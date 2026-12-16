"""Visitor passes: the neighbour authorises a visit from the portal and the entrance lets them in with the code."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_portal as portal
from services import comunidades_vida as vida
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_pase_de_visita(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    barrio = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Visitas", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, barrio, [{"codigo": "Lote 8"}, {"codigo": "Lote 9"}])
    service.cargar_personas(db.session, t.id, barrio, [{"nombre": "Ana Ejemplo", "unidad": "Lote 8", "telefono": "5491155552801"},
                                                        {"nombre": "Beto Ejemplo", "unidad": "Lote 9", "telefono": "5491155552802"}])
    db.session.commit()
    ana, beto = portal.token(t.id, "5491155552801"), portal.token(t.id, "5491155552802")
    url = "/api/v1/comunidades/vecino"

    r = panel.client.post(f"{url}/{ana}/visitas", json={"comunidad_id": barrio, "nombre": "Carla (amiga)", "nota": "Viene en auto"})
    assert r.status_code == 201
    visita = r.get_json()["visita"]
    assert len(visita["codigo"]) == 6 and visita["codigo"].isdigit() and visita["origen"] == "portal"
    assert [v["nombre"] for v in r.get_json()["lugar"]["visitas"]] == ["Carla (amiga)"]
    assert portal.vista_portal(db.session, beto)["portal"]["lugares"][0]["visitas"] == []
    assert panel.client.post(f"{url}/{ana}/visitas", json={"comunidad_id": barrio, "nombre": "X", "fecha": "2000-01-01"}).status_code == 400
    assert panel.client.post(f"{url}/{ana}/visitas", json={"comunidad_id": barrio, "nombre": "X", "unidad_id": 1}).status_code == 400
    # Another unit cannot cancel it.
    assert panel.client.post(f"{url}/{beto}/visitas/{visita['id']}/cancelar", json={"comunidad_id": barrio}).status_code == 404

    q = f"?tenant_slug={t.slug}"
    lista = panel.client.get(f"/api/v1/comunidades/{barrio}/visitas{q}", headers=panel.auth).get_json()["visitas"]
    assert [(v["unidad"], v["nombre"]) for v in lista] == [("Lote 8", "Carla (amiga)")]
    otro = "000000" if visita["codigo"] != "000000" else "111111"
    r = panel.client.post(f"/api/v1/comunidades/{barrio}/visitas/codigo{q}", json={"codigo": otro}, headers=panel.auth)
    assert r.status_code == 404
    r = panel.client.post(f"/api/v1/comunidades/{barrio}/visitas/codigo{q}", json={"codigo": visita["codigo"][:3] + " " + visita["codigo"][3:]},
                          headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["visita"]["estado"] == "ingreso" and r.get_json()["visita"]["unidad"] == "Lote 8"
    # The same pass does not open twice.
    r = panel.client.post(f"/api/v1/comunidades/{barrio}/visitas/codigo{q}", json={"codigo": visita["codigo"]}, headers=panel.auth)
    assert r.status_code == 404
    lugar = portal.vista_portal(db.session, ana)["portal"]["lugares"][0]
    assert lugar["visitas"][0]["estado"] == "ingreso"

    r = panel.client.post(f"{url}/{ana}/visitas", json={"comunidad_id": barrio, "nombre": "Plomero"})
    segunda = r.get_json()["visita"]["id"]
    assert panel.client.post(f"{url}/{ana}/visitas/{segunda}/cancelar", json={"comunidad_id": barrio}).status_code == 201
    assert [v["nombre"] for v in portal.vista_portal(db.session, ana)["portal"]["lugares"][0]["visitas"]] == ["Carla (amiga)"]
    assert vida.codigo_visita(segunda) != vida.codigo_visita(visita["id"])
