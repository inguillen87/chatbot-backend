"""The WhatsApp store on an organization's own number (any municipality, government or business).

The same store the Conversa test number runs (``tdf_meta_market``): TIENDA opens
the published «Tienda» Flow, the Flow adds to the cart, the quick buttons send
it, and the order closes with its codes and, when Mercado Pago is ready, its
payment link. Here it runs inside the production conversation transaction of
the organization whose number received the message, with that organization's
own catalog. Nothing is shared between organizations.

Off by default. An organization turns it on in its configuration::

    "whatsapp_store": {"enabled": true, "flow_id": "<published Flow id>", "draft": false}

The person is a pseudonym derived from the number (HMAC with the inbound hash
secret, per organization); the number is not stored by the store.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from types import SimpleNamespace
from typing import Any, Mapping

from flask import current_app

from services import tdf_meta_market as store
from services.meta_whatsapp_outbox import MetaReplyContent

CONFIG_KEY = "whatsapp_store"
STATE_KEY = "meta_store_v1"
_FLOW_ID = re.compile(r"\d{6,32}")


def settings(tenant: Any) -> dict[str, Any] | None:
    """The organization's store settings, or None while it is off or incomplete."""
    cfg = getattr(tenant, "configuracion", None)
    raw = cfg.get(CONFIG_KEY) if isinstance(cfg, Mapping) else None
    if not isinstance(raw, Mapping) or raw.get("enabled") is not True:
        return None
    flow_id = str(raw.get("flow_id") or "")
    if not _FLOW_ID.fullmatch(flow_id):
        return None
    return {"flow_id": flow_id, "draft": raw.get("draft") is True}


def _pseudonym(tenant_id: int, recipient: str) -> str:
    from services.whatsapp_provider_policy import whatsapp_provider_config

    secret = whatsapp_provider_config(current_app.config, "meta").get("WHATSAPP_INBOUND_HASH_SECRET")
    if not isinstance(secret, str) or len(secret.encode()) < 32:
        raise RuntimeError("meta_store_hash_secret_missing")
    material = f"store:{int(tenant_id)}:{recipient}".encode()
    return hmac.new(secret.encode(), material, hashlib.sha256).hexdigest()


def _contents(tenant: Any, config: dict[str, Any], body: str, buttons: tuple) -> tuple[MetaReplyContent, ...]:
    """The store's reply as production message items; the plain text stays the fallback."""
    if len(buttons) == 1 and isinstance(buttons[0], dict):
        marker = buttons[0]
        if marker == store.FLOW_MARKER and len(body) <= 1024:
            return (MetaReplyContent("interactive_flow", body, params={
                "flow_id": config["flow_id"], "cta": store.FLOW_CTA, "token": "tienda",
                "screen": store.market.SCREEN_ID, "draft": config["draft"]}),)
        if store.MENU_KEY in marker:
            return (MetaReplyContent("interactive_buttons", marker["body"], rows=tuple(
                {"id": reply_id, "title": title} for reply_id, title in marker[store.MENU_KEY])),)
        if store.LINK_KEY in marker:
            return (MetaReplyContent("interactive_cta", marker["body"],
                                     params={"label": marker["label"], "url": marker[store.LINK_KEY]}),)
    return (MetaReplyContent("text", body[:4096]),)


def try_execute_meta_store(turn: Any, sink: Any) -> bool:
    """Answer a store message on this organization's number. False when it is not one (or the store is off)."""
    from services.meta_whatsapp_outbox import _reply_messages

    tenant = turn.tenant_profile
    config = settings(tenant)
    if config is None:
        return False
    unit = turn.unit_of_work
    incoming = unit.claim.payload.get("input") or {}
    kind = unit.claim.message_kind
    if kind == "text":
        event = SimpleNamespace(content_type="text", text=incoming.get("text") or "")
    elif kind == "interactive":
        event = SimpleNamespace(content_type="interactive", selection=incoming.get("selection") or "")
    else:
        return False
    contact = _pseudonym(tenant.id, unit.contact_identity)
    answer = store.answer(event, {}, contact, lambda context: context, tenant=tenant)
    if answer is None:
        return False
    body, _context, _revision, buttons = answer
    contents = _contents(tenant, config, body, tuple(buttons or ()))
    try:
        _reply_messages(contents[0], unit.contact_identity[1:])
    except Exception:
        # Should a richer item not pass the provider contract, the words still arrive.
        contents = (MetaReplyContent("text", body[:4096]),)
    sink._extend(contents)
    return True


def menu_hint(tenant: Any) -> str | None:
    """The line an organization's own menu adds when its store is on."""
    return store.MENU_HINT if settings(tenant) is not None else None
