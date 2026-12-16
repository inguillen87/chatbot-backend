"""Vehicles and pets: the neighbour registers them, the administration finds a plate however it is typed."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_portal as portal
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_vehiculos_y_mascotas(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    barrio = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Registros", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, barrio, [{"codigo": "Lote 4"}, {"codigo": "Lote 5"}])
    service.cargar_personas(db.session, t.id, barrio, [{"nombre": "Ana Ejemplo", "unidad": "Lote 4", "telefono": "5491155551401"},
                                                        {"nombre": "Beto Ejemplo", "unidad": "Lote 5", "telefono": "5491155551402"}])
    db.session.commit()
    ana, beto = portal.token(t.id, "5491155551401"), portal.token(t.id, "5491155551402")
    url = "/api/v1/comunidades/vecino"
    r = panel.client.post(f"{url}/{ana}/registros", json={"comunidad_id": barrio, "tipo": "vehiculo", "nombre": "ab 123 cd", "detalle": "Gol gris"})
    assert r.status_code == 201 and r.get_json()["registro"]["nombre"] == "AB123CD"
    auto = r.get_json()["registro"]["id"]
    panel.client.post(f"{url}/{ana}/registros", json={"comunidad_id": barrio, "tipo": "mascota", "nombre": "Toby", "detalle": "Perro, caniche blanco"})
    assert panel.client.post(f"{url}/{ana}/registros", json={"comunidad_id": barrio, "tipo": "vehiculo", "nombre": "x"}).status_code == 400
    lugar = portal.vista_portal(db.session, ana)["portal"]["lugares"][0]
    assert [x["nombre"] for x in lugar["registros"]] == ["Toby", "AB123CD"] or [x["nombre"] for x in lugar["registros"]] == ["AB123CD", "Toby"]
    assert portal.vista_portal(db.session, beto)["portal"]["lugares"][0]["registros"] == []
    assert panel.client.post(f"{url}/{beto}/registros/{auto}/quitar", json={"comunidad_id": barrio}).status_code == 404

    q = f"?tenant_slug={t.slug}"
    r = panel.client.get(f"/api/v1/comunidades/{barrio}/registros{q}&buscar=ab-123", headers=panel.auth).get_json()
    assert [x["unidad"] for x in r["registros"]] == ["Lote 4"] and r["vehiculos"] == 1
    assert panel.client.get(f"/api/v1/comunidades/{barrio}/registros{q}&buscar=caniche", headers=panel.auth).get_json()["mascotas"] == 1
    assert panel.client.post(f"{url}/{ana}/registros/{auto}/quitar", json={"comunidad_id": barrio}).status_code == 201
    assert panel.client.get(f"/api/v1/comunidades/{barrio}/registros{q}", headers=panel.auth).get_json()["vehiculos"] == 0
