"""Open cases that are probably the same problem.

Two neighbours report the same broken street light: whoever attends should see
both at once and solve them together. A case is offered only when it is the same
subject AND the same place, because closing by mistake a case that was another
one leaves a person without an answer. Nothing is merged or changed here.
"""

from __future__ import annotations

from datetime import timedelta
import math
from typing import Any

from sqlalchemy import and_, func, or_

from services.employee_ticket_access import apply_employee_ticket_category_scope
from services.estacionamiento_utils import _dist_m
from utils.busqueda_sql import contiene, plano
from utils.time_utils import datetime_to_iso_utc, get_local_now

CONTRACT_VERSION = "tickets.similar.v1"
RADIUS_M = 250
WINDOW_DAYS = 120
MAX_ITEMS = 8
_MAX_CANDIDATES = 200
_CLOSED = ("resuelto", "cerrado", "completado", "finalizado", "cancelado", "archivado")


def _coordinates(ticket: Any) -> tuple[float, float] | None:
    try:
        lat, lon = float(ticket.latitud), float(ticket.longitud)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or (lat == 0 and lon == 0):
        return None
    return lat, lon


def _street(address: Any) -> str:
    """Street and number. Without a number it is not a place, it is a whole street."""

    first = " ".join(plano(address).split(",")[0].split())
    return first if len(first) >= 5 and any(character.isdigit() for character in first) else ""


def _same_subject(model: Any, ticket: Any):
    options = []
    if getattr(ticket, "categoria_id", None):
        options.append(model.categoria_id == ticket.categoria_id)
    name = str(getattr(ticket, "categoria", None) or "").strip().lower()
    if name:
        options.append(func.lower(func.trim(model.categoria)) == name)
    return or_(*options) if options else None


def find_similar_open_tickets(scoped_query: Any, model: Any, ticket: Any, actor: Any) -> list[dict]:
    """Similar open cases inside ``scoped_query``, the closest first."""

    subject = _same_subject(model, ticket)
    point, street = _coordinates(ticket), _street(getattr(ticket, "direccion", None))
    if subject is None or (point is None and not street):
        return []

    places = []
    if point is not None:
        lat_margin = RADIUS_M / 111_320
        lon_margin = lat_margin / max(0.1, math.cos(math.radians(point[0])))
        places.append(and_(
            model.latitud.between(point[0] - lat_margin, point[0] + lat_margin),
            model.longitud.between(point[1] - lon_margin, point[1] + lon_margin),
        ))
    if street:
        places.append(contiene(model.direccion, street))

    candidates = (
        apply_employee_ticket_category_scope(scoped_query, actor, model)
        .filter(model.id != ticket.id)
        .filter(func.lower(func.coalesce(model.estado, "nuevo")).notin_(_CLOSED))
        .filter(model.fecha >= get_local_now() - timedelta(days=WINDOW_DAYS))
        .filter(subject)
        .filter(or_(*places))
        .order_by(model.fecha.desc())
        .limit(_MAX_CANDIDATES)
        .all()
    )

    found = []
    for candidate in candidates:
        other = _coordinates(candidate)
        distance = round(_dist_m(*point, *other)) if point and other else None
        same_address = bool(street) and _street(candidate.direccion) == street
        # Two points that are far apart are two places, whatever the address says.
        if distance is not None and distance > RADIUS_M:
            continue
        if distance is None and not same_address:
            continue
        found.append((0 if same_address else distance, candidate, distance, same_address))
    found.sort(key=lambda row: row[0])
    return [
        {
            "ticket": candidate,
            "distance_m": distance,
            "reason": "same_address" if same_address else "nearby",
        }
        for _, candidate, distance, same_address in found[:MAX_ITEMS]
    ]


def similar_ticket_payload(row: dict, ticket_type: str, workflow: dict | None) -> dict:
    """What is needed to recognize the case. Who made it is not part of it."""

    ticket = row["ticket"]
    return {
        "id": ticket.id,
        "tipo": ticket_type,
        "source_model": "MunicipioTicket" if ticket_type == "municipio" else "PymeTicket",
        "nro_ticket": f"M-{ticket.nro_ticket}" if ticket_type == "municipio" else ticket.nro_ticket,
        "asunto": ticket.asunto or ticket.categoria or "Caso sin asunto",
        "categoria": ticket.categoria,
        "estado": ticket.estado,
        "direccion": ticket.direccion,
        "fecha": datetime_to_iso_utc(ticket.fecha),
        "distance_m": row["distance_m"],
        "reason": row["reason"],
        "workflow": workflow,
        "next_states": (workflow or {}).get("next_states") or [],
    }
