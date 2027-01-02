"""The home of the panel and the statistics count the same orders the shop sees in its list."""

import os
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

from app import create_app, db
from config import Config
from models import MarketOrder, Order, PedidoConversacional, PymePedido, TenantProfile, User
from routes.backoffice import _orders_summary_payload
from services.tenant_orders import tenant_orders


class OrdersConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False


class OrdersFromEverywhere(unittest.TestCase):
    def setUp(self):
        self.app = create_app(OrdersConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.shop, self.owner = self._shop("tienda-a")
        self.other, _ = self._shop("tienda-b")

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _shop(self, slug):
        owner = User(name=slug, email=f"{slug}@example.com", rol="admin", tenant_slug=slug)
        owner.set_password("secret123")
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(slug=slug, nombre=slug, tipo="pyme", pyme_id=owner.id)
        db.session.add(tenant)
        db.session.flush()
        owner.tenant_id = tenant.id
        db.session.commit()
        return tenant, owner

    def test_every_source_counts_once_and_only_for_its_shop(self):
        now = datetime.now(timezone.utc)
        db.session.add(MarketOrder(tenant_id=self.shop.id, status="nuevo", channel="web", total_monetary=100, contact_name="Ana Ejemplo"))
        db.session.add(MarketOrder(tenant_id=self.shop.id, status="confirmed", channel="whatsapp", total_monetary=300, metadata_payload={"source_conversational_id": 1}))
        db.session.add(MarketOrder(tenant_id=self.shop.id, status="cancelled", total_monetary=900))
        db.session.add(MarketOrder(tenant_id=self.shop.id, status="draft", total_monetary=900))
        db.session.add(MarketOrder(tenant_id=self.other.id, status="nuevo", total_monetary=5000))
        db.session.add(PedidoConversacional(id=1, tenant_id=self.shop.id, estado="confirmado", monto_monetario=300, items=[]))
        db.session.add(Order(tenant_id=self.shop.id, status="delivered", total=50, buyer_name="Beto Ejemplo"))
        old = PymePedido(pyme_id=self.owner.id, tenant_id=self.shop.id, asunto="-", detalles="[]", monto_total=20)
        old.estado, old.fecha = "pagado", now - timedelta(days=40)
        db.session.add(old)
        db.session.commit()

        payload = _orders_summary_payload(self.shop, "req")
        self.assertEqual(payload["summary"], {
            "total": 5, "active": 3, "finalized": 2, "to_confirm": 1, "to_prepare": 2, "confirmed_revenue": 70.0, "pending_revenue": 400.0, "unassigned": None,
        })
        self.assertEqual({(row["source_model"], row["total"]) for row in payload["active_orders"]}, {("MarketOrder", 100.0), ("MarketOrder", 300.0), ("PymePedido", 20.0)})
        self.assertEqual([bool(row["detail_endpoint"]) for row in payload["active_orders"]].count(True), 1)
        self.assertEqual(payload["active_orders"][-1]["source_model"], "PymePedido")
        self.assertEqual(payload["actions_by_status"]["cancelled"], ["view", "export"])
        recent = tenant_orders(self.shop, since=now - timedelta(days=7))
        self.assertEqual(len(recent), 4)

    def test_a_shop_without_orders_has_zeros(self):
        self.assertEqual(_orders_summary_payload(self.shop, "req")["summary"]["active"], 0)


if __name__ == "__main__":
    unittest.main()
