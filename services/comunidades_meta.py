"""Comunidades on the WhatsApp channel: the neighbour engine answering a real number.

The phone that writes is the neighbour's identity (no names, no IDs asked). Text, buttons, lists
and transcribed voice notes go to the same engine as the panel simulator; its answer is sent as
text, up to three buttons, or a list. The conversation state lives in the chat session's context.
"""
from __future__ import annotations

import json
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from models import db

CONTEXT_KEY = "comunidades"
PREFIJO = "com:"


def a_canal(accion: str) -> str:
    """Engine action id → channel reply id («com:vecino_saldo»); «-» travels as «__»."""
    return PREFIJO + accion.replace("-", "__")[:40]


def de_canal(seleccion: str) -> str:
    return seleccion[len(PREFIJO):].replace("__", "-") if seleccion.startswith(PREFIJO) else seleccion


def contenidos(mensajes: list[dict]):
    """Engine messages as channel replies, with plain text as the fallback for anything a channel refuses."""
    from services.meta_whatsapp_outbox import MetaReplyContent
    salida = []
    for mensaje in mensajes:
        texto = str(mensaje.get("texto") or "").strip() or "…"
        botones = [b for b in (mensaje.get("botones") or []) if b.get("id") and b.get("titulo")]
        if not botones or len(texto) > 1024:
            salida.append(MetaReplyContent("text", texto[:4096]))
            if botones:
                salida.append(MetaReplyContent("text", "Opciones: " + " · ".join(b["titulo"] for b in botones)))
        elif len(botones) <= 3:
            salida.append(MetaReplyContent("interactive_buttons", texto, rows=tuple(
                {"id": a_canal(b["id"]), "title": b["titulo"][:20]} for b in botones)))
        else:
            salida.append(MetaReplyContent("interactive_list", texto, rows=tuple(
                {"id": a_canal(b["id"]), "title": b["titulo"][:24]} for b in botones[:10])))
    return salida


def _entrada(kind: str, incoming: dict, voice_text):
    if kind == "text":
        return str(incoming.get("text") or ""), None
    if kind == "audio":
        return (voice_text or ""), None
    if kind == "interactive":
        seleccion = str(incoming.get("selection") or "")
        if seleccion.startswith("flow:"):
            try:
                datos = json.loads(seleccion[5:])
            except ValueError:
                datos = None
            return "", datos if isinstance(datos, dict) else None
        return de_canal(seleccion), None
    return "", None


def execute_comunidades_meta_turn(turn, sink, *, kind: str, incoming: dict, voice_text=None, voice_problem=None) -> None:
    from services.comunidades import personas_por_telefono
    from services.comunidades_conversacion import _msg, responder_flow, responder_por_telefono

    unit = turn.unit_of_work
    unit.require_turn(turn)
    tenant = turn.tenant_profile
    if kind == "audio" and not voice_text:
        sink.emit_text("🎙️ No pude escuchar bien el audio. ¿Me lo escribís?")
        return
    if kind == "location":
        sink.emit_text("Recibí la ubicación. Si es por un reclamo, contame en una frase qué pasa.")
        return
    entrada, flow = _entrada(kind, incoming if isinstance(incoming, dict) else {}, voice_text)
    original = turn.session_context.context_data
    data = deepcopy(original) if isinstance(original, dict) else {}
    estado = data.get(CONTEXT_KEY) if isinstance(data.get(CONTEXT_KEY), dict) else {}
    telefono = str(unit.contact_identity or "")
    if flow is not None and flow.get("accion") == "alta":
        from services.comunidades_altas import desde_flow
        resultado = desde_flow(db.session, tenant.id, telefono, flow)
    elif flow is not None:
        unidades = [p for p in personas_por_telefono(db.session, tenant.id, telefono) if p["unidad_id"] is not None]
        if len({(p["comunidad_id"], p["unidad_id"]) for p in unidades}) == 1:
            resultado = responder_flow(db.session, tenant.id, unidades[0]["comunidad_id"], unidades[0]["unidad_id"], flow)
        else:
            resultado = {"mensajes": [_msg("Para eso escribime qué necesitás y te pregunto la unidad.")], "estado": {}, "derivar": False}
    else:
        resultado = responder_por_telefono(db.session, tenant.id, telefono, entrada, estado)
    data[CONTEXT_KEY] = resultado.get("estado") or {}
    if resultado.get("derivar"):
        # A person of the administration takes over; the panel's live chat shows the conversation.
        data[CONTEXT_KEY]["derivado"] = True
    turn.session_context.context_data = data
    flag_modified(turn.session_context, "context_data")
    from services.meta_whatsapp_outbox import _reply_messages
    destino = telefono[1:] if telefono.startswith("+") else telefono
    for contenido in contenidos(resultado.get("mensajes") or []):
        try:
            _reply_messages(contenido, destino)
            sink._extend((contenido,))
        except Exception:
            sink.emit_text(contenido.body[:4096])
