"""One WhatsApp number per community: each line answers for its own community, neighbours register on it,
and the panel shows which number belongs to which community."""
import pytest

from models import ProviderSender, TenantProfile, db
from models_comunidades import ComunidadPersona
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_numeros as numeros
from services.comunidades_conversacion import responder_por_telefono
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_un_numero_por_comunidad(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    mirador = service.crear_comunidad(db.session, t.id, {"nombre": "Edificio Mirador", "tipo": "consorcio"}).id
    ceibos = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Los Ceibos", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, mirador, [{"codigo": "3B"}])
    service.cargar_unidades(db.session, t.id, ceibos, [{"codigo": "27"}])
    # The same person owns a unit in each community.
    service.cargar_personas(db.session, t.id, mirador, [{"nombre": "Ana Ejemplo", "unidad": "3B", "telefono": "5491155550001"}])
    service.cargar_personas(db.session, t.id, ceibos, [{"nombre": "Ana Ejemplo", "unidad": "27", "telefono": "5491155550001"}])
    linea_a = ProviderSender(tenant_id=t.id, channel="whatsapp", phone_number="+5491100000001", phone_number_id="111", waba_id="900", display_name="GESINT Mirador", status="active")
    linea_b = ProviderSender(tenant_id=t.id, channel="whatsapp", phone_number="+5491100000002", phone_number_id="222", waba_id="900", display_name="GESINT Ceibos", status="active")
    db.session.add_all([linea_a, linea_b])
    db.session.commit()

    url, q = "/api/v1/comunidades/whatsapp/numeros", f"?tenant_slug={t.slug}"
    vista = panel.client.get(url + q, headers=panel.auth).get_json()
    assert vista["resumen"] == {"numeros": 2, "con_comunidad": 0, "comunidades": 2, "sin_numero": 2}
    assert all(n["conectado"] and n["comunidad_id"] is None for n in vista["numeros"])

    r = panel.client.post(f"{url}/{linea_a.id}{q}", json={"comunidad_id": mirador}, headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["numero"]["comunidad"] == "Edificio Mirador" and r.get_json()["numero"]["vecinos"] == 1
    # One number, one community: another number cannot take the same community.
    assert panel.client.post(f"{url}/{linea_b.id}{q}", json={"comunidad_id": mirador}, headers=panel.auth).get_json()["reason_code"] == "comunidad_ya_tiene_numero"
    assert panel.client.post(f"{url}/{linea_b.id}{q}", json={"comunidad_id": ceibos}, headers=panel.auth).status_code == 201
    assert panel.client.post(f"{url}/{linea_b.id}{q}", json={"comunidad_id": 999999}, headers=panel.auth).status_code == 404
    assert panel.client.post(f"{url}/999999{q}", json={"comunidad_id": ceibos}, headers=panel.auth).status_code == 404
    assert panel.client.post(f"{url}/{linea_b.id}{q}", json={"comunidad": ceibos}, headers=panel.auth).status_code == 400
    vista = panel.client.get(url + q, headers=panel.auth).get_json()
    assert vista["resumen"] == {"numeros": 2, "con_comunidad": 2, "comunidades": 2, "sin_numero": 0}
    assert {n["telefono"]: n["comunidad"] for n in vista["numeros"]} == {"+5491100000001": "Edificio Mirador", "+5491100000002": "Barrio Los Ceibos"}

    assert numeros.comunidad_del_numero(db.session, t.id, linea_a.id) == mirador
    # The neighbour's portal shows the line of each of their communities.
    from services.comunidades_portal import token, vista_portal
    lugares = {l["comunidad"]: l["whatsapp"] for l in vista_portal(db.session, token(t.id, "5491155550001"))["portal"]["lugares"]}
    assert lugares == {"Edificio Mirador": "+5491100000001", "Barrio Los Ceibos": "+5491100000002"}
    assert numeros.comunidad_del_numero(db.session, t.id, linea_b.id) == ceibos
    assert numeros.comunidad_del_numero(db.session, t.id, None) is None and numeros.comunidad_del_numero(db.session, t.id + 999, linea_a.id) is None

    texto = lambda r: " ".join(m["texto"] for m in r["mensajes"])
    # Writing to a community's line: only that community answers. On the shared line, both.
    en_mirador = texto(responder_por_telefono(db.session, t.id, "5491155550001", "cuánto debo", solo_comunidad=mirador, simular=True))
    en_ceibos = texto(responder_por_telefono(db.session, t.id, "5491155550001", "cuánto debo", solo_comunidad=ceibos, simular=True))
    compartido = texto(responder_por_telefono(db.session, t.id, "5491155550001", "hola", simular=True))
    assert "3B" in en_mirador and "27" not in en_mirador
    assert "27" in en_ceibos and "3B" not in en_ceibos
    assert "3B" in compartido and "27" in compartido

    # Someone the community does not know registers on that community's line, without picking it from a list.
    alta = responder_por_telefono(db.session, t.id, "5491155550077", "hola", solo_comunidad=ceibos, simular=True)
    assert "Barrio Los Ceibos" in texto(alta) and alta["estado"] == {"paso": "alta_unidad", "comunidad_id": ceibos}
    assert not alta["mensajes"][0].get("botones")
    paso = responder_por_telefono(db.session, t.id, "5491155550077", "27", alta["estado"], solo_comunidad=ceibos, simular=True)
    assert paso["estado"]["paso"] == "alta_nombre" and paso["estado"]["comunidad_id"] == ceibos
    # A step started on another community's line does not carry over.
    otra = responder_por_telefono(db.session, t.id, "5491155550077", "3B", alta["estado"], solo_comunidad=mirador, simular=True)
    assert otra["estado"] == {"paso": "alta_unidad", "comunidad_id": mirador} and "Edificio Mirador" in texto(otra)
    # Known in Mirador, writing to Ceibos' line where they hold nothing: a sign-up for Ceibos.
    ComunidadPersona.query.filter_by(comunidad_id=ceibos, telefono="5491155550001").delete()
    db.session.commit()
    assert "Barrio Los Ceibos" in texto(responder_por_telefono(db.session, t.id, "5491155550001", "hola", solo_comunidad=ceibos, simular=True))

    # Freeing a number: it answers for the whole organization again.
    assert panel.client.post(f"{url}/{linea_a.id}{q}", json={"comunidad_id": None}, headers=panel.auth).status_code == 201
    assert numeros.comunidad_del_numero(db.session, t.id, linea_a.id) is None
