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


def test_tablero_de_participacion_y_marca(panel):
    from services import comunidades_obras as obras
    from services.comunidades import hoy_local
    from services.comunidades_participacion import tablero
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Tablero"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": f"T{i}"} for i in range(1, 5)])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "T1", "telefono": "5491155550801"}])
    votacion = vida.abrir_votacion(db.session, t.id, torre, {"pregunta": "¿Cambiamos la bomba?", "opciones": ["Sí", "No"]})["votacion"]
    obra = obras.crear(db.session, t.id, torre, {"titulo": "Bomba nueva"})["obra"]
    r = obras.avanzar(db.session, t.id, torre, obra["id"], {"texto": "Llegó la bomba.", "avance": 50, "avisar": True})
    assert r["aviso_publicado"] is True
    t.tema, t.logo_url = {"primaryColor": "#0f766e"}, "https://cdn.example.com/logo.png"
    db.session.commit()

    token = portal.token(t.id, "5491155550801")
    vista = portal.vista_portal(db.session, token)["portal"]
    assert vista["marca"] == {"logo": "https://cdn.example.com/logo.png", "color": "#0f766e"}
    assert any(a["titulo"].startswith("Obra: Bomba nueva (50 %)") for a in vista["lugares"][0]["avisos"])
    portal.votar(db.session, token, {"comunidad_id": torre, "votacion_id": votacion["id"], "opcion": 0})
    db.session.commit()

    fila = [f for f in tablero(db.session, t.id, None, hoy=hoy_local())["comunidades"] if f["comunidad_id"] == torre][0]
    assert fila["unidades"] == 4 and fila["participan"] == 1 and fila["participacion_pct"] == 25
    assert fila["votos"] == 1 and fila["obras_en_curso"] == 1
    assert tablero(db.session, t.id, set(), hoy=hoy_local())["comunidades"] == []
    r = panel.client.get(f"/api/v1/comunidades/tablero/participacion?tenant_slug={t.slug}",
                         headers={"Authorization": "Bearer " + panel.bearer})
    assert r.status_code == 200 and r.get_json()["dias"] == 90


def test_portal_en_portugues_e_ingles(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Idiomas", "pais": "BR", "moneda": "BRL"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "101"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Joana Exemplo", "unidad": "101", "telefono": "5511955550901"}])
    operacion.publicar_aviso(db.session, t.id, torre, {"titulo": "Pintura", "cuerpo": "Segunda-feira."})
    db.session.commit()
    token = portal.token(t.id, "5511955550901")
    pt = panel.client.get(f"/api/v1/comunidades/vecino/{token}?idioma=pt").get_json()["portal"]
    assert pt["idioma_sugerido"] == "pt"
    p = pt["lugares"][0]["participacion"]
    assert p["nivel"]["nombre"] == "Vizinho novo" and p["medallas"][0]["titulo"] == "Primeiro voto"
    assert pt["lugares"][0]["avisos"][0]["titulo"] == "Pintura"  # what people write stays as written
    en = panel.client.get(f"/api/v1/comunidades/vecino/{token}?idioma=en").get_json()["portal"]
    assert en["lugares"][0]["participacion"]["reglas"][0]["texto"] == "You voted"
    es = panel.client.get(f"/api/v1/comunidades/vecino/{token}").get_json()["portal"]
    assert es["lugares"][0]["participacion"]["nivel"]["nombre"] == "Vecino nuevo"
