"""Beneficios: points earned by taking part, exchanged once, honoured with a code."""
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


def test_beneficios_y_canje(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Beneficios", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "L1"}, {"codigo": "L2"}])
    service.cargar_personas(db.session, t.id, c, [{"nombre": "Ana Ejemplo", "unidad": "L1", "telefono": "5491155556601"},
                                                   {"nombre": "Beto Ejemplo", "unidad": "L2", "telefono": "5491155556602"}])
    db.session.commit()
    ana, beto = portal.token(t.id, "5491155556601"), portal.token(t.id, "5491155556602")
    q = f"?tenant_slug={t.slug}"
    base = f"/api/v1/comunidades/{c}/beneficios"
    post = lambda path, body=None: panel.client.post(f"{base}{path}{q}", json=body or {}, headers=panel.auth)

    assert post("", {"comercio": "Panadería Demo", "titulo": "Docena de facturas", "puntos": 0}).status_code == 400
    b = post("", {"comercio": "Panadería Demo", "titulo": "Docena de facturas", "puntos": 15, "cupo": 1}).get_json()["beneficio"]
    caro = post("", {"comercio": "Vivero Demo", "titulo": "Planta de regalo", "puntos": 500}).get_json()["beneficio"]
    lugar = portal.vista_portal(db.session, ana)["portal"]["lugares"][0]
    assert [x["titulo"] for x in lugar["beneficios"]] == ["Docena de facturas", "Planta de regalo"]
    assert lugar["participacion"]["disponibles"] == 0

    url = "/api/v1/comunidades/vecino"
    assert panel.client.post(f"{url}/{ana}/beneficios/{b['id']}/canje", json={"comunidad_id": c}).status_code == 409  # sin puntos
    # Proposing an idea earns 15 points.
    assert panel.client.post(f"{url}/{ana}/propuestas", json={"comunidad_id": c, "titulo": "Más árboles"}).status_code == 201
    r = panel.client.post(f"{url}/{ana}/beneficios/{b['id']}/canje", json={"comunidad_id": c})
    assert r.status_code == 201
    canje, lugar = r.get_json()["canje"], r.get_json()["lugar"]
    assert len(canje["codigo"]) == 6 and canje["estado"] == "pendiente"
    assert lugar["participacion"]["total"] == 15 and lugar["participacion"]["disponibles"] == 0 and lugar["participacion"]["canjeados"] == 15
    assert lugar["canjes"][0]["codigo"] == canje["codigo"] and [x["titulo"] for x in lugar["beneficios"]] == ["Planta de regalo"]  # cupo agotado
    assert panel.client.post(f"{url}/{ana}/beneficios/{b['id']}/canje", json={"comunidad_id": c}).status_code == 409
    assert panel.client.post(f"{url}/{ana}/beneficios/{caro['id']}/canje", json={"comunidad_id": c}).status_code == 409
    assert portal.vista_portal(db.session, beto)["portal"]["lugares"][0]["canjes"] == []

    visto = panel.client.get(f"{base}{q}", headers=panel.auth).get_json()
    assert visto["canjes"][0]["unidad"] == "L1" and "codigo" not in visto["canjes"][0] and visto["beneficios"][0]["quedan"] == 0
    assert post("/canjes/usar", {"codigo": "12"}).status_code == 400
    r = post("/canjes/usar", {"codigo": canje["codigo"]})
    assert r.status_code == 201 and r.get_json()["canje"]["estado"] == "usado" and r.get_json()["canje"]["unidad"] == "L1"
    assert post("/canjes/usar", {"codigo": canje["codigo"]}).status_code == 404  # una sola vez
    assert post(f"/{caro['id']}/pausar").get_json()["beneficio"]["disponible"] is False
    assert portal.vista_portal(db.session, ana)["portal"]["lugares"][0]["beneficios"] == []
