"""Payment links: a charge an organization shares by WhatsApp, a QR or its site.

The organization picks a template (a deposit, a monthly fee, a ticket, a
sign-up, a service or a donation where the person chooses the amount), names
the concept and the amount, and gets ``https://www.chatboc.ar/pagar/<code>``.
Whoever opens it pays with Mercado Pago and lands on their receipt
(``/r/<code>``), the same receipt WhatsApp orders use.

Each payment is its own MarketOrder (channel ``link``), so the panel, the
Mercado Pago webhook and the receipts treat it like any other order. The link
code is public on purpose (it is meant to be shared); it gives no access to
anything but paying. Links live in ``integration_event`` (provider
``chatboc_payment_link``), with no schema change.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

PROVIDER = "chatboc_payment_link"
CONTRACT = "chatboc.payment_link.v1"
PAGE = "https://www.chatboc.ar/pagar/"
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_CODE = re.compile(r"[2-9a-hjkmnp-z]{8}")
MAX_AMOUNT = Decimal("10000000")
MIN_AMOUNT = Decimal("1")


@dataclass(frozen=True)
class LinkTemplate:
    key: str
    title: str
    concept: str
    hint: str
    free_amount: bool = False
    suggested: tuple[int, ...] = ()


TEMPLATES: tuple[LinkTemplate, ...] = (
    LinkTemplate("sena", "Seña", "Seña de reserva", "Para confirmar un turno, una reserva o un pedido."),
    LinkTemplate("cuota", "Cuota", "Cuota mensual", "Talleres, clubes, colonias, escuelas, alquileres."),
    LinkTemplate("entrada", "Entrada", "Entrada al evento", "Recitales, charlas, ferias, funciones."),
    LinkTemplate("inscripcion", "Inscripción", "Inscripción", "Cursos, torneos, programas con arancel."),
    LinkTemplate("servicio", "Servicio", "Pago del servicio", "Un trabajo terminado, una visita, un envío."),
    LinkTemplate("donacion", "Donación", "Donación", "La persona elige cuánto aportar.",
                 free_amount=True, suggested=(1000, 2000, 5000, 10000)),
)
_BY_KEY = {template.key: template for template in TEMPLATES}


class PaymentLinkError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def normalize(raw: Any) -> str | None:
    text = str(raw or "").strip()
    if "/pagar/" in text:
        text = text.rsplit("/pagar/", 1)[1].split("?", 1)[0].split("#", 1)[0]
    text = text.strip("/ ").lower()
    return text if _CODE.fullmatch(text) else None


def parse_amount(raw: Any) -> Decimal | None:
    """«2500», «2.500», «2500,50» or a number → Decimal with cents; anything else → None."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        text = str(raw)
    else:
        text = re.sub(r"[^0-9,.]", "", str(raw))
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
            text = text.replace(".", "")
    try:
        value = Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return value if MIN_AMOUNT <= value <= MAX_AMOUNT else None


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    from services.marketplace_whatsapp_flow import format_money

    return format_money(value)


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def templates() -> list[dict[str, Any]]:
    return [{"key": t.key, "title": t.title, "concept": t.concept, "hint": t.hint,
             "free_amount": t.free_amount, "suggested": list(t.suggested)} for t in TEMPLATES]


def create(tenant: Any, *, template: str, concept: Any = None, amount: Any = None, description: Any = None,
           min_amount: Any = None, created_by: int | None = None) -> dict[str, Any]:
    from models import IntegrationEvent, db

    preset = _BY_KEY.get(str(template or ""))
    if preset is None:
        raise PaymentLinkError("payment_link_template_invalid")
    title = _clean(concept, 120) or preset.concept
    fixed = None
    minimum = None
    if preset.free_amount:
        minimum = parse_amount(min_amount) if min_amount not in (None, "") else None
    else:
        fixed = parse_amount(amount)
        if fixed is None:
            raise PaymentLinkError("payment_link_amount_invalid")
    code = new_code()
    payload = {
        "template": preset.key,
        "concept": title,
        "description": _clean(description, 280) or None,
        "amount": str(fixed) if fixed is not None else None,
        "free_amount": preset.free_amount,
        "min_amount": str(minimum) if minimum is not None else None,
        "suggested": list(preset.suggested),
        "active": True,
        "created_by": created_by,
        "created_at": _now(),
    }
    db.session.add(IntegrationEvent(tenant_id=int(tenant.id), provider=PROVIDER, event_id=code,
                                    event_type="payment_link_created", processed=False, payload=payload))
    db.session.commit()
    return admin_view(tenant, code)


def _row(code: str, tenant_id: int | None = None) -> Any:
    from models import IntegrationEvent

    query = IntegrationEvent.query.filter_by(provider=PROVIDER, event_id=code)
    if tenant_id is not None:
        query = query.filter_by(tenant_id=int(tenant_id))
    return query.first()


