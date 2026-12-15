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
    if kind == "image":
        return str(incoming.get("text") or ""), None  # the photo's caption, if any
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


def execute_comunidades_meta_turn(turn, sink, *, kind: str, incoming: dict, voice_text=None, voice_problem=None,
                                  photo_ref=None, photo_problem=None) -> None:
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
    if kind == "image" and not photo_ref:
        sink.emit_text("📷 No pude guardar la foto. Probá mandarla de nuevo, o contame por escrito qué pasa.")
        return
    entrada, flow = _entrada(kind, incoming if isinstance(incoming, dict) else {}, voice_text)
    foto = photo_ref if kind == "image" else None
    original = turn.session_context.context_data
    data = deepcopy(original) if isinstance(original, dict) else {}
    estado = data.get(CONTEXT_KEY) if isinstance(data.get(CONTEXT_KEY), dict) else {}
    telefono = str(unit.contact_identity or "")
    derivado = estado.get("derivado")
    if type(derivado) is int and flow is None:
        resultado = _con_la_administracion(tenant.id, derivado, estado, entrada, kind, foto=foto)
        if resultado is not None:
            _guardar(turn, data, resultado)
            for contenido in contenidos(resultado.get("mensajes") or []):
                sink._extend((contenido,))
            return
        estado = {key: value for key, value in estado.items() if key not in ("derivado", "nro", "avisado")}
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
        resultado = responder_por_telefono(db.session, tenant.id, telefono, entrada, estado, foto=foto)
    _guardar(turn, data, resultado)
    from services.meta_whatsapp_outbox import _reply_messages
    destino = telefono[1:] if telefono.startswith("+") else telefono
    for contenido in contenidos(resultado.get("mensajes") or []):
        try:
            _reply_messages(contenido, destino)
            sink._extend((contenido,))
        except Exception:
            sink.emit_text(contenido.body[:4096])


VOLVER = ("menu", "menú", "volver", "asistente", "salir", "inicio")
_CERRADO = {"resuelto", "cerrado", "closed", "resolved", "completado", "finalizado", "cancelado", "archivado", "rechazado"}


def _guardar(turn, data: dict, resultado: dict) -> None:
    data[CONTEXT_KEY] = resultado.get("estado") or {}
    turn.session_context.context_data = data
    flag_modified(turn.session_context, "context_data")


def _con_la_administracion(tenant_id: int, ticket_id: int, estado: dict, entrada: str, kind: str, *, foto=None):
    """While a person of the administration has the conversation, what the neighbour writes is added to that
    consultation and the assistant stays quiet. «menú» or a closed consultation gives the chat back.
    None means: back to the assistant for this message."""
    from datetime import datetime, timezone
    from models import MunicipioTicket, TicketComentario
    from services.comunidades_conversacion import MENU, _msg
    if " ".join(str(entrada or "").casefold().split()) in VOLVER:
        return {"mensajes": [_msg("Volví 👋 ¿Qué necesitás?", MENU)], "estado": {}}
    if str(entrada or "").startswith("vecino_"):
        return None  # a menu button: the neighbour went back to the assistant
    ticket = db.session.get(MunicipioTicket, ticket_id)
    if ticket is None or ticket.tenant_id != tenant_id or str(ticket.estado or "").strip().lower() in _CERRADO:
        return None
    texto = str(entrada or "").strip() or ("(Audio que no se pudo transcribir)" if kind == "audio"
                                           else "(Foto adjunta)" if foto else "")
    if foto:
        from services.comunidades_operacion import adjuntar_foto
        adjuntar_foto(db.session, ticket.id, foto)
    if texto:
        ahora = datetime.now(timezone.utc)
        db.session.add(TicketComentario(municipio_ticket_id=ticket.id, comentario=texto[:4000], es_admin=False,
                                        origen="whatsapp", fecha=ahora))
        ticket.ultima_actividad = ahora
    if estado.get("avisado"):
        return {"mensajes": [], "estado": estado}
    return {"mensajes": [_msg(f"Recibido ✅ Lo sumé a tu consulta {estado.get('nro') or ''}. Te responden por acá. "
                              "Para volver al asistente, escribí «menú».".replace("  ", " "))],
            "estado": {**estado, "avisado": True}}
