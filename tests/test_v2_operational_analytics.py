import json
import hashlib
import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from sqlalchemy import event

os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

from app import create_app, db
from services.auth_session_lifecycle import issue_token
from config import Config
import config.feature_flags as feature_flags
from models import (
    AnalyticsEventV2,
    ChatSessionContext,
    CategoriaTicket,
    EncEncuesta,
    EncLink,
    EncRespuesta,
    MarketOrder,
    MunicipioTicket,
    Order,
    PedidoConversacional,
    PymePedido,
    PymeTicket,
    TenantProfile,
    TenantTicket,
    TicketRealtimeState,
    User,
)
from services.territorial_evidence import (
    _boundary_contains_position,
    _validated_boundary_geometry,
    coordinate_jurisdiction_status,
    normalize_address_corridor_key,
    normalize_address_key,
    resolve_tenant_jurisdiction,
)


class V2OperationalAnalyticsTestConfig(Config):
    TESTING = True
    DEBUG = False
    ENABLE_DEMO_MODE = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    ENABLE_RUNTIME_SCHEMA_SYNC = False
    ENABLE_RUNTIME_TENANT_INIT = False


class V2OperationalAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(V2OperationalAnalyticsTestConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        self.hf_zero_shot_patch = patch("services.huggingface_ai_insights.classify_zero_shot", return_value=None)
        self.hf_zero_shot_patch.start()

        self.admin = User(name="Mauricio Junin", email="mauricio@junin.com", rol="admin", tenant_slug="junin")
        self.admin.set_password("123456")
        db.session.add(self.admin)
        db.session.flush()

        self.tenant = TenantProfile(slug="junin", nombre="Municipalidad de Junin", tipo="municipio", municipio_id=self.admin.id, plan="full")
        db.session.add(self.tenant)
        db.session.flush()
        self.admin.tenant_id = self.tenant.id

        self.employee = User(
            name="Operador Centro",
            email="operador@test.com",
            password_hash="hash",
            rol="empleado",
            tenant_id=self.tenant.id,
            tenant_slug=self.tenant.slug,
            es_empleado=True,
            accesibilidad={"employee_scope": {"categorias": ["reclamos"], "channels": ["whatsapp"], "zonas": ["centro"]}},
        )
        db.session.add(self.employee)
        db.session.flush()

        now = datetime.now(timezone.utc)
        self.ticket = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="reclamos",
            descripcion="Bache con foto enviado por WhatsApp",
            estado="nuevo",
            origen="whatsapp",
            latitud=-33.136,
            longitud=-68.49,
            datos_extra={
                "title": "Bache en centro",
                "priority": "high",
                "channel": "whatsapp",
                "assignee_id": self.employee.id,
                "sla_status": "breached",
                "zone": "centro",
                "genero": "femenino",
                "edad": 67,
            },
        )
        db.session.add(self.ticket)
        db.session.flush()
        db.session.add(
            MunicipioTicket(
                municipio_id=self.admin.id,
                tenant_id=None,
                pregunta="Arbol caido sobre calle municipal",
                asunto="Arbol caido",
                categoria="arbolado",
                estado="nuevo",
                canal_ingreso="whatsapp",
                distrito="Centro",
                latitud=-33.1364,
                longitud=-68.4896,
                detalles='{"genero": "no_binario", "edad": 45}',
                fecha=now,
            )
        )
        db.session.add(
            MunicipioTicket(
                municipio_id=self.admin.id,
                tenant_id=None,
                pregunta="Reclamo historico con ubicacion",
                asunto="Reclamo historico",
                categoria="historico",
                estado="cerrado",
                canal_ingreso="web",
                distrito="La Colonia",
                latitud=-33.145,
                longitud=-68.50,
                detalles='{"genero": "femenino", "edad": 39}',
                fecha=now - timedelta(days=800),
            )
        )

        encuesta = EncEncuesta(
            tenant_id=self.tenant.id,
            slug="voto-plaza",
            titulo="Votacion plaza",
            tipo="votacion",
            estado="publicada",
            es_votacion_envivo=True,
            mostrar_resultados_envivo=True,
        )
        db.session.add(encuesta)
        db.session.flush()
        db.session.add(EncLink(encuesta_id=encuesta.id, slug_publico="voto-plaza-publica", canal="whatsapp"))
        db.session.add(
            EncRespuesta(
                encuesta_id=encuesta.id,
                tenant_id=self.tenant.id,
                huella_unica="resp-1",
                lat=-33.137,
                lng=-68.491,
                canal="widget",
                barrio="Centro",
                genero="masculino",
                edad=34,
                metadata_payload={"categoria": "votacion_plaza"},
                submitted_at=now,
            )
        )
        db.session.add(
            AnalyticsEventV2(
                tenant_id=self.tenant.id,
                tenant_type="municipio",
                channel="whatsapp",
                event_name="message_in",
                session_id="session-ops",
                metadata_payload={"categoria": "consulta", "gender": "femenino", "age": 22},
                lat=-33.1358,
                lng=-68.4897,
                ts=now,
            )
        )
        db.session.add(
            ChatSessionContext(
                chat_session_id="session-ops",
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                context_data={"source": "whatsapp"},
                last_updated=now,
            )
        )
        db.session.add(
            TicketRealtimeState(
                ticket_type="tenant_ticket",
                ticket_id=self.ticket.id,
                viewer_key="employee:1",
                viewer_user_id=self.employee.id,
                viewer_role="empleado",
                active_session_id="session-ops",
                presence_status="active",
                last_presence_at=now,
            )
        )
        self.assisted_order = PedidoConversacional(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            estado="pendiente_revision",
            tipo="compra",
            origen="marketplace_upload",
            items=[],
            metadata_payload={
                "needs_operator_review": True,
                "match_summary": {
                    "matched": 1,
                    "unmatched": 2,
                    "detected": 3,
                    "needs_operator_review": True,
                },
                "customer": {
                    "name": "Cliente sensible",
                    "email": "cliente.sensible@example.com",
                    "phone": "+5492610000000",
                },
            },
        )
        db.session.add(self.assisted_order)
        db.session.commit()

    def tearDown(self):
        self.hf_zero_shot_patch.stop()
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _auth(self):
        return self._auth_for(self.admin, tenant_slug=self.tenant.slug)

    def _auth_for(self, user, *, tenant_slug=None):
        payload = {
            "user_id": user.id,
            "rol": user.rol,
            "tenant_slug": user.tenant_slug,
            "exp": datetime.utcnow() + timedelta(hours=1),
        }
        if user.rol == "super_admin":
            payload.update(
                {
                    "auth_provider": "clerk",
                    "session_kind": "clerk",
                    "sid": "sess_operational_gis_superadmin",
                    "clerk_sid": "sess_operational_gis_superadmin",
                    "jti": "jti_operational_gis_superadmin",
                    "sv": 1,
                }
            )
        token = issue_token(
            payload,
        )
        headers = {"Authorization": f"Bearer {token}"}
        if tenant_slug is not None:
            headers["X-Tenant-Slug"] = tenant_slug
        return headers

    def test_operations_dashboard_unifies_operational_metrics(self):
        response = self.client.get(
            "/api/v2/analytics/operations/dashboard",
            headers={**self._auth(), "X-Request-Id": "ops-dashboard-1"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.dashboard.v1")
        self.assertEqual(payload.get("request_id"), "ops-dashboard-1")
        self.assertEqual(response.headers.get("X-Request-Id"), "ops-dashboard-1")
        self.assertEqual((payload.get("summary") or {}).get("open_tickets"), 2)
        self.assertEqual((payload.get("summary") or {}).get("overdue_tickets"), 1)
        self.assertEqual((payload.get("summary") or {}).get("assisted_orders"), 1)
        self.assertEqual((payload.get("summary") or {}).get("orders_needing_review"), 1)
        self.assertEqual((payload.get("summary") or {}).get("unmatched_order_items"), 2)
        self.assertEqual((payload.get("surveys") or {}).get("summary", {}).get("votaciones_live"), 1)
        live_control = (payload.get("surveys") or {}).get("live_control_room") or {}
        self.assertEqual(live_control.get("contract_version"), "operations.survey_live_control_room.v1")
        self.assertEqual((live_control.get("summary") or {}).get("live_surveys"), 1)
        self.assertEqual((live_control.get("summary") or {}).get("responses_with_geo"), 1)
        self.assertEqual((live_control.get("realtime") or {}).get("refresh_seconds"), 10)
        self.assertIn("survey.vote.created", (live_control.get("realtime") or {}).get("socket_events") or [])
        monitor = (live_control.get("monitors") or [])[0]
        self.assertEqual(monitor.get("slug"), "voto-plaza")
        self.assertEqual(monitor.get("public_token"), "voto-plaza-publica")
        self.assertEqual(monitor.get("public_url"), "/e/voto-plaza-publica?tenant_slug=junin")
        self.assertEqual(monitor.get("admin_url"), "/admin/encuestas/1/analytics?focus=live")
        self.assertEqual(monitor.get("live_results_endpoint"), "/api/v2/public/surveys/voto-plaza-publica/live-results?tenant_slug=junin")
        self.assertEqual(monitor.get("whatsapp_template_id"), "gov_survey_invite")
        live_response = self.client.get(f"{monitor.get('live_results_endpoint')}&include_heatmap=0")

        self.assertEqual(live_response.status_code, 200)
        self.assertEqual(live_response.get_json().get("contract_version"), "surveys.live_results.v2")
        self.assertTrue(any(action.get("id") == "sync_whatsapp_survey_template" for action in live_control.get("actions") or []))
        self.assertEqual((payload.get("chats") or {}).get("summary", {}).get("whatsapp_messages"), 1)
        commerce = payload.get("commerce") or {}
        self.assertEqual(commerce.get("contract_version"), "operations.commerce.v1")
        self.assertEqual((commerce.get("summary") or {}).get("orders"), 1)
        self.assertEqual((commerce.get("summary") or {}).get("assisted_orders"), 1)
        self.assertEqual((commerce.get("summary") or {}).get("orders_needing_review"), 1)
        self.assertEqual((commerce.get("summary") or {}).get("unmatched_items"), 2)
        self.assertEqual((commerce.get("frontend_contract") or {}).get("render_as"), "commerce_assisted_ops")
        review_item = (commerce.get("review_items") or [])[0]
        self.assertEqual(review_item.get("ui_hint"), "open_assisted_order_review")
        self.assertEqual(
            review_item.get("endpoint"),
            f"/api/admin/tenants/{self.tenant.slug}/orders/conversational:{self.assisted_order.id}",
        )
        self.assertIn("/perfil?tab=pedidos", review_item.get("frontend_path") or "")
        self.assertIn("focus=assisted_order_queue", review_item.get("frontend_path") or "")
        self.assertTrue((review_item.get("pii") or {}).get("redacted"))
        self.assertEqual((payload.get("employees") or {}).get("summary", {}).get("employees"), 1)
        self.assertTrue((payload.get("maps") or {}).get("heatmap", {}).get("hotspots"))
        self.assertEqual((payload.get("trends") or {}).get("contract_version"), "operations.trends.v1")
        self.assertTrue(payload.get("next_best_actions"))
        self.assertTrue(any(action.get("id") == "review_assisted_orders" for action in payload.get("next_best_actions") or []))
        for action in payload.get("next_best_actions") or []:
            self.assertTrue(action.get("href"))
            self.assertEqual(action.get("frontend_path"), action.get("href"))
            self.assertFalse(str(action.get("href")).startswith("/api/"))
        actions_by_id = {action.get("id"): action for action in payload.get("next_best_actions") or []}
        self.assertIn("/perfil?tab=tickets", actions_by_id.get("review_overdue_tickets", {}).get("href") or "")
        self.assertIn("/perfil?tab=pedidos", actions_by_id.get("review_assisted_orders", {}).get("href") or "")
        self.assertEqual((payload.get("ai_brief") or {}).get("contract_version"), "operations.ai_brief.v1")
        self.assertEqual((payload.get("ai_brief") or {}).get("severity"), "high")
        self.assertTrue((payload.get("ai_brief") or {}).get("focus_items"))
        focus_ids = {item.get("id") for item in (payload.get("ai_brief") or {}).get("focus_items") or []}
        self.assertIn("orders_needing_review", focus_ids)
        self.assertEqual(((payload.get("ai_brief") or {}).get("signals") or {}).get("orders_needing_review"), 1)
        self.assertIn(
            "ai_brief",
            ((payload.get("frontend_contract") or {}).get("exports") or {}),
        )
        self.assertTrue(any(alert.get("reason_code") == "tickets_overdue" for alert in payload.get("alerts") or []))
        self.assertTrue(any(alert.get("reason_code") == "assisted_orders_need_review" for alert in payload.get("alerts") or []))

    def test_operational_surfaces_exclude_trusted_synthetic_responses(self):
        encuesta = EncEncuesta.query.filter_by(
            tenant_id=self.tenant.id,
            slug="voto-plaza",
        ).one()
        synthetic = EncRespuesta(
            encuesta_id=encuesta.id,
            tenant_id=self.tenant.id,
            huella_unica="trusted-synthetic-operational",
            lat=-34.704,
            lng=-58.482,
            canal="demo_seed",
            barrio="Escenario sintético",
            response_origin="synthetic_demo",
            metadata_payload={
                "is_demo_seed": True,
                "demo_seed_contract_version": "surveys.demo_seeding.v1",
                "demo_batch_id": f"seed-{encuesta.id}-1770000000000-deadbeefcafe",
                "categoria": "synthetic_marker_category",
            },
            submitted_at=datetime.now(timezone.utc),
        )
        db.session.add(synthetic)
        db.session.commit()

        dashboard_response = self.client.get(
            "/api/v2/analytics/operations/dashboard",
            headers=self._auth(),
        )
        freshness_response = self.client.get(
            "/api/v2/analytics/operations/freshness",
            headers=self._auth(),
        )
        heatmap_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0",
            headers=self._auth(),
        )

        self.assertEqual(dashboard_response.status_code, 200, dashboard_response.get_json())
        self.assertEqual(freshness_response.status_code, 200, freshness_response.get_json())
        self.assertEqual(heatmap_response.status_code, 200, heatmap_response.get_json())

        surveys = dashboard_response.get_json().get("surveys") or {}
        self.assertEqual((surveys.get("summary") or {}).get("responses"), 1)
        self.assertEqual(
            (surveys.get("response_provenance") or {}).get("synthetic_responses_excluded"),
            1,
        )
        self.assertFalse((surveys.get("response_provenance") or {}).get("contains_synthetic"))

        freshness = freshness_response.get_json()
        survey_source = next(
            item for item in freshness.get("sources") or []
            if item.get("key") == "surveys"
        )
        self.assertEqual(survey_source.get("period_count"), 1)
        self.assertEqual(
            (freshness.get("response_provenance") or {}).get("synthetic_responses_excluded"),
            1,
        )

        heatmap = heatmap_response.get_json()
        survey_point_ids = {
            item.get("id")
            for item in heatmap.get("points") or []
            if item.get("source") == "survey"
        }
        self.assertNotIn(f"survey_response:{synthetic.id}", survey_point_ids)
        self.assertEqual(len(survey_point_ids), 1)
        self.assertEqual(
            (heatmap.get("response_provenance") or {}).get("synthetic_responses_excluded"),
            1,
        )
        self.assertNotIn("synthetic_marker_category", json.dumps(heatmap))

    def test_queue_truth_keeps_full_backlog_and_reports_sla_unknowns(self):
        now = datetime.now(timezone.utc)
        old_open = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="alumbrado",
            descripcion="Reclamo abierto anterior a la ventana del dashboard",
            estado="nuevo",
            origen="whatsapp",
            datos_extra={},
            created_at=now - timedelta(days=30),
            updated_at=now - timedelta(days=30),
        )
        expired_due = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="agua",
            descripcion="SLA vencido respaldado solo por due_at",
            estado="nuevo",
            origen="web",
            datos_extra={
                "sla": {
                    "resolution_due_at": (now - timedelta(hours=2)).isoformat(),
                }
            },
        )
        foreign_owner = User(
            name="Operador ajeno",
            email="foreign-queue-truth@example.com",
            rol="admin",
            tenant_slug="foreign-queue-truth",
        )
        foreign_owner.set_password("123456")
        db.session.add(foreign_owner)
        db.session.flush()
        foreign_tenant = TenantProfile(
            slug="foreign-queue-truth",
            nombre="Tenant ajeno a la cola",
            tipo="pyme",
            pyme_id=foreign_owner.id,
            plan="full",
        )
        db.session.add_all([old_open, expired_due, foreign_tenant])
        db.session.flush()
        db.session.add(
            TenantTicket(
                tenant_id=foreign_tenant.id,
                categoria="privado",
                descripcion="foreign queue truth secret",
                estado="nuevo",
                origen="web",
                datos_extra={"sla_status": "breached"},
            )
        )
        db.session.commit()

        import routes.v2.analytics as analytics_routes

        analytics_routes._clear_operations_dashboard_cache_for_tests()
        response = self.client.get(
            "/api/v2/analytics/operations/dashboard?days=7",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        queue_truth = payload.get("queue_truth") or {}
        self.assertEqual(queue_truth.get("contract_version"), "operations.queue_truth.v1")
        self.assertEqual(queue_truth.get("grain"), "one_current_open_ticket")
        self.assertTrue(queue_truth.get("as_of"))
        self.assertEqual(
            queue_truth.get("source_models"),
            ["TenantTicket", "MunicipioTicket", "PymeTicket"],
        )

        snapshot = queue_truth.get("queue_snapshot") or {}
        snapshot_summary = snapshot.get("summary") or {}
        self.assertEqual(snapshot_summary.get("open_total"), 4)
        self.assertEqual(snapshot_summary.get("sla_breached"), 2)
        self.assertEqual(snapshot_summary.get("sla_unknown"), 2)
        self.assertEqual(snapshot_summary.get("unassigned"), 3)

        sla = snapshot.get("sla") or {}
        self.assertEqual(sla.get("eligible"), 4)
        self.assertEqual(sla.get("known"), 2)
        self.assertEqual(sla.get("unknown"), 2)
        self.assertEqual(sla.get("breached"), 2)
        self.assertEqual(sla.get("numerator"), 2)
        self.assertEqual(sla.get("denominator"), 2)
        self.assertEqual(sla.get("breach_rate_pct"), 100.0)

        age_buckets = {item.get("key"): item for item in snapshot.get("age_buckets") or []}
        self.assertEqual((age_buckets.get("gte_7d") or {}).get("count"), 1)
        self.assertIn("/perfil?tab=tickets", (age_buckets.get("gte_7d") or {}).get("href") or "")
        self.assertFalse((age_buckets.get("gte_7d") or {}).get("exact_filter"))
        ownership = snapshot.get("ownership") or {}
        self.assertIn("agent=unassigned", ownership.get("unassigned_href") or "")
        by_owner = ownership.get("by_owner") or []
        self.assertTrue(by_owner)
        self.assertTrue(all(item.get("link_semantics") == "navigation_only" for item in by_owner))
        self.assertTrue(all(item.get("exact_filter") is False for item in by_owner))
        # Each figure opens the tray with its own filter; the list is not promised to be the same instant.
        self.assertIn("sla=overdue", (snapshot.get("links") or {}).get("sla_breached") or "")
        self.assertIn("sla=at_risk", (snapshot.get("links") or {}).get("sla_at_risk") or "")
        self.assertIn("sla=unknown", (snapshot.get("links") or {}).get("sla_unknown") or "")
        link_contract = snapshot.get("link_contract") or {}
        self.assertFalse(((link_contract.get("sla_breached") or {}).get("exact_filter")))
        self.assertEqual(
            link_contract.get("unassigned"),
            {"semantics": "navigation_only", "exact_filter": False},
        )
        self.assertEqual(
            link_contract.get("ownership_by_owner"),
            {"semantics": "navigation_only", "exact_filter": False},
        )
        self.assertEqual(
            link_contract.get("reason_code"),
            "operational_queue_v1_not_yet_bound_to_queue_truth_snapshot",
        )
        self.assertIn("abre la bandeja con ese filtro", link_contract.get("notice") or "")

        period_flow = queue_truth.get("period_flow") or {}
        self.assertEqual(period_flow.get("grain"), "one_ticket_created_in_period")
        self.assertEqual((period_flow.get("summary") or {}).get("created_total"), 3)
        self.assertIn("historical_backlog_snapshot", period_flow.get("does_not_measure") or [])
        self.assertEqual((payload.get("summary") or {}).get("open_tickets"), 4)
        self.assertEqual((payload.get("summary") or {}).get("overdue_tickets"), 2)
        unavailable_trends = {item.get("key") for item in (payload.get("trends") or {}).get("unavailable") or []}
        self.assertEqual(unavailable_trends, {"open_tickets", "overdue_tickets", "live_votes"})
        self.assertNotIn("foreign queue truth secret", json.dumps(payload).lower())

    def test_queue_truth_applies_as_of_membership_and_quarantines_future_dates(self):
        now = datetime.now(timezone.utc)
        future_at = now + timedelta(days=30)
        future_tenant = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="futuro",
            descripcion="No debe entrar al corte operativo",
            estado="nuevo",
            origen="web",
            created_at=future_at,
            updated_at=future_at,
        )
        future_municipio = MunicipioTicket(
            tenant_id=self.tenant.id,
            municipio_id=self.admin.id,
            pregunta="Registro municipal con fecha futura",
            asunto="Futuro municipio",
            categoria="futuro",
            estado="nuevo",
            canal_ingreso="web",
            fecha=future_at,
        )
        future_pyme = PymeTicket(
            tenant_id=self.tenant.id,
            pregunta="Registro pyme con fecha futura",
            asunto="Futuro pyme",
            categoria="futuro",
            estado="nuevo",
            nro_ticket=987654320,
            fecha=future_at,
        )
        null_created_at = PymeTicket(
            tenant_id=self.tenant.id,
            pregunta="Registro legado sin fecha",
            asunto="Legado sin fecha",
            categoria="legado",
            estado="nuevo",
            nro_ticket=987654321,
            fecha=now,
        )
        db.session.add_all(
            [future_tenant, future_municipio, future_pyme, null_created_at]
        )
        db.session.flush()
        null_created_at.fecha = None
        db.session.commit()

        import routes.v2.analytics as analytics_routes

        analytics_routes._clear_operations_dashboard_cache_for_tests()
        response = self.client.get(
            "/api/v2/analytics/operations/dashboard?days=7",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        queue_truth = payload.get("queue_truth") or {}
        self.assertEqual((queue_truth.get("queue_snapshot") or {}).get("summary", {}).get("open_total"), 3)
        quality = queue_truth.get("membership_quality") or {}
        self.assertEqual(
            quality.get("creation_membership"),
            "created_at_null_or_lte_as_of",
        )
        self.assertEqual(
            (quality.get("null_created_at") or {}).get("included_records"),
            1,
        )
        future_quality = quality.get("future_created_at") or {}
        self.assertEqual(future_quality.get("state"), "quarantined")
        self.assertEqual(future_quality.get("excluded_records"), 3)
        self.assertEqual(
            {
                item.get("source_model"): item.get("excluded_records")
                for item in future_quality.get("by_source_model") or []
            },
            {"TenantTicket": 1, "MunicipioTicket": 1, "PymeTicket": 1},
        )

    def test_operations_commerce_unifies_normal_orders_and_maps_only_privacy_safe_locations(self):
        legacy = PymePedido(
            pyme_id=self.admin.id,
            tenant_id=self.tenant.id,
            asunto="Pedido ferreteria",
            detalles='[{"nombre": "Clavos", "cantidad": 2}]',
            monto_total=1500,
            nombre_cliente="Cliente privado legacy",
            email_cliente="legacy-private@example.com",
            direccion="Direccion legacy secreta 123",
            latitud=-33.1365,
            longitud=-68.492,
        )
        canonical = Order(
            tenant_id=self.tenant.id,
            buyer_name="Cliente privado canonical",
            buyer_email="canonical-private@example.com",
            buyer_phone="+5492611111111",
            status="created",
            channel="web_widget",
            total=2500,
            delivery_address={
                "address": "Direccion canonical secreta 456",
                "coordinates": {"lat": -33.137, "lng": -68.493},
            },
        )
        mirror = MarketOrder(
            tenant_id=self.tenant.id,
            status="pending",
            channel="marketplace",
            external_provider="pedido_conversacional",
            external_order_id=str(self.assisted_order.id),
            total_monetary=0,
            currency="ARS",
        )
        foreign_tenant = TenantProfile(
            slug="foreign-commerce",
            nombre="Foreign Commerce",
            tipo="pyme",
            pyme_id=self.admin.id,
            plan="full",
        )
        db.session.add(foreign_tenant)
        db.session.flush()
        foreign_legacy = PymePedido(
            pyme_id=self.admin.id,
            tenant_id=foreign_tenant.id,
            asunto="Pedido de otro tenant",
            detalles="[]",
            monto_total=9999,
            latitud=-34.607,
            longitud=-58.385,
        )
        db.session.add_all([legacy, canonical, mirror, foreign_legacy])
        db.session.commit()

        dashboard_response = self.client.get("/api/v2/analytics/operations/dashboard", headers=self._auth())
        self.assertEqual(dashboard_response.status_code, 200)
        commerce = dashboard_response.get_json().get("commerce") or {}
        summary = commerce.get("summary") or {}
        self.assertEqual(summary.get("source_records"), 4)
        self.assertEqual(summary.get("orders"), 3)
        self.assertEqual(summary.get("deduplicated_mirrors"), 1)
        self.assertEqual(summary.get("assisted_orders"), 1)
        self.assertEqual(summary.get("orders_needing_review"), 1)
        self.assertEqual(summary.get("total_monetary"), 4000.0)
        self.assertEqual(summary.get("currency"), "ARS")
        self.assertEqual(commerce.get("totals_by_currency"), [
            {"key": "ARS", "label": "ARS", "currency": "ARS", "amount": 4000.0, "count": 3},
        ])
        source_counts = {item.get("key"): item.get("count") for item in commerce.get("by_source_model") or []}
        self.assertEqual(source_counts.get("MarketOrder"), 1)
        self.assertEqual(source_counts.get("PymePedido"), 1)
        self.assertEqual(source_counts.get("Order"), 1)

        heatmap_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?source=orders&include_ai=0",
            headers=self._auth(),
        )
        self.assertEqual(heatmap_response.status_code, 200)
        heatmap = heatmap_response.get_json()
        self.assertEqual((heatmap.get("summary") or {}).get("commerce_points"), 2)
        self.assertEqual((heatmap.get("summary") or {}).get("points"), 2)
        self.assertIn("commerce_activity", (heatmap.get("render_contract") or {}).get("layers") or [])
        self.assertIn(
            "commerce_activity",
            {item.get("id") for item in (heatmap.get("map_layers") or {}).get("layers") or []},
        )
        commerce_quality = ((heatmap.get("source_quality") or {}).get("sources") or {}).get("commerce") or {}
        self.assertEqual(commerce_quality.get("records"), 3)
        self.assertEqual(commerce_quality.get("points"), 2)
        self.assertEqual(commerce_quality.get("privacy_mode"), "coordinates_without_customer_pii")
        for point in heatmap.get("points") or []:
            self.assertEqual(point.get("source"), "commerce")
            self.assertTrue((point.get("privacy") or {}).get("customer_pii_redacted"))

        serialized_heatmap = json.dumps(heatmap).lower()
        for secret in (
            "cliente privado",
            "legacy-private@example.com",
            "canonical-private@example.com",
            "+5492611111111",
            "direccion legacy secreta",
            "direccion canonical secreta",
        ):
            self.assertNotIn(secret, serialized_heatmap)

        detail_response = self.client.get(
            f"/api/admin/tenants/{self.tenant.slug}/orders/order:{canonical.id}",
            headers=self._auth(),
        )
        # This fixture deliberately makes the actor owner of two profiles.
        # Control-plane reads must reject that ambiguous ownership even when
        # the legacy analytics selector can isolate exact persisted rows.
        self.assertEqual(detail_response.status_code, 403)

    def test_canonical_order_detail_remains_available_with_consistent_ownership(self):
        canonical = Order(
            tenant_id=self.tenant.id,
            buyer_name="Local contract customer",
            status="created",
            channel="web_widget",
            total=2500,
        )
        db.session.add(canonical)
        db.session.commit()
        response = self.client.get(
            f"/api/admin/tenants/{self.tenant.slug}/orders/order:{canonical.id}",
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json().get("source_model"), "Order")

    def test_operations_excludes_explicit_foreign_municipio_ticket_with_shared_owner(self):
        foreign_tenant = TenantProfile(
            slug="foreign-municipio",
            nombre="Municipio ajeno",
            tipo="municipio",
            municipio_id=self.admin.id,
            plan="full",
        )
        db.session.add(foreign_tenant)
        db.session.flush()
        db.session.add(
            MunicipioTicket(
                municipio_id=self.admin.id,
                tenant_id=foreign_tenant.id,
                pregunta="Dato territorial de otro tenant",
                asunto="No debe aparecer",
                categoria="privado",
                estado="nuevo",
                canal_ingreso="whatsapp",
                latitud=-34.7,
                longitud=-58.5,
                fecha=datetime.now(timezone.utc),
            )
        )
        db.session.commit()

        response = self.client.get("/api/v2/analytics/operations/dashboard", headers=self._auth())

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        # Once the legacy owner maps to two profiles, its tenant_id=NULL row
        # is intentionally quarantined; only the exact TenantTicket remains.
        self.assertEqual((payload.get("summary") or {}).get("open_tickets"), 1)
        self.assertNotIn("dato territorial de otro tenant", json.dumps(payload).lower())

    def test_commerce_dedupe_inherits_amount_and_currency_from_complete_source(self):
        from services.operational_intelligence import _collect_commerce_records

        source_order = PedidoConversacional(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            estado="pendiente_revision",
            tipo="order_note",
            origen="marketplace_upload",
            monto_monetario=125,
            items=[],
            metadata_payload={"currency": "USD", "request_kind": "order_note"},
        )
        db.session.add(source_order)
        db.session.flush()
        mirror = MarketOrder(
            tenant_id=self.tenant.id,
            status="pending",
            channel="marketplace",
            external_provider="pedido_conversacional",
            external_order_id=str(source_order.id),
            total_monetary=0,
            currency="ARS",
        )
        db.session.add(mirror)
        db.session.commit()

        now = datetime.now(timezone.utc)
        records, raw_count = _collect_commerce_records(
            self.tenant,
            now - timedelta(days=1),
            now + timedelta(days=1),
        )
        merged = next(
            item
            for item in records
            if item.get("source_id") == mirror.id and item.get("source_model") == "MarketOrder"
        )

        self.assertGreaterEqual(raw_count, 3)
        self.assertEqual(merged.get("total"), 125.0)
        self.assertEqual(merged.get("currency"), "USD")
        self.assertEqual(merged.get("request_kind"), "order_note")

    def test_commerce_request_kinds_preserve_supported_document_classes(self):
        from services.operational_intelligence import _commerce_request_kind

        supported = {
            "order_note",
            "handwritten_order",
            "quote_request",
            "receipt",
            "tax_bill",
            "certificate",
            "service_request",
            "other",
        }

        self.assertEqual({_commerce_request_kind(value) for value in supported}, supported)

    def test_ticket_zones_require_explicit_territorial_fields(self):
        from services.operational_intelligence import (
            _municipio_ticket_record,
            _pyme_ticket_record,
            _tenant_ticket_record,
        )

        tenant_address_only = TenantTicket(
            tenant_id=self.tenant.id,
            descripcion="Direccion sin zona declarada",
            datos_extra={"address": "Av. San Martin 123, Junin"},
        )
        tenant_with_barrio = TenantTicket(
            tenant_id=self.tenant.id,
            descripcion="Barrio declarado",
            datos_extra={"address": "Av. San Martin 456, Junin", "barrio": "Centro"},
        )
        municipio_address_only = MunicipioTicket(
            pregunta="Direccion municipal sin distrito",
            direccion="Don Bosco 55, Junin",
            datos_extra={"direccion": "Don Bosco 55, Junin"},
        )
        municipio_with_zona = MunicipioTicket(
            pregunta="Zona municipal declarada",
            direccion="Belgrano 200, Junin",
            datos_extra={"zona": "Norte"},
        )
        pyme_address_only = PymeTicket(
            pregunta="Direccion comercial sin zona",
            nro_ticket=91001,
            direccion="Mitre 800, Junin",
            datos_extra={"address": "Mitre 800, Junin"},
        )
        pyme_with_distrito = PymeTicket(
            pregunta="Distrito comercial declarado",
            nro_ticket=91002,
            direccion="Rivadavia 100, Junin",
            datos_extra={"distrito": "Sur"},
        )

        self.assertEqual(_tenant_ticket_record(tenant_address_only).get("zone"), "sin_zona")
        self.assertEqual(_tenant_ticket_record(tenant_with_barrio).get("zone"), "centro")
        self.assertEqual(_municipio_ticket_record(municipio_address_only).get("zone"), "sin_zona")
        self.assertEqual(_municipio_ticket_record(municipio_with_zona).get("zone"), "norte")
        self.assertEqual(_pyme_ticket_record(pyme_address_only).get("zone"), "sin_zona")
        self.assertEqual(_pyme_ticket_record(pyme_with_distrito).get("zone"), "sur")

        for record in (
            _tenant_ticket_record(tenant_address_only),
            _municipio_ticket_record(municipio_address_only),
            _pyme_ticket_record(pyme_address_only),
        ):
            self.assertTrue(record.get("address"))
            self.assertNotEqual(record.get("zone"), record.get("address").lower())

    def test_tdf_province_heatmap_keeps_full_containment_and_local_data_viewport(self):
        self.tenant.slug = "tierra-del-fuego"
        self.tenant.nombre = "Tierra del Fuego"
        self.admin.tenant_slug = self.tenant.slug
        locations = [
            ("Ushuaia", -54.802, -68.303),
            ("Río Grande", -53.787, -67.710),
            ("Tolhuin", -54.510, -67.195),
            ("Punta Arenas", -53.164, -70.917),
        ]
        records = []
        for label, lat, lng in locations:
            record = TenantTicket(
                tenant_id=self.tenant.id, user_id=self.admin.id,
                categoria="tdf_boundary_probe", descripcion=label,
                estado="nuevo", origen="web", latitud=lat, longitud=lng,
            )
            db.session.add(record)
            records.append(record)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&categoria=tdf_boundary_probe&source=tickets",
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload["summary"]["ticket_points"], 3)
        self.assertEqual(
            {point["id"] for point in payload["points"]},
            {f"tenant_ticket:{record.id}" for record in records[:3]},
        )
        jurisdiction = payload["jurisdiction"]
        self.assertTrue(jurisdiction["containment_verified"])
        self.assertEqual(jurisdiction["truth_boundary"], "official_province_boundary_generalized")
        self.assertEqual(jurisdiction["bounds"]["south"], -90.0)
        self.assertEqual(jurisdiction["excluded_coordinate_records"], 1)
        self.assertNotIn("boundary_geometry", jurisdiction)
        self.assertNotIn("boundary_feature_collection", jurisdiction)
        boundaries = payload["geo_layers"]["boundaries"]
        self.assertEqual(len(boundaries["features"]), 1)
        self.assertEqual(boundaries["features"][0]["id"], "94")
        self.assertEqual(boundaries["metadata"]["provenance"], jurisdiction["boundary_authority"])
        viewport = payload["viewport_presets"]
        self.assertEqual(viewport["default_preset_id"], "fit_operational_bounds")
        self.assertEqual(viewport["presets"][0]["bounds"], {
            "south": -54.802, "north": -53.787, "west": -68.303, "east": -67.195,
        })
        # The complete province appears once in the HTTP document, not in each
        # jurisdiction descriptor or viewport, and leaves room for actual cases.
        self.assertLess(len(response.data), 2_100_000)

    def test_operations_heatmap_publishes_only_the_verified_official_boundary(self):
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        geo_layers = response.get_json().get("geo_layers") or {}
        boundaries = geo_layers.get("boundaries") or {}
        self.assertTrue((boundaries.get("metadata") or {}).get("official"))
        self.assertFalse((boundaries.get("metadata") or {}).get("synthetic"))
        self.assertEqual(len(boundaries.get("features") or []), 1)
        feature = (boundaries.get("features") or [])[0]
        self.assertEqual(feature.get("id"), "09")
        self.assertEqual((feature.get("properties") or {}).get("globalid"), "{FEA13AA1-46F3-4570-BAEE-188FF11AFF94}")
        self.assertEqual((feature.get("geometry") or {}).get("type"), "Polygon")

    def test_operations_heatmap_uses_one_filtered_ticket_population_for_all_territorial_outputs(self):
        now = datetime.now(timezone.utc)
        matching = [
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="contrato_territorial",
                descripcion="Punto territorial valido",
                estado="nuevo",
                origen="whatsapp",
                latitud=-33.136,
                longitud=-68.49,
                datos_extra={"zone": "Norte", "address": "Av. San Martín 100, Junín"},
                created_at=now,
            ),
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="contrato_territorial",
                descripcion="Direccion pendiente",
                estado="nuevo",
                origen="whatsapp",
                datos_extra={"zone": "Norte", "address": "Avenida San Martin 200, Junin"},
                created_at=now,
            ),
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="contrato_territorial",
                descripcion="Coordenada fuera de jurisdiccion",
                estado="nuevo",
                origen="whatsapp",
                latitud=-34.5889,
                longitud=-60.9462,
                datos_extra={"zone": "Norte", "address": "Av San Martin 300, Junin"},
                created_at=now,
            ),
        ]
        distractors = [
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="contrato_territorial",
                descripcion="Otro corredor",
                estado="nuevo",
                origen="web",
                latitud=-33.137,
                longitud=-68.491,
                datos_extra={"zone": "Norte", "address": "Calle Mitre 10, Junin"},
                created_at=now,
            ),
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="otra_categoria_territorial",
                descripcion="Mismo corredor pero otra categoria",
                estado="nuevo",
                origen="web",
                latitud=-33.138,
                longitud=-68.492,
                datos_extra={"zone": "Norte", "address": "Avenida San Martin 400, Junin"},
                created_at=now,
            ),
        ]
        db.session.add_all([*matching, *distractors])
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap"
            "?include_ai=0&source=tickets&categoria=contrato_territorial"
            "&zona=norte&corredor=Av.%20San%20Mart%C3%ADn",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        quality = payload.get("location_quality") or {}
        self.assertEqual(quality.get("total_ticket_records"), 3)
        self.assertEqual(quality.get("ticket_records_with_coordinates"), 1)
        self.assertEqual(quality.get("ticket_records_pending_geocode"), 1)
        self.assertEqual(quality.get("ticket_records_outside_jurisdiction"), 1)
        self.assertEqual((payload.get("summary") or {}).get("ticket_points"), 1)
        self.assertEqual((payload.get("summary") or {}).get("pending_geocode"), 1)
        self.assertEqual((payload.get("summary") or {}).get("outside_jurisdiction"), 1)
        self.assertEqual((payload.get("geocoding") or {}).get("candidate_count"), 1)
        self.assertEqual((payload.get("jurisdiction_review") or {}).get("candidate_count"), 1)
        facets = payload.get("territorial_facets") or {}
        self.assertEqual((facets.get("summary") or {}).get("ticket_records"), 3)
        self.assertEqual((facets.get("summary") or {}).get("mapped_records"), 1)
        self.assertEqual((facets.get("summary") or {}).get("pending_geocode_records"), 1)
        self.assertEqual((facets.get("summary") or {}).get("records_outside_jurisdiction"), 1)

    def test_address_facets_and_filters_normalize_equivalent_spellings(self):
        self.assertEqual(
            normalize_address_key("Av. San Martín Nro. 123, Junín"),
            normalize_address_key("Avenida San Martin 123 Junin"),
        )
        self.assertEqual(
            normalize_address_key("C. Mitre 80"),
            normalize_address_key("Calle Mitre 80"),
        )
        self.assertEqual(
            normalize_address_corridor_key("Av. San Martín 123, Junín"),
            normalize_address_corridor_key("Avenida San Martin 999; Junin"),
        )
        now = datetime.now(timezone.utc)
        db.session.add_all(
            [
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="direccion_equivalente",
                    descripcion="Formato abreviado",
                    estado="nuevo",
                    origen="web",
                    datos_extra={"address": "Av. San Martín Nro. 123, Junín"},
                    created_at=now,
                ),
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="direccion_equivalente",
                    descripcion="Formato expandido",
                    estado="nuevo",
                    origen="web",
                    datos_extra={"address": "Avenida San Martin 123 Junin"},
                    created_at=now,
                ),
            ]
        )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            query_string={
                "include_ai": "0",
                "source": "tickets",
                "categoria": "direccion_equivalente",
                "direccion": "Avenida San Martin 123 Junin",
            },
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("location_quality") or {}).get("total_ticket_records"), 2)
        self.assertEqual((payload.get("geocoding") or {}).get("candidate_count"), 2)
        addresses = (payload.get("territorial_facets") or {}).get("addresses") or []
        self.assertEqual(len(addresses), 1)
        self.assertEqual(addresses[0].get("count"), 2)
        self.assertEqual(addresses[0].get("key"), "avenida san martin 123 junin")
        self.assertEqual(
            (payload.get("applied_filters") or {}).get("address"),
            ["avenida san martin 123 junin"],
        )
        supported_filters = set(
            (payload.get("render_contract") or {}).get("segment_filters") or []
        )
        self.assertIn("direccion", supported_filters)
        self.assertIn("corredor", supported_filters)

    def test_employee_corridor_filter_stays_k_safe_and_does_not_echo_address(self):
        now = datetime.now(timezone.utc)
        for index in range(5):
            db.session.add(
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="reclamos",
                    descripcion=f"Reclamo corredor privado {index}",
                    estado="nuevo",
                    origen="whatsapp",
                    latitud=-33.11,
                    longitud=-68.49,
                    datos_extra={
                        "zone": "centro",
                        "address": f"Av. Libertad {100 + index}, Junin",
                    },
                    created_at=now,
                )
            )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            query_string={"include_ai": "0", "corredor": "Avenida Libertad"},
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "employee_aggregated")
        self.assertEqual((payload.get("summary") or {}).get("aggregated_observations"), 5)
        self.assertEqual(
            (payload.get("applied_filters") or {}).get("corridor"),
            ["private_filter_applied"],
        )
        serialized = json.dumps(payload, ensure_ascii=False).lower()
        self.assertNotIn("libertad", serialized)
        self.assertNotIn('"address"', serialized)
        self.assertNotIn("territorial_facets", payload)
        self.assertNotIn("geocoding", payload)

    def test_heatmap_ticket_source_denominator_includes_pyme_ticket(self):
        db.session.add(
            PymeTicket(
                tenant_id=self.tenant.id,
                pregunta="Incidencia empresarial geolocalizada",
                asunto="Incidencia pyme",
                categoria="denominador_pyme",
                estado="nuevo",
                nro_ticket=991001,
                direccion="Calle Mitre 500, Junin",
                latitud=-33.136,
                longitud=-68.49,
                fecha=datetime.now(timezone.utc),
            )
        )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap"
            "?include_ai=0&source=tickets&categoria=denominador_pyme",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        ticket_source = ((payload.get("source_quality") or {}).get("sources") or {}).get("ticket") or {}
        self.assertEqual((payload.get("location_quality") or {}).get("total_ticket_records"), 1)
        self.assertEqual(ticket_source.get("records"), 1)
        self.assertEqual(ticket_source.get("points"), 1)
        self.assertEqual(ticket_source.get("coordinate_coverage_pct"), 100.0)

    def test_operations_heatmap_extracts_nested_ticket_location_with_provenance_and_facets(self):
        ticket = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="luminarias_metadata",
            descripcion="Luminaria informada con ubicacion estructurada",
            estado="nuevo",
            origen="whatsapp",
            latitud=None,
            longitud=None,
            datos_extra={
                "location": {
                    "latitude": -33.136,
                    "longitude": -68.49,
                    "address": "San Martin 120, Ciudad de Junin",
                    "barrio": "Centro",
                }
            },
        )
        db.session.add(ticket)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&categoria=luminarias_metadata&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "privileged_exact")
        self.assertEqual((payload.get("summary") or {}).get("ticket_points"), 1)
        point = (payload.get("points") or [])[0]
        self.assertEqual(point.get("category"), "luminarias_metadata")
        self.assertEqual(point.get("lat"), -33.136)
        self.assertEqual(point.get("lng"), -68.49)
        self.assertEqual(point.get("address"), "San Martin 120, Ciudad de Junin")
        self.assertEqual(point.get("zone"), "centro")
        provenance = point.get("location_provenance") or {}
        self.assertEqual((provenance.get("coordinate") or {}).get("source"), "ticket_metadata")
        self.assertEqual((provenance.get("address") or {}).get("source"), "ticket_metadata")
        self.assertEqual((provenance.get("zone") or {}).get("source"), "ticket_metadata")
        self.assertEqual(provenance.get("external_geocoding_calls"), 0)
        self.assertFalse(provenance.get("writes_performed"))

        facets = payload.get("territorial_facets") or {}
        self.assertEqual(facets.get("contract_version"), "operations.heatmap.territorial_facets.v1")
        self.assertEqual((facets.get("summary") or {}).get("ticket_records"), 1)
        self.assertEqual((facets.get("summary") or {}).get("mapped_records"), 1)
        self.assertEqual((facets.get("summary") or {}).get("records_with_address"), 1)
        self.assertEqual((facets.get("summary") or {}).get("records_with_explicit_zone"), 1)
        self.assertEqual((facets.get("categories") or [])[0].get("key"), "luminarias_metadata")
        self.assertEqual((facets.get("addresses") or [])[0].get("label"), "San Martin 120, Ciudad de Junin")
        self.assertEqual((facets.get("explicit_zones") or [])[0].get("key"), "centro")
        self.assertEqual((facets.get("provenance") or {}).get("external_geocoding_calls"), 0)
        self.assertFalse((facets.get("provenance") or {}).get("writes_performed"))

    def test_operations_heatmap_excludes_coordinates_outside_configured_tenant_jurisdiction(self):
        inside = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="jurisdiction_probe",
            descripcion="Reclamo dentro del municipio",
            estado="nuevo",
            origen="whatsapp",
            latitud=-33.136,
            longitud=-68.49,
            datos_extra={"address": "San Martin 120, Junin, Mendoza"},
        )
        outside = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="jurisdiction_probe",
            descripcion="Coordenada de otra ciudad homonima",
            estado="nuevo",
            origen="whatsapp",
            latitud=-34.5889,
            longitud=-60.9462,
            datos_extra={"address": "Junin, Buenos Aires"},
        )
        san_martin = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="jurisdiction_probe",
            descripcion="Coordenada del vecino San Martin dentro del envelope legado",
            estado="nuevo",
            origen="whatsapp",
            latitud=-33.0808,
            longitud=-68.4895,
            datos_extra={"address": "San Martin, Mendoza"},
        )
        palmira = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="jurisdiction_probe",
            descripcion="Coordenada de Palmira dentro del envelope legado",
            estado="nuevo",
            origen="whatsapp",
            latitud=-33.0567,
            longitud=-68.4954,
            datos_extra={"address": "Palmira, Mendoza"},
        )
        db.session.add_all([inside, outside, san_martin, palmira])
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&categoria=jurisdiction_probe&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("ticket_points"), 1)
        self.assertEqual(len(payload.get("points") or []), 1)
        self.assertEqual((payload.get("points") or [])[0].get("id"), f"tenant_ticket:{inside.id}")
        self.assertTrue((payload.get("jurisdiction") or {}).get("containment_verified"))
        self.assertEqual((payload.get("jurisdiction") or {}).get("containment_method"), "point_in_polygon")
        self.assertEqual((payload.get("jurisdiction") or {}).get("truth_boundary"), "official_department_boundary_generalized")
        visible_ids = {point.get("id") for point in payload.get("points") or []}
        self.assertNotIn(f"tenant_ticket:{san_martin.id}", visible_ids)
        self.assertNotIn(f"tenant_ticket:{palmira.id}", visible_ids)
        self.assertTrue(all(-68.6 <= point.get("lng") <= -68.3 for point in payload.get("points") or []))

        jurisdiction = payload.get("jurisdiction") or {}
        self.assertTrue(jurisdiction.get("enforced"))
        self.assertEqual(jurisdiction.get("city"), "Junín")
        self.assertEqual(jurisdiction.get("state_name"), "Mendoza")
        self.assertEqual((jurisdiction.get("source") or {}).get("ref"), "municipios/junin/geo.json")
        authority = jurisdiction.get("boundary_authority") or {}
        self.assertEqual(authority.get("kind"), "official")
        self.assertEqual(authority.get("department_code"), "09")
        self.assertEqual(authority.get("global_id"), "{FEA13AA1-46F3-4570-BAEE-188FF11AFF94}")
        self.assertEqual(
            authority.get("snapshot_sha256"),
            "3dbfc3bb3c98601d6bf1897d737c1e739f39173f1c10c440aef35e516661a731",
        )
        self.assertIn("ide.mendoza.gov.ar", authority.get("source_ref") or "")
        self.assertEqual(jurisdiction.get("excluded_coordinate_records"), 3)
        self.assertEqual(jurisdiction.get("review_candidate_count"), 3)

        quality = payload.get("location_quality") or {}
        self.assertEqual(quality.get("ticket_records_outside_jurisdiction"), 3)
        self.assertEqual(quality.get("ticket_records_with_persisted_coordinates"), 4)
        review = payload.get("jurisdiction_review") or {}
        self.assertEqual(review.get("candidate_count"), 3)
        self.assertEqual(
            {candidate.get("record_id") for candidate in review.get("candidates") or []},
            {outside.id, san_martin.id, palmira.id},
        )
        self.assertTrue(
            all(
                candidate.get("reason_code") == "coordinates_outside_verified_jurisdiction"
                for candidate in review.get("candidates") or []
            )
        )

        facets = payload.get("territorial_facets") or {}
        category = next(
            item for item in facets.get("categories") or []
            if item.get("key") == "jurisdiction_probe"
        )
        self.assertEqual(category.get("count"), 4)
        self.assertEqual(category.get("mapped_count"), 1)
        self.assertEqual(category.get("outside_jurisdiction_count"), 3)
        self.assertEqual((facets.get("summary") or {}).get("records_outside_jurisdiction"), 3)

        resolved = resolve_tenant_jurisdiction(self.tenant)
        self.assertEqual(coordinate_jurisdiction_status(-33.136, -68.49, resolved), "within")
        self.assertEqual(coordinate_jurisdiction_status(-33.0808, -68.4895, resolved), "outside")
        self.assertEqual(coordinate_jurisdiction_status(-33.0567, -68.4954, resolved), "outside")
        self.assertEqual(coordinate_jurisdiction_status(-34.9, -60.0, resolved), "outside")

    def test_government_survey_heatmap_keeps_only_contained_real_coordinates(self):
        survey = EncEncuesta(
            tenant_id=self.tenant.id,
            slug="survey-jurisdiction-heatmap",
            titulo="Consulta territorial",
            descripcion="Prueba de evidencia territorial",
            tipo="opinion",
            estado="publicada",
        )
        db.session.add(survey)
        db.session.flush()
        inside = EncRespuesta(
            encuesta_id=survey.id,
            tenant_id=self.tenant.id,
            huella_unica="survey-inside-junin",
            canal="survey_gate_test",
            response_origin="real",
            lat=-33.136,
            lng=-68.49,
            metadata_payload={"categoria": "alumbrado"},
            submitted_at=datetime.now(timezone.utc),
        )
        outside = EncRespuesta(
            encuesta_id=survey.id,
            tenant_id=self.tenant.id,
            huella_unica="survey-outside-junin",
            canal="survey_gate_test",
            response_origin="real",
            lat=-34.5889,
            lng=-60.9462,
            metadata_payload={"categoria": "alumbrado"},
            submitted_at=datetime.now(timezone.utc),
        )
        db.session.add_all([inside, outside])
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap"
            "?include_ai=0&source=survey&channel=survey_gate_test",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        points = payload.get("points") or []
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].get("id"), f"survey_response:{inside.id}")
        self.assertEqual(points[0].get("lat"), inside.lat)
        self.assertEqual(points[0].get("lng"), inside.lng)
        self.assertEqual(points[0].get("coordinate_jurisdiction_status"), "within")
        self.assertTrue(points[0].get("containment_verified"))
        self.assertIn("ide.mendoza.gov.ar", points[0].get("source_ref") or "")
        self.assertEqual(
            points[0].get("snapshot_sha256"),
            "3dbfc3bb3c98601d6bf1897d737c1e739f39173f1c10c440aef35e516661a731",
        )
        self.assertEqual(
            points[0].get("jurisdiction_evidence"),
            {
                "contract_version": "operations.point_jurisdiction_evidence.v1",
                "containment_verified": True,
                "coordinate_jurisdiction_status": "within",
                "containment_method": "point_in_polygon",
                "authority_kind": "official",
                "source_ref": points[0].get("source_ref"),
                "snapshot_sha256": points[0].get("snapshot_sha256"),
            },
        )
        self.assertEqual((payload.get("summary") or {}).get("survey_points"), 1)
        jurisdiction = payload.get("jurisdiction") or {}
        self.assertTrue(jurisdiction.get("containment_verified"))
        authority = jurisdiction.get("boundary_authority") or {}
        self.assertEqual(authority.get("kind"), "official")
        self.assertTrue(authority.get("source_ref"))
        self.assertTrue(authority.get("snapshot_sha256"))
        self.assertEqual(jurisdiction.get("excluded_by_source"), [
            {"key": "surveys", "label": "surveys", "count": 1}
        ])
        visible_ids = {point.get("id") for point in points}
        self.assertNotIn(f"survey_response:{outside.id}", visible_ids)
        geo_feature = (payload.get("geo_layers") or {}).get("points", {}).get(
            "features", []
        )[0]
        self.assertTrue(
            (geo_feature.get("properties") or {}).get("containment_verified")
        )
        self.assertEqual(
            (geo_feature.get("properties") or {}).get("snapshot_sha256"),
            points[0].get("snapshot_sha256"),
        )

    def test_municipal_heatmap_fails_closed_when_official_boundary_hash_is_invalid(self):
        broken_admin = User(
            name="Boundary admin",
            email="boundary-admin@test.com",
            rol="admin",
            tenant_slug="broken-municipio",
        )
        broken_admin.set_password("secret123")
        db.session.add(broken_admin)
        db.session.flush()
        broken_tenant = TenantProfile(
            slug="broken-municipio",
            nombre="Municipio con limite dañado",
            tipo="municipio",
            municipio_id=broken_admin.id,
            plan="full",
        )
        db.session.add(broken_tenant)
        db.session.flush()
        broken_admin.tenant_id = broken_tenant.id
        blocked_ticket = TenantTicket(
            tenant_id=broken_tenant.id,
            user_id=broken_admin.id,
            categoria="broken_boundary_probe",
            descripcion="Coordenada que el envelope legado aceptaria",
            estado="nuevo",
            origen="web",
            latitud=-33.136,
            longitud=-68.49,
        )
        blocked_outside_envelope = TenantTicket(
            tenant_id=broken_tenant.id,
            user_id=broken_admin.id,
            categoria="broken_boundary_probe",
            descripcion="Coordenada fuera del envelope que tampoco prueba jurisdiccion oficial",
            estado="nuevo",
            origen="web",
            latitud=-34.5889,
            longitud=-60.9462,
        )
        db.session.add_all([blocked_ticket, blocked_outside_envelope])
        broken_survey = EncEncuesta(
            tenant_id=broken_tenant.id,
            slug="broken-boundary-survey",
            titulo="Encuesta sin autoridad territorial válida",
            descripcion="No debe alimentar el mapa",
            tipo="opinion",
            estado="publicada",
        )
        db.session.add(broken_survey)
        db.session.flush()
        db.session.add(
            EncRespuesta(
                encuesta_id=broken_survey.id,
                tenant_id=broken_tenant.id,
                huella_unica="broken-boundary-survey-response",
                canal="web",
                response_origin="real",
                lat=-33.136,
                lng=-68.49,
                metadata_payload={"categoria": "broken_boundary_probe"},
                submitted_at=datetime.now(timezone.utc),
            )
        )
        db.session.commit()

        token = issue_token(
            {
                "user_id": broken_admin.id,
                "rol": broken_admin.rol,
                "tenant_slug": broken_admin.tenant_slug,
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "municipios" / broken_tenant.slug
            config_dir.mkdir(parents=True)
            boundary_payload = {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "departamen": "BROKEN MUNICIPIO",
                            "codigo_dep": "XX",
                            "globalid": "{BROKEN-BOUNDARY-FIXTURE}",
                        },
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [-68.6, -33.2],
                                [-68.3, -33.2],
                                [-68.3, -33.0],
                                [-68.6, -33.0],
                                [-68.6, -33.2],
                            ]],
                        },
                    }
                ],
            }
            (config_dir / "boundary.geojson").write_text(
                json.dumps(boundary_payload),
                encoding="utf-8",
            )
            (config_dir / "geo.json").write_text(
                json.dumps(
                    {
                        "city": "Broken Municipio",
                        "state": "Mendoza",
                        "country": "AR",
                        "bounds": [-68.6, -33.2, -68.3, -33.0],
                        "boundary": {
                            "file": "boundary.geojson",
                            "snapshot_sha256": "0" * 64,
                            "authority": {
                                "kind": "official",
                                "publisher": "Fixture controlada",
                                "source_url": "https://example.invalid/official-boundary",
                                "department_code": "XX",
                                "global_id": "{BROKEN-BOUNDARY-FIXTURE}",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"DATA_DIR": temp_dir}, clear=False):
                response = self.client.get(
                    "/api/v2/analytics/operations/heatmap"
                    "?include_ai=0&categoria=broken_boundary_probe",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-Tenant-Slug": broken_tenant.slug,
                    },
                )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload.get("points"), [])
        self.assertEqual(payload.get("cells"), [])
        self.assertEqual(payload.get("hotspots"), [])
        self.assertEqual(payload.get("operational_hotspots"), [])
        geo_layers = payload.get("geo_layers") or {}
        self.assertEqual(((geo_layers.get("points") or {}).get("features")), [])
        self.assertEqual(((geo_layers.get("cells") or {}).get("features")), [])
        self.assertEqual(((geo_layers.get("hotspots") or {}).get("features")), [])
        self.assertNotIn("boundaries", geo_layers)
        jurisdiction = payload.get("jurisdiction") or {}
        self.assertFalse(jurisdiction.get("containment_verified"))
        self.assertEqual(jurisdiction.get("containment_method"), "operational_envelope")
        self.assertEqual(jurisdiction.get("map_eligibility_state"), "blocked")
        self.assertEqual(jurisdiction.get("excluded_coordinate_records"), 3)
        self.assertEqual(jurisdiction.get("excluded_by_source"), [])
        self.assertEqual(jurisdiction.get("unverified_coordinate_records"), 3)
        self.assertEqual(
            jurisdiction.get("unverified_by_source"),
            [
                {"key": "tickets", "label": "tickets", "count": 2},
                {"key": "surveys", "label": "surveys", "count": 1},
            ],
        )
        self.assertEqual(jurisdiction.get("review_candidate_count"), 2)
        self.assertEqual((payload.get("summary") or {}).get("points"), 0)
        self.assertEqual((payload.get("quality") or {}).get("reason_code"), "official_jurisdiction_boundary_unavailable")
        self.assertEqual(
            (payload.get("render_contract") or {}).get("empty_reason"),
            "official_jurisdiction_boundary_unavailable",
        )
        self.assertFalse((payload.get("render_contract") or {}).get("can_render_heatmap"))
        self.assertEqual(
            (payload.get("location_quality") or {}).get("ticket_records_unverified_jurisdiction"),
            2,
        )
        self.assertEqual(
            (payload.get("location_quality") or {}).get("ticket_records_outside_jurisdiction"),
            0,
        )
        self.assertEqual(
            ((payload.get("territorial_facets") or {}).get("summary") or {}).get("records_unverified_jurisdiction"),
            2,
        )
        facets = payload.get("territorial_facets") or {}
        self.assertEqual((facets.get("summary") or {}).get("records_outside_jurisdiction"), 0)
        category = next(
            item
            for item in facets.get("categories") or []
            if item.get("key") == "broken_boundary_probe"
        )
        self.assertEqual(category.get("outside_jurisdiction_count"), 0)
        self.assertEqual(category.get("unverified_jurisdiction_count"), 2)
        review = payload.get("jurisdiction_review") or {}
        self.assertEqual(review.get("reason_code"), "official_jurisdiction_boundary_unavailable")
        self.assertEqual(review.get("candidate_count"), 2)
        self.assertTrue(
            all(
                candidate.get("reason_code") == "official_jurisdiction_boundary_unavailable"
                for candidate in review.get("candidates") or []
            )
        )

    def test_tenant_jurisdiction_never_uses_junin_config_for_an_unconfigured_tenant(self):
        from services.territorial_evidence import resolve_tenant_jurisdiction

        foreign = TenantProfile(
            slug="foreign-unconfigured-jurisdiction",
            nombre="Tenant sin jurisdiccion",
            tipo="pyme",
            pyme_id=self.admin.id,
            plan="full",
        )

        contract = resolve_tenant_jurisdiction(foreign)

        self.assertFalse(contract.get("enforced"))
        self.assertEqual(contract.get("state"), "unconfigured")
        self.assertIsNone(contract.get("bounds"))
        self.assertEqual(contract.get("truth_boundary"), "no_tenant_specific_envelope")

    def test_unenforced_non_government_tenant_with_valid_point_is_map_eligible(self):
        owner = User(
            name="Pyme territorial",
            email="pyme-territorial@test.com",
            rol="admin",
            tenant_slug="pyme-territorial",
        )
        owner.set_password("secret123")
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(
            slug="pyme-territorial",
            nombre="Pyme territorial",
            tipo="pyme",
            pyme_id=owner.id,
            plan="full",
        )
        db.session.add(tenant)
        db.session.flush()
        owner.tenant_id = tenant.id
        ticket = TenantTicket(
            tenant_id=tenant.id,
            user_id=owner.id,
            categoria="entrega_comercial",
            descripcion="Punto valido de cobertura comercial",
            estado="nuevo",
            origen="web",
            latitud=-33.136,
            longitud=-68.49,
        )
        db.session.add(ticket)
        db.session.commit()

        token = issue_token(
            {
                "user_id": owner.id,
                "rol": owner.rol,
                "tenant_slug": owner.tenant_slug,
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
        )
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap"
            "?include_ai=0&source=tickets&categoria=entrega_comercial",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Tenant-Slug": tenant.slug,
            },
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(len(payload.get("points") or []), 1)
        self.assertEqual((payload.get("points") or [])[0].get("ticket_id"), ticket.id)
        jurisdiction = payload.get("jurisdiction") or {}
        self.assertFalse(jurisdiction.get("enforced"))
        self.assertEqual(jurisdiction.get("map_eligibility_state"), "eligible")
        self.assertEqual(
            jurisdiction.get("map_eligibility_reason_code"),
            "verified_jurisdiction_not_required",
        )
        self.assertEqual((payload.get("render_contract") or {}).get("state"), "ready")
        self.assertTrue((payload.get("render_contract") or {}).get("can_render_heatmap"))

    def test_geojson_array_root_fails_closed_without_breaking_heatmap_endpoint(self):
        owner = User(
            name="Municipio GeoJSON invalido",
            email="geojson-array@test.com",
            rol="admin",
            tenant_slug="geojson-array",
        )
        owner.set_password("secret123")
        db.session.add(owner)
        db.session.flush()
        tenant = TenantProfile(
            slug="geojson-array",
            nombre="GeoJSON Array",
            tipo="municipio",
            municipio_id=owner.id,
            plan="full",
        )
        db.session.add(tenant)
        db.session.flush()
        owner.tenant_id = tenant.id
        db.session.add(
            TenantTicket(
                tenant_id=tenant.id,
                user_id=owner.id,
                categoria="geojson_array_probe",
                descripcion="No debe publicarse sin limite oficial valido",
                estado="nuevo",
                origen="web",
                latitud=-33.136,
                longitud=-68.49,
            )
        )
        db.session.commit()

        token = issue_token(
            {
                "user_id": owner.id,
                "rol": owner.rol,
                "tenant_slug": owner.tenant_slug,
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
        )
        malformed_boundary = json.dumps([{"type": "FeatureCollection", "features": []}]).encode("utf-8")
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "municipios" / tenant.slug
            config_dir.mkdir(parents=True)
            (config_dir / "boundary.geojson").write_bytes(malformed_boundary)
            (config_dir / "geo.json").write_text(
                json.dumps(
                    {
                        "city": "GeoJSON Array",
                        "state": "Mendoza",
                        "country": "AR",
                        "bounds": [-68.6, -33.2, -68.3, -33.0],
                        "boundary": {
                            "file": "boundary.geojson",
                            "snapshot_sha256": hashlib.sha256(malformed_boundary).hexdigest(),
                            "authority": {
                                "kind": "official",
                                "publisher": "Fixture controlada",
                                "source_url": "https://example.invalid/official-boundary",
                                "department_code": "XX",
                                "global_id": "{ARRAY-ROOT}",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DATA_DIR": temp_dir}, clear=False):
                response = self.client.get(
                    "/api/v2/analytics/operations/heatmap"
                    "?include_ai=0&source=tickets&categoria=geojson_array_probe",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-Tenant-Slug": tenant.slug,
                    },
                )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload.get("points"), [])
        self.assertEqual((payload.get("jurisdiction") or {}).get("map_eligibility_state"), "blocked")
        self.assertEqual(
            (payload.get("jurisdiction") or {}).get("map_eligibility_reason_code"),
            "official_jurisdiction_boundary_unavailable",
        )
        self.assertEqual(
            (payload.get("jurisdiction_review") or {}).get("reason_code"),
            "official_jurisdiction_boundary_unavailable",
        )

    def test_multipolygon_containment_respects_holes_and_disjoint_polygons(self):
        geometry = _validated_boundary_geometry(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],
                        [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]],
                    ],
                    [[[20, 20], [22, 20], [22, 22], [20, 22], [20, 20]]],
                ],
            }
        )

        self.assertIsNotNone(geometry)
        self.assertTrue(_boundary_contains_position(geometry or {}, 2, 2))
        self.assertFalse(_boundary_contains_position(geometry or {}, 5, 5))
        self.assertTrue(_boundary_contains_position(geometry or {}, 21, 21))
        self.assertFalse(_boundary_contains_position(geometry or {}, 15, 15))

    def test_nested_location_without_scalar_address_is_not_stringified(self):
        from services.operational_intelligence import _tenant_ticket_record

        record = _tenant_ticket_record(
            TenantTicket(
                tenant_id=self.tenant.id,
                descripcion="GPS sin direccion textual",
                categoria="baches",
                datos_extra={"location": {"latitude": -33.08, "longitude": -68.47}},
            )
        )

        self.assertIsNone(record.get("address"))
        self.assertEqual(record.get("lat"), -33.08)
        self.assertEqual(record.get("lng"), -68.47)
        self.assertEqual(
            ((record.get("location_provenance") or {}).get("coordinate") or {}).get("source"),
            "ticket_metadata",
        )

    def test_territorial_category_uses_exact_lighting_aliases_and_preserves_raw_value(self):
        from services.operational_intelligence import _tenant_ticket_record

        expected = {
            "luminaria": "luminarias",
            "Luminarias": "luminarias",
            "alumbrado": "luminarias",
            "Alumbrado Publico": "luminarias",
            "Alumbrado Público": "luminarias",
            "alumbrado roto": "alumbrado roto",
        }

        for raw, canonical in expected.items():
            with self.subTest(raw=raw):
                record = _tenant_ticket_record(
                    TenantTicket(
                        tenant_id=self.tenant.id,
                        descripcion="Prueba de taxonomia territorial",
                        categoria=raw,
                    )
                )
                self.assertEqual(record.get("category"), canonical)
                self.assertEqual(record.get("raw_category"), raw)
                provenance = record.get("category_provenance") or {}
                self.assertFalse(provenance.get("fuzzy_matching"))
                self.assertFalse(provenance.get("writes_performed"))
                self.assertEqual(
                    provenance.get("method"),
                    "exact_alias" if canonical != raw.strip().lower() else "identity",
                )

    def test_metadata_ubicacion_requires_review_and_is_not_automatically_geocoded(self):
        ticket = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="alumbrado publico",
            descripcion="Referencia vecinal sin direccion validada",
            estado="nuevo",
            origen="whatsapp",
            datos_extra={"ubicacion": "al lado de la plaza principal"},
        )
        db.session.add(ticket)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&categoria=alumbrado%20publico&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("geocoding") or {}).get("candidate_count"), 0)
        review = payload.get("location_review") or {}
        self.assertEqual(review.get("candidate_count"), 1)
        self.assertFalse(review.get("automatic_geocoding"))
        candidate = (review.get("candidates") or [])[0]
        self.assertEqual(candidate.get("record_id"), ticket.id)
        self.assertEqual(candidate.get("category"), "luminarias")
        self.assertEqual(candidate.get("raw_category"), "alumbrado publico")
        self.assertEqual(
            candidate.get("reported_location_text"),
            "al lado de la plaza principal",
        )
        location = candidate.get("location_provenance") or {}
        reported = location.get("reported_location_text") or {}
        self.assertTrue(reported.get("requires_review"))
        self.assertEqual(reported.get("quality"), "reported_location_text")
        facets = payload.get("territorial_facets") or {}
        self.assertEqual((facets.get("summary") or {}).get("records_with_address"), 0)
        category = (facets.get("categories") or [])[0]
        self.assertEqual(category.get("key"), "luminarias")
        self.assertEqual(
            (category.get("raw_categories") or [])[0].get("label"),
            "alumbrado publico",
        )

    def test_employee_heatmap_omits_exact_reported_location_review_queue(self):
        db.session.add(
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="Luminarias",
                descripcion="Referencia privada",
                estado="nuevo",
                origen="whatsapp",
                datos_extra={"ubicacion": "frente a la vivienda azul"},
            )
        )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&source=tickets",
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "employee_aggregated")
        self.assertNotIn("location_review", payload)
        serialized = json.dumps(payload, ensure_ascii=False).lower()
        self.assertNotIn("vivienda azul", serialized)

    def test_operations_heatmap_returns_points_cells_and_layers(self):
        response = self.client.get("/api/v2/analytics/operations/heatmap", headers=self._auth())

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.heatmap.v1")
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "privileged_exact")
        self.assertEqual((payload.get("summary") or {}).get("ticket_points"), 2)
        self.assertGreaterEqual((payload.get("summary") or {}).get("points"), 4)
        self.assertTrue(payload.get("cells"))
        self.assertIn("tickets", (payload.get("render_contract") or {}).get("layers") or [])
        self.assertIn("surveys", (payload.get("render_contract") or {}).get("layers") or [])
        self.assertIn("analytics_events", (payload.get("render_contract") or {}).get("layers") or [])
        self.assertIn("ai_risk", (payload.get("render_contract") or {}).get("layers") or [])
        declared_layers = set((payload.get("render_contract") or {}).get("layers") or [])
        point_layers = {point.get("layer") for point in payload.get("points") or [] if point.get("layer")}
        self.assertTrue({"tickets", "surveys", "analytics_events"}.issubset(point_layers))
        self.assertTrue(point_layers.issubset(declared_layers))
        self.assertIn("interactive_globe", (payload.get("render_contract") or {}).get("recommended_views") or [])
        self.assertTrue(payload.get("category_layers"))
        self.assertEqual((payload.get("ai_insights") or {}).get("contract_version"), "huggingface.ai_insights.v1")
        self.assertEqual((payload.get("ai_layers") or {}).get("contract_version"), "huggingface.map_ai_layers.v1")
        self.assertEqual((payload.get("map_experience") or {}).get("preferred_visualization"), "interactive_globe_heatmap")
        self.assertIn("deckgl", ((payload.get("ai_layers") or {}).get("frontend_contract") or {}).get("map_engines") or [])
        self.assertEqual((payload.get("map_narrative") or {}).get("contract_version"), "operations.heatmap_narrative.v1")
        self.assertEqual(((payload.get("map_narrative") or {}).get("primary_metric") or {}).get("value"), (payload.get("summary") or {}).get("points"))
        self.assertEqual((payload.get("viewport_presets") or {}).get("contract_version"), "operations.heatmap_viewport_presets.v1")
        self.assertEqual((payload.get("viewport_presets") or {}).get("default_preset_id"), "fit_operational_bounds")
        viewport_ids = {item.get("id") for item in (payload.get("viewport_presets") or {}).get("presets") or []}
        self.assertIn("top_hotspot", viewport_ids)
        self.assertEqual((payload.get("layer_style_contract") or {}).get("contract_version"), "operations.heatmap_layer_styles.v1")
        layer_ids = {item.get("id") for item in (payload.get("layer_style_contract") or {}).get("layers") or []}
        self.assertIn("base_heatmap", layer_ids)
        self.assertIn("ai_risk_layers", layer_ids)
        self.assertIn("geocoding_queue", layer_ids)
        self.assertEqual((payload.get("hotspot_actions") or {}).get("contract_version"), "operations.heatmap_hotspot_actions.v1")
        action_ids = {item.get("id") for item in (payload.get("hotspot_actions") or {}).get("actions") or []}
        self.assertIn("inspect_hotspot_1", action_ids)
        playbook_ids = {item.get("id") for item in (payload.get("hotspot_actions") or {}).get("playbook") or []}
        self.assertIn("triage_high_density_zone", playbook_ids)
        operational_hotspots = payload.get("operational_hotspots") or []
        self.assertTrue(operational_hotspots)
        self.assertEqual((payload.get("summary") or {}).get("operational_hotspots"), len(operational_hotspots))
        self.assertIn("operational_hotspots", (payload.get("render_contract") or {}).get("premium_metadata") or [])
        first_operational_hotspot = operational_hotspots[0]
        self.assertGreater(first_operational_hotspot.get("operational_score") or 0, 0)
        self.assertEqual(first_operational_hotspot.get("rank_reason"), "sla_breached")
        self.assertGreaterEqual((first_operational_hotspot.get("signals") or {}).get("breached_sla") or 0, 1)
        self.assertGreaterEqual((first_operational_hotspot.get("signals") or {}).get("tickets") or 0, 1)
        self.assertGreaterEqual((first_operational_hotspot.get("signals") or {}).get("recent_24h") or 0, 1)
        self.assertEqual((first_operational_hotspot.get("recommended_action") or {}).get("ui_hint"), "focus_map_cell_and_filter_tickets")
        self.assertEqual((payload.get("ai_status") or {}).get("contract_version"), "operations.heatmap_ai_status.v1")
        self.assertIn((payload.get("ai_status") or {}).get("status"), {"hf_active", "local_fallback"})
        self.assertTrue((payload.get("ai_status") or {}).get("safe_to_render_without_hf_token"))
        self.assertTrue((payload.get("ai_status") or {}).get("ai_layers_ready"))
        self.assertIn("map_narrative", (payload.get("render_contract") or {}).get("premium_metadata") or [])
        self.assertEqual((payload.get("map_experience") or {}).get("viewport_contract"), "operations.heatmap_viewport_presets.v1")
        self.assertEqual((payload.get("quality") or {}).get("contract_version"), "operations.heatmap_quality.v1")
        self.assertTrue((payload.get("quality") or {}).get("can_render_heatmap"))
        self.assertIn((payload.get("quality") or {}).get("state"), {"ready", "partial"})
        self.assertEqual((payload.get("realtime") or {}).get("contract_version"), "operations.heatmap_realtime.v1")
        self.assertIn("whatsapp.message.created", (payload.get("realtime") or {}).get("socket_events") or [])
        self.assertEqual((payload.get("legend") or {}).get("mode"), "category_source_quality")
        self.assertIn("geo_layers", (payload.get("render_contract") or {}).get("premium_metadata") or [])
        self.assertIn("map_layers", (payload.get("render_contract") or {}).get("premium_metadata") or [])
        self.assertIn("source_quality", (payload.get("render_contract") or {}).get("premium_metadata") or [])
        self.assertEqual((payload.get("geo_layers") or {}).get("contract_version"), "operations.heatmap_geo_layers.v1")
        self.assertEqual((payload.get("map_layers") or {}).get("contract_version"), "operations.heatmap_map_layers.v1")
        self.assertEqual((payload.get("source_quality") or {}).get("contract_version"), "operations.heatmap_source_quality.v1")
        geo_points = (((payload.get("geo_layers") or {}).get("points") or {}).get("features") or [])
        self.assertEqual(len(geo_points), (payload.get("summary") or {}).get("points"))
        self.assertEqual(((payload.get("map_layers") or {}).get("telemetry") or {}).get("event_endpoint"), "/api/analytics/event")
        self.assertEqual(
            (((payload.get("source_quality") or {}).get("sources") or {}).get("ticket") or {}).get("points"),
            (payload.get("summary") or {}).get("ticket_points"),
        )
        self.assertEqual((payload.get("demographics") or {}).get("source"), "real_metadata_only")
        self.assertGreaterEqual((payload.get("summary") or {}).get("points_with_gender"), 3)
        self.assertGreaterEqual((payload.get("summary") or {}).get("points_with_age"), 3)
        render_filters = set((payload.get("render_contract") or {}).get("segment_filters") or [])
        self.assertIn("estado", render_filters)
        self.assertIn("zona", render_filters)
        self.assertIn("sla_state", render_filters)
        self.assertIn("assignee_id", render_filters)

        ticket_point = next(
            point for point in payload.get("points") or []
            if point.get("id") == f"tenant_ticket:{self.ticket.id}"
        )
        self.assertEqual(ticket_point.get("sla_state"), "breached")
        self.assertTrue(ticket_point.get("overdue"))
        self.assertEqual(ticket_point.get("zone"), "centro")
        self.assertEqual(ticket_point.get("assignee_id"), self.employee.id)
        self.assertEqual(ticket_point.get("source_model"), "TenantTicket")
        self.assertEqual(ticket_point.get("ticket_id"), self.ticket.id)
        ticket_actions = {item.get("id"): item for item in ticket_point.get("actions") or []}
        self.assertEqual(ticket_actions.get("open_record", {}).get("endpoint"), f"/api/v2/tickets/{self.ticket.id}")
        self.assertEqual(ticket_actions.get("open_record", {}).get("frontend_path"), ticket_actions.get("open_record", {}).get("href"))
        self.assertIn(
            f"/perfil?tab=tickets&source_model=TenantTicket&ticket_id={self.ticket.id}",
            ticket_actions.get("open_record", {}).get("href") or "",
        )
        self.assertEqual(ticket_actions.get("open_record", {}).get("source_model"), "TenantTicket")
        self.assertEqual(ticket_actions.get("open_record", {}).get("ticket_id"), self.ticket.id)
        self.assertEqual(ticket_actions.get("update_location", {}).get("method"), "PATCH")
        self.assertEqual(ticket_actions.get("update_location", {}).get("endpoint"), f"/api/v2/tickets/{self.ticket.id}")
        self.assertIn(
            f"/perfil?tab=tickets&source_model=TenantTicket&ticket_id={self.ticket.id}",
            ticket_actions.get("update_location", {}).get("href") or "",
        )
        self.assertIn("focus=open_geocoding_queue", ticket_actions.get("update_location", {}).get("href") or "")

        categories = {item.get("key") for item in (payload.get("segments") or {}).get("category") or []}
        genders = {item.get("key") for item in (payload.get("segments") or {}).get("gender") or []}
        age_ranges = {item.get("key") for item in (payload.get("segments") or {}).get("age_range") or []}
        statuses = {item.get("key") for item in (payload.get("segments") or {}).get("status") or []}
        zones = {item.get("key") for item in (payload.get("segments") or {}).get("zone") or []}
        sla_states = {item.get("key") for item in (payload.get("segments") or {}).get("sla_state") or []}
        self.assertIn("reclamos", categories)
        self.assertIn("arbolado", categories)
        self.assertIn("votacion_plaza", categories)
        self.assertIn("consulta", categories)
        self.assertIn("nuevo", statuses)
        self.assertIn("centro", zones)
        self.assertIn("breached", sla_states)
        self.assertIn("femenino", genders)
        self.assertIn("masculino", genders)
        self.assertIn("no_binario", genders)
        self.assertIn("18_24", age_ranges)
        self.assertIn("25_34", age_ranges)
        self.assertIn("45_59", age_ranges)
        self.assertIn("60_plus", age_ranges)

    def test_ticket_map_actions_preserve_opaque_identity_and_fail_closed(self):
        from urllib.parse import parse_qs, urlsplit

        from services.operational_intelligence import _ticket_action_contract

        opaque_ticket_id = "0007:A/B?#"
        record = {
            "source": "tenant_ticket",
            "source_model": "TenantTicket",
            "id": opaque_ticket_id,
            "category": "luminarias",
            "channel": "whatsapp",
            "status": "nuevo",
        }

        actions = {item.get("id"): item for item in _ticket_action_contract(record)}
        open_action = actions.get("open_record") or {}
        parsed_href = urlsplit(open_action.get("href") or "")
        parsed_query = parse_qs(parsed_href.query, keep_blank_values=True)

        self.assertEqual(parsed_href.path, "/perfil")
        self.assertEqual(parsed_query.get("tab"), ["tickets"])
        self.assertEqual(parsed_query.get("source_model"), ["TenantTicket"])
        self.assertEqual(parsed_query.get("ticket_id"), [opaque_ticket_id])
        self.assertEqual(open_action.get("ticket_id"), opaque_ticket_id)
        self.assertEqual(open_action.get("source_model"), "TenantTicket")
        self.assertEqual(open_action.get("endpoint"), "/api/v2/tickets/0007%3AA%2FB%3F%23")

        invalid_records = [
            {**record, "source_model": None},
            {**record, "source_model": "MunicipioTicket"},
            {**record, "id": None},
            {**record, "id": ""},
            {**record, "id": " 0007 "},
            {**record, "id": True},
            {**record, "id": 7.0},
            {key: value for key, value in record.items() if key != "source"},
        ]
        for invalid_record in invalid_records:
            with self.subTest(invalid_record=invalid_record):
                self.assertEqual(_ticket_action_contract(invalid_record), [])

    def test_operations_heatmap_employee_is_category_scoped_and_k_aggregated(self):
        allowed_lat = -33.112345
        allowed_lng = -68.498765
        restricted_centroids = {
            (-33.122, -68.512),
            (-33.132, -68.522),
            (-33.142, -68.532),
            (-33.152, -68.542),
        }

        for index in range(5):
            db.session.add(
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="reclamos",
                    descripcion=f"Reclamo permitido {index}",
                    estado="nuevo",
                    origen="web",
                    latitud=allowed_lat,
                    longitud=allowed_lng,
                    datos_extra={
                        "title": f"Permitido {index}",
                        "address": f"Direccion permitida exacta {index}",
                    },
                )
            )
            db.session.add(
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="secreto_tenant",
                    descripcion=f"tenant restricted secret {index}",
                    estado="nuevo",
                    origen="web",
                    latitud=-33.122345,
                    longitud=-68.511765,
                    datos_extra={"address": f"Tenant restringido {index}"},
                )
            )
            db.session.add(
                MunicipioTicket(
                    municipio_id=self.admin.id,
                    tenant_id=self.tenant.id,
                    pregunta=f"municipio restricted secret {index}",
                    asunto=f"Municipio restringido {index}",
                    categoria="secreto_municipio",
                    estado="nuevo",
                    direccion=f"Municipio restringido {index}",
                    latitud=-33.132345,
                    longitud=-68.521765,
                    fecha=datetime.now(timezone.utc),
                )
            )
            db.session.add(
                PymeTicket(
                    tenant_id=self.tenant.id,
                    pregunta=f"pyme restricted secret {index}",
                    asunto=f"Pyme restringido {index}",
                    categoria="secreto_pyme",
                    estado="nuevo",
                    nro_ticket=910000 + index,
                    direccion=f"Pyme restringido {index}",
                    latitud=-33.142345,
                    longitud=-68.531765,
                    fecha=datetime.now(timezone.utc),
                )
            )
            db.session.add(
                AnalyticsEventV2(
                    tenant_id=self.tenant.id,
                    tenant_type="municipio",
                    channel="web",
                    event_name=f"non_ticket_restricted_{index}",
                    metadata_payload={"categoria": "fuente_sin_scope"},
                    lat=-33.152345,
                    lng=-68.541765,
                    ts=datetime.now(timezone.utc),
                )
            )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0",
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        privacy = payload.get("privacy") or {}
        self.assertEqual(privacy.get("mode"), "employee_aggregated")
        self.assertEqual(privacy.get("k_min"), 5)
        self.assertEqual(privacy.get("coordinate_precision_decimals"), 3)
        self.assertIsInstance(privacy.get("suppressed"), dict)
        self.assertGreaterEqual((privacy.get("suppressed") or {}).get("low_cardinality_cells") or 0, 1)
        self.assertGreaterEqual((privacy.get("suppressed") or {}).get("cells") or 0, 1)
        self.assertGreaterEqual((privacy.get("suppressed") or {}).get("records") or 0, 1)
        self.assertGreaterEqual((payload.get("summary") or {}).get("suppressed_records") or 0, 1)
        self.assertEqual(privacy.get("category_scope"), "scoped")
        self.assertNotIn("points", payload)
        self.assertNotIn("category_layers", payload)
        self.assertNotIn("geocoding", payload)
        self.assertNotIn("territorial_facets", payload)
        self.assertNotIn("actions", json.dumps(payload))

        def assert_no_sensitive_keys(value):
            if isinstance(value, dict):
                self.assertNotIn("id", value)
                self.assertNotIn("address", value)
                self.assertNotIn("actions", value)
                for nested in value.values():
                    assert_no_sensitive_keys(nested)
            elif isinstance(value, list):
                for nested in value:
                    assert_no_sensitive_keys(nested)

        assert_no_sensitive_keys(payload)

        cells = payload.get("cells") or []
        self.assertEqual(len(cells), 1)
        cell = cells[0]
        self.assertEqual((cell.get("lat"), cell.get("lng")), (-33.112, -68.499))
        self.assertEqual(cell.get("count"), 5)
        self.assertGreaterEqual(cell.get("count"), privacy.get("k_min"))
        self.assertNotIn((cell.get("lat"), cell.get("lng")), restricted_centroids)
        self.assertNotIn("id", cell)
        self.assertNotIn("address", cell)

        features = (((payload.get("geo_layers") or {}).get("cells") or {}).get("features") or [])
        self.assertEqual(len(features), 1)
        self.assertEqual((features[0].get("geometry") or {}).get("coordinates"), [-68.499, -33.112])
        self.assertEqual((features[0].get("properties") or {}).get("count"), 5)
        self.assertNotIn("id", features[0].get("properties") or {})

        serialized = json.dumps(payload)
        for forbidden in (
            "tenant restricted secret",
            "municipio restricted secret",
            "pyme restricted secret",
            "non_ticket_restricted",
            "fuente_sin_scope",
            "Direccion permitida exacta",
            "Tenant restringido",
            "Municipio restringido",
            "Pyme restringido",
            f"tenant_ticket:{self.ticket.id}",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_operations_heatmap_preserves_id_only_category_scope_at_second_boundary(self):
        category = CategoriaTicket(
            tenant_id=self.tenant.id,
            nombre="categoria_por_id",
            tipo="ticket",
        )
        db.session.add(category)
        db.session.flush()
        self.employee.categorias_ticket.append(category)
        allowed_lat = -33.132345
        allowed_lng = -68.518765
        for index in range(5):
            db.session.add(
                MunicipioTicket(
                    municipio_id=self.admin.id,
                    tenant_id=self.tenant.id,
                    pregunta=f"Permitido por id {index}",
                    asunto=f"Permitido por id {index}",
                    categoria="etiqueta_desincronizada",
                    categoria_id=category.id,
                    estado="nuevo",
                    latitud=allowed_lat,
                    longitud=allowed_lng,
                    fecha=datetime.now(timezone.utc),
                )
            )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0",
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "employee_aggregated")
        cell = next(
            item
            for item in payload.get("cells") or []
            if (item.get("lat"), item.get("lng")) == (-33.132, -68.519)
        )
        self.assertEqual(cell.get("count"), 5)

    def test_operations_heatmap_employee_scope_survives_exact_category_alias(self):
        alias_employee = User(
            name="Operador Alumbrado",
            email="operador-alumbrado@test.com",
            password_hash="hash",
            rol="empleado",
            tenant_id=self.tenant.id,
            tenant_slug=self.tenant.slug,
            es_empleado=True,
            accesibilidad={
                "employee_scope": {"categorias": ["alumbrado publico"]}
            },
        )
        db.session.add(alias_employee)
        allowed_lat = -33.102345
        allowed_lng = -68.488765
        for index in range(5):
            db.session.add(
                TenantTicket(
                    tenant_id=self.tenant.id,
                    user_id=self.admin.id,
                    categoria="Alumbrado Publico",
                    descripcion=f"Alumbrado permitido {index}",
                    estado="nuevo",
                    origen="whatsapp",
                    latitud=allowed_lat,
                    longitud=allowed_lng,
                )
            )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&categoria=luminarias",
            headers=self._auth_for(alias_employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "employee_aggregated")
        cell = next(
            item
            for item in payload.get("cells") or []
            if (item.get("lat"), item.get("lng")) == (-33.102, -68.489)
        )
        self.assertEqual(cell.get("count"), 5)
        self.assertNotIn("raw_category", json.dumps(payload))
        self.assertNotIn("Alumbrado Publico", json.dumps(payload))

    def test_operations_heatmap_employee_empty_scope_fails_closed_before_aggregation(self):
        empty_scope_employee = User(
            name="Operador sin categorias",
            email="operador-sin-categorias@test.com",
            password_hash="hash",
            rol="empleado",
            tenant_id=self.tenant.id,
            tenant_slug=self.tenant.slug,
            es_empleado=True,
            accesibilidad={"employee_scope": {"categorias": []}},
        )
        db.session.add(empty_scope_employee)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            headers=self._auth_for(empty_scope_employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        privacy = payload.get("privacy") or {}
        self.assertEqual(privacy.get("mode"), "employee_aggregated")
        self.assertEqual(privacy.get("category_scope"), "empty_fail_closed")
        self.assertEqual(payload.get("cells"), [])
        self.assertEqual((((payload.get("geo_layers") or {}).get("cells") or {}).get("features")), [])
        self.assertFalse((payload.get("render_contract") or {}).get("can_render_heatmap"))
        self.assertEqual(
            (payload.get("render_contract") or {}).get("empty_reason"),
            "employee_category_scope_empty",
        )
        self.assertNotIn("points", payload)
        self.assertNotIn("geocoding", payload)
        self.assertNotIn("category_layers", payload)

    def test_operations_heatmap_superadmin_requires_explicit_tenant_and_keeps_exact_mode(self):
        super_admin = User(
            name="Platform GIS",
            email="guillen.marce@gmail.com",
            rol="super_admin",
            accesibilidad={
                "auth": {
                    "provider": "clerk",
                    "session_version": 1,
                    "clerk": {"user_id": "user_operational_gis_superadmin"},
                }
            },
        )
        super_admin.set_password("123456")
        db.session.add(super_admin)
        db.session.commit()

        missing_tenant = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            headers=self._auth_for(super_admin),
        )
        self.assertEqual(missing_tenant.status_code, 400)
        self.assertEqual(missing_tenant.get_json().get("reason_code"), "missing_tenant")

        explicit_tenant = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0",
            headers=self._auth_for(super_admin, tenant_slug=self.tenant.slug),
        )
        self.assertEqual(explicit_tenant.status_code, 200)
        payload = explicit_tenant.get_json()
        self.assertEqual((payload.get("privacy") or {}).get("mode"), "privileged_exact")
        self.assertTrue(payload.get("points"))
        self.assertTrue(any(point.get("id") for point in payload.get("points") or []))

    def test_operations_heatmap_supports_limit_and_bbox(self):
        limited_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&limit=2",
            headers=self._auth(),
        )
        self.assertEqual(limited_response.status_code, 200)
        limited_payload = limited_response.get_json()
        self.assertEqual((limited_payload.get("quality") or {}).get("max_points"), 2)
        self.assertLessEqual((limited_payload.get("summary") or {}).get("points"), 2)
        self.assertEqual(
            len((((limited_payload.get("geo_layers") or {}).get("points") or {}).get("features") or [])),
            (limited_payload.get("summary") or {}).get("points"),
        )

        bbox_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&bbox=-68.49005,-33.13605,-68.48995,-33.13595",
            headers=self._auth(),
        )
        self.assertEqual(bbox_response.status_code, 200)
        bbox_payload = bbox_response.get_json()
        self.assertTrue((bbox_payload.get("spatial_filter") or {}).get("applied"))
        self.assertEqual((bbox_payload.get("summary") or {}).get("points"), 1)
        point = (bbox_payload.get("points") or [])[0]
        self.assertEqual(point.get("id"), f"tenant_ticket:{self.ticket.id}")

    def test_operations_heatmap_can_skip_synchronous_ai_for_operational_load(self):
        response = self.client.get("/api/v2/analytics/operations/heatmap?include_ai=0", headers=self._auth())

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.heatmap.v1")
        self.assertEqual((payload.get("ai_insights") or {}).get("mode"), "deterministic_lightweight_dashboard")
        self.assertEqual(
            ((payload.get("ai_insights") or {}).get("hf_status") or {}).get("fallback_reason"),
            "lightweight_dashboard_mode",
        )
        self.assertEqual((payload.get("ai_status") or {}).get("status"), "local_fallback")
        self.assertTrue((payload.get("ai_status") or {}).get("safe_to_render_without_hf_token"))
        self.assertTrue((payload.get("ai_layers") or {}).get("layers"))

    def test_operations_heatmap_filters_by_demographics(self):
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?genero=femenino&edad=22",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("points"), 1)
        self.assertTrue((payload.get("summary") or {}).get("filtered"))
        self.assertEqual((payload.get("applied_filters") or {}).get("gender"), ["femenino"])
        self.assertEqual((payload.get("applied_filters") or {}).get("age_range"), ["18_24"])
        point = (payload.get("points") or [])[0]
        self.assertEqual(point.get("category"), "consulta")
        self.assertEqual(point.get("gender"), "femenino")
        self.assertEqual(point.get("age_range"), "18_24")
        self.assertNotIn("age", point)

    def test_operations_heatmap_filters_by_category_and_source_alias(self):
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?categoria=reclamos&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("points"), 1)
        point = (payload.get("points") or [])[0]
        self.assertEqual(point.get("category"), "reclamos")
        self.assertEqual(point.get("source"), "ticket")
        self.assertEqual((payload.get("applied_filters") or {}).get("category"), ["reclamos"])
        self.assertEqual((payload.get("applied_filters") or {}).get("source"), ["tickets"])

        operational_response = self.client.get(
            f"/api/v2/analytics/operations/heatmap?source=tickets&estado=nuevo&zona=centro&sla=breached&assignee_id={self.employee.id}",
            headers=self._auth(),
        )
        self.assertEqual(operational_response.status_code, 200)
        operational_payload = operational_response.get_json()
        self.assertEqual((operational_payload.get("summary") or {}).get("points"), 1)
        operational_point = (operational_payload.get("points") or [])[0]
        self.assertEqual(operational_point.get("id"), f"tenant_ticket:{self.ticket.id}")
        self.assertEqual((operational_payload.get("applied_filters") or {}).get("status"), ["nuevo"])
        self.assertEqual((operational_payload.get("applied_filters") or {}).get("zone"), ["centro"])
        self.assertEqual((operational_payload.get("applied_filters") or {}).get("sla_state"), ["breached"])
        self.assertEqual((operational_payload.get("applied_filters") or {}).get("assignee_id"), [str(self.employee.id)])

    def test_municipal_catalog_category_is_batched_and_shared_by_heatmap_and_dashboard(self):
        from services.operational_intelligence import _collect_ticket_records

        category = CategoriaTicket(tenant_id=self.tenant.id, nombre="Obras Públicas")
        db.session.add(category)
        db.session.flush()
        now = datetime.now(timezone.utc)
        tickets = [
            MunicipioTicket(
                tenant_id=self.tenant.id,
                municipio_id=self.admin.id,
                pregunta=f"Caso catálogo {index}",
                categoria="Etiqueta anterior",
                categoria_id=category.id,
                estado="nuevo",
                latitud=-33.136,
                longitud=-68.49,
                fecha=now,
            )
            for index in range(2)
        ]
        db.session.add_all(tickets)
        db.session.commit()
        category_queries = []

        def capture_category_query(_connection, _cursor, statement, _parameters, _context, _executemany):
            if "FROM categorias_ticket" in statement:
                category_queries.append(statement)

        event.listen(db.engine, "before_cursor_execute", capture_category_query)
        try:
            records = _collect_ticket_records(self.tenant, now - timedelta(days=1), now + timedelta(days=1))
        finally:
            event.remove(db.engine, "before_cursor_execute", capture_category_query)
        catalog_records = [record for record in records if record.get("id") in {ticket.id for ticket in tickets} and record.get("source_model") == "MunicipioTicket"]
        self.assertEqual(len(category_queries), 1)
        self.assertEqual(len(catalog_records), 2)
        self.assertTrue(all(record["category"] == "obras públicas" for record in catalog_records))
        self.assertTrue(all(record["raw_category"] == "Etiqueta anterior" for record in catalog_records))

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            query_string={"include_ai": "0", "source": "tickets", "categoria": "Obras Públicas"},
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(len(payload["points"]), 2)
        self.assertEqual(payload["points"][0]["category"], "obras públicas")
        self.assertEqual(payload["points"][0]["raw_category"], "Etiqueta anterior")
        authority = payload["points"][0]["category_authority"]
        self.assertTrue(authority["verified"])
        self.assertTrue(authority["conflict"])
        self.assertEqual(authority["source"], "tenant_category_catalog")
        from routes.ticket import serialize_ticket_to_json
        crm_ticket = serialize_ticket_to_json(tickets[0], "municipio", compact=True)
        self.assertEqual(crm_ticket["categoria"], "Obras Públicas")
        self.assertEqual(crm_ticket["category_authority"], authority)

        dashboard = self.client.get("/api/v2/analytics/operations/dashboard", headers=self._auth()).get_json()
        categories = {item["key"]: item["count"] for item in dashboard["tickets"]["by_category"]}
        self.assertEqual(categories.get("obras públicas"), 2)
        self.assertNotIn("etiqueta anterior", categories)
        self.assertTrue(all(db.session.get(MunicipioTicket, ticket.id).categoria == "Etiqueta anterior" for ticket in tickets))

    def test_municipal_heatmap_does_not_resolve_a_foreign_tenant_category_id(self):
        foreign_owner = User(name="Otro titular", email="foreign-catalog@test.com", rol="admin", password_hash="hash")
        db.session.add(foreign_owner)
        db.session.flush()
        foreign_tenant = TenantProfile(slug="foreign-catalog", nombre="Otro catálogo", tipo="pyme", pyme_id=foreign_owner.id)
        db.session.add(foreign_tenant)
        db.session.flush()
        foreign_category = CategoriaTicket(tenant_id=foreign_tenant.id, nombre="Categoria extranjera reservada")
        db.session.add(foreign_category)
        db.session.flush()
        ticket = MunicipioTicket(
            tenant_id=self.tenant.id,
            municipio_id=self.admin.id,
            pregunta="Referencia de categoría no válida",
            categoria="Persistida local",
            categoria_id=foreign_category.id,
            estado="nuevo",
            latitud=-33.136,
            longitud=-68.49,
            fecha=datetime.now(timezone.utc),
        )
        db.session.add(ticket)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            query_string={"include_ai": "0", "source": "tickets", "categoria": "Persistida local"},
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(len(payload["points"]), 1)
        self.assertEqual(payload["points"][0]["category"], "persistida local")
        self.assertFalse(payload["points"][0]["category_authority"]["verified"])
        self.assertEqual(payload["points"][0]["category_authority"]["reason_code"], "category_not_found_in_tenant_catalog")
        self.assertNotIn("Categoria extranjera reservada", json.dumps(payload, ensure_ascii=False))

    def test_employee_catalog_filter_keeps_persisted_category_authorization_and_k_privacy(self):
        category = CategoriaTicket(tenant_id=self.tenant.id, nombre="Obras renovadas")
        db.session.add(category)
        db.session.flush()
        # Name-only authorization must remain tied to the persisted category.
        self.employee.accesibilidad = {"employee_scope": {"categorias": ["Obras anteriores"]}}
        tickets = [
            MunicipioTicket(
                tenant_id=self.tenant.id,
                municipio_id=self.admin.id,
                pregunta=f"Caso autorizado {index}",
                categoria="Obras anteriores",
                categoria_id=category.id,
                estado="nuevo",
                latitud=-33.136,
                longitud=-68.49,
                fecha=datetime.now(timezone.utc),
            )
            for index in range(5)
        ]
        db.session.add_all(tickets)
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            query_string={"include_ai": "0", "categoria": "Obras renovadas"},
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload["privacy"]["mode"], "employee_aggregated")
        self.assertEqual(payload["summary"]["aggregated_observations"], 5)
        self.assertEqual(payload["cells"][0]["count"], 5)
        for private_key in ("category_authority", "raw_category", "category_provenance", "ticket_id"):
            self.assertNotIn(private_key, json.dumps(payload))

    def test_heatmap_distinguishes_outside_coordinates_from_missing_coordinates(self):
        for lat, lng in ((-34.9, -60.0), (None, None)):
            db.session.add(TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="diagnostico_ubicacion",
                descripcion="Caso de diagnóstico territorial",
                estado="nuevo",
                origen="web",
                latitud=lat,
                longitud=lng,
            ))
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&source=tickets&categoria=diagnostico_ubicacion",
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload["points"], [])
        self.assertEqual(payload["quality"]["reason_code"], "coordinates_outside_jurisdiction")
        self.assertEqual(payload["render_contract"]["empty_reason"], "coordinates_outside_jurisdiction")
        self.assertEqual(payload["quality"]["ticket_records_with_persisted_coordinates"], 1)
        self.assertEqual(payload["quality"]["ticket_records_without_coordinates"], 1)
        self.assertEqual(payload["quality"]["ticket_records_without_validated_coordinates"], 2)
        self.assertEqual(payload["quality"]["ticket_records_outside_jurisdiction"], 1)
        self.assertIn("fuera de la jurisdicción", payload["map_narrative"]["headline"])

        db.session.add(TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="diagnostico_ubicacion",
            descripcion="Dirección pendiente",
            estado="nuevo",
            origen="web",
            datos_extra={"address": "Av. San Martin 123, Junin"},
        ))
        db.session.commit()
        mixed_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&source=tickets&categoria=diagnostico_ubicacion",
            headers=self._auth(),
        )
        self.assertEqual(mixed_response.status_code, 200, mixed_response.get_json())
        mixed = mixed_response.get_json()
        self.assertEqual(mixed["points"], [])
        self.assertEqual(mixed["quality"]["reason_code"], "addresses_need_geocoding")
        self.assertEqual(mixed["render_contract"]["empty_reason"], "addresses_need_geocoding")
        self.assertEqual(mixed["quality"]["ticket_records_outside_jurisdiction"], 1)
        self.assertEqual(mixed["quality"]["ticket_records_without_coordinates"], 2)
        self.assertEqual(mixed["quality"]["pending_geocode"], 1)
        self.assertIn("fuera de la jurisdicción", mixed["map_narrative"]["body"])

    def test_dashboard_heatmap_publishes_period_population_and_aggregate_diagnosis(self):
        response = self.client.get("/api/v2/analytics/operations/dashboard", headers=self._auth())
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        heatmap = payload["maps"]["heatmap"]
        self.assertEqual(heatmap["period"], payload["period"])
        self.assertEqual(heatmap["population"]["ticket_membership"], "created_in_period")
        self.assertFalse(heatmap["population"]["current_open_queue"])
        self.assertEqual(heatmap["quality"]["total_ticket_records"], payload["tickets"]["summary"]["total"])
        self.assertEqual(heatmap["quality"]["coverage_numerator"], "tickets_with_validated_coordinates")
        self.assertEqual(heatmap["quality"]["coverage_denominator"], "tickets_created_in_period_after_filters")
        self.assertTrue(heatmap["jurisdiction"]["containment_verified"])
        self.assertNotIn("candidates", heatmap["geocoding"])

        employee_response = self.client.get(
            "/api/v2/analytics/operations/dashboard",
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )
        self.assertEqual(employee_response.status_code, 200, employee_response.get_json())
        employee_heatmap = employee_response.get_json()["maps"]["heatmap"]
        self.assertEqual(employee_heatmap["population"]["privacy_mode"], "employee_aggregated")
        self.assertIsNone(employee_heatmap["quality"])
        self.assertIsNone(employee_heatmap["jurisdiction"])

    def test_survey_only_map_has_unavailable_ticket_coverage_instead_of_zero_percent(self):
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?include_ai=0&source=surveys",
            headers=self._auth(),
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertGreater(payload["summary"]["survey_points"], 0)
        self.assertEqual(payload["quality"]["total_ticket_records"], 0)
        self.assertIsNone(payload["quality"]["coverage_rate"])
        self.assertIsNone(payload["quality"]["coverage_percent"])
        self.assertIsNone(payload["location_quality"]["coordinate_coverage_pct"])
        self.assertIsNone(payload["source_quality"]["sources"]["ticket"]["coordinate_coverage_pct"])
        survey_source = payload["source_quality"]["sources"]["survey"]
        self.assertIsNone(survey_source["coordinate_coverage_pct"])
        self.assertEqual(survey_source["records_scope"], "visible_geo_points_only")
        self.assertEqual(survey_source["coverage_reason_code"], "full_source_population_not_measured")
        self.assertNotIn("None%", payload["map_narrative"]["body"])

    def test_operations_heatmap_includes_legacy_municipio_owner_tickets(self):
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?categoria=arbolado&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("points"), 1)
        point = (payload.get("points") or [])[0]
        self.assertEqual(point.get("record_source"), "municipio_ticket")
        self.assertEqual(point.get("category"), "arbolado")
        self.assertEqual(point.get("gender"), "no_binario")
        self.assertEqual(point.get("age_range"), "45_59")

    def test_operations_heatmap_can_use_full_historical_range(self):
        default_response = self.client.get(
            "/api/v2/analytics/operations/heatmap?categoria=historico&source=tickets",
            headers=self._auth(),
        )
        self.assertEqual(default_response.status_code, 200)
        self.assertEqual((default_response.get_json().get("summary") or {}).get("points"), 0)

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?range=all&categoria=historico&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("points"), 1)
        point = (payload.get("points") or [])[0]
        self.assertEqual(point.get("category"), "historico")
        self.assertEqual(point.get("age_range"), "35_44")

    def test_operations_heatmap_empty_without_real_coordinates(self):
        empty_admin = User(name="empty-admin", email="empty-admin@test.com", rol="admin", tenant_slug="empty-tenant")
        empty_admin.set_password("secret123")
        db.session.add(empty_admin)
        db.session.flush()
        empty_tenant = TenantProfile(slug="empty-tenant", nombre="Empty Tenant", tipo="municipio", municipio_id=empty_admin.id, plan="full")
        db.session.add(empty_tenant)
        db.session.flush()
        empty_admin.tenant_id = empty_tenant.id
        db.session.add(
            TenantTicket(
                tenant_id=empty_tenant.id,
                user_id=empty_admin.id,
                categoria="reclamos",
                descripcion="Reclamo sin coordenadas",
                estado="nuevo",
                origen="web",
                datos_extra={"title": "Sin geo", "priority": "high", "channel": "web"},
            )
        )
        db.session.commit()

        token = issue_token(
            {
                "user_id": empty_admin.id,
                "rol": empty_admin.rol,
                "tenant_slug": empty_admin.tenant_slug,
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
        )
        response = self.client.get(
            "/api/v2/analytics/operations/heatmap",
            headers={"Authorization": f"Bearer {token}", "X-Tenant-Slug": empty_tenant.slug},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.heatmap.v1")
        self.assertEqual((payload.get("summary") or {}).get("points"), 0)
        self.assertEqual(payload.get("points"), [])
        self.assertEqual(payload.get("cells"), [])
        self.assertEqual(payload.get("hotspots"), [])
        self.assertEqual(payload.get("operational_hotspots"), [])
        self.assertEqual((payload.get("summary") or {}).get("operational_hotspots"), 0)
        self.assertFalse((payload.get("render_contract") or {}).get("can_render_heatmap"))
        self.assertEqual((payload.get("render_contract") or {}).get("state"), "empty")
        self.assertEqual((payload.get("quality") or {}).get("state"), "blocked")
        self.assertEqual((payload.get("quality") or {}).get("reason_code"), "missing_coordinates")
        self.assertEqual((payload.get("quality") or {}).get("visible_points"), 0)
        self.assertEqual((payload.get("map_narrative") or {}).get("state"), "blocked")
        self.assertEqual((payload.get("viewport_presets") or {}).get("default_preset_id"), "tenant_region_empty")
        self.assertEqual((payload.get("ai_status") or {}).get("contract_version"), "operations.heatmap_ai_status.v1")

    def test_operations_heatmap_queue_navigation_stays_disabled_when_there_are_no_pending_addresses(self):
        response = self.client.get("/api/v2/analytics/operations/heatmap", headers=self._auth())
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        action = next(item for item in payload["geocoding"]["guidance"]["recommended_actions"]
            if item["id"] == "open_geocoding_queue")
        self.assertFalse(action["enabled"])
        self.assertFalse(action["writes_enabled"])
        self.assertEqual(action["tenant_slug"], self.tenant.slug)
        self.assertNotIn("open_geocoding_queue", {item["id"] for item in payload["hotspot_actions"]["actions"]})

    def test_operations_heatmap_surfaces_addresses_pending_geocode(self):
        db.session.add(
            TenantTicket(
                tenant_id=self.tenant.id,
                user_id=self.admin.id,
                categoria="limpieza",
                descripcion="Residuo voluminoso informado con direccion pero sin GPS",
                estado="cerrado",
                origen="web",
                latitud=None,
                longitud=None,
                datos_extra={
                    "title": "Residuo en vereda",
                    "address": "Av. San Martin 123, Junin",
                    "zone": "centro",
                    "channel": "web",
                    "genero": "femenino",
                    "edad": 31,
                },
            )
        )
        db.session.commit()

        response = self.client.get(
            "/api/v2/analytics/operations/heatmap?categoria=limpieza&zona=centro&source=tickets",
            headers=self._auth(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual((payload.get("summary") or {}).get("points"), 0)
        self.assertEqual((payload.get("summary") or {}).get("pending_geocode"), 1)
        self.assertEqual((payload.get("geocoding") or {}).get("candidate_count"), 1)
        candidate = ((payload.get("geocoding") or {}).get("candidates") or [])[0]
        self.assertEqual(candidate.get("address"), "Av. San Martin 123, Junin")
        self.assertEqual(candidate.get("reason_code"), "address_without_coordinates")
        queue_identity = candidate.get("queue_identity") or {}
        self.assertEqual(queue_identity.get("contract_version"), "operations.territorial_geocoding.v1")
        self.assertEqual(queue_identity.get("tenant_id"), self.tenant.id)
        self.assertEqual(queue_identity.get("record_source"), "tenant_ticket")
        self.assertNotIn("address", queue_identity)
        self.assertEqual(len(queue_identity.get("address_digest") or ""), 64)
        processing = candidate.get("processing_contract") or {}
        self.assertEqual(processing.get("default_mode"), "dry_run")
        self.assertFalse(processing.get("provider_execution_enabled"))
        self.assertFalse(processing.get("writes_enabled"))
        execution = (payload.get("geocoding") or {}).get("execution") or {}
        self.assertEqual(execution.get("service_contract"), "operations.territorial_geocoding.v1")
        self.assertEqual(execution.get("audit_storage"), "territorial_geocoding_job+attempt")
        facets = payload.get("territorial_facets") or {}
        self.assertEqual((facets.get("summary") or {}).get("pending_geocode_records"), 1)
        self.assertEqual((facets.get("categories") or [])[0].get("key"), "limpieza")
        self.assertEqual((facets.get("addresses") or [])[0].get("label"), "Av. San Martin 123, Junin")
        self.assertEqual((facets.get("explicit_zones") or [])[0]["key"], "centro")
        self.assertEqual((facets.get("truth_boundary") or {}).get("zones"), "explicit_persisted_fields_only")
        self.assertEqual(candidate.get("source_model"), "TenantTicket")
        self.assertEqual(candidate.get("ticket_id"), candidate.get("record_id"))
        candidate_actions = {item.get("id"): item for item in candidate.get("actions") or []}
        self.assertEqual(candidate_actions.get("open_record", {}).get("endpoint"), f"/api/v2/tickets/{candidate.get('record_id')}")
        self.assertEqual(candidate_actions.get("open_record", {}).get("frontend_path"), candidate_actions.get("open_record", {}).get("href"))
        self.assertIn(
            f"/perfil?tab=tickets&source_model=TenantTicket&ticket_id={candidate.get('record_id')}",
            candidate_actions.get("open_record", {}).get("href") or "",
        )
        self.assertEqual(candidate_actions.get("update_location", {}).get("method"), "PATCH")
        self.assertEqual(candidate_actions.get("update_location", {}).get("endpoint"), f"/api/v2/tickets/{candidate.get('record_id')}")
        self.assertIn("focus=open_geocoding_queue", candidate_actions.get("update_location", {}).get("href") or "")
        self.assertTrue(candidate_actions.get("update_location", {}).get("writes_enabled"))
        self.assertIn("location.lat", candidate_actions.get("update_location", {}).get("requires") or [])
        self.assertTrue((payload.get("render_contract") or {}).get("address_geocoding"))
        self.assertEqual((payload.get("quality") or {}).get("state"), "pending_geocode")
        self.assertEqual((payload.get("quality") or {}).get("pending_geocode"), 1)
        self.assertEqual(((payload.get("geocoding") or {}).get("guidance") or {}).get("contract_version"), "operations.heatmap_geocoding_guidance.v1")
        self.assertEqual(((payload.get("geocoding") or {}).get("guidance") or {}).get("state"), "pending")
        self.assertEqual(((payload.get("geocoding") or {}).get("guidance") or {}).get("backend_external_calls"), "none")
        self.assertEqual(((payload.get("geocoding") or {}).get("recommended_action") or {}).get("method"), "dynamic")
        self.assertIn("candidates[]", ((payload.get("geocoding") or {}).get("recommended_action") or {}).get("endpoint_template") or "")
        guidance_action = {
            item.get("id"): item
            for item in ((payload.get("geocoding") or {}).get("guidance") or {}).get("recommended_actions") or []
        }.get("open_geocoding_queue") or {}
        self.assertIn("/perfil?tab=tickets", guidance_action.get("href") or "")
        self.assertEqual(guidance_action.get("frontend_path"), guidance_action.get("href"))
        self.assertTrue(guidance_action.get("enabled"))
        self.assertFalse(guidance_action.get("writes_enabled"))
        self.assertEqual(guidance_action.get("action_type"), "open_queue")
        self.assertEqual(guidance_action.get("tenant_slug"), self.tenant.slug)
        query = parse_qs(urlsplit(guidance_action["href"]).query)
        self.assertEqual(query, {
            "tab": ["tickets"], "tenant_slug": [self.tenant.slug],
            "focus": ["open_geocoding_queue"], "categoria": ["limpieza"], "zona": ["centro"],
        })
        self.assertEqual(urlsplit(guidance_action["href"]).path, "/perfil")
        self.assertIsNone(db.session.get(TenantTicket, candidate["ticket_id"]).latitud)
        self.assertIsNone(db.session.get(TenantTicket, candidate["ticket_id"]).longitud)
        labels = payload["ui"]["labels"]
        self.assertEqual(labels["pending_geocode"], "Ubicaciones pendientes de revisión")
        self.assertEqual(labels["realtime"], "Actualización por consulta")
        self.assertIn("20 segundos", labels["realtime_poll_description"])
        self.assertIn("No indica una conexión en vivo", labels["realtime_poll_description"])
        self.assertEqual(labels["reason_address_without_coordinates"], "Dirección sin coordenadas guardadas.")
        viewport_ids = {item.get("id") for item in (payload.get("viewport_presets") or {}).get("presets") or []}
        self.assertIn("geocoding_queue", viewport_ids)
        self.assertEqual(((payload.get("map_narrative") or {}).get("empty_state") or {}).get("recommended_view"), "geocoding_queue")
        action_ids = {item.get("id") for item in (payload.get("hotspot_actions") or {}).get("actions") or []}
        self.assertIn("open_geocoding_queue", action_ids)
        open_queue_action = {
            item.get("id"): item for item in (payload.get("hotspot_actions") or {}).get("actions") or []
        }.get("open_geocoding_queue") or {}
        self.assertIn("/perfil?tab=tickets", open_queue_action.get("href") or "")
        self.assertEqual(open_queue_action.get("frontend_path"), open_queue_action.get("href"))
        self.assertEqual(open_queue_action.get("href"), guidance_action.get("href"))
        geocode_playbook = {
            item.get("id"): item
            for item in (payload.get("hotspot_actions") or {}).get("playbook") or []
        }
        self.assertTrue((geocode_playbook.get("recover_missing_geolocation") or {}).get("enabled"))
        self.assertIn(
            "use_update_location_action",
            (geocode_playbook.get("recover_missing_geolocation") or {}).get("steps") or [],
        )

    def test_operations_executive_summary_returns_ai_contract(self):
        with patch(
            "routes.v2.analytics.generate_analytics_report",
            return_value={"summary": "Hay actividad operativa real.", "opportunities": [], "threats": [], "tone": "Civic"},
        ) as mocked_report:
            response = self.client.get(
                "/api/v2/analytics/operations/executive-summary",
                headers=self._auth(),
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.executive_summary.v1")
        self.assertEqual((payload.get("ai") or {}).get("summary"), "Hay actividad operativa real.")
        self.assertEqual((payload.get("model_policy") or {}).get("contract_version"), "llm.task_policy.v1")
        self.assertEqual((payload.get("model_policy") or {}).get("task_type"), "analytics")
        self.assertTrue((payload.get("model_policy") or {}).get("backoffice_optimized"))
        self.assertEqual((payload.get("frontend_contract") or {}).get("render_as"), "operations_ai_executive_summary")
        mocked_report.assert_called_once()

    def test_operations_export_pdf_returns_downloadable_dashboard_report(self):
        response = self.client.get(
            "/api/v2/analytics/operations/export.pdf",
            headers={**self._auth(), "X-Request-Id": "ops-pdf-1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertEqual(response.headers.get("X-Request-Id"), "ops-pdf-1")
        body = response.data.decode("latin-1", errors="ignore")
        self.assertIn("Reporte operativo Chatboc", body)
        self.assertIn("startxref", body)

    def test_operations_action_center_returns_prioritized_actions(self):
        response = self.client.get(
            "/api/v2/analytics/operations/action-center",
            headers={**self._auth(), "X-Request-Id": "ops-actions-1"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.action_center.v1")
        self.assertEqual(payload.get("request_id"), "ops-actions-1")
        self.assertTrue(payload.get("items"))
        self.assertTrue(any(item.get("reason_code") == "tickets_overdue" for item in payload.get("items") or []))
        self.assertEqual((payload.get("frontend_contract") or {}).get("render_as"), "action_center")

    def test_operations_ai_brief_returns_priority_contract_and_model_policy(self):
        response = self.client.get(
            "/api/v2/analytics/operations/ai-brief",
            headers={**self._auth(), "X-Request-Id": "ops-ai-brief-1"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.ai_brief.v1")
        self.assertEqual(payload.get("request_id"), "ops-ai-brief-1")
        self.assertEqual(response.headers.get("X-Request-Id"), "ops-ai-brief-1")
        self.assertEqual(payload.get("severity"), "high")
        self.assertEqual(payload.get("source_contract"), "operations.dashboard.v1")
        self.assertEqual((payload.get("tenant") or {}).get("slug"), "junin")
        self.assertTrue(payload.get("focus_items"))
        self.assertTrue(payload.get("top_action"))
        self.assertEqual((payload.get("model_policy") or {}).get("contract_version"), "llm.task_policy.v1")
        self.assertEqual((payload.get("model_policy") or {}).get("task_type"), "analytics")
        self.assertEqual((payload.get("frontend_contract") or {}).get("render_as"), "operations_ai_brief")
        signal_keys = (payload.get("signals") or {}).keys()
        self.assertIn("hf_configured", signal_keys)
        self.assertIn("hf_mode", signal_keys)

    def test_operations_ai_provider_status_returns_tenant_safe_contract(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-ops-secret",
                "GEMINI_API_KEY": "gemini-ops-secret",
                "HUGGINGFACE_API_TOKEN": "hf_ops_secret",
                "LLM_PROVIDER_ORDER": "gemini,openai",
                "HUGGINGFACE_ENABLED": "true",
                "HUGGINGFACE_ZERO_SHOT_ENABLED": "true",
            },
            clear=False,
        ):
            response = self.client.get(
                "/api/v2/analytics/operations/ai-provider-status",
                headers={**self._auth(), "X-Request-Id": "ops-ai-provider-status-1"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        serialized = json.dumps(payload)
        self.assertEqual(payload.get("contract_version"), "ai.provider_status_public.v1")
        self.assertEqual(payload.get("request_id"), "ops-ai-provider-status-1")
        self.assertEqual((payload.get("tenant") or {}).get("slug"), "junin")
        self.assertFalse(payload.get("secret_values_exposed"))
        frontend_contract = payload.get("frontend_contract") or {}
        self.assertEqual(frontend_contract.get("render_as"), "operations_ai_provider_status")
        self.assertTrue(frontend_contract.get("access_tenant_scoped"))
        self.assertEqual(frontend_contract.get("configuration_scope"), "platform_runtime")
        self.assertNotIn("tenant_scoped", frontend_contract)
        self.assertEqual((payload.get("model_policy") or {}).get("contract_version"), "llm.task_policy.v1")
        self.assertEqual((payload.get("model_policy") or {}).get("task_type"), "analytics")
        self.assertTrue(((payload.get("providers") or {}).get("gemini") or {}).get("configured"))
        self.assertTrue(((payload.get("providers") or {}).get("huggingface") or {}).get("configured"))
        self.assertFalse((payload.get("readiness") or {}).get("chat_ready"))
        self.assertFalse((payload.get("readiness") or {}).get("specialized_ai_ready"))
        self.assertNotIn("sk-ops-secret", serialized)
        self.assertNotIn("gemini-ops-secret", serialized)
        self.assertNotIn("hf_ops_secret", serialized)

    def test_operations_dashboard_cache_reuses_refresh_burst(self):
        from routes.v2 import analytics as analytics_routes

        self.app.config["ENABLE_OPERATIONS_DASHBOARD_CACHE_FOR_TESTS"] = True
        analytics_routes._clear_operations_dashboard_cache_for_tests()
        real_builder = analytics_routes.build_operational_dashboard

        try:
            with patch("routes.v2.analytics.build_operational_dashboard", wraps=real_builder) as mocked_builder:
                responses = [
                    self.client.get("/api/v2/analytics/operations/dashboard", headers=self._auth()),
                    self.client.get("/api/v2/analytics/operations/action-center", headers=self._auth()),
                    self.client.get("/api/v2/analytics/operations/ai-brief", headers=self._auth()),
                ]

            self.assertTrue(all(response.status_code == 200 for response in responses))
            self.assertEqual(mocked_builder.call_count, 1)
            self.assertEqual(responses[0].get_json().get("contract_version"), "operations.dashboard.v1")
            self.assertEqual(responses[1].get_json().get("contract_version"), "operations.action_center.v1")
            self.assertEqual(responses[2].get_json().get("contract_version"), "operations.ai_brief.v1")
        finally:
            analytics_routes._clear_operations_dashboard_cache_for_tests()
            self.app.config["ENABLE_OPERATIONS_DASHBOARD_CACHE_FOR_TESTS"] = False

    def test_operations_dashboard_cache_separates_admin_and_employee_heatmap_privacy(self):
        from routes.v2 import analytics as analytics_routes

        self.app.config["ENABLE_OPERATIONS_DASHBOARD_CACHE_FOR_TESTS"] = True
        analytics_routes._clear_operations_dashboard_cache_for_tests()

        try:
            admin_response = self.client.get(
                "/api/v2/analytics/operations/dashboard",
                headers=self._auth(),
            )
            employee_response = self.client.get(
                "/api/v2/analytics/operations/dashboard",
                headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
            )

            self.assertEqual(admin_response.status_code, 200)
            self.assertEqual(employee_response.status_code, 200)
            admin_heatmap = ((admin_response.get_json().get("maps") or {}).get("heatmap") or {})
            employee_heatmap = ((employee_response.get_json().get("maps") or {}).get("heatmap") or {})
            self.assertEqual((admin_heatmap.get("privacy") or {}).get("mode"), "privileged_exact")
            self.assertEqual((employee_heatmap.get("privacy") or {}).get("mode"), "employee_aggregated")
            self.assertEqual(employee_heatmap.get("hotspots"), [])
        finally:
            analytics_routes._clear_operations_dashboard_cache_for_tests()
            self.app.config["ENABLE_OPERATIONS_DASHBOARD_CACHE_FOR_TESTS"] = False

    def test_employee_dashboard_withholds_unbounded_sources_before_queries(self):
        sensitive_targets = (
            "services.operational_intelligence._survey_metrics",
            "services.operational_intelligence._chat_metrics",
            "services.operational_intelligence._collect_commerce_records",
            "services.operational_intelligence._commerce_metrics",
            "services.operational_intelligence._employee_metrics",
        )
        with ExitStack() as stack:
            for target in sensitive_targets:
                stack.enter_context(
                    patch(
                        target,
                        side_effect=AssertionError(
                            f"employee dashboard called unbounded source: {target}"
                        ),
                    )
                )
            response = self.client.get(
                "/api/v2/analytics/operations/dashboard",
                headers=self._auth_for(
                    self.employee,
                    tenant_slug=self.tenant.slug,
                ),
            )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        scope = payload.get("scope") or {}
        self.assertEqual(scope.get("mode"), "employee_category_limited")
        self.assertTrue(scope.get("category_scoped"))
        self.assertEqual(
            set(scope.get("unavailable_sources") or []),
            {"surveys", "chats", "commerce", "employees"},
        )
        for section_name in ("surveys", "chats", "commerce", "employees"):
            section = payload.get(section_name) or {}
            self.assertFalse(section.get("available"), section_name)
            self.assertEqual(
                section.get("reason_code"),
                "employee_category_boundary_unavailable",
                section_name,
            )
        self.assertEqual((payload.get("commerce") or {}).get("review_items"), [])
        alert_codes = {
            item.get("reason_code") for item in payload.get("alerts") or []
        }
        self.assertNotIn("whatsapp_without_team", alert_codes)
        encoded_actions = str(payload.get("next_best_actions") or []).lower()
        self.assertNotIn("encuesta", encoded_actions)
        self.assertNotIn("pedido asistido", encoded_actions)
        self.assertTrue(
            {
                item.get("reason_code")
                for item in payload.get("next_best_actions") or []
            }.issubset(
                {
                    "tickets_overdue",
                    "tickets_unassigned",
                    "heatmap_hotspot",
                    "all_clear",
                }
            )
        )

        from routes.v2.analytics import _dashboard_report_lines

        report_text = "\n".join(_dashboard_report_lines(payload))
        self.assertIn("Alcance: employee_category_limited", report_text)
        self.assertGreaterEqual(
            report_text.count("no disponible por alcance"),
            8,
        )

    def test_employee_executive_summary_excludes_unavailable_sources_from_ai(self):
        provider_payloads = []

        def _capture_provider(payload, *, tenant_type):
            provider_payloads.append((payload, tenant_type))
            return {
                "summary": "Resumen limitado al alcance autorizado.",
                "opportunities": [],
                "threats": [],
                "tone": "Scoped",
            }

        with patch(
            "routes.v2.analytics.generate_analytics_report",
            side_effect=_capture_provider,
        ):
            response = self.client.get(
                "/api/v2/analytics/operations/executive-summary",
                headers=self._auth_for(
                    self.employee,
                    tenant_slug=self.tenant.slug,
                ),
            )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(payload.get("reason_code"), "ai_scoped_summary_generated")
        self.assertEqual(
            (payload.get("scope") or {}).get("mode"),
            "employee_category_limited",
        )
        self.assertEqual(len(provider_payloads), 1)
        provider_payload, tenant_type = provider_payloads[0]
        self.assertEqual(tenant_type, "municipio")
        self.assertEqual(
            (provider_payload.get("scope") or {}).get("mode"),
            "employee_category_limited",
        )
        for section_name in ("surveys", "chats", "commerce", "employees"):
            self.assertNotIn(section_name, provider_payload)

    def test_employee_pdf_labels_unavailable_metrics_instead_of_zero(self):
        response = self.client.get(
            "/api/v2/analytics/operations/export.pdf",
            headers=self._auth_for(
                self.employee,
                tenant_slug=self.tenant.slug,
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        body = response.get_data().decode("latin-1")
        self.assertIn("Alcance: employee_category_limited", body)
        self.assertIn("no disponible por alcance", body)

    def test_operations_ai_ops_queue_disabled_by_feature_flag(self):
        with patch.object(feature_flags, "FEATURE_AI_OPS_QUEUE", False):
            response = self.client.get(
                "/api/v2/analytics/operations/ai-ops-queue",
                headers={**self._auth(), "X-Request-Id": "ops-ai-queue-disabled"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.ai_ops_queue.v1")
        self.assertFalse(payload.get("enabled"))
        self.assertEqual(payload.get("reason_code"), "feature_disabled")
        self.assertEqual(payload.get("request_id"), "ops-ai-queue-disabled")
        self.assertEqual(payload.get("items"), [])
        self.assertTrue((payload.get("advisory_policy") or {}).get("advisory_only"))
        self.assertFalse((payload.get("advisory_policy") or {}).get("mutates_operational_state"))
        self.assertEqual((payload.get("frontend_contract") or {}).get("state"), "disabled_by_feature_flag")

    def test_operations_ai_ops_queue_prioritizes_without_mutating_or_leaking_pii(self):
        before_ticket_state = self.ticket.estado
        before_order_state = self.assisted_order.estado

        with patch.object(feature_flags, "FEATURE_AI_OPS_QUEUE", True):
            response = self.client.get(
                "/api/v2/analytics/operations/ai-ops-queue?limit=10",
                headers={**self._auth(), "X-Request-Id": "ops-ai-queue-1"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.ai_ops_queue.v1")
        self.assertTrue(payload.get("enabled"))
        self.assertEqual(payload.get("agent_display_name"), "Valeria IA-Analytics")
        self.assertEqual(payload.get("request_id"), "ops-ai-queue-1")
        self.assertEqual((payload.get("tenant") or {}).get("slug"), "junin")
        self.assertEqual((payload.get("frontend_contract") or {}).get("render_as"), "ai_ops_queue")
        self.assertEqual((payload.get("model_policy") or {}).get("contract_version"), "llm.task_policy.v1")
        self.assertTrue((payload.get("summary") or {}).get("total") >= 3)
        self.assertGreaterEqual((payload.get("summary") or {}).get("high"), 1)
        self.assertTrue((payload.get("summary") or {}).get("advisory_only"))

        policy = payload.get("advisory_policy") or {}
        self.assertTrue(policy.get("advisory_only"))
        self.assertFalse(policy.get("mutates_operational_state"))
        self.assertTrue(policy.get("requires_operator_confirmation"))
        self.assertFalse(policy.get("external_ai_required"))

        items = payload.get("items") or []
        sources = {item.get("source") for item in items}
        self.assertIn("ticket", sources)
        self.assertIn("order", sources)
        self.assertIn("survey", sources)
        for item in items:
            self.assertTrue((item.get("pii") or {}).get("redacted"))
            action = item.get("recommended_action") or {}
            self.assertEqual(action.get("method"), "GET")
            self.assertTrue(action.get("endpoint"))
            self.assertTrue(action.get("href"))
            self.assertEqual(action.get("frontend_path"), action.get("href"))
            self.assertFalse(str(action.get("href")).startswith("/api/"))

        actions_by_source = {item.get("source"): item.get("recommended_action") or {} for item in items}
        self.assertIn("/tickets", actions_by_source.get("ticket", {}).get("href") or "")
        self.assertEqual(
            actions_by_source.get("order", {}).get("endpoint"),
            f"/api/admin/tenants/{self.tenant.slug}/orders/conversational:{self.assisted_order.id}",
        )
        self.assertIn("/pedidos/", actions_by_source.get("order", {}).get("href") or "")
        self.assertIn("/admin/encuestas", actions_by_source.get("survey", {}).get("href") or "")
        self.assertIn("focus=live", actions_by_source.get("survey", {}).get("href") or "")

        encoded = str(payload).lower()
        self.assertNotIn("cliente.sensible@example.com", encoded)
        self.assertNotIn("+5492610000000", encoded)
        self.assertNotIn("cliente sensible", encoded)
        self.assertNotIn("mauricio@junin.com", encoded)
        self.assertNotIn("operador@test.com", encoded)

        db.session.refresh(self.ticket)
        db.session.refresh(self.assisted_order)
        self.assertEqual(self.ticket.estado, before_ticket_state)
        self.assertEqual(self.assisted_order.estado, before_order_state)

    def test_operations_ai_ops_queue_employee_cannot_receive_out_of_scope_ticket_items(self):
        restricted = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="finanzas_restringidas",
            descripcion="Caso financiero reservado",
            estado="nuevo",
            origen="web",
            datos_extra={
                "title": "Caso financiero reservado",
                "priority": "high",
                "address": "Direccion financiera reservada",
            },
        )
        db.session.add(restricted)
        db.session.commit()

        with patch.object(feature_flags, "FEATURE_AI_OPS_QUEUE", True):
            employee_response = self.client.get(
                "/api/v2/analytics/operations/ai-ops-queue?limit=50",
                headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
            )
            admin_response = self.client.get(
                "/api/v2/analytics/operations/ai-ops-queue?limit=50",
                headers=self._auth(),
            )

        self.assertEqual(employee_response.status_code, 200)
        self.assertEqual(admin_response.status_code, 200)
        restricted_item_id = f"ticket:tenant_ticket:{restricted.id}"
        allowed_item_id = f"ticket:tenant_ticket:{self.ticket.id}"
        employee_items = employee_response.get_json().get("items") or []
        admin_items = admin_response.get_json().get("items") or []
        employee_ticket_ids = {item.get("id") for item in employee_items if item.get("source") == "ticket"}
        admin_ticket_ids = {item.get("id") for item in admin_items if item.get("source") == "ticket"}

        self.assertIn(allowed_item_id, employee_ticket_ids)
        self.assertNotIn(restricted_item_id, employee_ticket_ids)
        self.assertIn(restricted_item_id, admin_ticket_ids)
        employee_ticket_categories = {
            (item.get("signals") or {}).get("category")
            for item in employee_items
            if item.get("source") == "ticket"
        }
        self.assertEqual(employee_ticket_categories, {"reclamos"})
        self.assertNotIn("Caso financiero reservado", str(employee_response.get_json()))
        self.assertNotIn("Direccion financiera reservada", str(employee_response.get_json()))

    def test_employee_ai_ops_queue_never_queries_orders_or_surveys(self):
        with patch.object(feature_flags, "FEATURE_AI_OPS_QUEUE", True), patch(
            "services.operational_intelligence._survey_metrics",
            side_effect=AssertionError("employee queue queried surveys"),
        ), patch(
            "services.operational_intelligence._ai_ops_order_items",
            side_effect=AssertionError("employee queue queried orders"),
        ):
            response = self.client.get(
                "/api/v2/analytics/operations/ai-ops-queue?limit=50",
                headers=self._auth_for(
                    self.employee,
                    tenant_slug=self.tenant.slug,
                ),
            )

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(
            (payload.get("scope") or {}).get("mode"),
            "employee_category_limited",
        )
        self.assertEqual(
            {item.get("source") for item in payload.get("items") or []},
            {"ticket"},
        )
        self.assertEqual((payload.get("summary") or {}).get("orders_unmatched"), 0)
        self.assertEqual((payload.get("summary") or {}).get("survey_alerts"), 0)

    def test_operations_freshness_returns_source_diagnostics(self):
        response = self.client.get(
            "/api/v2/analytics/operations/freshness",
            headers={**self._auth(), "X-Request-Id": "ops-freshness-1"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload.get("contract_version"), "operations.freshness.v1")
        self.assertEqual(payload.get("request_id"), "ops-freshness-1")
        self.assertIn(payload.get("status"), {"fresh", "degraded", "empty"})
        self.assertTrue((payload.get("summary") or {}).get("has_operational_data"))
        self.assertTrue((payload.get("summary") or {}).get("can_render_dashboard"))
        sources = {item.get("key"): item for item in payload.get("sources") or []}
        self.assertIn("tickets", sources)
        self.assertIn("analytics_events", sources)
        self.assertIn("commerce", sources)
        self.assertIn("heatmap", sources)
        self.assertEqual(sources["tickets"].get("period_count"), 2)
        self.assertEqual(sources["commerce"].get("period_count"), 1)
        self.assertGreaterEqual(sources["heatmap"].get("period_count"), 1)
        self.assertEqual((payload.get("frontend_contract") or {}).get("render_as"), "analytics_freshness")

    def test_operations_freshness_scopes_ticket_count_and_latest_before_aggregation(self):
        now = datetime.now(timezone.utc)
        self.ticket.created_at = now - timedelta(hours=3)
        allowed = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="reclamos",
            descripcion="Caso permitido freshness",
            estado="nuevo",
            origen="web",
            created_at=now - timedelta(hours=2),
        )
        restricted = TenantTicket(
            tenant_id=self.tenant.id,
            user_id=self.admin.id,
            categoria="finanzas_reservadas",
            descripcion="Caso restringido freshness",
            estado="nuevo",
            origen="web",
            created_at=now - timedelta(hours=1),
        )
        db.session.add_all([allowed, restricted])
        db.session.commit()

        admin_response = self.client.get(
            "/api/v2/analytics/operations/freshness",
            headers=self._auth(),
        )
        employee_response = self.client.get(
            "/api/v2/analytics/operations/freshness",
            headers=self._auth_for(self.employee, tenant_slug=self.tenant.slug),
        )

        self.assertEqual(admin_response.status_code, 200, admin_response.get_json())
        self.assertEqual(employee_response.status_code, 200, employee_response.get_json())
        admin_tickets = next(
            item for item in admin_response.get_json().get("sources") or []
            if item.get("key") == "tickets"
        )
        employee_tickets = next(
            item for item in employee_response.get_json().get("sources") or []
            if item.get("key") == "tickets"
        )
        self.assertGreater(admin_tickets.get("period_count"), employee_tickets.get("period_count"))
        self.assertEqual(employee_tickets.get("period_count"), 2)
        employee_latest = datetime.fromisoformat(employee_tickets.get("latest_at"))
        allowed_created_at = allowed.created_at
        if allowed_created_at.tzinfo is None:
            allowed_created_at = allowed_created_at.replace(tzinfo=timezone.utc)
        self.assertEqual(employee_latest, allowed_created_at)
        self.assertNotEqual(admin_tickets.get("latest_at"), employee_tickets.get("latest_at"))

    def test_employee_freshness_does_not_query_unbounded_source_tables(self):
        statements = []

        def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(" ".join(str(statement).lower().split()))

        event.listen(db.engine, "before_cursor_execute", _capture)
        try:
            with patch(
                "services.operational_intelligence._collect_commerce_records",
                side_effect=AssertionError("employee freshness queried commerce"),
            ):
                response = self.client.get(
                    "/api/v2/analytics/operations/freshness",
                    headers=self._auth_for(
                        self.employee,
                        tenant_slug=self.tenant.slug,
                    ),
                )
        finally:
            event.remove(db.engine, "before_cursor_execute", _capture)

        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        self.assertEqual(
            (payload.get("scope") or {}).get("mode"),
            "employee_category_limited",
        )
        sources = {item.get("key"): item for item in payload.get("sources") or []}
        for source_name in ("surveys", "analytics_events", "chats", "commerce"):
            self.assertEqual(sources[source_name].get("status"), "unavailable")
            self.assertIsNone(sources[source_name].get("period_count"))
        sensitive_tables = (
            "enc_encuesta",
            "enc_respuesta",
            "public_survey",
            "analytics_events_v2",
            "chat_session_context",
            "pyme_pedido",
            "market_order",
            "pedido_conversacional",
            " from orders ",
        )
        sensitive_selects = [
            statement
            for statement in statements
            if statement.startswith("select")
            and any(table in statement for table in sensitive_tables)
        ]
        self.assertEqual(sensitive_selects, [])


if __name__ == "__main__":
    unittest.main()
