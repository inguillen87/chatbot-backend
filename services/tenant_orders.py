"""Every order of one organization, wherever it came in, counted once.

The web shop, WhatsApp, the older forms and the payment links keep their orders in different tables, and the same
purchase can leave a trace in two of them. Any figure about orders has to start here or it tells half the story.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from extensions import db
from models import MarketOrder, Order, PedidoConversacional, PymePedido, TenantProfile

CANCELLED = frozenset({"cancelado", "cancelada", "cancelled", "canceled", "rechazado", "rechazada", "rejected", "anulado", "returned", "devuelto"})
DELIVERED = frozenset({"finalizado", "finalizada", "completado", "completada", "completed", "entregado", "entregada", "delivered"})
PAID = frozenset({"pagado", "pagada", "paid"})
# Still being put together by the buyer: it is not an order yet.
UNFINISHED = frozenset({"borrador", "draft", "open", "abandonado", "abandoned"})
TO_CONFIRM = frozenset({"nuevo", "created", "submitted", "recibido", "pending", "pendiente", "pendiente_confirmacion"})
TO_PREPARE = frozenset({"confirmed", "confirmado", "confirmed_demo", "processing", "preparing", "preparando", "en_preparacion", "en_proceso"}) | PAID


def order_state(value: Any) -> str:
    return "_".join(str(value or "nuevo").strip().lower().replace("-", " ").split())


def tenant_orders(tenant: TenantProfile, *, since: Optional[datetime] = None, until: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Light rows, newest first: never the buyer's contact data, only the name the shop already sees in its list."""
    from services.analytics.repository import _pyme_entity_scope_filter
    from services.commerce_unified import dedupe_unified_orders

    found: List[Dict[str, Any]] = []

    def read(model, when, total, status, channel, number, customer, scope, metadata=None, key=None):
        columns = [model.id, when, total, status, channel, number, customer, *([metadata] if metadata is not None else []), *([key] if key is not None else [])]
        query = db.session.query(*columns).filter(scope)
        if since is not None:
            query = query.filter(when >= since)
        if until is not None:
            query = query.filter(when <= until)
        for row in query:
            extra = row[7] if len(row) > 7 else None
            found.append({
                "source_model": model.__name__, "source_id": row[0], "created_at": row[1], "total": float(row[2]) if row[2] is not None else None,
                "status": order_state(row[3]), "raw_status": row[3], "channel": row[4], "number": str(row[5]) if row[5] is not None else None, "customer": row[6],
                "metadata": {"idempotency_key": extra} if key is not None else extra if isinstance(extra, dict) else {},
            })

    read(MarketOrder, MarketOrder.created_at, MarketOrder.total_monetary, MarketOrder.status, MarketOrder.channel, MarketOrder.id, MarketOrder.contact_name,
         MarketOrder.tenant_id == tenant.id, metadata=MarketOrder.metadata_payload)
    read(PymePedido, PymePedido.fecha, PymePedido.monto_total, PymePedido.estado, PymePedido.channel, PymePedido.nro_pedido, PymePedido.nombre_cliente,
         _pyme_entity_scope_filter(tenant, tenant_column=PymePedido.tenant_id, owner_column=PymePedido.pyme_id), key=PymePedido.idempotency_key)
    read(PedidoConversacional, PedidoConversacional.created_at, PedidoConversacional.monto_monetario, PedidoConversacional.estado, PedidoConversacional.origen,
         PedidoConversacional.id, db.literal(None), PedidoConversacional.tenant_id == tenant.id)
    read(Order, Order.created_at, Order.total, Order.status, Order.channel, Order.id, Order.buyer_name, Order.tenant_id == tenant.id)

    orders = [order for order in dedupe_unified_orders(found) if order["status"] not in UNFINISHED]
    # Some tables keep the zone and others do not; all of them are in UTC.
    return sorted(orders, key=lambda order: order["created_at"].replace(tzinfo=None) if order["created_at"] else datetime.min, reverse=True)
