import unittest
from app import create_app, db
from config import Config
from models import User, MunicipioTicket, TenantProfile
from datetime import datetime
from routes.ticket import get_tickets_del_usuario_logic

class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False

class TicketSearchTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.create_all()

        self.admin = User(email='admin@test.com', name='Admin', rol='admin', tipo_chat='municipio')
        self.admin.set_password('password')
        self.neighbor = User(email='vecino@test.com', name='Juan Gomez')
        self.neighbor.set_password('password')
        db.session.add_all([self.admin, self.neighbor])
        db.session.flush()

        self.admin.municipio_id = self.admin.id
        self.tenant = TenantProfile(
            slug='ticket-search-municipio',
            nombre='Municipio Ticket Search',
            tipo='municipio',
            municipio_id=self.admin.id,
            is_active=True,
        )
        db.session.add(self.tenant)
        db.session.flush()
        self.admin.tenant_id = self.tenant.id
        self.admin.tenant_slug = self.tenant.slug
        db.session.commit()

        t1 = MunicipioTicket(id=1, nro_ticket='100', estado='nuevo', fecha=datetime.now(),
                             categoria='luminaria rota', municipio_id=self.admin.id, user_id=self.neighbor.id,
                             tenant_id=self.tenant.id, nombre_vecino='Carlos Perez', dni_vecino='12345678')
        t2 = MunicipioTicket(id=2, nro_ticket='101', estado='resuelto', fecha=datetime.now(),
                             categoria='bache', municipio_id=self.admin.id, user_id=self.neighbor.id,
                             tenant_id=self.tenant.id, nombre_vecino='Juan Gomez')
        db.session.add_all([t1, t2])
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def test_search_by_name(self):
        with self.app.test_request_context('?q=Gomez'):
            response = get_tickets_del_usuario_logic(self.admin)
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(len(data['tickets']), 2)

    def test_search_by_estado(self):
        with self.app.test_request_context('?q=resuelto'):
            response = get_tickets_del_usuario_logic(self.admin)
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(len(data['tickets']), 1)
            self.assertEqual(data['tickets'][0]['estado'], 'resuelto')

    def test_search_by_nombre_vecino(self):
        with self.app.test_request_context('?q=Perez'):
            response = get_tickets_del_usuario_logic(self.admin)
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(len(data['tickets']), 1)
            self.assertEqual(data['tickets'][0]['nombre_usuario'], 'Carlos Perez')

    def _numbers(self, typed):
        with self.app.test_request_context(query_string={'q': typed}):
            response = get_tickets_del_usuario_logic(self.admin)
            self.assertEqual(response.status_code, 200)
            return sorted(str(t['nro_ticket']).split('-')[-1] for t in response.get_json()['tickets'])

    def test_search_finds_what_the_search_box_promises(self):
        db.session.add(MunicipioTicket(id=4, nro_ticket='104', estado='nuevo', fecha=datetime.now(),
                                       asunto='El portón no cierra', categoria='seguridad', direccion='Av. Mitre 250',
                                       municipio_id=self.admin.id, tenant_id=self.tenant.id,
                                       nombre_vecino='Ana Ruiz', telefono_vecino='+54 9 261 000-0104'))
        db.session.commit()
        for typed in ('porton', 'PORTÓN cierra', 'seguridad', 'mitre 250', 'ruiz porton', '261 000 0104', '2610000104', '104'):
            self.assertEqual(self._numbers(typed), ['104'], typed)
        # Every word counts, and a few loose digits are not a phone.
        self.assertEqual(self._numbers('porton luminaria'), [])
        self.assertEqual(self._numbers('2610'), [])

    def test_number_search_compiles_as_text_for_shops(self):
        from sqlalchemy.dialects import postgresql
        from models import PymeTicket
        from routes.ticket import _ticket_text_search_condition

        sql = str(_ticket_text_search_condition(PymeTicket, '104').compile(dialect=postgresql.dialect()))
        self.assertIn('CAST(pyme_ticket.nro_ticket AS VARCHAR)', sql)

    def test_search_finds_a_name_typed_without_accents(self):
        # Whoever attends looks for «suarez»: the neighbour was written «Suárez».
        db.session.add(MunicipioTicket(id=3, nro_ticket='102', estado='nuevo', fecha=datetime.now(),
                                       categoria='poda', municipio_id=self.admin.id, user_id=None,
                                       tenant_id=self.tenant.id, nombre_vecino='Martín Suárez'))
        db.session.commit()
        for typed in ('suarez', 'SUÁREZ', 'martin'):
            with self.app.test_request_context(f'?q={typed}'):
                response = get_tickets_del_usuario_logic(self.admin)
                self.assertEqual(response.status_code, 200)
                nombres = [t.get('nombre_usuario') or t.get('nombre_vecino') for t in response.get_json()['tickets']]
                self.assertEqual(nombres, ['Martín Suárez'], typed)

    def test_filter_luminaria_category(self):
        with self.app.test_request_context('?categoria=Luminarias'):
            response = get_tickets_del_usuario_logic(self.admin)
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(len(data['tickets']), 1)
            self.assertEqual(data['tickets'][0]['categoria'], 'Luminarias')

    def test_normalize_category_helper(self):
        from utils.ticket_utils import normalize_category
        self.assertEqual(normalize_category('luminaria sin luz'), 'Luminarias')
        self.assertEqual(normalize_category('pozo en la calle'), 'Arreglo De Calle')
        self.assertEqual(normalize_category('poste sin luz'), 'Luminarias')
        self.assertEqual(normalize_category('arbol del vecino'), 'Arbol Caido')

    def test_dni_serialized(self):
        from routes.ticket import serialize_ticket_to_json
        ticket = MunicipioTicket.query.get(1)
        data = serialize_ticket_to_json(ticket, 'municipio')
        self.assertEqual(data['dni'], '12345678')
        self.assertEqual(data['tenant_type'], 'municipio')
        self.assertEqual(data['municipio_id'], self.admin.id)
        self.assertEqual(data['socket_room'], f'tenant_{self.tenant.id}')

    def test_ticket_text_never_mutates_global_category_dictionary(self):
        from services.herramientas_municipio import recargar_cache_keywords_para_tests
        from utils.ticket_utils import normalize_category

        nuevo = MunicipioTicket(id=3, nro_ticket='102', estado='nuevo', fecha=datetime.now(),
                                 categoria='luminaria', municipio_id=self.admin.id, user_id=self.neighbor.id,
                                 tenant_id=self.tenant.id, nombre_vecino='Ana Lopez', detalles='xilofonozonal apagado')
        db.session.add(nuevo)
        db.session.commit()

        recargar_cache_keywords_para_tests()
        self.assertEqual(normalize_category('alumbrado'), 'Luminarias')
        self.assertEqual(normalize_category('xilofonozonal'), 'xilofonozonal')

if __name__ == '__main__':
    unittest.main()
