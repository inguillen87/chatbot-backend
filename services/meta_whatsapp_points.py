"""Points on Meta WhatsApp: a welcome gift and a benefits market to spend them.

The first greeting of each WhatsApp number gets welcome points once (a small
gesture: many people arrive stressed, to complain or ask for something). The
balance and the organization's benefits are one tap away («Mis puntos»);
spending asks for confirmation and returns a redemption code. Works the same
for a government (vecinos) and a company (clientes). Points are not money.

The organization sets ``rewards_rules.welcome_points`` (0 turns the gift off)
and its own ``rewards_redemptions``; without its own catalog a clearly
labelled demo catalog is shown.
"""
from __future__ import annotations

import logging
import re
import secrets
import unicodedata

from models import db
from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages

logger = logging.getLogger(__name__)

POINTS_MENU_ID = "menu:puntos"
WELCOME_POINTS_DEFAULT = 100
_ASKS = re.compile(r"^(?:mis\s+)?(?:puntos|beneficios|canjes?|canjear(?:\s+puntos)?|mercado|market|premios|"
                   r"cuantos\s+puntos\s+tengo|mi\s+saldo)[\s?!.]*$")
DEMO_CATALOG = [
    {"id": "demo_turno_prioritario", "label": "Turno con prioridad", "points_cost": 100,
     "description": "Un turno con prioridad para un trámite presencial."},
    {"id": "demo_sorteo", "label": "Sorteo mensual", "points_cost": 50,
     "description": "Una participación en el sorteo mensual de beneficios."},
    {"id": "demo_comercio", "label": "Descuento en comercio", "points_cost": 200,
     "description": "Un descuento en un comercio adherido."},
]


def _key(value) -> str:
    """Benefit id as a Meta reply id fragment ([a-z0-9_], ≤40)."""
    return re.sub(r"[^a-z0-9_]", "_", _fold(value))[:40] or "beneficio"


