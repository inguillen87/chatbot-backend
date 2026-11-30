"""«Mis reclamos» on Meta WhatsApp: the claims this same number registered, with their status.

Only claims whose contact phone is this verified WhatsApp sender, in this
organization, are listed. No PIN or personal data beyond what the person
already received in each receipt.
"""
from __future__ import annotations

import re

from models import MunicipioTicket
from services.meta_flow_runtime import _STATUS_LABELS

MY_CLAIMS_ID = "menu:mis_reclamos"
_STATUS_ICONS = {"Recibido": "📥", "En validacion": "🔎", "Asignado": "👷", "En proceso": "🛠️",
                 "Resuelto": "✅", "Cerrado": "📁", "Esperando agente": "⏳"}
_ASKS = re.compile(
    r"\s*(?:ver\s+)?(?:mis\s+reclamos|mi\s+reclamo|estado(?:\s+(?:de|del))?(?:\s+(?:mi|mis|el|los))?\s+reclamos?"
    r"|c[oó]mo\s+va\s+mi\s+reclamo|seguimiento(?:\s+de\s+mi\s+reclamo)?|consultar\s+(?:mi\s+)?reclamo)[\s?.!¿]*",
    re.IGNORECASE)


def asks_for_my_claims(text: str | None) -> bool:
    return bool(text) and _ASKS.fullmatch(text.strip().strip("¿?")) is not None


def _label(estado) -> str:
    raw = str(estado or "nuevo").strip().lower()
    return _STATUS_LABELS.get(raw, raw.replace("_", " ").capitalize() or "Recibido")


def try_execute_meta_my_claims(turn, sink, text_or_selection) -> bool:
    if turn.tenant_profile.tipo != "municipio":
        return False
    if text_or_selection != MY_CLAIMS_ID and not asks_for_my_claims(text_or_selection):
        return False
    phone = turn.contact_identity
    tickets = (MunicipioTicket.query
               .filter_by(tenant_id=turn.tenant_id, telefono_vecino=phone)
               .order_by(MunicipioTicket.fecha.desc(), MunicipioTicket.id.desc())
               .limit(5).all()) if phone else []
    if not tickets:
        sink.emit_text("No encontré reclamos hechos desde este número. Si querés iniciar uno, "
                       "escribí *Iniciar reclamo* o tocá esa opción en el MENÚ.")
        return True
    lines = ["📋 *Tus reclamos*" + (" (los 5 más recientes)" if len(tickets) == 5 else "")]
    for ticket in tickets:
        label = _label(ticket.estado)
        when = ticket.fecha.strftime("%d/%m") if ticket.fecha else ""
        lines.append(f"\n{_STATUS_ICONS.get(label, '•')} *M-{ticket.nro_ticket}* · {ticket.categoria or 'Reclamo'}"
                     f"\nEstado: *{label}*" + (f" · {when}" if when else ""))
    lines.append("\nPara ver el detalle, abrí el enlace de tu comprobante. Escribí MENÚ para volver a las opciones.")
    sink.emit_text("\n".join(lines))
    return True
