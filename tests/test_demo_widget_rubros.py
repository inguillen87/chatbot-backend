"""The landing widget: every business category and the neighbour demo answer in their own voice."""
from models import MunicipioTicket, TenantProfile, db
from models_comunidades import ComunidadReserva, ComunidadVoto
from routes.chat import _demo_comunidades_response, _demo_sector_from_values
from services import comunidades as service
from services import comunidades_vida as vida
from services.demo_pillar_catalog import category_for_rubro, normalize_demo_sector, sector_for_rubro
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


def test_every_category_listed_in_the_widget_has_its_own_demo():
    for slug in ("almacen", "farmacia", "gastronomia", "energia", "fintech", "bodega", "ferreteria"):
        assert sector_for_rubro(slug) == "empresas", slug
        assert category_for_rubro(slug)["label"]
    for slug in ("consorcios", "barrios_cerrados", "clubes"):
        assert sector_for_rubro(slug) == "comunidades"
    assert normalize_demo_sector("Consorcios") == "comunidades"
    assert _demo_sector_from_values("comunidades", "administracion-aurora-demo", tipo_chat="municipio") == "comunidades"
    assert _demo_sector_from_values("empresas", "farmacia") == "empresas"


def _demo_building():
    tenant = TenantProfile.query.order_by(TenantProfile.id).first()
    edificio = service.crear_comunidad(db.session, tenant.id, {"nombre": "Edificio Demo"})
    service.cargar_unidades(db.session, tenant.id, edificio.id, [{"codigo": "1A", "coeficiente": "60"}, {"codigo": "1B", "coeficiente": "40"}])
    vida.crear_espacio(db.session, tenant.id, edificio.id, {"nombre": "Parrilla de la terraza"})
    vida.abrir_votacion(db.session, tenant.id, edificio.id, {"pregunta": "¿Pintamos el frente?"})
    db.session.commit()
    return tenant


def test_the_neighbour_demo_uses_the_real_engine_and_writes_nothing(http):
    service.ensure_schema(db.engine)
    tenant = _demo_building()
    contexto = {}

    def say(text, foto=None):
        return _demo_comunidades_response(tenant=tenant, entrada=text, contexto_chat=contexto,
                                          attachment_info=foto, request_id="t", chat_session_id="s")

    hello = say("initial_greeting")
    assert "Edificio Demo" in hello["message_body"]
    assert [b.get("action_id") or b.get("id") for b in hello["botones"]][:2] == ["vecino_saldo", "vecino_reclamo"]

    claim = say("Hay una pérdida de agua en el palier del primer piso", foto={"url": "x"})
    assert "Simulación" in claim["message_body"]
    assert "foto" in claim["message_body"]

    assert "espacio" in say("vecino_reservar")["message_body"]
    vote = say("vecino_votar")
    assert "Pintamos" in vote["message_body"]
    assert "Simulación" in say(vote["botones"][0].get("action_id") or vote["botones"][0]["id"])["message_body"]

    assert MunicipioTicket.query.count() == 0
    assert ComunidadReserva.query.count() == 0
    assert ComunidadVoto.query.count() == 0


def test_the_widget_opens_the_neighbour_demo_session(http):
    service.ensure_schema(db.engine)
    tenant = _demo_building()
    http.app.config["DEMO_COMUNIDADES_TENANT_SLUG"] = tenant.slug
    from routes.v2.demo import demo_compat_bp
    if "demo_compat" not in http.app.blueprints:
        http.app.register_blueprint(demo_compat_bp, url_prefix="/api")
    client = http.app.test_client()
    response = client.post("/api/v2/demo/session", json={
        "surface": "widget", "source": "landing_widget_selector",
        "sector": "comunidades", "rubro": "consorcios", "label": "Consorcios y edificios",
    })
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body.get("tenant_slug") == tenant.slug
    menu = body["workspace"]["default_menu"]["items"]
    assert [item["id"] for item in menu][:2] == ["vecino_saldo", "vecino_reclamo"]
    assert all(item["id"].startswith("vecino_") for item in menu)
    farmacia = client.post("/api/v2/demo/session", json={
        "surface": "widget", "source": "landing_widget_selector", "sector": "empresas", "rubro": "farmacia",
        "response_profile": "widget_compact",
    })
    assert farmacia.status_code == 200, farmacia.get_json()
    assert farmacia.get_json().get("next_step") != "select_rubro"
    items = farmacia.get_json()["workspace"]["default_menu"]["items"]
    assert items[0]["id"] == "enviar_receta"
    assert len(items) <= 6


def test_public_demos_prefer_named_demos_over_test_sandboxes():
    from types import SimpleNamespace
    from services.demo_pillar_catalog import demo_tenant_preference

    tenants = [SimpleNamespace(id=1, slug="colegio-sandbox-qa", nombre="Colegio Sandbox QA"),
               SimpleNamespace(id=2, slug="colegio-san-martin", nombre="Colegio San Martín"),
               SimpleNamespace(id=3, slug="instituto-demo", nombre="Instituto Demo")]
    assert [t.id for t in sorted(tenants, key=demo_tenant_preference)] == [3, 2, 1]


def test_the_club_rubro_answers_from_a_club_with_club_words(http):
    service.ensure_schema(db.engine)
    tenant = _demo_building()
    club = service.crear_comunidad(db.session, tenant.id, {"nombre": "Club Demo Ribera", "tipo": "club"}).id
    service.cargar_unidades(db.session, tenant.id, club, [{"codigo": "1043"}])
    hola = _demo_comunidades_response(tenant=tenant, entrada="initial_greeting",
                                      contexto_chat={"rubro_context": {"slug": "clubes", "subvertical": "club"}},
                                      attachment_info=None, request_id="t", chat_session_id="s")
    assert "Club Demo Ribera" in hola["message_body"]
    assert "Mi cuota" in [b.get("label") or b.get("texto") or b.get("title") for b in hola["botones"]]
    edificio = _demo_comunidades_response(tenant=tenant, entrada="initial_greeting", contexto_chat={},
                                          attachment_info=None, request_id="t", chat_session_id="s")
    assert "Edificio Demo" in edificio["message_body"]


def test_club_and_gated_community_quick_actions_speak_their_words():
    from types import SimpleNamespace
    from routes.v2.demo import _demo_rubro_context
    tenant = SimpleNamespace(id=1, slug="administracion-aurora-demo", nombre="Demo", tipo="municipio", vertical="comunidades")
    club = _demo_rubro_context(sector="comunidades", rubro="clubes", tenant=tenant)
    etiquetas = [a["label"] for a in club["quick_actions"]]
    assert etiquetas[0] == "Mi cuota" and "Reservar una cancha" in etiquetas and "Mis expensas" not in etiquetas
    barrio = _demo_rubro_context(sector="comunidades", rubro="barrios_cerrados", tenant=tenant)
    assert "Quincho" in next(a["description"] for a in barrio["quick_actions"] if a["id"] == "vecino_reservar")
