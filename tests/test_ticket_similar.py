"""Cases of the same subject in the same place, and only inside one organization."""

import unittest
from datetime import datetime, timedelta, timezone

from app import create_app, db
from config import Config
from models import CategoriaTicket, MunicipioTicket, TenantProfile, User
from services.auth_session_lifecycle import issue_token


class SimilarConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False


class SimilarTicketsTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(SimilarConfig)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        self.owner, self.tenant = self._organization("parecidos-uno")
        self.case = self._ticket(asunto="Luz quemada", direccion="Mitre 250", latitud=-33.0, longitud=-68.5)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def _organization(self, slug):
        owner = User(name="Titular", email=f"{slug}@example.test", password_hash="local-fixture",
                     rol="admin", tipo_chat="municipio", tenant_slug=slug)
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(slug=slug, nombre=slug, tipo="municipio", municipio_id=owner.id, plan="full")
        db.session.add(tenant)
        db.session.flush()
        owner.tenant_id = tenant.id
        return owner, tenant

    def _ticket(self, *, owner=None, tenant=None, categoria="Luminaria", estado="nuevo", days=0, **values):
        ticket = MunicipioTicket(
            tenant_id=(tenant or self.tenant).id, municipio_id=(owner or self.owner).id, pregunta="Caso de prueba",
            categoria=categoria, estado=estado, fecha=datetime.now(timezone.utc) - timedelta(days=days),
            nombre_vecino="Persona de prueba", telefono_vecino="0000000", **values,
        )
        db.session.add(ticket)
        db.session.flush()
        return ticket

    def _get(self, ticket, actor=None, tenant=None):
        actor, tenant = actor or self.owner, tenant or self.tenant
        token = issue_token({"user_id": actor.id, "rol": actor.rol, "tenant_id": tenant.id, "tenant_slug": tenant.slug,
                             "exp": datetime.now(timezone.utc) + timedelta(hours=1)})
        return self.client.get(f"/tickets/municipio/{ticket.id}/parecidos",
                               headers={"Authorization": f"Bearer {token}", "X-Tenant-Slug": tenant.slug})

    def test_same_subject_and_same_place_only(self):
        near = self._ticket(asunto="No anda el foco", latitud=-33.001, longitud=-68.5)
        same_address = self._ticket(asunto="Poste sin luz", direccion="MITRE 250, Centro")
        self._ticket(asunto="Lejos", latitud=-33.01, longitud=-68.5)
        self._ticket(asunto="Misma calle, otra altura", direccion="Mitre 2500")
        self._ticket(asunto="Misma dirección, punto lejano", direccion="Mitre 250", latitud=-33.2, longitud=-68.5)
        self._ticket(asunto="Otro tema", categoria="Bache", latitud=-33.0, longitud=-68.5)
        self._ticket(asunto="Ya resuelto", estado="resuelto", latitud=-33.0, longitud=-68.5)
        self._ticket(asunto="De hace mucho", days=200, latitud=-33.0, longitud=-68.5)
        db.session.commit()

        response = self._get(self.case)
        self.assertEqual(response.status_code, 200, response.get_json())
        items = response.get_json()["items"]
        self.assertEqual([item["id"] for item in items], [same_address.id, near.id])
        self.assertEqual([item["reason"] for item in items], ["same_address", "nearby"])
        self.assertAlmostEqual(items[1]["distance_m"], 111, delta=3)
        self.assertEqual(items[0]["next_states"], ["en_proceso", "cerrado"])
        self.assertNotIn("Persona de prueba", response.get_data(as_text=True))
        self.assertNotIn("0000000", response.get_data(as_text=True))

    def test_never_crosses_organizations(self):
        other_owner, other_tenant = self._organization("parecidos-dos")
        foreign = self._ticket(owner=other_owner, tenant=other_tenant, asunto="Ajeno", latitud=-33.0, longitud=-68.5)
        db.session.commit()
        self.assertEqual(self._get(self.case).get_json()["items"], [])
        self.assertEqual(self._get(foreign).status_code, 404)

    def test_an_employee_only_sees_their_own_subjects(self):
        self._ticket(asunto="Cerca", latitud=-33.0, longitud=-68.5)
        employee = User(name="Equipo", email="equipo@example.test", password_hash="local-fixture", rol="empleado",
                        tipo_chat="municipio", tenant_slug=self.tenant.slug, tenant_id=self.tenant.id,
                        municipio_id=self.owner.id)
        db.session.add(employee)
        other = CategoriaTicket(tenant_id=self.tenant.id, nombre="Bache")
        db.session.add(other)
        db.session.flush()
        employee.categorias_ticket = [other]
        db.session.commit()
        self.assertEqual(self._get(self.case, actor=employee).status_code, 404)

    def test_without_a_place_nothing_is_guessed(self):
        alone = self._ticket(asunto="Sin lugar")
        self._ticket(asunto="También sin lugar")
        db.session.commit()
        self.assertEqual(self._get(alone).get_json()["items"], [])


if __name__ == "__main__":
    unittest.main()
