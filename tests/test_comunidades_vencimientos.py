"""Vencimientos: recurring duties with a traffic light, history, and a board across communities."""
from datetime import date, timedelta

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_vencimientos as v
from services.comunidades import hoy_local
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_sumar_meses_y_semaforo():
    assert v.sumar_meses(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert v.sumar_meses(date(2026, 12, 15), 6) == date(2027, 6, 15)
    hoy = date(2026, 12, 15)
    assert v.semaforo(date(2026, 12, 1), hoy) == "vencido"
    assert v.semaforo(date(2026, 12, 30), hoy) == "pronto"
    assert v.semaforo(date(2027, 3, 1), hoy) == "al_dia"


def test_vencimientos_de_punta_a_punta(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Vencimientos"}).id
    db.session.commit()
    q, base = f"?tenant_slug={t.slug}", f"/api/v1/comunidades/{torre}/vencimientos"
    datos = panel.client.get(base + q, headers=panel.auth).get_json()
    assert {s["tipo"] for s in datos["sugeridos"]} >= {"matafuegos", "tanques", "ascensores"}

    hoy = hoy_local()
    vencido = (hoy - timedelta(days=5)).isoformat()
    r = panel.client.post(base + q, headers=panel.auth, json={"tipo": "tanques", "vence": vencido, "proveedor": "Tanques Demo"})
    assert r.status_code == 201
    tanques = r.get_json()["vencimiento"]
    assert tanques["semaforo"] == "vencido" and tanques["cada_meses"] == 6 and tanques["titulo"] == "Limpieza de tanques de agua"
    panel.client.post(base + q, headers=panel.auth, json={"tipo": "seguro", "vence": (hoy + timedelta(days=10)).isoformat()})
    assert "tanques" not in {s["tipo"] for s in panel.client.get(base + q, headers=panel.auth).get_json()["sugeridos"]}

    tablero = panel.client.get(f"/api/v1/comunidades/tablero/vencimientos{q}", headers=panel.auth).get_json()
    mios = [x for x in tablero["vencimientos"] if x["comunidad_id"] == torre]
    assert [x["semaforo"] for x in mios] == ["vencido", "pronto"] and mios[0]["comunidad"] == "Torre Vencimientos"

    r = panel.client.post(f"{base}/{tanques['id']}/hecho{q}", headers=panel.auth, json={"nota": "Certificado 0042"})
    hecho = r.get_json()["vencimiento"]
    assert hecho["vence"] == v.sumar_meses(hoy, 6).isoformat() and hecho["semaforo"] == "al_dia" and hecho["veces"] == 1
    assert hecho["ultimo"]["nota"] == "Certificado 0042"
    assert panel.client.post(base + q, headers=panel.auth, json={"tipo": "otro", "vence": "mañana"}).status_code == 400
