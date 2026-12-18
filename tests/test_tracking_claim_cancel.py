import os
import unittest

os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

from app import create_app, db
from config import Config
from models import MunicipioTicket, TenantProfile, TicketComentario, User


class CancelConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False
    RATELIMIT_ENABLED = False


class ClaimCancelTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(CancelConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        owner = User(name="Municipio", email="cancel@test.com", rol="admin", tipo_chat="municipio")
        owner.set_password("secret123")
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(slug="cancel", nombre="Municipio", tipo="municipio",
                               municipio_id=owner.id, configuracion={})
        db.session.add(tenant)
        db.session.flush()
        self.ticket = MunicipioTicket(tenant_id=tenant.id, municipio_id=owner.id, nro_ticket="900002",
                                      consulta_pin="654321", asunto="Luminaria", pregunta="Consulta",
                                      estado="abierto")
        db.session.add(self.ticket)
        db.session.commit()
        self.url = f"/api/public/tracking/claims/{self.ticket.id}/cancel"

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def experience(self):
        return self.client.get("/api/public/tracking/experience?kind=claim&code=M-900002",
                               headers={"X-Tracking-Pin": "654321"}).get_json()

    def test_an_open_claim_is_cancelled_once_with_its_pin(self):
        self.assertEqual(self.experience()["cancellation"]["available"], True)
        first = self.client.post(self.url, json={"pin": "654321"})
        self.assertEqual(first.status_code, 201, first.get_json())
        self.assertEqual(first.get_json()["cancellation"]["cancelled"], True)
        self.assertEqual(first.get_json()["cancellation"]["available"], False)
        self.assertEqual(db.session.get(MunicipioTicket, self.ticket.id).estado, "cerrado")
        again = self.client.post(self.url, json={"pin": "654321"})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(TicketComentario.query.count(), 1)
        self.assertEqual(self.experience()["cancellation"]["cancelled"], True)
        self.assertEqual(self.experience()["satisfaction"]["available"], False)

    def test_a_wrong_pin_or_extra_fields_cancel_nothing(self):
        self.assertEqual(self.client.post(self.url, json={"pin": "000000"}).status_code, 404)
        self.assertEqual(self.client.post(self.url, json={"pin": "654321", "motivo": "x"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, json={}).status_code, 400)
        self.assertEqual(db.session.get(MunicipioTicket, self.ticket.id).estado, "abierto")
        self.assertEqual(TicketComentario.query.count(), 0)

    def test_a_finished_claim_cannot_be_cancelled(self):
        self.ticket.estado = "resuelto"
        db.session.commit()
        self.assertEqual(self.experience()["cancellation"]["available"], False)
        self.assertEqual(self.client.post(self.url, json={"pin": "654321"}).status_code, 409)
        self.assertEqual(self.experience()["cancellation"]["cancelled"], False)


if __name__ == "__main__":
    unittest.main()
