"""Carts and orders belong to one organization: nobody else reads or changes them."""

import os
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

from app import create_app, db
from config import Config
from models import MarketCart, MarketCartItem, MarketOrder, TenantProfile, User
from services.auth_session_lifecycle import issue_token


class CartsConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False


class CartsAndOrdersNeedASession(unittest.TestCase):
    def setUp(self):
        self.app = create_app(CartsConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        self.shop_a, self.admin_a = self._shop("tienda-a")
        self.shop_b, self.admin_b = self._shop("tienda-b")
        self.customer = self._user("cliente@example.com", "usuario", "tienda-a", self.shop_a.id)
        self.cart_a = self._cart(self.shop_a, "Ana Ejemplo", "+5490000000001")
        self.cart_b = self._cart(self.shop_b, "Beto Ejemplo", "+5490000000002")
        self.order_b = MarketOrder(tenant_id=self.shop_b.id, contact_name="Beto Ejemplo", status="nuevo", channel="web", total_monetary=100)
        db.session.add(self.order_b)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _user(self, email, rol, slug, tenant_id=None):
        user = User(name=email.split("@")[0], email=email, rol=rol, tenant_slug=slug, tenant_id=tenant_id)
        user.set_password("secret123")
        db.session.add(user)
        db.session.commit()
        return user

    def _shop(self, slug):
        admin = self._user(f"{slug}@example.com", "admin", slug)
        tenant = TenantProfile(slug=slug, nombre=slug, tipo="pyme", pyme_id=admin.id)
        db.session.add(tenant)
        db.session.commit()
        admin.tenant_id = tenant.id
        db.session.commit()
        return tenant, admin

    def _cart(self, tenant, name, phone, *, status="open", hours=2):
        before = datetime.now(timezone.utc) - timedelta(hours=hours)
        cart = MarketCart(tenant_id=tenant.id, session_id=f"secreto-{name}", status=status, contact_name=name,
                          contact_phone=phone, channel="whatsapp", created_at=before, updated_at=before)
        cart.items.append(MarketCartItem(name_snapshot="Yerba 1 kg", quantity=2, price_monetary=1500))
        db.session.add(cart)
        db.session.commit()
        return cart

    def _as(self, user, slug=None):
        token = issue_token({"user_id": user.id, "rol": user.rol, "tenant_id": user.tenant_id, "tenant_slug": user.tenant_slug,
                             "exp": datetime.now(timezone.utc) + timedelta(hours=1)})
        return {"Authorization": f"Bearer {token}", **({"X-Tenant-Slug": slug} if slug else {})}

    def test_nobody_reads_carts_without_a_session(self):
        answer = self.client.get("/carrito/abandonados", headers={"X-Tenant-Slug": "tienda-a"})
        self.assertEqual(answer.status_code, 401)
        self.assertNotIn("Ana", answer.get_data(as_text=True))

    def test_nobody_triggers_a_recovery_without_a_session(self):
        answer = self.client.post(f"/carrito/abandonados/{self.cart_a.id}/recuperar", json={"mensaje": "hola"}, headers={"X-Tenant-Slug": "tienda-a"})
        self.assertEqual(answer.status_code, 401)
        self.assertNotIn("0000001", answer.get_data(as_text=True))

    def test_a_customer_or_another_shop_cannot_read_the_carts(self):
        self.assertEqual(self.client.get("/carrito/abandonados", headers=self._as(self.customer, "tienda-a")).status_code, 403)
        self.assertEqual(self.client.get("/carrito/abandonados", headers=self._as(self.admin_b, "tienda-a")).status_code, 403)
        self.assertEqual(self.client.get("/carrito/abandonados?slug=tienda-a", headers=self._as(self.admin_b)).status_code, 403)

    def test_the_shop_sees_only_its_open_carts_with_real_contact_data(self):
        self._cart(self.shop_a, "Ya compró", "+5490000000003", status="submitted")
        answer = self.client.get("/carrito/abandonados", headers=self._as(self.admin_a, "tienda-a"))
        self.assertEqual(answer.status_code, 200)
        data = answer.get_json()
        self.assertEqual([c["cliente_nombre"] for c in data["carritos"]], ["Ana Ejemplo"])
        cart = data["carritos"][0]
        self.assertEqual((cart["cliente_telefono"], cart["total"], data["total_abandonados"], data["monto_total"]), ("+5490000000001", 3000.0, 1, 3000.0))
        self.assertEqual(cart["items"], [{"nombre": "Yerba 1 kg", "cantidad": 2.0, "precio": 1500.0, "subtotal": 3000.0}])
        self.assertIn("Yerba 1 kg", cart["mensaje_sugerido"])
        # The session id opens the buyer's cart: it never leaves the server.
        self.assertNotIn("secreto", answer.get_data(as_text=True))

    def test_recovery_is_only_for_the_own_cart_and_never_claims_to_have_sent(self):
        theirs = self.client.post(f"/carrito/abandonados/{self.cart_b.id}/recuperar", json={}, headers=self._as(self.admin_a, "tienda-a"))
        self.assertEqual(theirs.status_code, 404)
        self.assertNotIn("Beto", theirs.get_data(as_text=True))
        own = self.client.post(f"/carrito/abandonados/{self.cart_a.id}/recuperar", json={"mensaje": "Hola Ana & cía"}, headers=self._as(self.admin_a, "tienda-a")).get_json()
        self.assertFalse(own["whatsapp_sent"])
        self.assertEqual(own["abrir_whatsapp"], "https://wa.me/5490000000001?text=Hola%20Ana%20%26%20c%C3%ADa")

    def test_an_order_of_another_shop_cannot_be_changed_or_created(self):
        for user, path, header in (
            (self.admin_a, "tienda-b", None), (self.admin_a, "tienda-b", "tienda-b"), (self.admin_a, "tienda-b", "tienda-a"), (self.customer, "tienda-b", None),
        ):
            with self.subTest(user=user.email, path=path, header=header):
                change = self.client.put(f"/api/admin/tenants/{path}/orders/{self.order_b.id}", json={"status": "cancelled"}, headers=self._as(user, header))
                self.assertIn(change.status_code, (400, 403, 404))
                create = self.client.post(f"/api/admin/tenants/{path}/orders", json={"contact_name": "X", "items": []}, headers=self._as(user, header))
                self.assertIn(create.status_code, (400, 403, 404))
        # The address decides: naming another shop in a header does not reach its orders either.
        self.assertEqual(self.client.put(f"/api/admin/tenants/tienda-a/orders/{self.order_b.id}", json={"status": "cancelled"}, headers=self._as(self.admin_a, "tienda-b")).status_code, 404)
        db.session.expire_all()
        self.assertEqual(db.session.get(MarketOrder, self.order_b.id).status, "nuevo")
        self.assertEqual(MarketOrder.query.filter_by(tenant_id=self.shop_b.id).count(), 1)

    def test_a_customer_cannot_manage_the_orders_of_the_shop(self):
        mine = MarketOrder(tenant_id=self.shop_a.id, contact_name="Ana", status="nuevo", channel="web", total_monetary=1)
        db.session.add(mine)
        db.session.commit()
        self.assertEqual(self.client.put(f"/api/admin/tenants/tienda-a/orders/{mine.id}", json={"status": "paid"}, headers=self._as(self.customer)).status_code, 403)
        self.assertEqual(self.client.get("/api/admin/tenants/tienda-a/notifications", headers=self._as(self.customer)).status_code, 403)
        self.assertEqual(self.client.put(f"/api/admin/tenants/tienda-a/orders/{mine.id}", json={"note": "ok"}, headers=self._as(self.admin_a)).status_code, 200)


if __name__ == "__main__":
    unittest.main()
