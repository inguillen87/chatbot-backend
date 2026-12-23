"""Support can open the door for a locked-out person without ever knowing their password."""

from app import db
from models import AdminAuditLog, User
from tests.auth_test_utils import clerk_superadmin_headers


def _platform(client, slug="soporte-org"):
    sa = User(name="Plataforma", email=f"sa-{slug}@chatboc.ar", rol="super_admin")
    sa.set_password("Synthetic123")
    db.session.add(sa)
    db.session.commit()
    headers = clerk_superadmin_headers(sa)
    created = client.post(
        "/api/admin/tenants",
        json={"slug": slug, "nombre": "Organización sintética", "tipo": "municipio", "email_admin": f"owner@{slug}.invalid"},
        headers=headers,
    )
    assert created.status_code == 201, created.json
    return sa, headers


def test_lists_who_signs_in_without_any_credential(client):
    _sa, headers = _platform(client)

    response = client.get("/api/admin/tenants/soporte-org/access-support/users", headers=headers)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    body = response.json
    assert body["link_minutes"] == 60
    assert [(user["email"], user["is_owner"]) for user in body["users"]] == [("owner@soporte-org.invalid", True)]
    assert not {"password", "password_hash", "token", "entity_token"} & set(body["users"][0])


def test_one_time_link_lets_the_person_choose_the_password(client):
    _sa, headers = _platform(client, "soporte-enlace")
    owner = User.query.filter_by(email="owner@soporte-enlace.invalid").one()

    issued = client.post(
        f"/api/admin/tenants/soporte-enlace/access-support/users/{owner.id}/reset-link", headers=headers
    )

    assert issued.status_code == 200, issued.json
    assert issued.json["single_use"] is True and issued.json["expires_in_minutes"] == 60
    token = issued.json["token"]
    audit = AdminAuditLog.query.filter_by(action="issue_access_reset_link").one()
    assert audit.details == {"target_user_id": owner.id}
    assert token not in str(audit.details)

    confirmed = client.post(
        "/api/auth/password/reset/confirm", json={"token": token, "new_password": "NuevaClave2026"}
    )
    assert confirmed.status_code == 200, confirmed.json
    db.session.refresh(owner)
    assert owner.check_password("NuevaClave2026")
    # The link works once.
    again = client.post("/auth/password/reset/confirm", json={"token": token, "new_password": "OtraClave2026"})
    assert again.status_code == 400


def test_refuses_other_organizations_and_platform_accounts(client):
    sa, headers = _platform(client, "soporte-limites")
    created = client.post(
        "/api/admin/tenants",
        json={"slug": "soporte-ajena", "nombre": "Otra sintética", "tipo": "municipio", "email_admin": "owner@soporte-ajena.invalid"},
        headers=headers,
    )
    assert created.status_code == 201, created.json
    foreign = User.query.filter_by(email="owner@soporte-ajena.invalid").one()

    wrong_tenant = client.post(
        f"/api/admin/tenants/soporte-limites/access-support/users/{foreign.id}/reset-link", headers=headers
    )
    assert wrong_tenant.status_code == 404
    platform = client.post(
        f"/api/admin/tenants/soporte-limites/access-support/users/{sa.id}/reset-link", headers=headers
    )
    assert platform.status_code == 404
    anonymous = client.application.test_client()
    assert anonymous.get("/api/admin/tenants/soporte-limites/access-support/users").status_code in (401, 403)
    assert anonymous.post(f"/api/admin/tenants/soporte-limites/access-support/users/{foreign.id}/reset-link").status_code in (401, 403)
    db.session.refresh(foreign)
    assert foreign.password_reset_selector is None


