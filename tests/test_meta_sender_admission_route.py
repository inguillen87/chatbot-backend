"""Super admin switch for the per-number Meta admission; offline, real SQLite."""
import pytest

from models import AuditEvent, ProviderSender, db
from routes.meta_sender_admission import meta_sender_admission_bp
from services.auth_session_lifecycle import issue_token
from services.meta_sender_admission import ADMISSION_KEY
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

PREFIX = "/api/internal/meta-senders"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(meta_sender_admission_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    return http


def _sender():
    return db.session.query(ProviderSender).filter(ProviderSender.phone_number_id.isnot(None)).order_by(ProviderSender.id).first()


def test_only_a_platform_super_admin_can_list_or_switch(panel):
    sender = _sender()
    target = PREFIX + "/" + str(sender.id) + "/admission"
    body = {"tenant_id": sender.tenant_id, "mode": "open"}
    assert panel.client.get(PREFIX).status_code == 401
    assert panel.client.post(target, json=body).status_code == 401
    assert panel.client.post(target, json=body, headers={"Authorization": "Bearer bad"}).status_code == 401
    db.session.expire_all()
    assert not (_sender().metadata_json or {}).get(ADMISSION_KEY)


def test_switch_opens_one_number_audits_it_and_returns_to_canary(panel):
    sender = _sender()
    sender_id, tenant_id = sender.id, sender.tenant_id
    listed = panel.client.get(PREFIX, headers=panel.auth).get_json()
    assert listed["ok"] and {row["admission"] for row in listed["senders"]} == {"canary"}
    assert sender_id in {row["sender_id"] for row in listed["senders"]}
    target = PREFIX + "/" + str(sender_id) + "/admission"
    # Wrong tenant, unknown mode and extra fields never write.
    assert panel.client.post(target, json={"tenant_id": tenant_id + 999, "mode": "open"}, headers=panel.auth).status_code == 404
    assert panel.client.post(target, json={"tenant_id": tenant_id, "mode": "all"}, headers=panel.auth).status_code == 400
    assert panel.client.post(target, json={"tenant_id": tenant_id, "mode": "open", "contact": "x"},
                             headers=panel.auth).status_code == 400
    db.session.expire_all()
    assert AuditEvent.query.filter_by(event_type="meta_sender_admission_changed").count() == 0
    opened = panel.client.post(target, json={"tenant_id": tenant_id, "mode": "open"}, headers=panel.auth)
    assert opened.status_code == 200 and opened.get_json()["admission"] == "open"
    db.session.expire_all()
    assert db.session.get(ProviderSender, sender_id).metadata_json[ADMISSION_KEY] == "open"
    rows = panel.client.get(PREFIX, headers=panel.auth).get_json()["senders"]
    assert [row["admission"] for row in rows if row["sender_id"] == sender_id] == ["open"]
    closed = panel.client.post(target, json={"tenant_id": tenant_id, "mode": "canary"}, headers=panel.auth)
    assert closed.get_json()["admission"] == "canary"
    audits = AuditEvent.query.filter_by(event_type="meta_sender_admission_changed").order_by(AuditEvent.id).all()
    assert [(a.details["from"], a.details["to"], a.resource_id) for a in audits] == [
        ("canary", "open", str(sender_id)), ("open", "canary", str(sender_id))]


def test_tenant_admin_token_cannot_switch(panel):
    sender = _sender()
    token = issue_token({"user_id": 2, "session_kind": "clerk", "auth_provider": "clerk",
        "clerk_sid": "synthetic-tenant-session", "sv": 0, "exp": 4102444800,
        "audience": "tenant_owner", "auth_intent": "tenant_owner"})
    result = panel.client.post(PREFIX + "/" + str(sender.id) + "/admission",
        json={"tenant_id": sender.tenant_id, "mode": "open"}, headers={"Authorization": "Bearer " + token})
    assert result.status_code in (401, 403)
    db.session.expire_all()
    assert not (_sender().metadata_json or {}).get(ADMISSION_KEY)
