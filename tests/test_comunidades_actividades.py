"""Actividades: sign up people of one's unit, waiting list, automatic promotion, roster only for the administration."""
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


def test_actividades_e_inscripciones(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Club Actividades", "tipo": "club"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "S1"}, {"codigo": "S2"}])
    service.cargar_personas(db.session, t.id, c, [{"nombre": "Ana Ejemplo", "unidad": "S1", "telefono": "5491155557701"},
                                                   {"nombre": "Beto Ejemplo", "unidad": "S2", "telefono": "5491155557702"}])
    db.session.commit()
    ana, beto = portal.token(t.id, "5491155557701"), portal.token(t.id, "5491155557702")
    q = f"?tenant_slug={t.slug}"
    base = f"/api/v1/comunidades/{c}/actividades"
    post = lambda path, body=None: panel.client.post(f"{base}{path}{q}", json=body or {}, headers=panel.auth)
    url = "/api/v1/comunidades/vecino"

    assert post("", {"nombre": " ", "cupo": 2}).status_code == 400
    a = post("", {"nombre": "Escuelita de fútbol", "horario": "Martes y jueves 18 h", "lugar": "Cancha 2", "a_cargo": "Profe Demo",
                  "cupo": 2, "cuota": "12000"}).get_json()["actividad"]
    assert a["quedan"] == 2 and a["cuota"] == "12000.00"

    ins = lambda tok, body: panel.client.post(f"{url}/{tok}/actividades/{a['id']}/inscripcion", json={"comunidad_id": c, **body})
    r = ins(ana, {})  # herself, by default
    assert r.status_code == 201 and r.get_json()["actividad"]["mias"][0]["nombre"] == "Ana Ejemplo" and "lista" not in r.get_json()["actividad"]
    assert ins(ana, {"nombre": "ana ejemplo"}).status_code == 409
    juli = ins(ana, {"nombre": "Juli (hija)"}).get_json()["actividad"]
    assert juli["quedan"] == 0 and [m["estado"] for m in juli["mias"]] == ["inscripta", "inscripta"]
    r = ins(beto, {"nombre": "Tomi"})
    assert r.get_json()["actividad"]["mias"] == [{"id": r.get_json()["actividad"]["mias"][0]["id"], "nombre": "Tomi", "estado": "espera", "puesto": 1}]

    visto = portal.vista_portal(db.session, beto)["portal"]["lugares"][0]["actividades"][0]
    assert visto["inscriptos"] == 2 and visto["en_espera"] == 1 and [m["nombre"] for m in visto["mias"]] == ["Tomi"]
    lista = panel.client.get(f"{base}{q}", headers=panel.auth).get_json()["actividades"][0]["lista"]
    assert [(i["nombre"], i["unidad"], i["estado"]) for i in lista] == [("Ana Ejemplo", "S1", "inscripta"), ("Juli (hija)", "S1", "inscripta"), ("Tomi", "S2", "espera")]

    # Beto cannot drop Ana's sign-up; when Ana drops hers, Tomi gets the place.
    ajena = juli["mias"][0]["id"]
    assert panel.client.post(f"{url}/{beto}/actividades/{a['id']}/inscripcion/{ajena}/baja", json={"comunidad_id": c}).status_code == 404
    r = panel.client.post(f"{url}/{ana}/actividades/{a['id']}/inscripcion/{ajena}/baja", json={"comunidad_id": c})
    assert r.status_code == 201 and [m["nombre"] for m in r.get_json()["actividad"]["mias"]] == ["Juli (hija)"]
    assert portal.vista_portal(db.session, beto)["portal"]["lugares"][0]["actividades"][0]["mias"][0]["estado"] == "inscripta"

    r = post(f"/{a['id']}/inscripciones/{juli['mias'][1]['id']}/baja")
    assert r.status_code == 201 and r.get_json()["entro"] is None and r.get_json()["actividad"]["quedan"] == 1
    assert post(f"/{a['id']}/pausar").get_json()["estado"] == "pausada"
    assert ins(ana, {"nombre": "Otra"}).status_code == 409
    assert portal.vista_portal(db.session, ana)["portal"]["lugares"][0]["actividades"] == []
    assert post(f"/{a['id']}/cerrar").status_code == 201 and post(f"/{a['id']}/activar").status_code == 404
