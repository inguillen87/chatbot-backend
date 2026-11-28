from __future__ import annotations

from decimal import Decimal

import pytest

from app import db
from models import MarketOrder
from services import commerce_contracts, payment_links, whatsapp_payments
from tests.test_integration_fixes import _create_admin_tenant, app, client  # noqa: F401


@pytest.fixture
def mercado_pago(monkeypatch):
    created = []

    def fake_preference(token, payload):
        created.append(payload)
        return {"id": f"pref-{len(created)}",
                "init_point": f"https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=pref-{len(created)}"}

    monkeypatch.setattr(whatsapp_payments, "payment_ready", lambda tenant: True)
    monkeypatch.setattr(commerce_contracts, "create_mercadopago_preference", fake_preference)
    return created


def test_a_shop_creates_a_deposit_link_and_someone_pays_it(client, mercado_pago):  # noqa: F811
    _, tenant, headers = _create_admin_tenant(plan="free")
    base = f"/api/admin/tenants/{tenant.slug}/payment-links"
    listed = client.get(base, headers=headers).get_json()
    assert [t["key"] for t in listed["templates"]] == ["sena", "cuota", "entrada", "inscripcion", "servicio", "donacion"]
    assert client.post(base, json={"template": "sena"}, headers=headers).status_code == 422  # needs an amount
    link = client.post(base, json={"template": "sena", "concept": "Seña turno de corte", "amount": "5.000"},
                       headers=headers).get_json()
    assert link["url"].startswith("https://www.chatboc.ar/pagar/") and link["amount"] == "$ 5.000"

    page = client.get(f"/api/public/pay/{link['code']}").get_json()
    assert page["concept"] == "Seña turno de corte" and page["available"] is True and page["free_amount"] is False
    # The amount is the link's, whatever the page sends.
    paid = client.post(f"/api/public/pay/{link['code']}", json={"amount": "1"}).get_json()
    assert paid["pay_url"].startswith("https://www.mercadopago.com.ar/")
    assert mercado_pago[0]["items"][0]["unit_price"] == 5000.0
    assert mercado_pago[0]["metadata"]["source"] == "payment_link"
    order = MarketOrder.query.filter_by(tenant_id=tenant.id).one()
    assert order.channel == "link" and order.status == "pending_payment" and order.total_monetary == Decimal("5000.00")

    receipt_code = paid["receipt_url"].rsplit("/", 1)[1]
    assert whatsapp_payments.public_view(receipt_code)["status"] == "pending"
    order.status = "paid"
    db.session.commit()
    assert whatsapp_payments.public_view(receipt_code)["status"] == "paid"
    summary = client.get(base, headers=headers).get_json()["links"][0]
    assert summary["paid_count"] == 1 and summary["collected"] == "$ 5.000"

    off = client.patch(f"{base}/{link['code']}", json={"active": False}, headers=headers).get_json()
    assert off["active"] is False
    assert client.get(f"/api/public/pay/{link['code']}").get_json()["available"] is False
    assert client.post(f"/api/public/pay/{link['code']}", json={}).status_code == 422


def test_a_donation_lets_the_person_choose_above_the_minimum(client, mercado_pago):  # noqa: F811
    _, tenant, headers = _create_admin_tenant(plan="free")
    link = client.post(f"/api/admin/tenants/{tenant.slug}/payment-links",
                       json={"template": "donacion", "concept": "Colecta del comedor", "min_amount": "500"},
                       headers=headers).get_json()
    page = client.get(f"/api/public/pay/{link['code']}").get_json()
    assert page["free_amount"] is True and page["min_amount"] == "$ 500"
    assert [s["label"] for s in page["suggested"]] == ["$ 1.000", "$ 2.000", "$ 5.000", "$ 10.000"]
    assert client.post(f"/api/public/pay/{link['code']}", json={"amount": "100"}).status_code == 422
    assert client.post(f"/api/public/pay/{link['code']}", json={"amount": "2.500"}).status_code == 200
    line = MarketOrder.query.filter_by(tenant_id=tenant.id).one().items[0]
    assert line.modalidad == "donacion" and line.price_monetary == Decimal("2500.00")


def test_without_mercado_pago_the_link_says_so_and_charges_nothing(client):  # noqa: F811
    _, tenant, headers = _create_admin_tenant(plan="free")
    link = client.post(f"/api/admin/tenants/{tenant.slug}/payment-links",
                       json={"template": "cuota", "amount": "12000"}, headers=headers).get_json()
    assert client.get(f"/api/public/pay/{link['code']}").get_json()["available"] is False
    assert client.post(f"/api/public/pay/{link['code']}", json={}).status_code == 503
    assert MarketOrder.query.filter_by(tenant_id=tenant.id).count() == 0
    assert client.get("/api/public/pay/nope").status_code == 422


@pytest.mark.parametrize("raw, expected", [("5000", "5000.00"), ("5.000", "5000.00"), ("2.500,50", "2500.50"),
                                           (1200, "1200.00"), ("0", None), ("abc", None), ("20000000", None)])
def test_amounts_read_argentine_notation(raw, expected):
    value = payment_links.parse_amount(raw)
    assert (str(value) if value is not None else None) == expected
