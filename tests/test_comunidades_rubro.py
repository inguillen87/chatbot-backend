"""The «Comunidades» catalogue rows: idempotent service and super admin operation."""
import pytest

from models import AuditEvent, Rubro, db
from routes.comunidades_admin import comunidades_admin_bp
from services.comunidades_rubro import KEYS, ensure_comunidades_rubros
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

PATH = "/api/internal/comunidades/rubro"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_admin_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    return http


def test_service_creates_the_line_once_and_keeps_ids(panel):
    first = ensure_comunidades_rubros(db.session)
    db.session.commit()
    assert set(first) == set(KEYS) and all(first.values())
    ids = {row.clave: row.id for row in Rubro.query.filter(Rubro.clave.in_(KEYS))}
    root = ids["comunidades_root"]
    assert {row.padre_id for row in Rubro.query.filter(Rubro.clave.in_(KEYS[1:]))} == {root}
    Rubro.query.filter_by(clave="consorcios").one().nombre = "Renamed by hand"
    db.session.commit()
    again = ensure_comunidades_rubros(db.session)
    db.session.commit()
    assert not any(again.values())
    assert {row.clave: row.id for row in Rubro.query.filter(Rubro.clave.in_(KEYS))} == ids
    assert Rubro.query.filter_by(clave="consorcios").one().nombre == "Consorcios y edificios"


def test_only_a_super_admin_can_enable_the_line_and_it_is_audited_once(panel):
    assert panel.client.get(PATH).status_code == 401
    assert panel.client.post(PATH).status_code == 401
    assert Rubro.query.filter(Rubro.clave.in_(KEYS)).count() == 0
    before = panel.client.get(PATH, headers=panel.auth).get_json()
    assert before["ok"] and before["ready"] is False and before["rubros"] == []
    done = panel.client.post(PATH, headers=panel.auth).get_json()
    assert done["ready"] and sorted(done["created"]) == sorted(KEYS) and len(done["rubros"]) == len(KEYS)
    repeat = panel.client.post(PATH, headers=panel.auth).get_json()
    assert repeat["ready"] and repeat["created"] == []
    assert AuditEvent.query.filter_by(event_type="comunidades_rubro_created").count() == 1
    assert panel.client.get(PATH, headers=panel.auth).get_json()["ready"] is True


def test_cookie_panel_reads_status_by_post_with_its_origin(panel):
    """Browsers omit Origin on a same-origin GET, so the cookie path reads by POST."""
    from routes.meta_sender_admission import meta_sender_admission_bp
    panel.app.register_blueprint(meta_sender_admission_bp)
    panel.client.set_cookie("auth_token", panel.bearer)
    origin = {"Origin": "https://www.chatboc.ar"}
    assert panel.client.get(PATH).status_code == 403
    for path in (PATH + "/estado", "/api/internal/comunidades/esquema/estado", "/api/internal/meta-senders/estado"):
        assert panel.client.post(path).status_code == 403
        result = panel.client.post(path, headers=origin)
        assert result.status_code == 200 and result.get_json()["ok"] is True
    assert Rubro.query.filter(Rubro.clave.in_(KEYS)).count() == 0


def test_tenant_initialization_does_not_hide_the_communities_line_as_legacy():
    """init_tenants hides catalogue rows it does not know; this line must be known to it."""
    import inspect
    import init_tenants
    from services.comunidades_rubro import KEYS
    source = inspect.getsource(init_tenants.init_tenants)
    assert "comunidades_keys" in source and "valid_keys.update(comunidades_keys)" in source
    assert set(KEYS) == {"comunidades_root", "consorcios", "barrios_cerrados", "clubes"}
