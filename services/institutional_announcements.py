"""Notices by WhatsApp to the people who asked for them: what is ready and what is still missing.

People sign up by writing ALTA in the organization's WhatsApp and leave with BAJA. A notice
written by the organization outside a conversation can only go out as a message template
approved by Meta in the organization's own WhatsApp account. This module tells the team how
many people are waiting for notices, proposes the template to send for approval, and checks
a notice against the rules a template variable has. It sends nothing.
"""
from __future__ import annotations

import re

from sqlalchemy import func

from services.institutional_assistant_content import ContentError

MAX_NOTICE = 550
TEMPLATE = {
    "name": "aviso_del_organismo", "language": "es_AR", "category": "MARKETING",
    "body": "{{1}} te avisa:\n\n{{2}}\n\nRecibís este mensaje porque pediste avisos por WhatsApp.",
    "footer": "Para dejar de recibirlos, respondé BAJA.", "quick_reply": "BAJA",
    "example": ["Tierra del Fuego", "El lunes 4 de enero la oficina de Ushuaia atiende de 9 a 13."],
}
UI = {
    "title": "Avisos por WhatsApp", "intro": "Para avisar un cambio de horario, una fecha o un trámite nuevo a quienes pidieron recibir avisos.",
    "audience_none": "Todavía nadie pidió avisos.", "audience_one": "1 persona pidió recibir avisos.",
    "audience_many": "{n} personas pidieron recibir avisos.",
    "signup_on": "Se anotan escribiendo ALTA en el WhatsApp del organismo y se dan de baja con BAJA.",
    "signup_off": "La invitación a anotarse todavía no está activada en el WhatsApp del organismo.",
    "write": "Escribí el aviso", "write_help": "Un solo párrafo, sin saltos de línea, de hasta {max} caracteres. Sin nombres ni datos personales.",
    "preview": "Así lo recibe la persona", "counter": "{n} de {max}",
    "too_long": "El aviso supera los {max} caracteres.", "line_breaks": "El aviso tiene que ir en un solo párrafo: WhatsApp no acepta saltos de línea acá.",
    "spaces": "Hay muchos espacios seguidos: dejá uno solo.",
    "template_title": "Plantilla para pedirle a Meta", "template_help": "Meta aprueba este texto una sola vez en la cuenta de WhatsApp del organismo. Después, cada aviso solo cambia la parte marcada.",
    "category_note": "Categoría propuesta: marketing. Meta puede cambiarla cuando revisa la plantilla.",
    "copy": "Copiar el texto de la plantilla", "copied": "Texto copiado.",
    "send": "Enviar el aviso", "sending_blocked": "El envío se activa cuando la plantilla esté aprobada en la cuenta de WhatsApp del organismo.",
    "show": "Ver avisos", "hide": "Cerrar", "unavailable": "No se pudo consultar el estado de los avisos.",
}


def audience(tenant_id: int) -> int:
    """How many people's latest recorded choice is to receive notices. A count, never who."""
    from models import ConsentLedger, db
    latest = (db.session.query(ConsentLedger.contact_key, func.max(ConsentLedger.id).label("last"))
              .filter(ConsentLedger.tenant_id == tenant_id, ConsentLedger.channel == "whatsapp",
                      ConsentLedger.status.in_(("opt_in", "opt_out")))
              .group_by(ConsentLedger.contact_key).subquery())
    return int(db.session.query(func.count(ConsentLedger.id))
               .join(latest, ConsentLedger.id == latest.c.last)
               .filter(ConsentLedger.status == "opt_in").scalar() or 0)


def check_notice(text) -> list[str]:
    """Why a notice cannot travel inside the approved template, in the order a person would fix it."""
    if not isinstance(text, str):
        raise ContentError("knowledge_command_invalid", 400)
    problems = []
    if len(text.strip()) > MAX_NOTICE:
        problems.append("too_long")
    if re.search(r"[\r\n\t]", text.strip()):
        problems.append("line_breaks")
    if re.search(r" {4,}", text):
        problems.append("spaces")
    return problems


def overview(tenant, app_config) -> dict:
    return {"contract_version": "chatboc.institutional_announcements.v1", "tenant": {"id": tenant.id, "slug": tenant.slug},
            "organization": str(getattr(tenant, "nombre", "") or tenant.slug)[:60],
            "audience": audience(tenant.id), "signup_offered": app_config.get("META_TDF_SANDBOX_NEWS_OPT_IN_ENABLED") is True,
            "sending": {"available": False, "blocked": "template_not_approved"},
            "limits": {"notice": MAX_NOTICE}, "template": {**TEMPLATE, "example": list(TEMPLATE["example"])}, "ui": dict(UI)}