def test_real_mailbox_then_the_link_goes_by_email_and_support_never_sees_it(client, monkeypatch):
    _sa, headers = _platform(client, "soporte-correo")
    owner = User.query.filter_by(email="owner@soporte-correo.invalid").one()
    base = f"/api/admin/tenants/soporte-correo/access-support/users/{owner.id}"

    changed = client.post(f"{base}/email", json={"email": "  Persona.Real@Example.com ", "name": "Persona Real"}, headers=headers)
    assert changed.status_code == 200, changed.json
    assert changed.json["email"] == "persona.real@example.com" and changed.json["name"] == "Persona Real"
    assert not {"password", "token"} & set(changed.json)
    assert client.post(f"{base}/email", json={"email": "no-es-un-correo"}, headers=headers).status_code == 400
    otra = User(name="Otra", email="ocupado@example.com", rol="admin")
    otra.set_password("Synthetic123")
    db.session.add(otra)
    db.session.commit()
    assert client.post(f"{base}/email", json={"email": "Ocupado@example.com"}, headers=headers).status_code == 409

    sent = {}

    def fake_send(user, token, *, organization, minutes):
        sent.update(to=user.email, token=token, organization=organization, minutes=minutes)
        return True
    monkeypatch.setattr("services.auth_notification_service.send_access_link_email", fake_send)
    monkeypatch.setattr("services.auth_notification_service.access_link_mail_ready", lambda: True)
    mailed = client.post(f"{base}/send-link", headers=headers)
    assert mailed.status_code == 200, mailed.json
    assert mailed.json["sent"] is True and "token" not in mailed.json and sent["token"] not in str(mailed.json)
    assert sent["to"] == "persona.real@example.com" and sent["minutes"] == 60
    # The mailed link is the same one-time link: the person chooses the password.
    assert client.post("/api/auth/password/reset/confirm", json={"token": sent["token"], "new_password": "ClaveElegida2026"}).status_code == 200
    db.session.refresh(owner)
    assert owner.check_password("ClaveElegida2026")
    # Without a mail service the answer says so instead of pretending.
    monkeypatch.setattr("services.auth_notification_service.send_access_link_email", lambda *a, **k: False)
    monkeypatch.setattr("services.clerk_invitations.invite", lambda email: "unavailable")
    assert client.post(f"{base}/send-link", headers=headers).status_code == 503
    # No mail password on the server: the sign-in provider sends the invitation, and no reset token is made.
    monkeypatch.setattr("services.auth_notification_service.access_link_mail_ready", lambda: False)
    invited = []
    monkeypatch.setattr("services.clerk_invitations.invite", lambda email: invited.append(email) or "sent")
    by_invitation = client.post(f"{base}/send-link", headers=headers)
    assert by_invitation.status_code == 200 and by_invitation.json["via"] == "invitation" and by_invitation.json["expires_in_days"] == 7
    assert invited == ["persona.real@example.com"]
    monkeypatch.setattr("services.clerk_invitations.invite", lambda email: "already_registered")
    known = client.post(f"{base}/send-link", headers=headers)
    assert known.status_code == 409 and known.json["reason_code"] == "access_already_registered" and known.json["login_url"].endswith("/login")


def test_the_provider_invitation_asks_only_when_the_person_is_new(app, monkeypatch):
    from services import clerk_invitations as inv
    calls = []

    class Answer:
        def __init__(self, status, body): self.status_code, self._body = status, body
        def json(self): return self._body
    people = {"value": []}
    monkeypatch.setattr(inv.requests, "get", lambda url, **k: calls.append(("get", url, k["params"]["email_address"])) or Answer(200, people["value"]))
    monkeypatch.setattr(inv.requests, "post", lambda url, **k: calls.append(("post", url, k["json"])) or Answer(200, {"id": "inv_1"}))
    monkeypatch.setenv("CLERK_SECRET_KEY", "synthetic")
    monkeypatch.setattr("services.clerk_auth_service.clerk_enabled", lambda: True)
    with app.app_context():
        assert inv.invite(" Nueva@Example.com ") == "sent"
        assert calls[0][2] == "nueva@example.com" and calls[1][2]["notify"] is True and calls[1][2]["redirect_url"].endswith("/login")
        people["value"] = [{"id": "user_1"}]
        calls.clear()
        assert inv.invite("nueva@example.com") == "already_registered" and [c[0] for c in calls] == ["get"]
        monkeypatch.delenv("CLERK_SECRET_KEY")
        assert inv.invite("nueva@example.com") == "unavailable"


def test_a_placeholder_address_is_not_mailed(client):
    _sa, headers = _platform(client, "soporte-local")
    owner = User.query.filter_by(email="owner@soporte-local.invalid").one()
    owner.email = "admin@soporte-local.chatboc.local"
    db.session.commit()
    r = client.post(f"/api/admin/tenants/soporte-local/access-support/users/{owner.id}/send-link", headers=headers)
    assert r.status_code == 409 and r.json["reason_code"] == "access_email_placeholder"


def test_an_open_relay_is_used_without_login_and_a_closed_one_is_not(app, monkeypatch):
    import smtplib
    from services import auth_notification_service as mailer
    calls = []

    class Relay:
        def __init__(self, host, port, timeout=None): calls.append(("connect", host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): calls.append(("tls",))
        def login(self, *a): calls.append(("login",))
        def send_message(self, msg): calls.append(("send", msg["To"], "restablecer#token=" in msg.get_body(("plain",)).get_content()))
    monkeypatch.setattr(smtplib, "SMTP", Relay)
    for key in ("ZOHO_SMTP_USER", "SMTP_USER", "ZOHO_SMTP_PASSWORD", "SMTP_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ZOHO_SMTP_HOST", "relay.example.com")
    person = User(name="Persona", email="persona@example.com", rol="admin")
    with app.app_context():
        monkeypatch.setitem(app.config, "SMTP_REQUIRE_AUTH", "false")
        assert mailer.send_access_link_email(person, "sel.ver", organization="Org", minutes=60) is True
        assert ("login",) not in calls and ("send", "persona@example.com", True) in calls
        calls.clear()
        monkeypatch.setitem(app.config, "SMTP_REQUIRE_AUTH", "true")
        assert mailer.send_access_link_email(person, "sel.ver", organization="Org", minutes=60) is False
        assert calls == []
