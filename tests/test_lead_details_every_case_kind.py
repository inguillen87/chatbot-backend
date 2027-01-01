"""Shop and unified cases keep their CRM notes in ``datos_extra``; municipality cases in ``detalles``.

The platform CRM read ``detalles`` on all of them: with one shop case in the period every platform
view answered 500, and a note written on a shop case was reported as saved and lost.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from models import AdminAuditLog, MunicipioTicket, PymeTicket, TenantProfile, TenantTicket, User
from tests.auth_test_utils import clerk_superadmin_headers


def _user(email, kind, rol="admin"):
    user = User(email=email, name=email.split("@")[0], rol=rol, tipo_chat=kind)
    user.set_password("pass")
    db.session.add(user)
    db.session.flush()
    return user


@pytest.fixture
def scene(client, app):
    admin = _user("sa-details@test.com", "admin", "super_admin")
    town_owner, shop_owner = _user("town-details@test.com", "municipio"), _user("shop-details@test.com", "pyme")
    town = TenantProfile(slug="town-details", nombre="Town", tipo="municipio", municipio_id=town_owner.id)
    shop = TenantProfile(slug="shop-details", nombre="Shop", tipo="pyme", pyme_id=shop_owner.id)
    db.session.add_all([town, shop])
    db.session.flush()
    claim = MunicipioTicket(tenant_id=town.id, municipio_id=town_owner.id, pregunta="Luz", estado="nuevo")
    sale = PymeTicket(tenant_id=shop.id, pregunta="¿Tienen stock?", nro_ticket=7001, estado="nuevo",
                      telefono="000 0001", datos_extra={"nombre": "Ana Inventada", "canal": "web"})
    lead = TenantTicket(tenant_id=shop.id, descripcion="Quiero comprar", categoria="lead_capture",
                        datos_extra={"contact": {"name": "Luis Inventado", "phone": "000 0002"}})
    query = TenantTicket(tenant_id=shop.id, descripcion="¿A qué hora abren?", categoria="consulta")
    db.session.add_all([claim, sale, lead, query])
    db.session.commit()
    return {"headers": clerk_superadmin_headers(admin), "town": town, "shop": shop, "claim": claim, "sale": sale, "lead": lead}


def _pipeline(client, scene, query=""):
    response = client.get(f"/api/admin/leads/pipeline{query}", headers=scene["headers"])
    assert response.status_code == 200
    return response.get_json()


def test_the_platform_crm_lists_the_cases_of_every_kind_of_organization(client, scene):
    items = {item["id"]: item for item in _pipeline(client, scene)["items"]}
    sale = items[f"pyme:{scene['sale'].id}"]
    assert (sale["nombre"], sale["telefono"], sale["tenant_slug"]) == ("Ana Inventada", "000 0001", "shop-details")
    lead = items[f"tenant:{scene['lead'].id}"]
    assert (lead["nombre"], lead["telefono"], lead["summary"]) == ("Luis Inventado", "000 0002", "Quiero comprar")
    # A question about opening hours is not a sale.
    assert len([key for key in items if key.startswith("tenant:")]) == 1


@pytest.mark.parametrize("path", ["strategic-overview", "analytics/tenant-health"])
def test_platform_views_answer_when_there_are_shop_cases(client, scene, path):
    prefix = "/api/admin/leads" if path.startswith("strategic") else "/api/admin"
    response = client.get(f"{prefix}/{path}", headers=scene["headers"])
    assert response.status_code == 200


@pytest.mark.parametrize("kind, key", [("pyme", "sale"), ("tenant", "lead"), ("municipio", "claim")])
def test_a_note_and_a_stage_survive_the_next_read_and_keep_what_was_there(client, scene, kind, key):
    case = scene[key]
    slug = "town-details" if kind == "municipio" else "shop-details"
    base = f"/api/admin/tenants/{slug}/leads/{kind}/{case.id}"
    before = dict(case.datos_extra or {}) if kind != "municipio" else {}
    assert client.post(f"{base}/timeline", json={"note": "Lo llamo mañana"}, headers=scene["headers"]).status_code == 200
    assert client.patch(f"{base}/stage", json={"stage": "calificado"}, headers=scene["headers"]).status_code == 200
    db.session.expire_all()
    timeline = client.get(f"{base}/timeline", headers=scene["headers"]).get_json()["timeline"]
    assert "Lo llamo mañana" in [event.get("note") for event in timeline]
    assert client.get(f"/api/admin/leads/{kind}/{case.id}/timeline", headers=scene["headers"]).get_json()["timeline"]
    stored = next(item for item in _pipeline(client, scene)["items"] if item["id"] == f"{kind}:{case.id}")
    assert stored["stage"] == "calificado"
    if before:
        assert before.items() <= db.session.get(type(case), case.id).datos_extra.items()


def test_a_small_organization_is_not_hidden_by_the_newest_cases_of_the_rest(client, scene):
    now = datetime.now(timezone.utc)
    scene["sale"].fecha = now - timedelta(days=5)
    db.session.add_all([
        MunicipioTicket(tenant_id=scene["town"].id, municipio_id=scene["town"].municipio_id, pregunta=f"Caso {n}", fecha=now)
        for n in range(4)
    ])
    db.session.commit()
    everybody = _pipeline(client, scene, "?limit=3")
    assert everybody["truncated"] is True and everybody["total"] == 3
    shop = _pipeline(client, scene, "?limit=3&tenant_slug=SHOP-details")
    assert {item["tenant_slug"] for item in shop["items"]} == {"shop-details"}
    assert f"pyme:{scene['sale'].id}" in {item["id"] for item in shop["items"]}
    assert shop["truncated"] is False
    assert _pipeline(client, scene, "?tenant_slug=no-existe")["items"] == []


def test_old_cases_that_only_carry_the_owner_account_still_belong_to_their_organization(client, scene):
    old = MunicipioTicket(municipio_id=scene["town"].municipio_id, pregunta="Caso viejo", estado="nuevo")
    db.session.add(old)
    db.session.commit()
    town = _pipeline(client, scene, "?tenant_slug=town-details")
    assert f"municipio:{old.id}" in {item["id"] for item in town["items"]}


def test_moving_several_cases_leaves_alone_the_one_that_belongs_to_somebody_else(client, scene):
    response = client.patch("/api/admin/leads/bulk-stage", headers=scene["headers"], json={"stage": "ganado", "updates": [
        {"ticket_type": "pyme", "ticket_id": scene["sale"].id, "tenant_slug": "shop-details"},
        {"ticket_type": "municipio", "ticket_id": scene["claim"].id, "tenant_slug": "shop-details"},
    ]})
    body = response.get_json()
    assert (response.status_code, body["changed"], len(body["errors"])) == (200, 1, 1)
    db.session.expire_all()
    assert db.session.get(PymeTicket, scene["sale"].id).estado == "cerrado"
    assert db.session.get(MunicipioTicket, scene["claim"].id).estado == "nuevo"
    entry = AdminAuditLog.query.filter_by(action="lead_bulk_stage_update").one()
    assert f"pyme:{scene['sale'].id}" in str(entry.details) and f"municipio:{scene['claim'].id}" not in str(entry.details)
