"""WhatsApp templates and Flows: valid for Meta, every button understood by the engine, Flows that act."""
from datetime import date
import json

import pytest

from models import MunicipioTicket, db
from models_comunidades import ComunidadReserva, ComunidadVisita
from services import comunidades_conversacion as chat
from services import comunidades_porteria as porteria
from services import comunidades_vida as vida
from services import comunidades_whatsapp_catalogo as catalogo
from services import comunidades as service
from tests.test_comunidades_vida import _torre, panel, HOY  # noqa: F401  (fixtures and data)
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def test_every_template_and_flow_meets_metas_rules():
    datos = catalogo.catalogo()
    assert len(datos["plantillas"]) >= 15 and len(datos["flows"]) >= 4
    assert [p["nombre"] for p in datos["plantillas"] if p["problemas"]] == []
    assert [f["nombre"] for f in datos["flows"] if f["problemas"]] == []
    assert len({p["nombre"] for p in datos["plantillas"]}) == len(datos["plantillas"])
    meta = catalogo.meta_template_payload(catalogo.plantilla_por_nombre("com_expensa_emitida"))
    assert meta["category"] == "UTILITY" and meta["language"] == "es_AR"
    assert meta["components"][0]["example"]["body_text"][0][0] == "Lucía"


def test_every_template_button_is_understood_by_the_engine(panel):
    first, second, torre, ids = _torre()
    for plantilla in catalogo.PLANTILLAS:
        for accion, _ in plantilla["botones"]:
            respuesta = chat.responder(db.session, first, torre, ids["U1"], accion, hoy=HOY, simular=True)
            assert "No llegué a entenderte" not in respuesta["mensajes"][0]["texto"], accion


def test_sending_a_template_carries_the_engine_action_as_payload():
    body = catalogo.mensaje_plantilla("com_recordatorio_vencimiento", "+54 9 11 5555-0111",
                                      ["Lucía", "3º B", "Edificio Mirador", "10/01", "$ 1.000,00"])
    assert body["to"] == "5491155550111" and body["template"]["language"]["code"] == "es_AR"
    assert [c["parameters"][0]["payload"] for c in body["template"]["components"][1:]] == ["vecino_como_pagar", "vecino_ya_pague"]
    with pytest.raises(ValueError):
        catalogo.mensaje_plantilla("com_recordatorio_vencimiento", "1", ["solo uno"])


def test_how_to_pay_phones_and_parcels(panel):
    first, second, torre, ids = _torre()
    sin_datos = chat.responder(db.session, first, torre, ids["U1"], "¿Cómo pago la expensa?", hoy=HOY)
    assert sin_datos["derivar"] is True
    with pytest.raises(service.ComunidadError, match="datos_cbu_invalido"):
        porteria.guardar_datos(db.session, first, torre, {"pago": {"cbu": "123"}})
    porteria.guardar_datos(db.session, first, torre, {"pago": {"alias": "MIRADOR.EXPENSAS", "cbu": "0000003100012345678901", "titular": "Consorcio Mirador"},
                                                      "telefonos": [{"nombre": "Encargado", "telefono": "11 5555-0000"}]})
    pagar = chat.responder(db.session, first, torre, ids["U1"], "pasame el alias", hoy=HOY)["mensajes"][0]
    assert "MIRADOR.EXPENSAS" in pagar["texto"] and pagar["botones"][0]["id"] == "vecino_ya_pague"
    assert "Encargado: 11 5555-0000" in chat.responder(db.session, first, torre, ids["U1"], "teléfono de emergencia", hoy=HOY)["mensajes"][0]["texto"]
    comprobante = chat.responder(db.session, first, torre, ids["U1"], "vecino_ya_pague", hoy=HOY)
    listo = chat.responder(db.session, first, torre, ids["U1"], "", comprobante["estado"], hoy=HOY, foto="whatsapp-media:9")
    assert "ya tiene tu comprobante (número" in listo["mensajes"][0]["texto"] and listo["derivar"] is False
    from models import MunicipioTicket
    assert MunicipioTicket.query.filter_by(tenant_id=first, asunto="Comprobante de pago para imputar").one().foto_url_directa == "whatsapp-media:9"

    paquete = porteria.recibir(db.session, first, torre, {"unidad": "U1", "descripcion": "Caja de Mercado Libre"})["encomienda"]
    assert "Caja de Mercado Libre" in chat.responder(db.session, first, torre, ids["U1"], "¿me llegó algún paquete?", hoy=HOY)["mensajes"][0]["texto"]
    chat.responder(db.session, first, torre, ids["U1"], "vecino_paquete_retirado", hoy=HOY)
    assert porteria.pendientes(db.session, first, torre) == []
    with pytest.raises(service.ComunidadError, match="encomienda_ya_retirada"):
        porteria.entregar(db.session, first, torre, paquete["id"])
    with pytest.raises(service.ComunidadError):
        porteria.recibir(db.session, second, torre, {"unidad": "U1", "descripcion": "x"})


