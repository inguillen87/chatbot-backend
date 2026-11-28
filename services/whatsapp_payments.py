"""Pay a WhatsApp order with Mercado Pago and keep the receipt one tap away.

When a WhatsApp order has something to pay in money and the organization has
Mercado Pago ready, sending the order also creates a payment link. The person
pays, Mercado Pago brings them back to a receipt page (``/r/<code>``) that
shows the order as paid, with a button that reopens the same WhatsApp chat
with «PEDIDO» written, where the bot confirms it too.

No phone number is stored for this: the order stays bound to the contact's
pseudonym, Mercado Pago's webhook marks it paid, and the receipt code (only its
SHA-256 is kept, like vouchers) is what opens the page.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from services.market_vouchers import display, new_code, normalize

PROVIDER = "chatboc_receipt"
CONTRACT = "chatboc.market_receipt.v1"
RECEIPT_PAGE = "https://www.chatboc.ar/r/"
_PHONE_KEYS = ("whatsapp_return_phone", "whatsapp_number", "whatsapp_phone")
_PAID = {"paid"}
_FAILED = {"payment_failed", "cancelled"}

logger = logging.getLogger(__name__)


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _config(tenant: Any) -> dict[str, Any]:
    cfg = getattr(tenant, "configuracion", None)
    return cfg if isinstance(cfg, dict) else {}


def money_lines(order: Any) -> list[Any]:
    return [line for line in order.items if line.price_monetary and Decimal(str(line.price_monetary)) > 0]


def payment_ready(tenant: Any) -> bool:
    try:
        from services.commerce_contracts import payment_capabilities

        return bool(payment_capabilities(tenant).get("payment_ready"))
    except Exception:
        logger.exception("payment capabilities unavailable for tenant %s", getattr(tenant, "id", None))
        return False


def return_to_chat_url(tenant: Any) -> str | None:
    """wa.me link back to the organization's WhatsApp with «PEDIDO» ready to send."""
    cfg = _config(tenant)
    for key in _PHONE_KEYS:
        raw = cfg.get(key)
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        digits = re.sub(r"\D", "", str(raw or ""))
        if 8 <= len(digits) <= 15:
            return f"https://wa.me/{digits}?text={quote('PEDIDO')}"
    return None


def _preference_payload(order: Any, tenant: Any, receipt_code: str, source: str) -> dict[str, Any]:
    from services.commerce_contracts import _app_base_url

    items = [{
        "title": str(line.name_snapshot or "Producto")[:250],
        "quantity": int(line.quantity or 1),
        "unit_price": float(Decimal(str(line.price_monetary))),
        "currency_id": "ARS",
    } for line in money_lines(order)]
    back = RECEIPT_PAGE + receipt_code
    notification = _config(tenant).get("mercadopago_notification_url") or (
        f"{_app_base_url()}/mercadopago_webhook?tenant_slug={getattr(tenant, 'slug', '')}")
    return {
        "items": items,
        "external_reference": f"MO-{order.id}",
        "metadata": {"tenant_id": tenant.id, "tenant_slug": tenant.slug, "market_order_id": order.id,
                     "source": source},
        "back_urls": {"success": back, "failure": back, "pending": back},
        "auto_return": "approved",
        "notification_url": notification,
        "statement_descriptor": str(getattr(tenant, "nombre", "") or "Chatboc")[:22],
    }


def offer_payment(order: Any, tenant: Any) -> dict[str, Any] | None:
    return start_payment(order, tenant, source="whatsapp_order")


def start_payment(order: Any, tenant: Any, *, source: str) -> dict[str, Any] | None:
    """Create the Mercado Pago link and the receipt for a sent order with money to pay.

    Returns ``{"pay_url", "receipt_url"}`` or None when there is nothing to pay,
    the organization has no Mercado Pago ready, or Mercado Pago did not answer
    (the order then follows the agreed-payment path, as before)."""
    from models import IntegrationEvent, OrderEvent, db
    from services.commerce_contracts import create_mercadopago_preference

    if not money_lines(order) or not payment_ready(tenant):
        return None
    token = _config(tenant).get("mercadopago_access_token")
    code = new_code()
    try:
        preference = create_mercadopago_preference(str(token), _preference_payload(order, tenant, code, source))
    except Exception:
        logger.warning("whatsapp order %s: Mercado Pago preference failed", order.id, exc_info=True)
        return None
    pay_url = str(preference.get("init_point") or preference.get("sandbox_init_point") or "").strip()
    if not pay_url.startswith("https://"):
        return None
    db.session.add(IntegrationEvent(
        tenant_id=int(order.tenant_id), provider=PROVIDER, event_id=_digest(code),
        event_type="receipt_issued", processed=False,
        payload={"order_id": order.id, "issued_at": datetime.now(timezone.utc).isoformat()},
    ))
    order.status = "pending_payment"
    order.external_url = pay_url
    metadata = dict(order.metadata_payload or {})
    metadata["payment"] = "mercadopago"
    metadata["checkout"] = {**(metadata.get("checkout") or {}), "preference_id": preference.get("id"),
                            "init_point": pay_url, "channel": str(order.channel or "whatsapp")}
    order.metadata_payload = metadata
    db.session.add(OrderEvent(market_order_id=order.id, type=f"{source}_payment_link_sent",
                              payload={"preference_id": preference.get("id")}))
    db.session.add(order)
    return {"pay_url": pay_url, "receipt_url": RECEIPT_PAGE + code, "code": code}


def payment_text(payment: dict[str, Any] | None) -> str:
    if not payment:
        return ""
    return ("\n\n💳 Pagá con Mercado Pago:\n" + payment["pay_url"]
            + "\nAl terminar vas a ver tu comprobante y podés volver a este chat.")


def _money(value: Decimal) -> str:
    from services.marketplace_whatsapp_flow import format_money

    return format_money(value)


def public_view(raw_code: Any) -> dict[str, Any] | None:
    """The receipt page: what was ordered, how much, and whether it is paid."""
    from models import IntegrationEvent, MarketOrder, db

    code = normalize(str(raw_code or "").replace("/r/", "/v/"))
    if code is None:
        return None
    row = IntegrationEvent.query.filter_by(provider=PROVIDER, event_id=_digest(code)).first()
    if row is None or not isinstance(row.payload, dict):
        return None
    order = db.session.get(MarketOrder, int(row.payload.get("order_id") or 0))
    if order is None or int(order.tenant_id) != int(row.tenant_id):
        return None
    tenant = order.tenant
    status = str(order.status or "")
    state = "paid" if status in _PAID else "failed" if status in _FAILED else "pending"
    lines = []
    total = Decimal("0")
    for line in money_lines(order):
        subtotal = Decimal(str(line.price_monetary)) * int(line.quantity or 1)
        total += subtotal
        lines.append({"name": str(line.name_snapshot or "Producto")[:120], "quantity": int(line.quantity or 1),
                      "amount": _money(subtotal)})
    checkout = (order.metadata_payload or {}).get("checkout") or {}
    payment_id = str(checkout.get("payment_id") or "")
    return {
        "contract_version": CONTRACT,
        "code": display(code),
        "order_number": order.id,
        "status": state,
        "lines": lines,
        "total": _money(total),
        "paid_reference": payment_id[-6:] if state == "paid" and payment_id else None,
        "pay_url": order.external_url if state != "paid" and str(order.external_url or "").startswith("https://") else None,
        "return_to_chat_url": return_to_chat_url(tenant),
        "store": {"name": getattr(tenant, "nombre", None), "slug": getattr(tenant, "slug", None)},
    }
