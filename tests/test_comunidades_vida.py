"""Bookings, weighted votes and the neighbour's conversation."""
from datetime import date

import pytest

from models import MunicipioTicket, TenantProfile, db
from models_comunidades import ComunidadReserva, ComunidadVoto
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as chat
from services import comunidades_vida as vida
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

HOY = date(2026, 12, 13)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _torre():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Vida"})
    service.cargar_unidades(db.session, first, torre.id, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "30"}, {"codigo": "U3", "coeficiente": "20"}])
    service.cargar_personas(db.session, first, torre.id, [{"nombre": "Ana Demo", "unidad": "U1", "telefono": "5491155550101"},
                                                           {"nombre": "Ana Demo", "unidad": "U2", "telefono": "5491155550101"},
                                                           {"nombre": "Leo Demo", "unidad": "U3", "telefono": "5491155550103"}])
    db.session.commit()
    ids = {u["codigo"]: u["id"] for u in service.detalle(db.session, first, torre.id)["unidades"]}
    return first, second, torre.id, ids


def test_a_slot_is_booked_once_and_votes_weigh_by_coefficient(panel):
    first, second, torre, ids = _torre()
    sum_id = vida.crear_espacio(db.session, first, torre, {"nombre": "SUM"})["espacio"]["id"]
    with pytest.raises(service.ComunidadError, match="espacio_repetido"):
        vida.crear_espacio(db.session, first, torre, {"nombre": "sum"})
    slot = {"espacio_id": sum_id, "unidad": "U1", "fecha": "2026-12-24", "turno": "noche"}
    booked = vida.reservar(db.session, first, torre, slot, hoy=HOY)["reserva"]
    with pytest.raises(service.ComunidadError, match="reserva_turno_ocupado"):
        vida.reservar(db.session, first, torre, {**slot, "unidad": "U2"}, hoy=HOY)
    vida.reservar(db.session, first, torre, {**slot, "unidad": "U2", "turno": "tarde"}, hoy=HOY)
    for bad in ({**slot, "fecha": "2026-12-01"}, {**slot, "fecha": "2027-06-01"}, {**slot, "turno": "siesta"}, {**slot, "fecha": "x"}):
        with pytest.raises(service.ComunidadError, match="reserva_fecha_invalida"):
            vida.reservar(db.session, first, torre, bad, hoy=HOY)
    with pytest.raises(service.ComunidadError):
        vida.reservar(db.session, second, torre, slot, hoy=HOY)
    with pytest.raises(service.ComunidadError, match="reserva_no_encontrada"):
        vida.cancelar_reserva(db.session, first, torre, booked["id"], unidad_id=ids["U2"])
    vida.cancelar_reserva(db.session, first, torre, booked["id"], unidad_id=ids["U1"])
    assert vida.reservar(db.session, first, torre, {**slot, "unidad": "U3"}, hoy=HOY)["reserva"]["unidad"] == "U3"
    db.session.commit()
    assert [(r["unidad"], r["turno"]) for r in vida.reservas(db.session, first, torre, desde=HOY)] == [("U3", "noche"), ("U2", "tarde")]

    vote = vida.abrir_votacion(db.session, first, torre, {"pregunta": "¿Pintamos el frente?"})["votacion"]
    for bad in ({"pregunta": ""}, {"pregunta": "x", "opciones": ["Sí"]}, {"pregunta": "x", "opciones": ["a", "A"]},
                {"pregunta": "x", "opciones": ["a", "b", "c", "d"]}, {"pregunta": "x", "opciones": ["a", "b" * 21]}):
        with pytest.raises(service.ComunidadError, match="votacion_campo_invalido"):
            vida.abrir_votacion(db.session, first, torre, bad)
    vida.votar(db.session, first, torre, vote["id"], {"unidad": "U1", "opcion": 1})
    vida.votar(db.session, first, torre, vote["id"], {"unidad": "U3", "opcion": 0})
    seen = vida.votar(db.session, first, torre, vote["id"], {"unidad": "U1", "opcion": 0})["votacion"]
    assert ComunidadVoto.query.count() == 2 and seen["participacion_pct"] == "70.00" and seen["unidades_que_votaron"] == 2
    assert [(o["texto"], o["unidades"], o["coeficiente"]) for o in seen["opciones"]] == [
        ("A favor", 2, "70.00"), ("En contra", 0, "0.00"), ("Me abstengo", 0, "0.00")]
    with pytest.raises(service.ComunidadError, match="votacion_opcion_invalida"):
        vida.votar(db.session, first, torre, vote["id"], {"unidad": "U2", "opcion": 5})
    with pytest.raises(service.ComunidadError, match="votacion_no_encontrada"):
        vida.votar(db.session, second, torre, vote["id"], {"unidad": "U2", "opcion": 0})
    vida.cerrar_votacion(db.session, first, torre, vote["id"])
    with pytest.raises(service.ComunidadError, match="votacion_cerrada"):
        vida.votar(db.session, first, torre, vote["id"], {"unidad": "U2", "opcion": 0})


