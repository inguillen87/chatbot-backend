"""Tracking links use the organization's own verified domain (white label) only when active."""
from types import SimpleNamespace

from services import organization_domain_binding as binding


def _tenant(record=None, plan="full", active=True):
    config = {binding.KEY: record} if record else {}
    return SimpleNamespace(id=7, slug="junin", is_active=active, plan=plan, configuracion=config)


def test_without_a_binding_the_platform_link_stays(monkeypatch):
    assert binding.tenant_public_base_url(_tenant(), "https://www.chatboc.ar/chat") == "https://www.chatboc.ar/chat"


def test_an_active_verified_domain_replaces_the_platform_host(monkeypatch):
    record = {"host": "reclamos.junin.gob.ar", "status": "active"}
    monkeypatch.setattr(binding, "read_record", lambda tenant: record)
    monkeypatch.setattr(binding, "_active", lambda rec, now: True)
    monkeypatch.setattr("services.plan_access.tenant_allows_custom_domains", lambda tenant: True)
    assert binding.tenant_public_base_url(_tenant(), "https://www.chatboc.ar/chat") == "https://reclamos.junin.gob.ar"


def test_expired_or_not_entitled_domain_falls_back(monkeypatch):
    record = {"host": "reclamos.junin.gob.ar", "status": "active"}
    monkeypatch.setattr(binding, "read_record", lambda tenant: record)
    monkeypatch.setattr(binding, "_active", lambda rec, now: False)
    monkeypatch.setattr("services.plan_access.tenant_allows_custom_domains", lambda tenant: True)
    assert binding.tenant_public_base_url(_tenant(), "https://x") == "https://x"
    monkeypatch.setattr(binding, "_active", lambda rec, now: True)
    monkeypatch.setattr("services.plan_access.tenant_allows_custom_domains", lambda tenant: False)
    assert binding.tenant_public_base_url(_tenant(), "https://x") == "https://x"
