"""Prioridades de hoy: the to-do list comes from the data, most urgent first."""
from datetime import timedelta

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_vencimientos as vencimientos
from services.comunidades import hoy_local
from services.comunidades_prioridades import prioridades
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_prioridades(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Prioridades"}).id
    hoy = hoy_local()
    vencimientos.crear(db.session, t.id, torre, {"tipo": "matafuegos", "vence": (hoy - timedelta(days=9)).isoformat()})
    vencimientos.crear(db.session, t.id, torre, {"tipo": "seguro", "vence": (hoy + timedelta(days=3)).isoformat()})
    db.session.commit()
    lista = prioridades(db.session, t.id, None)["prioridades"]
    mias = [p for p in lista if p["comunidad_id"] == torre]
    assert mias[0]["titulo"] == "Recarga de matafuegos: vencido" and mias[0]["color"] == "rose"
    assert mias[1]["titulo"].startswith("Seguro integral del consorcio: vence pronto")
    assert prioridades(db.session, t.id, set())["prioridades"] == [] or all(p["comunidad_id"] is None for p in prioridades(db.session, t.id, set())["prioridades"])
    r = panel.client.get(f"/api/v1/comunidades/tablero/prioridades?tenant_slug={t.slug}", headers=panel.auth)
    assert r.status_code == 200 and r.get_json()["prioridades"]
