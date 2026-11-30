"""Set up an organization's WhatsApp store in a few steps, without technical knowledge.

The setup page in the panel reads ``status(tenant)``: a checklist of what is done
and what is next (catalog, WhatsApp number, Mercado Pago, store published), and
``publish(tenant)`` does the one technical step for the organization: it builds
the «Tienda» Flow from its own catalog, creates it on its own WhatsApp Business
account, uploads it, publishes it and turns the store on for its number.

It uses the WhatsApp credential the organization already connected (sealed per
organization in ``provider_connection``); no platform token, nothing typed.
Publishing a Flow on Meta cannot be undone (a published Flow is immutable), so
it only happens when the organization's admin asks for it; catalog changes are
published as a new Flow and the store moves to it.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from flask import current_app

CONFIG_KEY = "whatsapp_store"
FLOW_CATEGORY = "OTHER"


class StoreSetupError(RuntimeError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


def _connection(tenant: Any) -> Any:
    from models import ProviderConnection

    return (ProviderConnection.query
            .filter_by(tenant_id=int(tenant.id), provider="meta", channel="whatsapp", environment="production")
            .order_by(ProviderConnection.id.desc()).first())


def _sender(tenant: Any, connection: Any) -> Any:
    from models import ProviderSender

    if connection is None:
        return None
    return (ProviderSender.query.filter_by(tenant_id=int(tenant.id), provider_connection_id=connection.id)
            .order_by(ProviderSender.id.desc()).first())


def _digest(document: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _artifact(tenant: Any):
    from services import marketplace_whatsapp_flow as market

    offers = market.tenant_offers(int(tenant.id))
    if not offers:
        return None, offers
    store_name = str(getattr(tenant, "nombre", "") or tenant.slug)
    return market.build_marketplace_flow(store_name=store_name, offers=offers), offers


def _store_config(tenant: Any) -> dict[str, Any]:
    cfg = getattr(tenant, "configuracion", None)
    raw = cfg.get(CONFIG_KEY) if isinstance(cfg, dict) else None
    return dict(raw) if isinstance(raw, dict) else {}


def status(tenant: Any) -> dict[str, Any]:
    """The setup checklist, in the order a person does it."""
    from services.whatsapp_payments import payment_ready

    artifact, offers = _artifact(tenant)
    connection = _connection(tenant)
    sender = _sender(tenant, connection)
    store = _store_config(tenant)
    connected = connection is not None and bool(connection.external_account_id)
    published = bool(store.get("flow_id")) and store.get("enabled") is True
    current = _digest(artifact.document) if artifact is not None else None
    outdated = published and current is not None and store.get("catalog_digest") not in (None, current)
    categories = sorted({offer.category for offer in offers})
    phone = re.sub(r"\D", "", str(getattr(sender, "phone_number", "") or ""))
    steps = [
        {"key": "catalog", "done": bool(offers),
         "detail": (f"{len(offers)} {'opción' if len(offers) == 1 else 'opciones'} en {len(categories)} "
                    f"{'categoría' if len(categories) == 1 else 'categorías'}" if offers
                    else "Cargá tu catálogo o elegí una plantilla.")},
        {"key": "whatsapp", "done": connected,
         "detail": ("Número conectado" if connected else "Conectá el número de WhatsApp de tu organización.")},
        {"key": "payments", "done": payment_ready(tenant), "optional": True,
         "detail": ("Mercado Pago listo" if payment_ready(tenant)
                    else "Opcional: conectá Mercado Pago para cobrar en el chat.")},
        {"key": "store", "done": published and not outdated,
         "detail": ("Tienda publicada en WhatsApp" if published and not outdated
                    else "Tu catálogo cambió: publicá la versión nueva." if outdated
                    else "Publicá la tienda en tu WhatsApp.")},
    ]
    return {
        "contract_version": "chatboc.whatsapp_store_setup.v1",
        "steps": steps,
        "can_publish": bool(offers) and connected,
        "published": published,
        "paused": bool(store.get("flow_id")) and store.get("enabled") is not True,
        "outdated": outdated,
        "flow_id": store.get("flow_id"),
        "published_at": store.get("published_at"),
        "categories": categories,
        "offers": len(offers),
        "test_url": f"https://wa.me/{phone}?text=TIENDA" if published and 8 <= len(phone) <= 15 else None,
    }


def _credentials(tenant: Any, connection: Any):
    from services.meta_flow_management import MetaGraphCredentials
    from services.meta_whatsapp_credentials import open_token

    credential = open_token(connection=connection, tenant_id=int(tenant.id), now=int(time.time()),
                            app_config=current_app.config)
    version = str(current_app.config.get("META_GRAPH_API_VERSION") or "v23.0")
    return MetaGraphCredentials(waba_id=str(connection.external_account_id), api_version=version,
                                base_url="https://graph.facebook.com", timeout_seconds=20.0,
                                access_token=credential.access_token, token_source="tenant_connection")


def publish(tenant: Any, *, http: Any = None) -> dict[str, Any]:
    """Build, create, upload and publish this organization's store Flow; turn the store on."""
    import requests
    from models import db
    from services.meta_flow_management import MetaFlowGraphClient, MetaFlowManagementError
    from services.tenant_provider_credentials import ProviderCredentialError

    artifact, _offers = _artifact(tenant)
    if artifact is None:
        raise StoreSetupError("catalog_without_offers")
    connection = _connection(tenant)
    if connection is None or not connection.external_account_id:
        raise StoreSetupError("whatsapp_not_connected")
    try:
        client = MetaFlowGraphClient(_credentials(tenant, connection), http=http or requests)
    except (ProviderCredentialError, MetaFlowManagementError) as exc:
        raise StoreSetupError("whatsapp_credential_unavailable") from exc
    name = f"Tienda {str(getattr(tenant, 'nombre', '') or tenant.slug)[:40]} {datetime.now(timezone.utc):%Y%m%d%H%M}"
    try:
        flow_id = client.create_flow(name=name, category=FLOW_CATEGORY, endpoint_uri=None)
        client.upload_flow_json(flow_id, artifact.canonical_json)
        client.publish_flow(flow_id)
    except MetaFlowManagementError as exc:
        raise StoreSetupError(exc.code, 502 if exc.status_code >= 500 else 409) from exc
    cfg = dict(getattr(tenant, "configuracion", None) or {})
    previous = cfg.get(CONFIG_KEY) if isinstance(cfg.get(CONFIG_KEY), dict) else {}
    cfg[CONFIG_KEY] = {
        "enabled": True,
        "flow_id": flow_id,
        "draft": False,
        "catalog_digest": _digest(artifact.document),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "previous_flow_id": previous.get("flow_id"),
    }
    tenant.configuracion = cfg
    db.session.add(tenant)
    db.session.commit()
    return status(tenant)


def set_enabled(tenant: Any, enabled: bool) -> dict[str, Any]:
    from models import db

    cfg = dict(getattr(tenant, "configuracion", None) or {})
    store = dict(cfg.get(CONFIG_KEY) or {})
    if enabled and not store.get("flow_id"):
        raise StoreSetupError("store_not_published")
    store["enabled"] = bool(enabled)
    cfg[CONFIG_KEY] = store
    tenant.configuracion = cfg
    db.session.add(tenant)
    db.session.commit()
    return status(tenant)