def _fold(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def welcome_points_for(tenant) -> int:
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    rules = config.get("rewards_rules") if isinstance(config.get("rewards_rules"), dict) else {}
    try:
        from flask import current_app
        # Exact-bundle tests opt in to the gift explicitly through the tenant rule.
        default = current_app.config.get("META_WELCOME_POINTS_DEFAULT",
                                          0 if current_app.config.get("TESTING") else WELCOME_POINTS_DEFAULT)
    except RuntimeError:
        default = WELCOME_POINTS_DEFAULT
    try:
        return max(int(rules.get("welcome_points", default)), 0)
    except (TypeError, ValueError):
        return 0


def survey_points_for(tenant) -> int:
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    rules = config.get("rewards_rules") if isinstance(config.get("rewards_rules"), dict) else {}
    try:
        from flask import current_app
        default = 0 if current_app.config.get("TESTING") else 50
    except RuntimeError:
        default = 50
    try:
        return max(int(rules.get("encuesta", default)), 0)
    except (TypeError, ValueError):
        return 0


def grant_survey_points(turn, sink, survey_id) -> int:
    """Once per survey and number, after a participation was really registered."""
    from models_memory import PointsLedger

    amount = survey_points_for(turn.tenant_profile)
    if amount <= 0 or type(survey_id) is not int or not _tables_ready():
        return 0
    account = _account(turn, create=True)
    reference = f"survey:{survey_id}"
    if PointsLedger.query.filter_by(account_id=account.id, reason="survey", reference_id=reference).first():
        return 0
    _move(account, amount, "survey", reference=reference)
    sink.emit_text(f"⭐ ¡Sumaste *{amount} puntos* por participar! Ahora tenés {account.balance}. "
                   "Escribí *PUNTOS* para ver los beneficios.")
    return amount


def catalog_for(tenant):
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    configured = config.get("rewards_redemptions")
    if isinstance(configured, list) and configured:
        from services.rewards import recompensas_service
        return recompensas_service().catalogo_canje_para_tenant(tenant), False
    return [dict(item) for item in DEMO_CATALOG], True


def _account(turn, *, create):
    from models_memory import LoyaltyAccount
    from services.crm_intelligence import resolve_or_create_contact

    unit = turn.unit_of_work
    contact = resolve_or_create_contact(
        turn.tenant_profile, phone=unit.contact_identity, whatsapp_id=unit.contact_identity,
        name=None, legacy_user=None, contact_type="neighbor" if turn.tenant_profile.tipo == "municipio" else "customer",
        source="whatsapp_inbound", unit_of_work=unit, conversation_turn_id=unit.claim.turn_id)
    account = (LoyaltyAccount.query.filter_by(tenant_id=turn.tenant_id, contact_id=contact.id)
               .with_for_update().one_or_none())
    if account is None and create:
        account = LoyaltyAccount(tenant_id=turn.tenant_id, contact_id=contact.id, balance=0)
        db.session.add(account)
        db.session.flush()
    return account


_TABLES_READY = None


def _tables_ready() -> bool:
    """The points tables exist in this database (checked once per process, outside the turn)."""
    global _TABLES_READY
    if _TABLES_READY is None:
        try:
            from sqlalchemy import inspect
            inspector = inspect(db.engine)
            _TABLES_READY = all(inspector.has_table(name) for name in ("contact", "loyalty_account", "points_ledger"))
            logger.info("[META_POINTS] points tables ready=%s", _TABLES_READY)
        except Exception:
            return False
    return _TABLES_READY


def _move(account, amount, reason, reference=None):
    from models_memory import PointsLedger

    account.balance = int(account.balance or 0) + amount
    db.session.add(PointsLedger(account_id=account.id, amount=amount, reason=reason,
                                reference_id=reference, balance_snapshot=account.balance))
    db.session.flush()


def grant_welcome_points(turn, sink) -> int:
    """Once per number and organization. 0 when off, already given or unavailable."""
    from models_memory import PointsLedger

    amount = welcome_points_for(turn.tenant_profile)
    if amount <= 0 or not _tables_ready():
        return 0
    account = _account(turn, create=True)
    if PointsLedger.query.filter_by(account_id=account.id, reason="welcome").first() is not None:
        return 0
    _move(account, amount, "welcome")
    balance = account.balance
    sink.emit_text(f"🎁 ¡Te regalamos *{amount} puntos* de bienvenida! Ya tenés {balance} puntos para "
                   "canjear por beneficios. Escribí *PUNTOS* cuando quieras verlos.")
    return amount


def wants_points(text_or_selection) -> bool:
    if not isinstance(text_or_selection, str):
        return False
    if text_or_selection == POINTS_MENU_ID or text_or_selection.startswith(("canje:", "canjeok:")):
        return True
    return bool(_ASKS.match(_fold(text_or_selection).strip("¿?")))


def try_execute_meta_points(turn, sink, text_or_selection) -> bool:
    if not wants_points(text_or_selection):
        return False
    recipient = sink.unit.contact_identity[1:]
    catalog, demo = catalog_for(turn.tenant_profile)
    by_id = {_key(item["id"]): item for item in catalog}
    if not _tables_ready():
        sink.emit_text("Ahora no puedo mostrar tus puntos. Probá de nuevo en un rato o escribí MENÚ.")
        return True
    account = _account(turn, create=False)
    balance = int(account.balance or 0) if account else 0
    if text_or_selection.startswith("canje:"):
        item = by_id.get(text_or_selection.split(":", 1)[1])
        if item is None:
            sink.emit_text("Ese beneficio ya no está disponible. Escribí PUNTOS para ver los actuales.")
            return True
        cost = int(item["points_cost"])
        if balance < cost:
            sink.emit_text(f"Para *{item['label']}* necesitás {cost} puntos y tenés {balance}. "
                           "Sumá puntos participando en encuestas y usando el canal. Escribí PUNTOS para volver.")
            return True
        body = (f"¿Canjeás *{item['label']}* por *{cost} puntos*?\n\n{item.get('description') or ''}\n\n"
                f"Te quedarían {balance - cost} puntos.").strip()
        _buttons(sink, recipient, body, ((f"canjeok:{_key(item['id'])}", "✅ Sí, canjear"),
                                         (POINTS_MENU_ID, "↩️ Volver")))
        return True
    if text_or_selection.startswith("canjeok:"):
        item = by_id.get(text_or_selection.split(":", 1)[1])
        cost = int(item["points_cost"]) if item else 0
        if item is None or account is None or balance < cost:
            sink.emit_text("No pude hacer ese canje: revisá tu saldo con PUNTOS.")
            return True
        code = secrets.token_hex(3).upper()
        _move(account, -cost, "redemption", reference=f"{item['id']}:{code}"[:100])
        note = ("\n\n_Beneficio de demostración: la organización define sus beneficios reales._"
                if demo else "")
        sink.emit_text(f"✅ ¡Listo! Canjeaste *{item['label']}*.\n\nTu código: *{code}*\n"
                       f"Te quedan {account.balance} puntos.{note}")
        return True
    rows = tuple({"id": f"canje:{_key(item['id'])}", "title": _short(item["label"], 24),
                  "description": _short(f"{item['points_cost']} puntos · {item.get('description') or ''}", 72)}
                 for item in catalog[:10])
    body = (f"⭐ Tenés *{balance} puntos*.\n\nElegí un beneficio para canjear." if rows
            else f"⭐ Tenés *{balance} puntos*. Pronto vas a poder canjearlos por beneficios.")
    if demo and rows:
        body += "\n\n_Beneficios de demostración._"
    item = MetaReplyContent("interactive_list", body, rows=rows) if rows else None
    if item is not None:
        try:
            _reply_messages(item, recipient)
            sink._extend((item,))
            return True
        except Exception:
            pass
    sink.emit_text(body)
    return True


def _buttons(sink, recipient, body, buttons):
    item = MetaReplyContent("interactive_buttons", _short(body, 1024),
                            rows=tuple({"id": rid, "title": title[:20]} for rid, title in buttons))
    try:
        _reply_messages(item, recipient)
    except Exception:
        sink.emit_text(body)
        return
    sink._extend((item,))
