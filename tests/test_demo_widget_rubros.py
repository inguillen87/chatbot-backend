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

    hello = say("__INIT__")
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