def _stats(tenant_id: int, code: str) -> dict[str, Any]:
    from sqlalchemy import func
    from models import MarketOrder, db

    paid, collected = db.session.query(func.count(MarketOrder.id), func.coalesce(func.sum(MarketOrder.total_monetary), 0)) \
        .filter(MarketOrder.tenant_id == int(tenant_id), MarketOrder.external_provider == PROVIDER,
                MarketOrder.external_order_id == code, MarketOrder.status == "paid").one()
    return {"paid_count": int(paid or 0), "collected": _money(Decimal(str(collected or 0)))}


def admin_view(tenant: Any, code: str) -> dict[str, Any]:
    row = _row(code, tenant.id)
    payload = row.payload if row is not None and isinstance(row.payload, dict) else {}
    amount = Decimal(payload["amount"]) if payload.get("amount") else None
    return {
        "code": code,
        "url": PAGE + code,
        "template": payload.get("template"),
        "concept": payload.get("concept"),
        "description": payload.get("description"),
        "amount": _money(amount),
        "free_amount": bool(payload.get("free_amount")),
        "active": bool(payload.get("active", True)),
        "created_at": payload.get("created_at"),
        **_stats(tenant.id, code),
    }


def list_links(tenant: Any) -> list[dict[str, Any]]:
    from models import IntegrationEvent

    rows = (IntegrationEvent.query.filter_by(tenant_id=int(tenant.id), provider=PROVIDER)
            .order_by(IntegrationEvent.id.desc()).limit(100).all())
    return [admin_view(tenant, row.event_id) for row in rows]


def set_active(tenant: Any, raw_code: Any, active: bool) -> dict[str, Any] | None:
    from models import db

    code = normalize(raw_code)
    row = _row(code, tenant.id) if code else None
    if row is None:
        return None
    payload = dict(row.payload or {})
    payload["active"] = bool(active)
    row.payload = payload
    db.session.commit()
    return admin_view(tenant, code)


def public_view(raw_code: Any) -> dict[str, Any] | None:
    from services.whatsapp_payments import payment_ready

    code = normalize(raw_code)
    row = _row(code) if code else None
    if row is None or not isinstance(row.payload, dict):
        return None
    payload = row.payload
    tenant = row.tenant
    amount = Decimal(payload["amount"]) if payload.get("amount") else None
    minimum = Decimal(payload["min_amount"]) if payload.get("min_amount") else None
    return {
        "contract_version": CONTRACT,
        "code": code,
        "concept": payload.get("concept"),
        "description": payload.get("description"),
        "amount": _money(amount),
        "free_amount": bool(payload.get("free_amount")),
        "min_amount": _money(minimum),
        "suggested": [{"value": value, "label": _money(Decimal(value))} for value in payload.get("suggested") or []],
        "available": bool(payload.get("active", True)) and payment_ready(tenant),
        "store": {"name": getattr(tenant, "nombre", None), "slug": getattr(tenant, "slug", None)},
    }


def checkout(raw_code: Any, *, amount: Any = None) -> dict[str, Any]:
    """Start one payment of this link: an order with one line, its Mercado Pago link and receipt."""
    from models import MarketOrder, MarketOrderItem, OrderEvent, db
    from services.whatsapp_payments import start_payment

    code = normalize(raw_code)
    row = _row(code) if code else None
    if row is None or not isinstance(row.payload, dict):
        raise PaymentLinkError("payment_link_not_found")
    payload = row.payload
    if not payload.get("active", True):
        raise PaymentLinkError("payment_link_inactive")
    if payload.get("free_amount"):
        value = parse_amount(amount)
        minimum = Decimal(payload["min_amount"]) if payload.get("min_amount") else MIN_AMOUNT
        if value is None or value < minimum:
            raise PaymentLinkError("payment_link_amount_invalid")
    else:
        value = Decimal(payload["amount"])
    tenant = row.tenant
    is_donation = payload.get("template") == "donacion"
    order = MarketOrder(tenant_id=int(row.tenant_id), status="pending", channel="link", currency="ARS",
                        total_monetary=value, external_provider=PROVIDER, external_order_id=code,
                        metadata_payload={"source": "payment_link", "payment_link": code})
    db.session.add(order)
    db.session.flush()
    db.session.add(MarketOrderItem(order_id=order.id, quantity=1, price_monetary=value, currency="ARS",
                                   modalidad="donacion" if is_donation else "venta",
                                   name_snapshot=str(payload.get("concept") or "Pago")[:255]))
    db.session.add(OrderEvent(market_order_id=order.id, type="payment_link_checkout", payload={"link": code}))
    db.session.flush()
    db.session.refresh(order)
    payment = start_payment(order, tenant, source="payment_link")
    if payment is None:
        db.session.rollback()
        raise PaymentLinkError("payment_unavailable")
    db.session.commit()
    return {"pay_url": payment["pay_url"], "receipt_url": payment["receipt_url"]}
