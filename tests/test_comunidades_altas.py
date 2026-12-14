"""A number nobody knows signs itself up from WhatsApp; the administration approves it with one click."""
from datetime import date

import pytest

from models import TenantProfile, db
from models_comunidades import ComunidadVisita
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_altas as altas
from services import comunidades_conversacion as chat
from services import comunidades_whatsapp_catalogo as cat
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

HOY = date(2026, 12, 14)
NUEVO = "5491155559911"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _torre():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Altas"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "3º B"}, {"codigo": "12"}])
    service.cargar_personas(db.session, first, torre, [{"unidad": "12", "nombre": "Leo Paz", "telefono": "5491155550103"}])
    return first, second, torre


def test_unit_keys_ignore_how_people_write_them():
    assert {altas.clave_unidad(t) for t in ("3º B", "3B", "piso 3 depto b", "3-b", "3°b")} == {"3b"}


def test_an_unknown_number_signs_up_and_is_approved(panel):
    first, second, torre = _torre()
    say = lambda texto, estado=None: chat.responder_por_telefono(db.session, first, NUEVO, texto, estado, hoy=HOY)
    step = say("hola")
    assert "no está asociado" in step["mensajes"][0]["texto"] and step["derivar"] is False
    step = say("el 5 Z", step["estado"])
    assert "No encuentro esa unidad" in step["mensajes"][0]["texto"]
    step = say("piso 3 depto b", step["estado"])
    assert step["mensajes"][0]["texto"].startswith("Unidad 3º B.")
    step = say("Marta Gómez", step["estado"])
    assert [b["id"] for b in step["mensajes"][0]["botones"]] == ["alta_propietario", "alta_inquilino"]
    step = say("alta_inquilino", step["estado"])
    assert "Le pasé tu pedido" in step["mensajes"][0]["texto"]
    assert "ya está en la administración" in say("hola")["mensajes"][0]["texto"]

    pedidos = altas.pendientes(db.session, first)
    assert [(p["nombre"], p["unidad"], p["rol"], p["telefono"]) for p in pedidos] == [("Marta Gómez", "3º B", "inquilino", NUEVO)]
    assert altas.pendientes(db.session, second) == []
    assert service.detalle(db.session, first, torre)["personas_total"] == 1  # pending people are not neighbours yet

    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    listed = panel.client.get("/api/v1/comunidades/altas" + q, headers=panel.auth)
    assert listed.status_code == 200 and listed.get_json()["pedidos"][0]["nombre"] == "Marta Gómez"
    done = panel.client.post(f"/api/v1/comunidades/{torre}/altas/{pedidos[0]['id']}/aprobar" + q, headers=panel.auth)
    assert done.status_code == 201 and done.get_json()["pedido"]["estado"] == "activa"
    assert panel.client.post(f"/api/v1/comunidades/{torre}/altas/{pedidos[0]['id']}/rechazar" + q, headers=panel.auth).status_code == 409
    assert say("hola")["mensajes"][0]["texto"].startswith("Hola, Marta.")


def test_sign_up_flow_carries_unit_and_role_and_the_name_closes_it(panel):
    first, _, torre = _torre()
    unidades = cat.datos_iniciales_flow(db.session, first, torre, "com_flow_alta_vecino")["unidades"]
    tres_b = next(u for u in unidades if u["title"] == "3º B")
    step = altas.desde_flow(db.session, first, NUEVO, {"accion": "alta", "unidad": tres_b["id"], "rol": "propietario"})
    assert step["estado"]["paso"] == "alta_nombre"
    step = chat.responder_por_telefono(db.session, first, NUEVO, "Raúl Díaz", step["estado"], hoy=HOY)
    assert "Le pasé tu pedido" in step["mensajes"][0]["texto"]
    assert altas.pendientes(db.session, first)[0]["rol"] == "propietario"


def test_flows_carry_only_options_and_the_chat_asks_the_rest(panel):
    from services.meta_whatsapp_webhook import flow_reply_selection
    import json
    for nombre, respuesta in (("com_flow_reclamo", {"accion": "reclamo", "tema": "agua", "urgencia": "urgente"}),
                              ("com_flow_visita", {"accion": "visita", "fecha": "2026-12-20"}),
                              ("com_flow_reserva", {"accion": "reserva", "espacio": "3", "fecha": "2026-12-20", "turno": "noche"}),
                              ("com_flow_alta_vecino", {"accion": "alta", "unidad": "u12", "rol": "inquilino"})):
        assert cat.validar_flow(cat.FLOWS[nombre]["flow"]) == []
        assert flow_reply_selection({"response_json": json.dumps({**respuesta, "flow_token": "t"})}).startswith("flow:")

    first, _, torre = _torre()
    unidad = service.detalle(db.session, first, torre)["unidades"][0]["id"]
    step = chat.responder_flow(db.session, first, torre, unidad, {"accion": "visita", "fecha": "2026-12-20"}, hoy=HOY)
    assert step["estado"] == {"paso": "visita_nombre", "fecha": "2026-12-20"}
    done = chat.responder(db.session, first, torre, unidad, "Tomás Ruiz", step["estado"], hoy=HOY)
    assert "Tomás Ruiz" in done["mensajes"][0]["texto"]
    assert ComunidadVisita.query.filter_by(unidad_id=unidad, nombre="Tomás Ruiz").one().fecha == date(2026, 12, 20)

    step = chat.responder_flow(db.session, first, torre, unidad, {"accion": "reclamo", "tema": "agua", "urgencia": "urgente"},
                               simular=True, hoy=HOY)
    assert step["mensajes"][0]["texto"].startswith("Entendido, es urgente.") and step["estado"]["tema"] == "Agua y pérdidas"
    filed = chat.responder(db.session, first, torre, unidad, "Pierde el tanque del tercer piso", step["estado"], simular=True, hoy=HOY)
    assert "«Agua y pérdidas»" in filed["mensajes"][0]["texto"]