def test_completed_flows_act_like_the_chat(panel):
    first, second, torre, ids = _torre()
    espacio = vida.crear_espacio(db.session, first, torre, {"nombre": "SUM"})["espacio"]["id"]
    inicial = catalogo.datos_iniciales_flow(db.session, first, torre, "com_flow_reserva")
    assert inicial["espacios"] == [{"id": str(espacio), "title": "SUM"}]
    reserva = chat.responder_flow(db.session, first, torre, ids["U1"], {"accion": "reserva", "espacio": str(espacio),
                                  "fecha": date.today().isoformat(), "turno": "noche"})
    assert "Reserva confirmada" in reserva["mensajes"][0]["texto"] and ComunidadReserva.query.count() == 1
    visita = chat.responder_flow(db.session, first, torre, ids["U1"], {"accion": "visita", "nombre": "Ana Demo", "fecha": HOY.isoformat()}, hoy=HOY)
    assert "Ana Demo puede entrar" in visita["mensajes"][0]["texto"] and ComunidadVisita.query.count() == 1
    simulado = chat.responder_flow(db.session, first, torre, ids["U1"], {"accion": "reclamo", "detalle": "Se rompió el portón del garaje", "fotos": ["x"]},
                                   simular=True, hoy=HOY)
    assert "con tu foto" in simulado["mensajes"][0]["texto"] and MunicipioTicket.query.count() == 0
    flow_in = chat.de_whatsapp({"type": "interactive", "interactive": {"type": "nfm_reply", "nfm_reply": {"response_json": json.dumps({"accion": "visita"})}}})
    assert flow_in["flow"] == {"accion": "visita"}
    lista = chat.a_whatsapp({"texto": "También podés:", "botones": [{"id": a, "titulo": t} for a, t in chat.MAS]})
    assert lista["interactive"]["type"] == "list" and len(lista["interactive"]["action"]["sections"][0]["rows"]) == len(chat.MAS)
    envio = catalogo.mensaje_flow("com_flow_reserva", "5491100000000", "123", "Elegí espacio y día", inicial, token="t")
    assert envio["interactive"]["action"]["parameters"]["flow_action_payload"] == {"screen": "RESERVA", "data": inicial}


def test_catalog_data_and_parcels_over_http(panel):
    from models import TenantProfile
    first, second, torre, ids = _torre()
    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    client = panel.client
    catalogo_http = client.get("/api/v1/comunidades/whatsapp/catalogo" + q, headers=panel.auth).get_json()
    assert len(catalogo_http["plantillas"]) >= 15 and catalogo_http["flows"][0]["flow_json"]["version"] == "6.0"
    guardado = client.post(f"/api/v1/comunidades/{torre}/datos" + q, headers=panel.auth, json={"pago": {"alias": "TORRE.VIDA"}, "telefonos": []})
    assert guardado.status_code == 201 and guardado.get_json()["datos"]["pago"] == {"alias": "TORRE.VIDA"}
    alta = client.post(f"/api/v1/comunidades/{torre}/encomiendas" + q, headers=panel.auth, json={"unidad": "U2", "descripcion": "Sobre"})
    assert alta.status_code == 201
    eid = alta.get_json()["encomienda"]["id"]
    assert [e["unidad"] for e in client.get(f"/api/v1/comunidades/{torre}/encomiendas" + q, headers=panel.auth).get_json()["encomiendas"]] == ["U2"]
    assert client.post(f"/api/v1/comunidades/{torre}/encomiendas/{eid}/entregar" + q, headers=panel.auth).status_code == 201
