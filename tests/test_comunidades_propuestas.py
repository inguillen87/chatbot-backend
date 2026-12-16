"""Propuestas de vecinos: propose, back once per unit, never see who; the administration answers."""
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


def test_propuestas(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Ideas", "tipo": "consorcio"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": f"{n}A"} for n in range(1, 9)])
    service.cargar_personas(db.session, t.id, c, [{"nombre": f"Vecino {n}", "unidad": f"{n}A", "telefono": f"54911555530{n:02d}"} for n in range(1, 4)])
    db.session.commit()
    a, b, d = (portal.token(t.id, f"54911555530{n:02d}") for n in (1, 2, 3))
    url = "/api/v1/comunidades/vecino"

    r = panel.client.post(f"{url}/{a}/propuestas", json={"comunidad_id": c, "titulo": "Bicicletero en la cochera", "detalle": "Hay lugar al fondo."})
    assert r.status_code == 201
    p = r.get_json()["propuesta"]
    assert p["apoyos"] == 0 and p["meta"] == 2 and p["mia"] and "unidad" not in p
    vista_b = portal.vista_portal(db.session, b)["portal"]["lugares"][0]["propuestas"]
    assert vista_b[0]["titulo"] == "Bicicletero en la cochera" and not vista_b[0]["mia"] and "unidad" not in vista_b[0]

    assert panel.client.post(f"{url}/{a}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c}).status_code == 409  # propia
    r = panel.client.post(f"{url}/{b}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c})
    assert r.status_code == 201 and r.get_json()["propuesta"]["apoyos"] == 1 and r.get_json()["propuesta"]["apoyada"]
    r = panel.client.post(f"{url}/{b}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c})  # lo retira
    assert r.get_json()["propuesta"]["apoyos"] == 0
    panel.client.post(f"{url}/{b}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c})
    r = panel.client.post(f"{url}/{d}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c})
    assert r.get_json()["propuesta"]["para_asamblea"]

    for n in range(2):
        assert panel.client.post(f"{url}/{a}/propuestas", json={"comunidad_id": c, "titulo": f"Idea {n}"}).status_code == 201
    assert panel.client.post(f"{url}/{a}/propuestas", json={"comunidad_id": c, "titulo": "Una más"}).status_code == 409
    assert panel.client.post(f"{url}/{a}/propuestas", json={"comunidad_id": c, "titulo": " "}).status_code == 400

    q = f"?tenant_slug={t.slug}"
    lista = panel.client.get(f"/api/v1/comunidades/{c}/propuestas{q}", headers=panel.auth).get_json()["propuestas"]
    assert lista[0]["titulo"] == "Bicicletero en la cochera" and lista[0]["unidad"] == "1A" and lista[0]["apoyos"] == 2
    r = panel.client.post(f"/api/v1/comunidades/{c}/propuestas/{p['id']}/respuesta{q}",
                          json={"estado": "aceptada", "respuesta": "Se instala en marzo."}, headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["propuesta"]["estado_texto"] == "Aceptada"
    assert panel.client.post(f"{url}/{d}/propuestas/{p['id']}/apoyo", json={"comunidad_id": c}).status_code == 409  # cerrada
    otra = lista[1]["id"]
    panel.client.post(f"/api/v1/comunidades/{c}/propuestas/{otra}/respuesta{q}", json={"estado": "oculta"}, headers=panel.auth)
    titulos = [x["titulo"] for x in portal.vista_portal(db.session, b)["portal"]["lugares"][0]["propuestas"]]
    assert len(titulos) == 2 and "Bicicletero en la cochera" in titulos

    from datetime import date
    from services.comunidades_participacion import participacion
    pa = participacion(db.session, t.id, c, portal.vista_portal(db.session, a)["portal"]["lugares"][0]["unidad_id"], hoy=date.today())
    assert {m["id"] for m in pa["medallas"] if m["ganada"]} >= {"con_ideas"}
