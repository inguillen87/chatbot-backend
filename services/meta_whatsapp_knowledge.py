"""Published municipal orientation (trámites, tasas, contactos...) on the Meta number.

Answers come only from the organization's published corpus through the same
responder the web assistant and the TDF pilot use. A tap on a topic row is the
same as choosing it on the web menu; a typed or spoken question goes through the
corpus selector. Nothing here creates claims or other business records.
"""
from __future__ import annotations

from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages

MENU_FOOTER = "Escribí MENÚ para volver al inicio."
_LIST_BODY_LIMIT = 1024


def _short(text, limit):
    text = " ".join(str(text or "").split()) or "Opción"
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def start_topics(owner):
    """[(row_id, title)] of the published start menu, or [] when there is no corpus."""
    from services.institutional_assistant import maybe_handle_institutional_question
    try:
        result = maybe_handle_institutional_question("menu", owner, None)
    except Exception:
        return []
    if not isinstance(result, dict) or result.get("fuente") != "institutional_knowledge":
        return []
    rows = []
    for button in result.get("botones") or []:
        action = button.get("action_id")
        if isinstance(action, str) and action.startswith("knowledge:") and len(action) <= 200:
            rows.append((action, str(button.get("texto") or "Tema")))
    return rows


def emit_rows(sink, body, rows, *, button="Ver opciones"):
    """Body + tappable list (≤10 rows); plain text when it does not fit."""
    recipient = sink.unit.contact_identity[1:]
    item = None
    if rows and len(body) <= _LIST_BODY_LIMIT:
        list_rows = tuple({"id": row_id, "title": _short(title, 24)}
                          | ({"description": _short(title, 72)} if len(" ".join(title.split())) > 24 else {})
                          for row_id, title in rows[:10])
        item = MetaReplyContent("interactive_list", body, rows=list_rows)
        try:
            _reply_messages(item, recipient)
        except Exception:
            item = None
    if item is None:
        lines = "\n".join("• " + title for _, title in rows[:10])
        sink.emit_text((body + ("\n\n" + lines if lines else ""))[:4096])
    else:
        sink._extend((item,))


def try_execute_meta_knowledge(turn, sink, question) -> bool:
    """Answer from the published corpus. False when this organization has none."""
    from services.institutional_assistant import maybe_handle_institutional_question
    from services.institutional_assistant_whatsapp import present_answer_parts

    if turn.tenant_profile.tipo != "municipio" or not isinstance(question, str) or not question.strip():
        return False
    # «Parada 1234»: the next buses, where the municipality connected its city's transit data.
    from services.transit_arrivals import maybe_handle_transit_question
    buses = maybe_handle_transit_question(question, turn.owner_user)
    if buses:
        sink.emit_text(buses["message_body"][:4096])
        return True
    # «Ayuda», «emergencia»: the phones this municipality loaded, when it loaded any.
    from services.help_lines import maybe_handle_help_lines
    phones = maybe_handle_help_lines(question, turn.owner_user)
    if phones:
        sink.emit_text(phones["message_body"][:4096])
        return True
    # «Recolección Centro»: what the municipality does in that zone and when.
    from services.zone_calendar import maybe_handle_zone_calendar
    zone = maybe_handle_zone_calendar(question, turn.owner_user)
    if zone:
        sink.emit_text(zone["message_body"][:4096])
        return True
    # «Turno»: where to book, for a municipality that offers appointments.
    from services.municipal_turnos import maybe_handle_turnos
    appointments = maybe_handle_turnos(question, turn.owner_user, whatsapp=True)
    if appointments:
        sink.emit_text(appointments["message_body"][:4096])
        return True
    session = turn.session_context
    result = maybe_handle_institutional_question(question, turn.owner_user, session)
    if not isinstance(result, dict) or not result.get("message_body"):
        return False
    tenant = turn.tenant_profile
    parts, session.context_data = present_answer_parts(result, session.context_data or {},
                                                       tenant_id=tenant.id, tenant_slug=tenant.slug)
    text = "\n\n".join(part for part in (parts["text"], parts.get("acronyms") or "", *parts["links"],
                                         parts["notices"]) if part)
    rows = [(b["action_id"], str(b.get("texto") or "Opción")) for b in result.get("botones") or []
            if isinstance(b.get("action_id"), str) and b["action_id"].startswith("knowledge:")]
    if rows and len(text) + len(MENU_FOOTER) + 2 <= _LIST_BODY_LIMIT:
        emit_rows(sink, text + "\n\n" + MENU_FOOTER, rows)
    else:
        sink.emit_text((text + "\n\n" + MENU_FOOTER)[:4096])
        if rows:
            emit_rows(sink, "Más opciones sobre este tema:", rows)
    return True


def try_execute_meta_transit_location(turn, sink) -> bool:
    """A location shared outside a claim: the closest bus stops, where the municipality connected its stops.

    False everywhere else, so the message keeps the path it had. The location is used and not stored."""
    from services.transit_arrivals import nearby_stops, stops_source
    location = turn.location if isinstance(getattr(turn, "location", None), dict) else None
    tenant = turn.tenant_profile
    if tenant.tipo != "municipio" or location is None or stops_source(tenant) is None:
        return False
    sink.emit_text(nearby_stops(tenant, location.get("latitude"), location.get("longitude"))["text"][:4096])
    return True
