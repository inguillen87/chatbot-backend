"""The numbers of the period come from the cases and orders the team works with."""

import os
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

from app import create_app, db
from config import Config
from models import MarketOrder, MarketOrderItem, MunicipioTicket, PymePedido, PymeTicket, TenantProfile, TicketComentario, User
from routes.admin_analytics import _build_realtime_recommendations
from services.analytics.filters import AnalyticsFilters
from services.analytics.period_board import period_board

NOW = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)  # Saturday noon in Buenos Aires


class BoardConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False


class PeriodBoard(unittest.TestCase):
    def setUp(self):
        self.app = create_app(BoardConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _organization(self, slug, kind):
        owner = User(name=slug, email=f"{slug}@example.com", rol="admin", tenant_slug=slug)
        owner.set_password("secret123")
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(slug=slug, nombre=slug, tipo=kind, **{f"{kind}_id": owner.id})
        db.session.add(tenant)
        db.session.flush()
        owner.tenant_id = tenant.id
        db.session.commit()
        return tenant, owner

    def _filters(self, tenant, owner, scope, *, days=7, **more):
        empty = dict(canales=(), categorias=(), estados=(), agentes=(), zonas=(), etiquetas=(), rubros=(), bbox=None, pyme_ids=(), resolution=8)
        return AnalyticsFilters(tenant_id=str(owner.id), scope=scope, date_from=NOW - timedelta(days=days), date_to=NOW, tenant_profile_id=tenant.id, **{**empty, **more})

    def _case(self, owner, tenant, *, days=0, hours=0, category="Alumbrado", state="nuevo", channel="whatsapp", reply=None):
        opened = NOW - timedelta(days=days, hours=hours)
        case = MunicipioTicket(nro_ticket=900000 + MunicipioTicket.query.count(), municipio_id=owner.id, tenant_id=tenant.id, pregunta="-", asunto="-",
                               categoria=category, estado=state, canal_ingreso=channel, fecha=opened)
        db.session.add(case)
        db.session.flush()
        if reply is not None:
            db.session.add(TicketComentario(municipio_ticket_id=case.id, comentario="-", es_admin=True, fecha=opened + timedelta(minutes=reply)))
        db.session.commit()
        return case

    def _measures(self, board):
        return {measure["id"]: measure for measure in board["measures"]}

    def test_a_service_sees_its_cases_their_curve_and_the_stretch_before(self):
        tenant, owner = self._organization("organismo", "municipio")
        self._case(owner, tenant, days=0, reply=10)
        self._case(owner, tenant, days=0, hours=1, category="alumbrado_publico", state="resuelto", reply=30)
        self._case(owner, tenant, days=6, category="Baches", channel="web")
        self._case(owner, tenant, days=8)
        other, other_owner = self._organization("otro-organismo", "municipio")
        self._case(other_owner, other)

        board = period_board(self._filters(tenant, owner, "municipio"), now=NOW)
        measures = self._measures(board)
        self.assertEqual(list(measures), ["cases", "first_reply", "solved", "open"])
        self.assertEqual((measures["cases"]["value"], measures["cases"]["previous"], measures["cases"]["change_pct"]), (3, 1, 200.0))
        self.assertEqual(measures["cases"]["series"], [1, 0, 0, 0, 0, 0, 2])
        self.assertEqual(sum(measures["cases"]["previous_series"]), 1)
        self.assertEqual((measures["first_reply"]["value"], measures["first_reply"]["better"]), (20.0, "down"))
        self.assertIsNone(measures["first_reply"]["series"][0])
        self.assertEqual((measures["solved"]["value"], measures["open"]["value"]), (1, 2))
        self.assertIsNone(measures["cases"]["better"])
        self.assertEqual(len(board["moments"]), 7)
        self.assertEqual(board["compared_with"], "los 7 días anteriores")
        self.assertEqual(board["headline"], "En los últimos 7 días entraron 3 casos: 2 siguen abiertos.")
        topics, channels = board["rankings"]
        self.assertEqual([(item["label"], item["value"]) for item in topics["items"]], [("Alumbrado", 1), ("Alumbrado publico", 1), ("Baches", 1)])
        self.assertEqual(topics["items"][1]["filter"], "alumbrado_publico")
        self.assertEqual([(item["label"], item["value"]) for item in channels["items"]], [("WhatsApp", 2), ("Web", 1)])
        self.assertEqual(board["rhythm"]["peak"], {"day": "Sábado", "hour": 11, "value": 1})

    def test_days_are_the_days_of_the_country_not_of_the_server(self):
        tenant, owner = self._organization("organismo", "municipio")
        self._case(owner, tenant, hours=13)  # 23:00 of the day before in Buenos Aires, already Saturday for the server
        self.assertEqual(self._measures(period_board(self._filters(tenant, owner, "municipio"), now=NOW))["cases"]["series"], [0, 0, 0, 0, 0, 1, 0])

    def test_filters_and_the_last_day_by_hour(self):
        tenant, owner = self._organization("organismo", "municipio")
        self._case(owner, tenant, hours=2)
        self._case(owner, tenant, hours=3, channel="web")
        board = period_board(self._filters(tenant, owner, "municipio", days=1, canales=("web",)), now=NOW)
        self.assertEqual((board["granularity"], len(board["moments"])), ("hour", 24))
        self.assertEqual(self._measures(board)["cases"]["series"][-4:], [1, 0, 0, 0])

    def test_without_movement_nothing_is_invented(self):
        tenant, owner = self._organization("organismo", "municipio")
        board = period_board(self._filters(tenant, owner, "municipio"), now=NOW)
        self.assertTrue(board["empty"])
        self.assertEqual(board["headline"], "En los últimos 7 días no entraron casos.")
        self.assertEqual((board["rankings"], board["rhythm"]), ([], None))
        reply = self._measures(board)["first_reply"]
        self.assertEqual((reply["value"], reply["previous"], reply["change_pct"], reply["previous_series"]), (None, None, None, None))

    def test_a_shop_sees_every_order_once_and_its_best_sellers(self):
        tenant, owner = self._organization("tienda", "pyme")

        def order(total, *, days=0, status="nuevo", channel="web", metadata=None, item=None):
            at = NOW - timedelta(days=days)
            row = MarketOrder(tenant_id=tenant.id, status=status, channel=channel, total_monetary=total, metadata_payload=metadata, created_at=at, updated_at=at)
            if item:
                row.items.append(MarketOrderItem(name_snapshot=item, quantity=3))
            db.session.add(row)

        order(1000, item="Yerba 1 kg")
        order(3000, channel="whatsapp", metadata={"source_conversational_id": 7})
        order(9999, status="cancelado", item="Yerba 1 kg")
        order(2000, days=8)
        for number, total, key in (("A1", 3000, "conv_order_7"), ("A2", 500, None)):
            old = PymePedido(pyme_id=owner.id, asunto="-", detalles="[]")
            old.tenant_id, old.nro_pedido, old.monto_total, old.fecha, old.idempotency_key, old.channel = tenant.id, number, total, NOW, key, "whatsapp"
            db.session.add(old)
        db.session.add(PymeTicket(nro_ticket=1, user_id=owner.id, tenant_id=tenant.id, pregunta="-", estado="nuevo", categoria="Envíos", fecha=NOW))
        db.session.commit()

        board = period_board(self._filters(tenant, owner, "pyme"), now=NOW)
        measures = self._measures(board)
        self.assertEqual(list(measures), ["sales", "orders", "average", "cases", "first_reply"])
        self.assertEqual((measures["orders"]["value"], measures["sales"]["value"], measures["average"]["value"]), (3, 4500.0, 1500.0))
        self.assertEqual((measures["sales"]["previous"], measures["sales"]["change_pct"]), (2000.0, 125.0))
        self.assertEqual([ranking["id"] for ranking in board["rankings"]], ["products", "topics", "channels"])
        self.assertEqual(board["rankings"][0]["items"], [{"label": "Yerba 1 kg", "value": 3, "filter": None, "share": 100.0}])
        self.assertEqual(board["headline"], "En los últimos 7 días entraron 3 pedidos y hubo 1 consulta: una sigue abierta. Lo que más se repite: Envíos.")

    def test_an_organization_of_another_kind_or_owner_gets_nothing(self):
        tenant, owner = self._organization("organismo", "municipio")
        stranger = self._organization("tienda", "pyme")[1]
        self.assertIsNone(period_board(self._filters(tenant, stranger, "municipio"), now=NOW))
        self.assertIsNone(period_board(self._filters(tenant, owner, "pyme"), now=NOW))


class PlainRecommendations(unittest.TestCase):
    def test_inner_names_never_reach_the_team(self):
        texts = _build_realtime_recommendations(
            top_channels=[{"channel": "web", "count": 28}], top_events=[{"event": "raro_interno", "count": 40}, {"event": "catalog_viewed", "count": 28}],
            sentiment={"negative": 2, "positive": 1}, hotspots=[{"label": "sin_dato", "count": 28}, {"label": "Centro", "count": 4}])
        self.assertEqual(len(texts), 4)
        self.assertTrue(texts[0].startswith("2 mensajes recientes muestran malestar"))
        self.assertIn("Están mirando tu catálogo (28 veces)", texts[1])
        self.assertNotRegex(" ".join(texts), r"sin_dato|raro_interno|catalog_viewed|hotspot|eventos")
        self.assertEqual(_build_realtime_recommendations(top_channels=[{"channel": "x_y", "count": 9}], top_events=[], sentiment={}, hotspots=[]), [])


if __name__ == "__main__":
    unittest.main()
