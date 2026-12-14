"""Comunidades on the WhatsApp channel: replies the channel accepts, selections the engine understands."""
import re

from services import comunidades_conversacion as chat
from services import comunidades_meta as canal
from services.meta_whatsapp_cloud import _REPLY_ID
from services.meta_whatsapp_outbox import _reply_messages


def test_every_engine_action_becomes_a_valid_channel_id_and_comes_back():
    acciones = [a for a, _ in chat.MENU + chat.MAS] + ["espacio_12", "voto_0", "unidad_3-17", "cancelar_99", "visita_manana"]
    for accion in acciones:
        assert _REPLY_ID.fullmatch(canal.a_canal(accion)), accion
        assert canal.de_canal(canal.a_canal(accion)) == accion


def test_engine_messages_become_buttons_lists_or_text_the_channel_accepts():
    salida = canal.contenidos([
        {"texto": "Hola. ¿Qué necesitás?", "botones": [{"id": a, "titulo": t} for a, t in chat.MENU]},
        {"texto": "También podés:", "botones": [{"id": a, "titulo": t} for a, t in chat.MAS]},
        {"texto": "Listo.", "botones": []},
    ])
    assert [c.kind for c in salida] == ["interactive_buttons", "interactive_list", "text"]
    for contenido in salida:
        _reply_messages(contenido, "5491155550111")  # raises if the channel would refuse it


def test_inbound_selection_and_flows_are_translated():
    assert canal._entrada("interactive", {"selection": "com:vecino_saldo"}, None) == ("vecino_saldo", None)
    assert canal._entrada("interactive", {"selection": 'flow:{"accion":"reserva","turno":"noche"}'}, None) == ("", {"accion": "reserva", "turno": "noche"})
    assert canal._entrada("audio", {}, "cuánto debo") == ("cuánto debo", None)
    assert canal._entrada("text", {"text": "hola"}, None) == ("hola", None)
