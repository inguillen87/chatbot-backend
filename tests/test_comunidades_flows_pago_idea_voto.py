"""The payment, idea and vote Flows: valid Flow JSON 7.3 and each answer handled like the chat would."""
from datetime import date, timedelta

import pytest

from models import TenantProfile, db
from models_comunidades import ComunidadUnidad
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_propuestas as propuestas
from services import comunidades_vida as vida
from services import comunidades_whatsapp_catalogo as catalogo
from services.comunidades_conversacion import responder_flow
from services.meta_flow_json import validate_flow_document
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    return http


def test_flows_pago_idea_voto(panel):
    for nombre in ("com_flow_pago", "com_flow_idea", "com_flow_votacion"):
        flow = catalogo.FLOWS[nombre]["flow"]
        assert validate_flow_document(flow).valid and catalogo.validar_flow(flow) == [], nombre
    assert all(catalogo.validar_plantilla(p) == [] for p in catalogo.PLANTILLAS)
    assert len({p["nombre"] for p in catalogo.PLANTILLAS}) == len(catalogo.PLANTILLAS)

    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Edificio Flows", "tipo": "consorcio"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "1A"}, {"codigo": "1B"}])
    u1, u2 = [u.id for u in ComunidadUnidad.query.filter_by(comunidad_id=c).order_by(ComunidadUnidad.codigo)]
    hoy = date.today()
    texto = lambda r: " ".join(m["texto"] for m in r["mensajes"])

    # Payment: it goes to the administration's inbox; the form never marks a payment by itself.
    avisos = []
    registrar = lambda s, tid, cid, data: avisos.append(data) or {"reclamo": {"nro_ticket": "T-1"}}
    limites = catalogo.datos_iniciales_flow(db.session, t.id, c, "com_flow_pago")
    assert limites["hoy"] == hoy.isoformat() and limites["desde"] < limites["hoy"]
    r = responder_flow(db.session, t.id, c, u1, {"medio": "transferencia", "monto": "305595", "fecha": hoy.isoformat(), "referencia": "OP 99"},
                       hoy=hoy, registrar_reclamo=registrar)
    assert "comprobante" in texto(r) and len(avisos) == 1
    assert "305595" in avisos[0]["descripcion"] and "transferencia" in avisos[0]["descripcion"] and "OP 99" in avisos[0]["descripcion"]
    futuro = responder_flow(db.session, t.id, c, u1, {"medio": "efectivo", "monto": "10", "fecha": (hoy + timedelta(days=2)).isoformat()},
                            hoy=hoy, registrar_reclamo=registrar)
    assert "Faltó" in texto(futuro) and len(avisos) == 1

    # Idea: published like from the portal, with the limit of three open ideas per unit.
    r = responder_flow(db.session, t.id, c, u1, {"titulo": "Más bicicleteros", "detalle": "Junto a la cochera"}, hoy=hoy)
    assert "Más bicicleteros" in texto(r)
    assert [p["titulo"] for p in propuestas.de_comunidad(db.session, t.id, c)] == ["Más bicicleteros"]
    for titulo in ("Luces led", "Huerta en la terraza"):
        responder_flow(db.session, t.id, c, u1, {"titulo": titulo}, hoy=hoy)
    assert "tres ideas" in texto(responder_flow(db.session, t.id, c, u1, {"titulo": "Otra idea más"}, hoy=hoy))
    assert "Faltó" in texto(responder_flow(db.session, t.id, c, u2, {"titulo": "ok"}, hoy=hoy))

    # Vote: the option id carries its vote; a closed vote is said, never moved to another one.
    assert catalogo.datos_votacion(db.session, t.id, c) is None
    v = vida.abrir_votacion(db.session, t.id, c, {"pregunta": "¿Pintamos el frente?", "opciones": ["Sí", "No"]})["votacion"]["id"]
    datos = catalogo.datos_iniciales_flow(db.session, t.id, c, "com_flow_votacion")
    assert datos["pregunta"] == "¿Pintamos el frente?" and datos["opciones"] == [{"id": f"{v}-0", "title": "Sí"}, {"id": f"{v}-1", "title": "No"}]
    r = responder_flow(db.session, t.id, c, u1, {"opcion": f"{v}-1"}, hoy=hoy)
    assert "No" in texto(r) and "¿Pintamos el frente?" in texto(r)
    assert vida.votaciones(db.session, t.id, c)[0]["opciones"][1]["unidades"] == 1
    vida.cerrar_votacion(db.session, t.id, c, v)
    assert "ya cerró" in texto(responder_flow(db.session, t.id, c, u2, {"opcion": f"{v}-0"}, hoy=hoy))
    assert responder_flow(db.session, t.id, c, u2, {"opcion": "999999-0"}, hoy=hoy)["derivar"] is True


def test_botones_de_plantillas_tienen_respuesta(panel):
    """Every template button lands on something the chat answers, with or without the agenda form published."""
    from services.comunidades_conversacion import responder
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Edificio Botones", "tipo": "consorcio"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "1A"}])
    u = ComunidadUnidad.query.filter_by(comunidad_id=c).one().id
    nuevas = [p for p in catalogo.PLANTILLAS if p["nombre"] in ("com_reserva_recordatorio", "com_visita_pase", "com_actividad_nueva",
              "com_actividad_lugar", "com_propuesta_apoyada", "com_propuesta_respondida", "com_presupuestos_votar",
              "com_beneficio_canjeado", "com_objeto_encontrado")]
    assert len(nuevas) == 9
    for accion in {a for p in nuevas for a, _ in p["botones"]}:
        r = responder(db.session, t.id, c, u, accion, {}, simular=True)
        assert r["mensajes"] and "No reconocí" not in r["mensajes"][0]["texto"] and not r["derivar"], accion
