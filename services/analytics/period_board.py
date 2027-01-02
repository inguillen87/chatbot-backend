"""What happened in the period, ready to be read: each number with its own curve and the same stretch before it.

Counts come from the cases and orders the team works with. Nothing is estimated: a figure without data is
``None`` and a comparison exists only when there was something before.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import func

from extensions import db
from models import MarketOrder, MarketOrderItem, MunicipioTicket, Order, PedidoConversacional, PymePedido, PymeTicket, TenantProfile, TicketComentario

from .filters import AnalyticsFilters
from .repository import _municipio_tenant_for_filters, _pyme_tenant_for_filters, municipio_ticket_query, pyme_pedido_query, pyme_ticket_query

logger = logging.getLogger(__name__)

CONTRACT = "analytics.period_board.v1"
LOCAL = ZoneInfo("America/Argentina/Buenos_Aires")
MAX_DAYS = 92
DAYS = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
CHANNEL_WORDS = {
    "web": "Web", "web_widget": "Chat de la web", "widget": "Chat de la web", "widget_web": "Chat de la web", "portal": "Portal",
    "whatsapp": "WhatsApp", "voice": "Teléfono", "phone": "Teléfono", "realtime_voice": "Voz", "email": "Correo",
    "instagram": "Instagram", "facebook": "Facebook", "messenger": "Messenger", "telegram": "Telegram", "qr": "Código QR",
    "presencial": "En persona", "manual": "Cargado por el equipo", "api": "Otro sistema",
}
_CLOSED = {"cerrado", "resuelto", "completado", "closed", "resolved"}
_CANCELLED = {"cancelado", "cancelada", "cancelled", "canceled", "rechazado", "rejected", "anulado"}
# A chat order that never got to be paid is a try, not an order.
_UNFINISHED = {"pendiente_pago", "borrador", "draft", "abandonado"}


def _local(moment: Any) -> Optional[datetime]:
    if not isinstance(moment, datetime):
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(LOCAL)


def _words(value: Any, known: Optional[Dict[str, str]] = None) -> str:
    raw = str(value or "").strip()
    if known and raw.lower() in known:
        return known[raw.lower()]
    text = " ".join(raw.replace("_", " ").split())
    return text[:1].upper() + text[1:] if text else ""


class _Window:
    """Whole local days ending today (or the last 24 hours), and the same stretch right before."""

    def __init__(self, filters: AnalyticsFilters, now: Optional[datetime] = None):
        end = _local(filters.date_to) or _local(now or datetime.now(timezone.utc))
        start = _local(filters.date_from) or end - timedelta(days=30)
        days = max(1, min(MAX_DAYS, round((end - start).total_seconds() / 86400)))
        self.hourly = days == 1
        self.size = 24 if self.hourly else days
        self.step = timedelta(hours=1) if self.hourly else timedelta(days=1)
        last = end.replace(minute=0, second=0, microsecond=0) if self.hourly else end.replace(hour=0, minute=0, second=0, microsecond=0)
        self.start, self.end = last - self.step * (self.size - 1), end
        self.shift = self.step * self.size

    def filters(self, base: AnalyticsFilters, before: bool) -> AnalyticsFilters:
        back = self.shift if before else timedelta(0)
        return replace(base, date_from=(self.start - back).astimezone(timezone.utc), date_to=(self.end - back).astimezone(timezone.utc))

    def slot(self, moment: Any, before: bool) -> Optional[int]:
        local = _local(moment)
        if local is None:
            return None
        start = self.start - (self.shift if before else timedelta(0))
        # By calendar date, so a change of hour in the year never moves a day.
        index = int((local - start) // self.step) if self.hourly else (local.date() - start.date()).days
        return index if 0 <= index < self.size else None

    def moments(self) -> List[str]:
        return [(self.start + self.step * i).isoformat() for i in range(self.size)]


def _first_replies(model_column, ids: Sequence[int]) -> Dict[int, datetime]:
    replies: Dict[int, datetime] = {}
    for start in range(0, len(ids), 500):
        rows = db.session.query(model_column, func.min(TicketComentario.fecha)).filter(
            model_column.in_(ids[start:start + 500]), TicketComentario.es_admin.is_(True)).group_by(model_column).all()
        replies.update({ticket_id: moment for ticket_id, moment in rows})
    return replies


def _cases(filters: AnalyticsFilters, *, municipal: bool) -> List[Dict[str, Any]]:
    if municipal:
        query, model, owner, channel = municipio_ticket_query(filters), MunicipioTicket, TicketComentario.municipio_ticket_id, MunicipioTicket.canal_ingreso
    else:
        query, model, owner, channel = pyme_ticket_query(filters), PymeTicket, TicketComentario.pyme_ticket_id, None
    columns = [model.id, model.fecha, model.estado, model.categoria] + ([channel] if channel is not None else [])
    rows = query.with_entities(*columns).all()
    replies = _first_replies(owner, [row[0] for row in rows])
    cases = []
    for row in rows:
        opened, reply = _local(row[1]), _local(replies.get(row[0]))
        minutes = (reply - opened).total_seconds() / 60 if opened and reply and reply >= opened else None
        cases.append({"at": row[1], "closed": str(row[2] or "").strip().lower() in _CLOSED, "category": row[3],
                      "channel": row[4] if len(row) > 4 else None, "reply": minutes})
    return cases


def _orders(filters: AnalyticsFilters, tenant: TenantProfile) -> List[Dict[str, Any]]:
    """Every way an order can come in, once: the same purchase may have left a trace in two places."""
    from services.commerce_unified import dedupe_unified_orders

    def within(query, column):
        return query.filter(column >= filters.date_from, column <= filters.date_to)

    found: List[Dict[str, Any]] = []

    def add(model: str, row_id, at, total, status, channel, metadata=None):
        found.append({"source_model": model, "source_id": row_id, "created_at": at, "total": float(total) if total is not None else None,
                      "status": str(status or "").strip().lower(), "channel": channel, "metadata": metadata if isinstance(metadata, dict) else {}})

    for row in within(db.session.query(MarketOrder.id, MarketOrder.created_at, MarketOrder.total_monetary, MarketOrder.status, MarketOrder.channel,
                                       MarketOrder.metadata_payload).filter(MarketOrder.tenant_id == tenant.id), MarketOrder.created_at):
        add("MarketOrder", *row)
    for row in pyme_pedido_query(filters).with_entities(PymePedido.id, PymePedido.fecha, PymePedido.monto_total, PymePedido.estado, PymePedido.channel, PymePedido.idempotency_key):
        add("PymePedido", *row[:5], {"idempotency_key": row[5]})
    for row in within(db.session.query(PedidoConversacional.id, PedidoConversacional.created_at, PedidoConversacional.monto_monetario, PedidoConversacional.estado,
                                       PedidoConversacional.origen).filter(PedidoConversacional.tenant_id == tenant.id), PedidoConversacional.created_at):
        add("PedidoConversacional", *row)
    for row in within(db.session.query(Order.id, Order.created_at, Order.total, Order.status, Order.channel).filter(Order.tenant_id == tenant.id), Order.created_at):
        add("Order", *row)
    wanted = {value.lower() for value in filters.canales}
    return [order for order in dedupe_unified_orders(found)
            if order["status"] not in _CANCELLED | _UNFINISHED and (not wanted or str(order["channel"] or "").lower() in wanted)]


def _best_sellers(order_ids: Sequence[int]) -> Counter:
    sold: Counter = Counter()
    for start in range(0, len(order_ids), 500):
        for name, quantity in db.session.query(MarketOrderItem.name_snapshot, func.sum(MarketOrderItem.quantity)).filter(
                MarketOrderItem.order_id.in_(order_ids[start:start + 500])).group_by(MarketOrderItem.name_snapshot):
            if name:
                sold[name] += int(quantity or 0)
    return sold


def _series(window: _Window, rows: Iterable[Dict[str, Any]], key: str, before: bool, value) -> List[Any]:
    slots: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        index = window.slot(row[key], before)
        if index is not None:
            slots[index].append(row)
    return [value(slots.get(index, [])) for index in range(window.size)]


def _median_reply(rows: Sequence[Dict[str, Any]]) -> Optional[float]:
    minutes = [row["reply"] for row in rows if row["reply"] is not None]
    return round(median(minutes), 1) if minutes else None


def _measure(window: _Window, identifier: str, label: str, help_text: str, unit: str, now_rows, before_rows, key: str, value, *, better: Optional[str] = None) -> Dict[str, Any]:
    current, previous = value(now_rows), value(before_rows) if before_rows else None
    change = round((current - previous) / previous * 100, 1) if current is not None and previous else None
    return {
        "id": identifier, "label": label, "help": help_text, "unit": unit, "value": current, "previous": previous, "change_pct": change,
        # Whether going up is good news, bad news or neither. The screen never colours what it cannot judge.
        "better": better,
        "series": _series(window, now_rows, key, False, value), "previous_series": _series(window, before_rows, key, True, value) if before_rows else None,
    }


def _ranking(identifier: str, label: str, counts: Counter, *, known: Optional[Dict[str, str]] = None, filter_name: Optional[str] = None, limit: int = 5) -> Optional[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for raw, count in counts.items():
        name = _words(raw, known)
        if not name or not count:
            continue
        # Several inner names may be the same thing for people: they are added up and then cannot be used as a filter.
        item = grouped.setdefault(name, {"label": name, "value": 0, "filter": str(raw) if filter_name else None})
        item["value"] += int(count)
        if item["filter"] != str(raw):
            item["filter"] = None
    if not grouped:
        return None
    ordered = sorted(grouped.values(), key=lambda item: (-item["value"], item["label"]))
    total = sum(item["value"] for item in ordered)
    items = [{**item, "share": round(item["value"] / total * 100, 1)} for item in ordered[:limit]]
    return {"id": identifier, "label": label, "filter": filter_name, "total": total, "items": items, "others": sum(item["value"] for item in ordered[limit:])}


def _rhythm(moments: Iterable[Any]) -> Optional[Dict[str, Any]]:
    grid = [[0] * 24 for _ in DAYS]
    for moment in moments:
        local = _local(moment)
        if local:
            grid[local.weekday()][local.hour] += 1
    day, hour = max(((d, h) for d in range(7) for h in range(24)), key=lambda spot: grid[spot[0]][spot[1]])
    if not grid[day][hour]:
        return None
    return {"days": list(DAYS), "values": grid, "peak": {"day": DAYS[day], "hour": hour, "value": grid[day][hour]}}


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,}".replace(",", ".") + f" {one if count == 1 else many}"


def _headline(window: _Window, cases, orders, ranking, *, shop: bool) -> str:
    when = "En las últimas 24 horas" if window.hourly else f"En los últimos {window.size} días"
    parts = []
    if shop:
        parts.append(f"{when} entraron {_plural(len(orders), 'pedido', 'pedidos')}" if orders else f"{when} no entraron pedidos")
    if cases:
        opened = sum(not case["closed"] for case in cases)
        what = _plural(len(cases), "consulta" if shop else "caso", "consultas" if shop else "casos")
        state = "ninguno sigue abierto" if not opened else "uno sigue abierto" if opened == 1 else f"{opened} siguen abiertos"
        if shop:
            state = state.replace("ninguno", "ninguna").replace("uno", "una").replace("abiertos", "abiertas").replace("abierto", "abierta")
        parts.append(f"{'y hubo' if shop else when + (' entró' if len(cases) == 1 else ' entraron')} {what}: {state}")
    elif not shop:
        return f"{when} no entraron casos."
    text = " ".join(parts) + "."
    leaders = ranking["items"][:2] if ranking else []
    if leaders and (len(leaders) == 1 or leaders[0]["value"] > leaders[1]["value"]):  # a tie has no «most»
        text += f" Lo que más se repite: {ranking['items'][0]['label']}."
    return text


def period_board(filters: AnalyticsFilters, *, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    if filters.scope not in {"municipio", "pyme"}:
        return None
    shop = filters.scope == "pyme"
    tenant = _pyme_tenant_for_filters(filters) if shop else _municipio_tenant_for_filters(filters)
    if tenant is None:
        return None
    from services.education_contracts import is_education_tenant

    sells = shop and not is_education_tenant(tenant)
    window = _Window(filters, now)
    current, before = window.filters(filters, False), window.filters(filters, True)
    cases, cases_before = _cases(current, municipal=not shop), _cases(before, municipal=not shop)
    orders, orders_before = (_orders(current, tenant), _orders(before, tenant)) if sells else ([], [])

    def count(rows):
        return len(rows)

    def money(rows):
        return round(sum(row["total"] or 0 for row in rows), 2)

    def average(rows):
        priced = [row["total"] for row in rows if row["total"]]
        return round(sum(priced) / len(priced), 2) if priced else None

    measures = []
    if sells:
        measures += [
            _measure(window, "sales", "Ventas", "Suma de los pedidos recibidos, sin los cancelados.", "money", orders, orders_before, "created_at", money, better="up"),
            _measure(window, "orders", "Pedidos", "Pedidos recibidos por todos los canales, sin los cancelados.", "count", orders, orders_before, "created_at", count, better="up"),
            _measure(window, "average", "Promedio por pedido", "Lo que se gasta en cada pedido con precio.", "money", orders, orders_before, "created_at", average, better="up"),
        ]
    noun = "Consultas" if shop else "Casos"
    measures += [
        _measure(window, "cases", noun, f"{noun} que entraron en el período.", "count", cases, cases_before, "at", count),
        _measure(window, "first_reply", "Primera respuesta", "La mitad recibió respuesta de una persona en este tiempo o menos.", "minutes", cases, cases_before, "at", _median_reply, better="down"),
    ]
    if not sells:
        measures += [
            _measure(window, "solved", "Resueltos", "De los que entraron en el período, cuántos ya están cerrados.", "count", cases, cases_before, "at", lambda rows: sum(row["closed"] for row in rows), better="up"),
            _measure(window, "open", "Siguen abiertos", "De los que entraron en el período, cuántos esperan una solución.", "count", cases, cases_before, "at", lambda rows: sum(not row["closed"] for row in rows), better="down"),
        ]
    # In a shop these filters would change the enquiries and leave the sales as they were: they are only shown.
    topics = _ranking("topics", "Temas", Counter(case["category"] for case in cases if case["category"]), filter_name=None if sells else "categoria")
    rankings = [topics]
    if sells:
        sold = _best_sellers([order["source_id"] for order in orders if order["source_model"] == "MarketOrder"])
        rankings.insert(0, _ranking("products", "Más pedidos", sold))
    rankings.append(_ranking("channels", "Canales", Counter(row["channel"] for row in [*cases, *orders] if row["channel"]), known=CHANNEL_WORDS, filter_name=None if sells else "canal"))
    return {
        "contract_version": CONTRACT,
        "granularity": "hour" if window.hourly else "day",
        "moments": window.moments(),
        "compared_with": "las 24 horas anteriores" if window.hourly else f"los {window.size} días anteriores",
        "headline": _headline(window, cases, orders, topics, shop=sells),
        "empty": not cases and not orders,
        "measures": measures,
        "rankings": [ranking for ranking in rankings if ranking],
        "rhythm": _rhythm([*(case["at"] for case in cases), *(order["created_at"] for order in orders)]),
    }


def safe_period_board(filters: AnalyticsFilters) -> Optional[Dict[str, Any]]:
    """The rest of the page does not depend on this block: a failure here leaves it out, and is logged."""
    try:
        return period_board(filters)
    except Exception:
        db.session.rollback()
        logger.exception("[analytics] period board unavailable scope=%s", filters.scope)
        return None
