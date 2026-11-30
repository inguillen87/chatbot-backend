"""Setting up an organization's WhatsApp store from the panel, step by step."""
from __future__ import annotations

import json

import pytest

from app import db
from models import CatalogoItem, ProviderConnection, ProviderSender
from services import meta_flow_management, whatsapp_store_setup as setup
from tests.test_integration_fixes import _create_admin_tenant, app, client  # noqa: F401


class FakeGraph:
    calls: list = []

    def __init__(self, credentials, http=None):
        FakeGraph.calls.append(("init", credentials.waba_id, credentials.access_token))

    def create_flow(self, *, name, category, endpoint_uri):
        FakeGraph.calls.append(("create", name, category, endpoint_uri))
        return "998877665544332"

    def upload_flow_json(self, flow_id, canonical_json):
        FakeGraph.calls.append(("upload", flow_id, json.loads(canonical_json)["screens"][0]["id"]))
        return {"success": True}

    def publish_flow(self, flow_id):
        FakeGraph.calls.append(("publish", flow_id))


@pytest.fixture
def graph(monkeypatch):
    FakeGraph.calls = []
    monkeypatch.setattr(meta_flow_management, "MetaFlowGraphClient", FakeGraph)
    monkeypatch.setattr(setup, "_credentials", lambda tenant, connection: meta_flow_management.MetaGraphCredentials(
        waba_id=str(connection.external_account_id), api_version="v23.0", base_url="https://graph.facebook.com",
        timeout_seconds=20.0, access_token="tenant-token", token_source="tenant_connection"))
    return FakeGraph


def test_an_organization_sets_up_its_store_in_steps(client, graph):  # noqa: F811
    owner, tenant, headers = _create_admin_tenant(plan="free")
    base = f"/api/admin/tenants/{tenant.slug}/whatsapp-store"
    first = client.get(base, headers=headers).get_json()
    assert [(s["key"], s["done"]) for s in first["steps"]] == [
        ("catalog", False), ("whatsapp", False), ("payments", False), ("store", False)]
    assert first["can_publish"] is False
    assert client.post(f"{base}/publish", json={"confirm": True}, headers=headers).get_json()["error"] == "catalog_without_offers"

    db.session.add(CatalogoItem(user_id=owner.id, tenant_id=tenant.id, nombre="Combo de la semana",
                                categoria="Promos", modalidad="venta", precio="9500", disponible=True))
    connection = ProviderConnection(tenant_id=tenant.id, provider="meta", channel="whatsapp",
                                    environment="production", status="active", external_account_id="111222333444")
    db.session.add(connection); db.session.flush()
    db.session.add(ProviderSender(tenant_id=tenant.id, provider_connection_id=connection.id,
                                  phone_number="+54 9 260 455-0000", waba_id="111222333444"))
    db.session.commit()
    ready = client.get(base, headers=headers).get_json()
    assert ready["can_publish"] is True and ready["steps"][0]["detail"] == "1 opción en 1 categoría"

    # Publishing is irreversible on Meta: it needs an explicit confirmation.
    assert client.post(f"{base}/publish", json={}, headers=headers).status_code == 422
    published = client.post(f"{base}/publish", json={"confirm": True}, headers=headers).get_json()
    assert [call[0] for call in graph.calls] == ["init", "create", "upload", "publish"]
    assert graph.calls[0] == ("init", "111222333444", "tenant-token")
    assert graph.calls[1][2:] == ("OTHER", None)
    assert published["published"] is True and published["flow_id"] == "998877665544332"
    assert published["test_url"] == "https://wa.me/5492604550000?text=TIENDA"
    assert all(step["done"] for step in published["steps"] if not step.get("optional"))
    db.session.refresh(tenant)
    assert tenant.configuracion["whatsapp_store"]["enabled"] is True

    # A catalog change asks for a new publication.
    db.session.add(CatalogoItem(user_id=owner.id, tenant_id=tenant.id, nombre="Tarjeta de regalo",
                                categoria="Regalos", modalidad="venta", precio="15000", disponible=True))
    db.session.commit()
    stale = client.get(base, headers=headers).get_json()
    assert stale["outdated"] is True and stale["steps"][3]["done"] is False

    off = client.patch(base, json={"enabled": False}, headers=headers).get_json()
    assert off["published"] is False and off["paused"] is True
    assert client.patch(base, json={"enabled": True}, headers=headers).get_json()["published"] is True
    client.patch(base, json={"enabled": False}, headers=headers)
    from services.meta_whatsapp_store import settings
    db.session.refresh(tenant)
    assert settings(tenant) is None