def test_the_neighbour_conversation_books_votes_claims_and_hands_over(panel):
    first, second, torre, ids = _torre()
    sum_id = vida.crear_espacio(db.session, first, torre, {"nombre": "Parrilla"})["espacio"]["id"]
    vote = vida.abrir_votacion(db.session, first, torre, {"pregunta": "¿Cambiamos el portero?", "opciones": ["Sí", "No"]})["votacion"]
    db.session.commit()
    say = lambda entrada, estado=None, **kw: chat.responder(db.session, first, torre, ids["U3"], entrada, estado, hoy=HOY, **kw)
    hello = say("hola")
    assert [b["id"] for b in hello["mensajes"][0]["botones"]] == ["vecino_saldo", "vecino_reclamo", "vecino_mas"]
    assert all(len(b["titulo"]) <= 20 for m in hello["mensajes"] for b in m["botones"])
    assert "todavía no hay expensas" in say("cuánto debo?")["mensajes"][0]["texto"]
    assert say("quiero hablar con una persona")["derivar"] is True

    step = say("se rompió el portón")
    assert step["estado"] == {"paso": "reclamo_texto"}
    assert "un poco más" in say("no", step["estado"])["mensajes"][0]["texto"]
    done = say("El portón del garage no cierra", step["estado"])
    assert "número de seguimiento" in done["mensajes"][0]["texto"] and done["estado"] == {}
    ticket = MunicipioTicket.query.filter_by(tenant_id=first).one()
    assert ticket.asunto == "El portón del garage no cierra" and ticket.datos_extra["unidad"] == "U3"
    dry = say("El ascensor hace ruido", {"paso": "reclamo_texto"}, simular=True)
    assert "Simulación" in dry["mensajes"][0]["texto"] and MunicipioTicket.query.filter_by(tenant_id=first).count() == 1

    step = say("quiero reservar la parrilla")
    assert step["mensajes"][0]["botones"] == [{"id": f"espacio_{sum_id}", "titulo": "Parrilla"}]
    step = say(f"espacio_{sum_id}", step["estado"])
    assert "No entendí la fecha" in say("mañana a la tarde tipo", step["estado"])["mensajes"][0]["texto"]
    step = say("24/12", step["estado"])
    assert [b["id"] for b in step["mensajes"][0]["botones"]] == ["turno_manana", "turno_tarde", "turno_noche"]
    assert "Reservado el 24 de diciembre a la noche" in say("turno_noche", step["estado"])["mensajes"][0]["texto"]
    assert ComunidadReserva.query.filter_by(unidad_id=ids["U3"], estado="confirmada").count() == 1
    again = chat.responder(db.session, first, torre, ids["U1"], "24/12", {"paso": "reserva_fecha", "espacio_id": sum_id}, hoy=HOY)
    assert [b["id"] for b in again["mensajes"][0]["botones"]] == ["turno_manana", "turno_tarde"]

    step = say("hay alguna votación?")
    assert step["mensajes"][0]["botones"] == [{"id": "voto_0", "titulo": "Sí"}, {"id": "voto_1", "titulo": "No"}]
    assert "quedó registrado" in say("voto_1", step["estado"])["mensajes"][0]["texto"]
    assert vida.votaciones(db.session, first, torre)[0]["participacion_pct"] == "20.00"

    # The phone number is the identity: nobody is asked who they are.
    one = chat.responder_por_telefono(db.session, first, "+54 9 11 5555 0103", "hola", hoy=HOY)
    assert one["mensajes"][0]["texto"].startswith("Hola, Leo. Soy el asistente de Torre Vida.") and one["derivar"] is False
    two = chat.responder_por_telefono(db.session, first, "5491155550101", "hola", hoy=HOY)
    assert two["mensajes"][0]["texto"].startswith("Hola, Ana. Así están tus unidades:") and "unidad U1" in two["mensajes"][0]["texto"] \
        and "unidad U2" in two["mensajes"][0]["texto"]
    ask = chat.responder_por_telefono(db.session, first, "5491155550101", "quiero votar", hoy=HOY)
    assert [b["titulo"] for b in ask["mensajes"][0]["botones"]] == ["U1", "U2"] and ask["estado"] == {"pendiente": "vecino_votar"}
    picked = chat.responder_por_telefono(db.session, first, "5491155550101", ask["mensajes"][0]["botones"][1]["id"], ask["estado"], hoy=HOY)
    assert picked["estado"]["unidad"] == f"{torre}-{ids['U2']}" and picked["estado"]["paso"] == "voto"
    unknown = chat.responder_por_telefono(db.session, first, "5491100000000", "hola")
    assert unknown["derivar"] is True and "no está asociado" in unknown["mensajes"][0]["texto"]
    assert chat.responder_por_telefono(db.session, second, "5491155550103", "hola")["derivar"] is True

    # A photo starts a claim; the topic comes from the neighbour's own words; a full sentence is not asked twice.
    before = MunicipioTicket.query.filter_by(tenant_id=first).count()
    photo = chat.responder_por_telefono(db.session, first, "5491155550103", "", foto="whatsapp-media:abc", hoy=HOY)
    assert "Recibí la foto" in photo["mensajes"][0]["texto"] and photo["estado"]["foto"] == "whatsapp-media:abc"
    filed = chat.responder_por_telefono(db.session, first, "5491155550103", "El vecino del 2 tiene los perros sueltos en el pasillo", photo["estado"], hoy=HOY)
    assert "con tu foto en «Ruidos y convivencia»" in filed["mensajes"][0]["texto"]
    last = MunicipioTicket.query.filter_by(tenant_id=first).order_by(MunicipioTicket.id.desc()).first()
    assert last.foto_url_directa == "whatsapp-media:abc" and last.canal_ingreso == "WhatsApp" and last.nombre_vecino == "Leo Demo"
    direct = chat.responder_por_telefono(db.session, first, "5491155550103", "Hay un caño roto que pierde agua en la cochera", hoy=HOY)
    assert "«Filtraciones y humedad»" in direct["mensajes"][0]["texto"]
    assert MunicipioTicket.query.filter_by(tenant_id=first).count() == before + 2
    from services.comunidades_operacion import clasificar
    assert [clasificar(t) for t in ("música alta toda la noche", "se rompió un juego de la plazoleta", "no anda el ascensor", "hola")] == [
        "Ruidos y convivencia", "Espacios comunes", "Ascensor", "Otro"]
    assert chat.etiquetas(["Parrilla de la terraza", "SUM"]) == ["Parrilla", "SUM"]
    assert chat.etiquetas(["Cancha de tenis del norte", "Cancha de tenis del sur"]) == ["1. Cancha de tenis", "2. Cancha de tenis"]
    assert all(len(t) <= 20 for t in chat.etiquetas(["Supercalifragilisticoespialidoso", "Salón de usos múltiples del primer piso"]))

    # WhatsApp in and out.
    assert chat.a_whatsapp(one["mensajes"][0])["interactive"]["action"]["buttons"][0]["reply"] == {"id": "vecino_saldo", "title": "Mis expensas"}
    assert chat.a_whatsapp({"texto": "ok", "botones": []}) == {"type": "text", "text": {"body": "ok", "preview_url": False}}
    assert chat.de_whatsapp({"type": "interactive", "interactive": {"button_reply": {"id": "voto_1"}}})["entrada"] == "voto_1"
    assert chat.de_whatsapp({"type": "image", "image": {"id": "M1", "caption": "caño roto"}}) == {"entrada": "caño roto", "foto": "whatsapp-media:M1"}
    assert chat.de_whatsapp({"type": "sticker"}) == {"entrada": "", "foto": None}

    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    url = f"/api/v1/comunidades/{torre}/unidades/{ids['U3']}/conversacion"
    assert panel.client.post(url, json={"entrada": "hola"}).status_code in (401, 403)
    sim = panel.client.post(url + q, headers=panel.auth, json={"entrada": "El timbre no anda en mi piso", "estado": {"paso": "reclamo_texto"}})
    assert "Simulación" in sim.get_json()["respuesta"]["mensajes"][0]["texto"]
    assert MunicipioTicket.query.filter_by(tenant_id=first).count() == before + 2
    seen = panel.client.get(f"/api/v1/comunidades/{torre}/vida" + q, headers=panel.auth).get_json()
    assert seen["espacios"][0]["nombre"] == "Parrilla" and seen["votaciones"][0]["pregunta"] == "¿Cambiamos el portero?"
