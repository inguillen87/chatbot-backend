"""Vouchers: issued on a sent WhatsApp order, shown by code, checked once by the venue."""
from __future__ import annotations

import pytest

from app import db
from models import CatalogoItem, IntegrationEvent, MarketOrder, MarketOrderItem
from services import market_vouchers as vouchers
from tests.test_integration_fixes import _create_admin_tenant, app, client  # noqa: F401


def _order(tenant, owner):
    order = MarketOrder(tenant_id=tenant.id, status="pending", channel="whatsapp", currency="ARS",
                        contact_key="wa_flow:x")
    db.session.add(order); db.session.flush()
    db.session.add_all([
        MarketOrderItem(order_id=order.id, product_id=None, quantity=1, price_points=1500, modalidad="canje",
                        name_snapshot="Kit escolar completo"),
        MarketOrderItem(order_id=order.id, product_id=None, quantity=2, modalidad="inscripcion",
                        name_snapshot="Charla de crianza"),
        MarketOrderItem(order_id=order.id, product_id=None, quantity=1, modalidad="donacion",
                        name_snapshot="Donar útiles"),
    ])
    db.session.flush(); db.session.refresh(order)
    return order


@pytest.mark.parametrize("raw,expected", [
    ("k7mq-4xpz-2r", "K7MQ4XPZ2R"), ("https://www.chatboc.ar/v/K7MQ4XPZ2R?x=1", "K7MQ4XPZ2R"), ("K7MQ 4XPZ 2R", "K7MQ4XPZ2R"), ("K7MQ4XPZ2", None), ("O7MQ4XPZ2R", None),
])
def test_codes_are_normalized_and_unambiguous(raw, expected):
    assert vouchers.normalize(raw) == expected
    assert all(c not in vouchers.new_code() for c in "01OIL")


def test_vouchers_are_issued_shown_and_used_once(client):  # noqa: F811
    owner, tenant, headers = _create_admin_tenant(plan="free")
    issued = vouchers.issue_for_order(_order(tenant, owner))
    db.session.commit()
    assert [item["name"] for item in issued] == ["Kit escolar completo", "Charla de crianza"]
    code = issued[0]["code"]
    stored = IntegrationEvent.query.filter_by(provider=vouchers.PROVIDER).all()
    assert len(stored) == 2 and all(code not in str(row.event_id) + str(row.payload) for row in stored)

    page = client.get(f"/api/public/vouchers/{issued[0]['display'].lower()}").get_json()
    assert page["status"] == "valid" and page["name"] == "Kit escolar completo" and page["points"] == 1500
    assert client.get("/api/public/vouchers/K7MQ4XPZ2R").status_code == 422
    qr = client.get(f"/api/public/vouchers/{code}/qr.svg")
    assert qr.status_code == 200 and qr.mimetype == "image/svg+xml" and b"<svg" in qr.data
    assert client.get("/api/public/vouchers/K7MQ4XPZ2R/qr.svg").status_code == 404

    first = client.post(f"/api/admin/tenants/{tenant.slug}/vouchers/redeem", json={"code": code}, headers=headers)
    assert first.status_code == 200 and first.get_json()["result"] == "redeemed"
    again = client.post(f"/api/admin/tenants/{tenant.slug}/vouchers/redeem", json={"code": code}, headers=headers)
    assert again.status_code == 409 and again.get_json()["voucher"]["used_at"]
    assert client.get(f"/api/public/vouchers/{code}").get_json()["status"] == "used"
    bad = client.post(f"/api/admin/tenants/{tenant.slug}/vouchers/redeem", json={"code": "nope"}, headers=headers)
    assert bad.status_code == 422 and bad.get_json()["result"] == "invalid"


def test_another_organization_cannot_redeem_my_voucher(client):  # noqa: F811
    from models import TenantProfile
    owner, tenant, _ = _create_admin_tenant(plan="free")
    code = vouchers.issue_for_order(_order(tenant, owner))[0]["code"]
    other = TenantProfile(slug="otra-org", nombre="Otra", tipo="pyme", pyme_id=owner.id)
    db.session.add(other); db.session.commit()
    assert vouchers.redeem(other, code, staff_user_id=owner.id) == ("invalid", None)
    assert vouchers.redeem(tenant, code, staff_user_id=owner.id)[0] == "redeemed"


def test_the_qr_is_live_so_an_old_screenshot_does_not_work(client):  # noqa: F811
    import re
    owner, tenant, headers = _create_admin_tenant(plan="free")
    first, second = (item["code"] for item in vouchers.issue_for_order(_order(tenant, owner)))
    db.session.commit()
    now = 1_800_000_000.0
    svg = vouchers.qr_svg(first, now=now)
    assert svg is not None
    token = vouchers.live_token(first, now=now)
    scan = f"{vouchers.VOUCHER_PAGE}{first}?k={token}"
    assert vouchers.scanned(scan) == (first, token)
    # A USB reader typing into an uppercase box still carries the signature.
    assert vouchers.scanned(scan.upper()) == (first, token)

    # A screenshot of the QR two minutes old: refused, and the voucher stays valid.
    assert vouchers.redeem(tenant, scan, staff_user_id=owner.id, now=now + 120)[0] == "expired"
    assert vouchers.public_view(first)["status"] == "valid"
    # A forged signature, or another code's signature: refused.
    assert vouchers.redeem(tenant, f"{vouchers.VOUCHER_PAGE}{first}?k={token[:-1]}0",
                           staff_user_id=owner.id, now=now)[0] in {"expired"}
    other = vouchers.live_token(second, now=now)
    assert vouchers.redeem(tenant, f"{vouchers.VOUCHER_PAGE}{first}?k={other}", staff_user_id=owner.id,
                           now=now)[0] == "expired"
    # The live QR, scanned within the minute: used, and only once.
    outcome, view = vouchers.redeem(tenant, scan, staff_user_id=owner.id, now=now + 40)
    assert outcome == "redeemed" and view["method"] == "live_qr"
    assert vouchers.redeem(tenant, scan, staff_user_id=owner.id, now=now + 41)[0] == "used"
    # Once used there is no QR to show.
    assert vouchers.qr_svg(first, now=now) is None

    # Typed by hand it still works once, marked so the venue looks at the phone.
    assert vouchers.redeem(tenant, vouchers.display(second), staff_user_id=owner.id)[1]["method"] == "typed"

    # The panel answers an old screenshot with 409 «expired».
    third = vouchers.issue_for_order(_order(tenant, owner))[0]["code"]
    db.session.commit()
    stale = f"{vouchers.VOUCHER_PAGE}{third}?k={vouchers.live_token(third, now=now)}"
    response = client.post(f"/api/admin/tenants/{tenant.slug}/vouchers/redeem", json={"code": stale}, headers=headers)
    assert response.status_code == 409 and response.get_json()["result"] == "expired"
    assert re.fullmatch(r"\d+\.[0-9a-f]{12}", token)
