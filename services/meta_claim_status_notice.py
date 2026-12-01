"""Claim status notices and the satisfaction question on Meta WhatsApp.

When the team changes a WhatsApp claim's status, the person gets a short notice
on the organization's Meta number (inside the 24 h customer-service window).
When the claim is resolved or closed, the notice asks «¿Cómo te atendimos?»;
the person answers 1 to 5 and the rating is stored like the tracking page's.
Outside the window nothing is sent here (an approved template is needed).
"""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm.attributes import flag_modified

from models import MunicipioTicket, TicketSatisfaccion, db

logger = logging.getLogger(__name__)

RATING_ASKED_KEY = "whatsapp_rating_requested_at"
RATING_WINDOW = timedelta(days=7)
_RATING_EMOJI = {"😀": 5, "😃": 5, "🙂": 4, "😐": 3, "🙁": 2, "☹️": 2, "😞": 1, "😡": 1}
_RATING_WORDS = {"excelente": 5, "muy bien": 5, "bien": 4, "regular": 3, "mal": 2, "muy mal": 1}
RATING_QUESTION = ("¿Cómo te atendimos? Respondé con un número:\n"
                   "5 😀 Excelente\n4 🙂 Bien\n3 😐 Regular\n2 🙁 Mal\n1 😞 Muy mal")


def _fold(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split()).strip(" .!")


def _label(estado) -> str:
    from services.meta_flow_runtime import _STATUS_LABELS
    raw = str(estado or "").strip().lower()
    return _STATUS_LABELS.get(raw, raw.replace("_", " ").capitalize() or "Actualizado")


def notify_meta_claim_status(ticket, nuevo_estado) -> bool:
    """Best effort; True when the notice was staged on Meta (so no other channel sends it)."""
    from services.meta_whatsapp_outbox import MetaAgentReplyUnavailable, stage_meta_agent_reply
    from services.ticket_service import _meta_agent_reply_tenant
    from services.tracking_experience import claim_is_finished

    if (not isinstance(ticket, MunicipioTicket) or str(ticket.canal_ingreso or "").lower() != "whatsapp"
            or not ticket.telefono_vecino or not _meta_agent_reply_tenant(ticket.tenant_id)):
        return False
    body = f"📋 Novedad en tu reclamo *M-{ticket.nro_ticket}*: ahora está *{_label(nuevo_estado)}*."
    finished = claim_is_finished(ticket)
    rated = finished and TicketSatisfaccion.query.filter_by(ticket_id=ticket.id, tipo="municipio").first()
    if finished and not rated:
        body += "\n\n" + RATING_QUESTION
    try:
        stage_meta_agent_reply(tenant_id=int(ticket.tenant_id), recipient_phone=ticket.telefono_vecino,
                               body=body, reply_key=f"claim-status-{ticket.id}-{int(time.time())}")
        if finished and not rated:
            extra = dict(ticket.datos_extra or {})
            extra[RATING_ASKED_KEY] = datetime.now(timezone.utc).isoformat()
            ticket.datos_extra = extra
            flag_modified(ticket, "datos_extra")
        db.session.commit()
        return True
    except MetaAgentReplyUnavailable:
        db.session.rollback()
        return False
    except Exception as exc:
        db.session.rollback()
        logger.warning("[META_CLAIM_STATUS] notice not staged error_type=%s", type(exc).__name__)
        return False


def parse_rating(text):
    raw = str(text or "").strip()
    if raw in _RATING_EMOJI:
        return _RATING_EMOJI[raw]
    folded = _fold(raw)
    if re.fullmatch(r"[1-5]", folded):
        return int(folded)
    return _RATING_WORDS.get(folded)


def try_execute_meta_claim_rating(turn, sink) -> bool:
    """A 1-5 answer right after «¿Cómo te atendimos?» rates that claim once."""
    rating = parse_rating(turn.message_body)
    if rating is None or turn.tenant_profile.tipo != "municipio":
        return False
    since = datetime.now(timezone.utc) - RATING_WINDOW
    candidates = (MunicipioTicket.query.filter_by(tenant_id=turn.tenant_id, telefono_vecino=turn.contact_identity)
                  .order_by(MunicipioTicket.id.desc()).limit(10).all())
    for ticket in candidates:
        asked = (ticket.datos_extra or {}).get(RATING_ASKED_KEY) if isinstance(ticket.datos_extra, dict) else None
        try:
            asked_at = datetime.fromisoformat(asked) if isinstance(asked, str) else None
        except ValueError:
            asked_at = None
        if asked_at is None or asked_at < since:
            continue
        locked = db.session.get(MunicipioTicket, ticket.id, with_for_update={"of": MunicipioTicket})
        if TicketSatisfaccion.query.filter_by(ticket_id=locked.id, tipo="municipio").first():
            continue
        db.session.add(TicketSatisfaccion(ticket_id=locked.id, tipo="municipio", puntuacion=rating * 2))
        extra = dict(locked.datos_extra or {})
        extra.pop(RATING_ASKED_KEY, None)
        locked.datos_extra = extra
        flag_modified(locked, "datos_extra")
        db.session.flush()
        thanks = ("¡Gracias! 🙌 Nos alegra que haya salido bien." if rating >= 4 else
                  "Gracias por contarnos. 🙏 Lo vamos a revisar para mejorar."
                  " Si querés, escribí *hablar con una persona*.")
        sink.emit_text(f"{thanks}\n\nCalificaste el reclamo M-{locked.nro_ticket} con {rating} de 5.")
        return True
    return False
