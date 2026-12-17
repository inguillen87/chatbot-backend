"""The agenda Flow: valid Flow JSON 7.3, real initial data, and each screen's answer handled like the chat would."""
from datetime import date, timedelta

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_actividades as actividades
from services import comunidades_meta as meta
from services import comunidades_vida as vida
from services import comunidades_whatsapp_catalogo as catalogo
from services import meta_whatsapp_cloud as cloud
from services.comunidades_conversacion import responder_flow
from services.meta_flow_json import validate_flow_document
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_flow_agenda(panel):
    assert validate_flow_document(catalogo.FLOW_AGENDA).valid and catalogo.validar_flow(catalogo.FLOW_AGENDA) == []
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Agenda", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "L1"}, {"codigo": "L2"}])
    service.cargar_personas(db.session, t.id, c, [{"nombre": "Ana Ejemplo", "unidad": "L1", "telefono": "5491155558801"}])
    hoy = date.today()
    vacio = catalogo.datos_agenda(db.session, t.id, c, hoy=hoy)
    assert vacio["espacios"][0]["id"] == "0" and vacio["actividades"][0]["id"] == "0" and vacio["dias_completos"] == []

    sum_ = vida.crear_espacio(db.session, t.id, c, {"nombre": "SUM"})["espacio"]["id"]
    yoga = actividades.crear(db.session, t.id, c, {"nombre": "Yoga", "horario": "Sábados 10 h", "cupo": 1})["actividad"]["id"]
    from models_comunidades import ComunidadUnidad
    u1, u2 = [u.id for u in ComunidadUnidad.query.filter_by(comunidad_id=c).order_by(ComunidadUnidad.codigo)]
    lleno = (hoy + timedelta(days=3)).isoformat()
    for turno in ("manana", "tarde"):
        vida.reservar(db.session, t.id, c, {"espacio_id": sum_, "unidad_id": u2, "fecha": lleno, "turno": turno}, hoy=hoy)
    datos = catalogo.datos_agenda(db.session, t.id, c, hoy=hoy)
    assert datos["espacios"] == [{"id": str(sum_), "title": "SUM", "description": "Turnos: mañana, tarde o noche"}]
    assert datos["actividades"] == [{"id": str(yoga), "title": "Yoga", "description": "Sábados 10 h · quedan 1 lugares"}]
    assert datos["dias_completos"] == [] and datos["hasta_visita"] == (hoy + timedelta(days=30)).isoformat()

    texto = lambda r: r["mensajes"][0]["texto"]
    r = responder_flow(db.session, t.id, c, u1, {"espacio": str(sum_), "fecha": lleno, "turno": "tarde"}, hoy=hoy)
    assert "Justo se ocupó SUM" in texto(r) and "queda libre: noche" in texto(r)
    r = responder_flow(db.session, t.id, c, u1, {"espacio": str(sum_), "fecha": lleno, "turno": "noche"}, hoy=hoy)
    assert "Reserva confirmada: SUM" in texto(r) and "turno noche" in texto(r)
    assert catalogo.datos_agenda(db.session, t.id, c, hoy=hoy)["dias_completos"] == [lleno]
    assert "no tiene espacios" in texto(responder_flow(db.session, t.id, c, u1, {"espacio": "0", "fecha": lleno, "turno": "noche"}, hoy=hoy))

    r = responder_flow(db.session, t.id, c, u1, {"actividad": str(yoga), "quien": ""}, hoy=hoy)
    assert "Ana Ejemplo queda anotado en «Yoga» (Sábados 10 h)" in texto(r)
    assert "ya estaba anotado" in texto(responder_flow(db.session, t.id, c, u1, {"actividad": str(yoga)}, hoy=hoy))
    r = responder_flow(db.session, t.id, c, u1, {"actividad": str(yoga), "quien": "Juli (hija)"}, hoy=hoy)
    assert "lista de espera, en el puesto 1" in texto(r)

    r = responder_flow(db.session, t.id, c, u1, {"visita_nombre": "Carla", "visita_fecha": hoy.isoformat(), "visita_nota": "en auto"}, hoy=hoy)
    visita = vida.visitas_de_unidad(db.session, t.id, u1, hoy=hoy)[0]
    assert "Carla puede entrar" in texto(r) and visita["codigo"] in texto(r) and visita["nota"] == "en auto"

    # Sending: initial data travels in the flow message and survives the outbox's rebuild; bad data is refused.
    envio = cloud.flow_payload(recipient="5491155558801", body="Elegí", flow_id="1234567890", cta="Abrir la agenda", token="comunidades-agenda",
                               screen="ESPACIO", data={k: datos[k] or ["1970-01-01"] for k in ("espacios", "hoy", "hasta", "dias_completos")})
    carga = envio["interactive"]["action"]["parameters"]["flow_action_payload"]
    assert carga["screen"] == "ESPACIO" and carga["data"]["espacios"][0]["title"] == "SUM"
    assert cloud.rebuild_interactive(envio["interactive"], "5491155558801") == envio
    sin_datos = cloud.flow_payload(recipient="5491155558801", body="b", flow_id="1234567890", cta="c", token="t", screen="S")
    assert sin_datos["interactive"]["action"]["parameters"]["flow_action_payload"] == {"screen": "S"}
    with pytest.raises(cloud.MetaContractError):
        cloud.flow_payload(recipient="5491155558801", body="b", flow_id="1234567890", cta="c", token="t", screen="S", data={"x": {"anidado": 1}})

    # Setting it up: off until the administrator stores the published id.
    assert meta.flow_agenda(t) is None
    q = f"?tenant_slug={t.slug}"
    assert panel.client.post(f"/api/v1/comunidades/whatsapp/flows/agenda{q}", json={"flow_id": "abc"}, headers=panel.auth).status_code == 400
    r = panel.client.post(f"/api/v1/comunidades/whatsapp/flows/agenda{q}", json={"flow_id": "1234567890123456"}, headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["agenda"]["enabled"] is True
    db.session.refresh(t)
    assert meta.flow_agenda(t) == {"flow_id": "1234567890123456", "draft": False}
    visto = panel.client.get(f"/api/v1/comunidades/whatsapp/catalogo{q}", headers=panel.auth).get_json()
    assert visto["agenda"]["flow_id"] == "1234567890123456"
    assert next(f for f in visto["flows"] if f["nombre"] == "com_flow_agenda")["pantallas"] == [
        "¿Qué querés agendar?", "Reservar un espacio", "Actividades", "Autorizar una visita"]
    assert meta._agenda_pedida("quiero reservar el sum", {}) == "vecino_reservar" and meta._agenda_pedida("reservar", {"paso": "x"}) is None
    assert meta._agenda_pedida("quiero agendar algo", {}) == "vecino_agendar" and meta._agenda_pedida("cuánto debo", {}) is None


def test_publicar_flow_agenda(panel, monkeypatch):
    from models import ProviderSender
    from services import meta_flow_management as gestion
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    q = f"?tenant_slug={t.slug}"
    url = f"/api/v1/comunidades/whatsapp/flows/agenda/publicar{q}"
    catalogo_url = f"/api/v1/comunidades/whatsapp/catalogo{q}"
    assert panel.client.get(catalogo_url, headers=panel.auth).get_json()["publicacion"]["puede_publicar"] is False
    assert panel.client.post(url, headers=panel.auth).get_json()["reason_code"] == "flow_sin_whatsapp"
    db.session.add(ProviderSender(tenant_id=t.id, channel="whatsapp", waba_id="123456789012345"))
    db.session.commit()
    assert panel.client.post(url, headers=panel.auth).get_json()["reason_code"] == "flow_sin_permiso_meta"

    panel.app.config["META_GRAPH_ACCESS_TOKEN"] = "x" * 40
    assert panel.client.get(catalogo_url, headers=panel.auth).get_json()["publicacion"] == {"puede_publicar": True, "motivo": None}
    llamadas = []

    def falla(self, **kw):
        llamadas.append(kw)
        raise gestion.MetaFlowManagementError("meta_flow_json_rejected", "x", status_code=422,
                                              details={"meta_flow_id": "777000111", "validation_errors": [{"message": "Campo inválido"}]})
    monkeypatch.setattr(gestion.MetaFlowGraphClient, "provision_and_publish", falla)
    r = panel.client.post(url, headers=panel.auth)
    assert r.status_code == 502 and r.get_json()["reason_code"] == "flow_meta_rechazo"
    visto = panel.client.get(catalogo_url, headers=panel.auth).get_json()["agenda"]
    assert visto["enabled"] is False and visto["flow_id"] == "777000111" and visto["problema"] == "Campo inválido"
    db.session.refresh(t)
    assert meta.flow_agenda(t) is None

    def anda(self, **kw):
        llamadas.append(kw)
        return {"created": False, "published_now": True, "verification": {"verified": True, "meta_flow_id": kw["meta_flow_id"]}}
    monkeypatch.setattr(gestion.MetaFlowGraphClient, "provision_and_publish", anda)
    r = panel.client.post(url, headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["agenda"] == {"enabled": True, "flow_id": "777000111", "draft": False}
    assert llamadas[0]["meta_flow_id"] is None and llamadas[1]["meta_flow_id"] == "777000111"  # the half-made draft is reused
    assert llamadas[1]["category"] == "APPOINTMENT_BOOKING" and llamadas[1]["endpoint_uri"] is None
    db.session.refresh(t)
    assert meta.flow_agenda(t) == {"flow_id": "777000111", "draft": False}
    assert "problema" not in t.configuracion[meta.FLOWS_KEY]["agenda"]


def test_publicar_los_otros_formularios(panel, monkeypatch):
    """Payment, idea and vote are published like the agenda, each kept apart, and open from the chat once published."""
    from models import ProviderSender
    from services import meta_flow_management as gestion
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    q = f"?tenant_slug={t.slug}"
    db.session.add(ProviderSender(tenant_id=t.id, channel="whatsapp", waba_id="123456789012345"))
    db.session.commit()
    panel.app.config["META_GRAPH_ACCESS_TOKEN"] = "x" * 40
    llamadas = []

    def anda(self, **kw):
        llamadas.append(kw)
        return {"created": True, "published_now": True, "verification": {"verified": True, "meta_flow_id": "88800011" + str(len(llamadas))}}
    monkeypatch.setattr(gestion.MetaFlowGraphClient, "provision_and_publish", anda)
    assert panel.client.post(f"/api/v1/comunidades/whatsapp/flows/nada/publicar{q}", headers=panel.auth).status_code == 404
    db.session.refresh(t)
    assert meta._formulario_pedido(t, "ya pagué", {}) is None  # not published yet: the chat steps answer
    for clave, categoria in (("pago", "OTHER"), ("idea", "OTHER"), ("voto", "SURVEY")):
        r = panel.client.post(f"/api/v1/comunidades/whatsapp/flows/{clave}/publicar{q}", headers=panel.auth)
        assert r.status_code == 201 and r.get_json()[clave]["enabled"] is True, clave
        assert llamadas[-1]["category"] == categoria and llamadas[-1]["flow_name"] == meta.PUBLICABLES[clave][1]
        assert validate_flow_document(llamadas[-1]["document"]).valid
    visto = panel.client.get(f"/api/v1/comunidades/whatsapp/catalogo{q}", headers=panel.auth).get_json()
    assert visto["formularios"]["com_flow_pago"] == {"clave": "pago", "enabled": True, "flow_id": "888000111", "problema": None}
    assert visto["formularios"]["com_flow_agenda"]["enabled"] is False and visto["agenda"]["enabled"] is False
    db.session.refresh(t)
    assert meta.flow_publicado(t, "idea") == {"flow_id": "888000112", "draft": False} and meta.flow_agenda(t) is None
    assert meta._formulario_pedido(t, "ya pagué", {}) == "pago"
    assert meta._formulario_pedido(t, "tengo una idea para el edificio", {}) == "idea"
    assert meta._formulario_pedido(t, "quiero votar", {}) == "voto"
    assert meta._formulario_pedido(t, "ya pagué", {"paso": "reclamo_texto"}) is None  # never in the middle of a step
    assert meta._formulario_pedido(t, "cuánto debo", {}) is None
