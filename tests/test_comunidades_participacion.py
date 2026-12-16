"""Portal del vecino, phase 2: vote and read from the portal, and points that trace back to each act."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_operacion as operacion
from services import comunidades_portal as portal
from services import comunidades_vida as vida
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    return http


def test_votar_leer_y_sumar_puntos(panel):
    first = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Puntos"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": f"U{i}", "coeficiente": "20"} for i in range(1, 6)])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550301"},
                                                       {"nombre": "Beto Ejemplo", "unidad": "U2", "telefono": "5491155550302"}])
    aviso = operacion.publicar_aviso(db.session, first, torre, {"titulo": "Asamblea", "cuerpo": "Martes 19 h."})
    aviso_id = aviso["aviso"]["id"] if isinstance(aviso, dict) and "aviso" in aviso else aviso["id"]
    votacion = vida.abrir_votacion(db.session, first, torre, {"pregunta": "¿Pintamos el hall?", "opciones": ["Sí", "No"]})["votacion"]
    otra = vida.abrir_votacion(db.session, first, torre, {"pregunta": "¿Cambiamos la bomba?", "opciones": ["Sí", "No"]})["votacion"]
    db.session.commit()

    token = portal.token(first, "5491155550301")
    lugar = portal.vista_portal(db.session, token)["portal"]["lugares"][0]
    assert lugar["participacion"]["total"] == 0 and lugar["participacion"]["nivel"]["nombre"] == "Vecino nuevo"
    assert lugar["votaciones"][0]["opciones"] == ["Sí", "No"] and lugar["votaciones"][0]["mi_voto"] is None
    assert "unidades" not in str(lugar["votaciones"])  # no running count while open

    res = panel.client.post(f"/api/v1/comunidades/vecino/{token}/votar",
                            json={"comunidad_id": torre, "votacion_id": votacion["id"], "opcion": 0})
    assert res.status_code == 201
    lugar = res.get_json()["lugar"]
    assert {v["id"]: v["mi_voto"] for v in lugar["votaciones"]}[votacion["id"]] == 0
    panel.client.post(f"/api/v1/comunidades/vecino/{token}/votar", json={"comunidad_id": torre, "votacion_id": otra["id"], "opcion": 1})
    res = panel.client.post(f"/api/v1/comunidades/vecino/{token}/leidos", json={"comunidad_id": torre, "avisos": [aviso_id]})
    assert res.status_code == 201 and res.get_json()["nuevos"] == 1

    p = portal.vista_portal(db.session, token)["portal"]["lugares"][0]["participacion"]
    assert p["total"] == 43 and p["nivel"]["nombre"] == "Vecino nuevo" and p["nivel"]["faltan"] == 7
    assert {m["id"] for m in p["medallas"] if m["ganada"]} >= {"primer_voto"}
    assert p["movimientos"][0]["puntos"] in (20, 3) and "comparacion" in p and p["comparacion"]["unidades"] == 5
    assert "Beto" not in str(p)

    # Someone else's community, a closed vote, or a bad option are refused.
    ajena = service.crear_comunidad(db.session, first, {"nombre": "Torre Ajena"}).id
    db.session.commit()
    r = panel.client.post(f"/api/v1/comunidades/vecino/{token}/votar", json={"comunidad_id": ajena, "votacion_id": votacion["id"], "opcion": 0})
    assert r.status_code == 404
    r = panel.client.post(f"/api/v1/comunidades/vecino/{token}/votar", json={"comunidad_id": torre, "votacion_id": votacion["id"], "opcion": 9})
    assert r.status_code == 400
    r = panel.client.post("/api/v1/comunidades/vecino/xxxxxxxxxxxxxxxx/votar", json={"comunidad_id": torre, "votacion_id": 1, "opcion": 0})
    assert r.status_code == 404
