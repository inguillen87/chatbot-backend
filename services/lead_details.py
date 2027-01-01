"""The free-form notes of a CRM case, wherever its table keeps them.

Municipality cases keep them as JSON text in ``detalles``.  Shop cases and the
unified tenant cases have no such column: theirs is ``datos_extra``.  Writing
``ticket.detalles`` on those only sets a Python attribute, so a stage note
looked saved and was gone on the next read, and reading it raised.
"""
from __future__ import annotations

import json

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import NoInspectionAvailable
from sqlalchemy.orm.attributes import flag_modified

ASSISTED_CATEGORIES = {"lead_capture", "marketplace_assisted_order", "commerce_assisted_intake"}


def _notes_column(ticket) -> str:
    try:
        columns = sa_inspect(type(ticket)).columns.keys()
    except (NoInspectionAvailable, AttributeError):
        return "detalles"
    return "detalles" if "detalles" in columns or "datos_extra" not in columns else "datos_extra"


def read_lead_details(ticket) -> dict:
    """A copy of the notes; empty when there are none or they cannot be read."""
    value = getattr(ticket, _notes_column(ticket), None)
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, dict) else {}


def save_lead_details(ticket, details: dict) -> None:
    """Store the notes in the column this kind of case really has."""
    if _notes_column(ticket) == "datos_extra":
        ticket.datos_extra = dict(details or {})
        flag_modified(ticket, "datos_extra")
        return
    ticket.detalles = json.dumps(details, ensure_ascii=False)


def is_commercial_tenant_case(ticket) -> bool:
    """Whether a unified tenant case is a sales lead rather than a claim or a query."""
    details = read_lead_details(ticket)
    if str(getattr(ticket, "categoria", None) or "").strip().lower() in ASSISTED_CATEGORIES:
        return True
    markers = {
        str(details.get(key) or "").strip().lower()
        for key in ("type", "contract_version", "intake_ticket_contract_version", "assisted_request_contract_version")
    }
    return bool(
        markers & {"commerce_assisted_intake", "marketplace.commerce_intake_ticket.v1", "marketplace.assisted_request.v1"}
        or details.get("pedido_conversacional_id")
        or details.get("conversational_order_id")
    )


def _section(value) -> dict:
    return value if isinstance(value, dict) else {}


def _first(*values):
    for value in values:
        cleaned = value.strip() if isinstance(value, str) else value
        if cleaned not in (None, "", [], {}):
            return cleaned
    return None


def lead_contact(ticket, details: dict) -> dict:
    """Name, phone and e-mail the person left, from the column or from the notes."""
    contact = _section(details.get("contact"))
    profile = _section(details.get("customer_profile"))
    request = _section(details.get("assisted_request"))
    asked = _section(request.get("contact"))
    review = _section(_section(details.get("crm_review_card")).get("contact"))
    follow_up = _section(_section(request.get("public_follow_up")).get("contact"))
    column = lambda name: getattr(ticket, name, None)  # noqa: E731 - one table has it, another does not
    return {
        "nombre": _first(
            column("nombre_vecino"), column("nombre_cliente"), details.get("contact_name"), details.get("nombre_cliente"),
            details.get("nombre"), details.get("name"), contact.get("name"), contact.get("nombre"), profile.get("name"),
            profile.get("nombre"), asked.get("name"), asked.get("nombre"), review.get("name"), follow_up.get("name"),
            details.get("profile_name"),
        ),
        "telefono": _first(
            column("telefono_vecino"), column("telefono_cliente"), column("telefono"), details.get("contact_phone"),
            details.get("telefono_cliente"), details.get("telefono"), details.get("phone"), contact.get("phone"),
            contact.get("telefono"), profile.get("phone"), profile.get("telefono"), asked.get("phone"),
            asked.get("telefono"), review.get("phone"), follow_up.get("phone"),
        ),
        "email": _first(
            column("email_vecino"), column("email_cliente"), column("email"), details.get("contact_email"),
            details.get("email_cliente"), details.get("email"), contact.get("email"), profile.get("email"),
            asked.get("email"), review.get("email"), follow_up.get("email"),
        ),
    }
