"""Avisos automáticos: an event queues the matching template for the people it concerns, and
it goes out from the community's own number."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from models import ProviderSender, TenantProfile, db
from models_comunidades import ComunidadEnvio
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_envios as envios
from services import comunidades_numeros as numeros
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    http.t = t
    http.mirador = service.crear_comunidad(db.session, t.id, {"nombre": "Edificio Mirador", "tipo": "consorcio"}).id
    service.cargar_unidades(db.session, t.id, http.mirador, [{"codigo": "3B"}, {"codigo": "1A"}])
    service.cargar_personas(db.session, t.id, http.mirador, [
        {"nombre": "Ana Ejemplo", "unidad": "3B", "telefono": "5491155550001"},
        {"nombre": "Beto Ejemplo", "unidad": "3B"},
        {"nombre": "Caro Ejemplo", "unidad": "1A", "telefono": "5491155550003"}])
    db.session.commit()
    http.q = f"?tenant_slug={t.slug}"
    return http


def _linea(panel):
    linea = ProviderSender(tenant_id=panel.t.id, channel="whatsapp", phone_number="+5491100000001", phone_number_id="111",
                           waba_id="900", display_name="GESINT Mirador", status="active")
    db.session.add(linea)
    db.session.commit()
    numeros.asignar(db.session, panel.t.id, linea.id, {"comunidad_id": panel.mirador})
    db.session.commit()


def test_un_paquete_avisa_a_quien_vive_en_la_unidad_y_no_guarda_telefonos(panel):
    base = f"/api/v1/comunidades/{panel.mirador}"
    r = panel.client.post(f"{base}/encomiendas{panel.q}", json={"unidad": "3B", "descripcion": "caja de Mercado Libre"}, headers=panel.auth)
    assert r.status_code in (200, 201), r.get_json()
    filas = ComunidadEnvio.query.all()
    # Only Ana: Beto has no phone and Caro lives in another unit.
    assert [(f.plantilla, f.estado, f.valores) for f in filas] == [
        ("com_encomienda_recibida", "pendiente", ["3B", "Edificio Mirador", "caja de Mercado Libre", "portería"])]
    assert "549115555" not in str([(f.clave, f.valores) for f in filas])
    vista = panel.client.get(f"/api/v1/comunidades/whatsapp/envios{panel.q}", headers=panel.auth).get_json()
    assert vista["resumen"] == {"pendiente": 1, "enviado": 0, "fallido": 0, "vencido": 0}
    assert vista["sin_numero"] == ["Edificio Mirador"]
    assert vista["envios"][0]["persona"] == "Ana Ejemplo" and vista["envios"][0]["titulo"] == "Llegó un paquete"
    assert {regla["evento"] for regla in vista["reglas"]} == set(envios.REGLAS)
    # Without a number nothing leaves; the notice keeps waiting with its reason.
    hecho = envios.despachar(db.session, panel.t.id, panel.app.config, post=lambda *a, **k: pytest.fail("no debía salir"))
    assert hecho == {"enviados": 0, "fallidos": 0, "en_espera": 1} and ComunidadEnvio.query.one().motivo == "sin_numero"


def test_sale_una_vez_desde_el_numero_de_la_comunidad(panel, monkeypatch):
    _linea(panel)
    datos = {"encomienda": {"id": 7, "unidad": "3B", "descripcion": "sobre"}}
    assert envios.por_evento(db.session, "encomienda_recibida", panel.t.id, panel.mirador, datos) == 1
    assert envios.por_evento(db.session, "encomienda_recibida", panel.t.id, panel.mirador, datos) == 0  # same event, once
    assert envios.por_evento(db.session, "no_existe", panel.t.id, panel.mirador, datos) == 0
    assert envios.por_evento(db.session, "encomienda_recibida", panel.t.id, panel.mirador, {"roto": 1}) == 0  # never raises
    db.session.commit()
    monkeypatch.setattr("services.meta_flow_management.resolve_meta_graph_credentials", lambda **k: SimpleNamespace(
        ready=True, access_token="t" * 20, graph_base_url="https://graph.facebook.com/v23.0"))
    llamadas = []

    def post(url, **kwargs):
        llamadas.append((url, kwargs["json"]))
        return SimpleNamespace(status_code=200, content=b"1", json=lambda: {"messages": [{"id": "wamid.X"}]})
    assert envios.despachar(db.session, panel.t.id, panel.app.config, post=post) == {"enviados": 1, "fallidos": 0, "en_espera": 0}
    url, cuerpo = llamadas[0]
    assert url == "https://graph.facebook.com/v23.0/111/messages"
    assert cuerpo["to"] == "5491155550001" and cuerpo["template"]["name"] == "com_encomienda_recibida"
    fila = ComunidadEnvio.query.one()
    assert (fila.estado, fila.mensaje_id, fila.motivo) == ("enviado", "wamid.X", None)
    assert envios.despachar(db.session, panel.t.id, panel.app.config, post=post) == {"enviados": 0, "fallidos": 0, "en_espera": 0}
    assert len(llamadas) == 1


def test_meta_rechaza_o_pasa_un_dia(panel, monkeypatch):
    _linea(panel)
    monkeypatch.setattr("services.meta_flow_management.resolve_meta_graph_credentials", lambda **k: SimpleNamespace(
        ready=True, access_token="t" * 20, graph_base_url="https://graph.facebook.com/v23.0"))
    envios.por_evento(db.session, "visita_ingreso", panel.t.id, panel.mirador, {"visita": {"id": 3, "unidad": "1A", "nombre": "Tomás Ruiz"}})
    db.session.commit()
    rechazo = lambda url, **k: SimpleNamespace(status_code=404, content=b"1", json=lambda: {"error": {"code": 132001}})
    assert envios.despachar(db.session, panel.t.id, panel.app.config, post=rechazo)["fallidos"] == 1
    assert ComunidadEnvio.query.one().motivo == "plantilla_no_aprobada"
    envios.por_evento(db.session, "visita_ingreso", panel.t.id, panel.mirador, {"visita": {"id": 4, "unidad": "1A", "nombre": "Otra Visita"}})
    db.session.commit()
    manana = datetime.now(timezone.utc) + timedelta(hours=25)
    assert envios.despachar(db.session, panel.t.id, panel.app.config, post=rechazo, ahora=manana) == {"enviados": 0, "fallidos": 0, "en_espera": 0}
    assert sorted(f.estado for f in ComunidadEnvio.query.all()) == ["fallido", "vencido"]


def test_un_aviso_de_la_administracion_va_a_toda_la_comunidad(panel):
    r = panel.client.post(f"/api/v1/comunidades/{panel.mirador}/avisos{panel.q}", headers=panel.auth,
                          json={"titulo": "Corte de agua", "cuerpo": "El martes de 9 a 13 se cambia la bomba."})
    assert r.status_code in (200, 201), r.get_json()
    filas = ComunidadEnvio.query.order_by(ComunidadEnvio.id).all()
    assert len(filas) == 2 and filas[0].plantilla == "com_aviso_administracion"
    assert filas[0].valores == ["Edificio Mirador", "Corte de agua", "El martes de 9 a 13 se cambia la bomba."]


def test_la_expensa_avisa_a_cada_persona_con_el_importe_de_su_unidad(panel):
    from models_comunidades import ComunidadUnidad
    ids = {u.codigo: u.id for u in ComunidadUnidad.query.filter_by(comunidad_id=panel.mirador)}
    emitida = {"liquidacion": {"id": 9, "periodo": "2026-12", "estado": "emitida", "vencimiento": "2027-01-10", "cargos": [
        {"unidad_id": ids["3B"], "unidad": "3B", "importe": "300000.00", "interes": "5595.04", "multas": "0.00"},
        {"unidad_id": ids["1A"], "unidad": "1A", "importe": "120000.00", "interes": "0.00", "multas": "0.00"}]}}
    assert envios.por_evento(db.session, "expensa_emitida", panel.t.id, panel.mirador, emitida) == 2
    assert envios.por_evento(db.session, "expensa_emitida", panel.t.id, panel.mirador, emitida) == 0
    filas = {f.valores[0]: f.valores for f in ComunidadEnvio.query.all()}
    assert filas["Ana"] == ["Ana", "diciembre", "3B", "Edificio Mirador", "$ 305.595,04", "10/01"]
    assert filas["Caro"][4] == "$ 120.000,00"
    # No due date, no notice: the template says when it is due and a date is never made up.
    sin_fecha = {"liquidacion": {**emitida["liquidacion"], "id": 10, "vencimiento": None}}
    assert envios.por_evento(db.session, "expensa_emitida", panel.t.id, panel.mirador, sin_fecha) == 0


def test_con_numero_el_aviso_sale_apenas_ocurre(panel, monkeypatch):
    _linea(panel)
    monkeypatch.setattr("services.meta_flow_management.resolve_meta_graph_credentials", lambda **k: SimpleNamespace(
        ready=True, access_token="t" * 20, graph_base_url="https://graph.facebook.com/v23.0"))
    enviados = []
    import requests
    monkeypatch.setattr(requests, "post", lambda url, **k: enviados.append(k["json"]["template"]["name"]) or SimpleNamespace(
        status_code=200, content=b"1", json=lambda: {"messages": [{"id": "wamid.Y"}]}))
    r = panel.client.post(f"/api/v1/comunidades/{panel.mirador}/encomiendas{panel.q}", json={"unidad": "3B", "descripcion": "sobre"}, headers=panel.auth)
    assert r.status_code in (200, 201)
    assert enviados == ["com_encomienda_recibida"] and ComunidadEnvio.query.one().estado == "enviado"
    # If Meta is down the parcel is still registered.
    monkeypatch.setattr(requests, "post", lambda url, **k: (_ for _ in ()).throw(RuntimeError("sin red")))
    r = panel.client.post(f"/api/v1/comunidades/{panel.mirador}/encomiendas{panel.q}", json={"unidad": "3B", "descripcion": "caja"}, headers=panel.auth)
    assert r.status_code in (200, 201)
    assert sorted(f.estado for f in ComunidadEnvio.query.all()) == ["enviado", "fallido"]


def test_lo_que_la_administracion_carga_por_alguien_le_avisa_a_esa_unidad(panel):
    from datetime import timedelta
    from services import comunidades_vida as vida
    from services.comunidades import hoy_local
    base = f"/api/v1/comunidades/{panel.mirador}"
    espacio = vida.crear_espacio(db.session, panel.t.id, panel.mirador, {"nombre": "Parrilla"})["espacio"]["id"]
    db.session.commit()
    dia = hoy_local() + timedelta(days=3)
    r = panel.client.post(f"{base}/reservas{panel.q}", headers=panel.auth,
                          json={"espacio_id": espacio, "unidad": "3B", "fecha": dia.isoformat(), "turno": "noche"})
    assert r.status_code in (200, 201), r.get_json()
    s = panel.client.post(f"{base}/sanciones{panel.q}", headers=panel.auth,
                          json={"unidad": "1A", "tipo": "multa", "motivo": "Ruidos molestos después de las 23", "importe": "15000"})
    assert s.status_code in (200, 201), s.get_json()
    por_plantilla = {f.plantilla: f.valores for f in ComunidadEnvio.query.all()}
    assert por_plantilla["com_reserva_confirmada"] == ["Parrilla", f"{envios.DIAS[dia.weekday()]} {dia.strftime('%d/%m')}", "noche", "3B"]
    assert por_plantilla["com_sancion_notificada"] == ["Edificio Mirador", "cargo por multa", "1A", "Ruidos molestos después de las 23"]
    # Each went to the unit's own people only (Ana in 3B, Caro in 1A).
    assert ComunidadEnvio.query.count() == 2
    # A claim with no unit has nobody to tell; with a unit, its people hear the number.
    datos = {"reclamo": {"ticket_id": 77, "nro_ticket": 1042, "asunto": "Pérdida de agua en el palier", "unidad": None}}
    assert envios.por_evento(db.session, "reclamo_recibido", panel.t.id, panel.mirador, datos) == 0
    datos["reclamo"]["unidad"] = "3B"
    assert envios.por_evento(db.session, "reclamo_recibido", panel.t.id, panel.mirador, datos) == 1
    assert envios.por_evento(db.session, "reclamo_recibido", panel.t.id, panel.mirador, datos) == 0
    ultimo = ComunidadEnvio.query.order_by(ComunidadEnvio.id.desc()).first()
    assert (ultimo.plantilla, ultimo.valores) == ("com_reclamo_recibido", ["Pérdida de agua en el palier", "1042"])


def test_una_votacion_con_fecha_avisa_a_los_propietarios_y_deja_de_recibir_votos(panel):
    from datetime import timedelta
    from models_comunidades import ComunidadPersona, ComunidadVotacion
    from services import comunidades_vida as vida
    from services.comunidades import ComunidadError, hoy_local
    import pytest
    base = f"/api/v1/comunidades/{panel.mirador}/votaciones{panel.q}"
    ComunidadPersona.query.filter_by(nombre="Caro Ejemplo").one().rol = "inquilino"
    db.session.commit()
    cierre = hoy_local() + timedelta(days=7)
    sin_fecha = panel.client.post(base, headers=panel.auth, json={"pregunta": "¿Cambiamos el portero?"})
    assert sin_fecha.status_code in (200, 201) and sin_fecha.get_json()["votacion"]["cierra_el"] is None
    assert ComunidadEnvio.query.count() == 0          # the message names a last day: without one, nothing is sent
    con_fecha = panel.client.post(base, headers=panel.auth, json={"pregunta": "¿Pintamos el frente en marzo?", "cierra_el": cierre.isoformat()})
    assert con_fecha.status_code in (200, 201), con_fecha.get_json()
    envio = ComunidadEnvio.query.one()               # Ana owns 3B; Caro rents 1A and does not vote
    assert (envio.plantilla, envio.valores) == ("com_votacion_abierta", ["Edificio Mirador", "¿Pintamos el frente en marzo?", cierre.strftime("%d/%m")])
    for malo in ((hoy_local() - timedelta(days=1)).isoformat(), (hoy_local() + timedelta(days=200)).isoformat(), "pronto"):
        assert panel.client.post(base, headers=panel.auth, json={"pregunta": "¿Otra?", "cierra_el": malo}).status_code == 400
    votacion = db.session.get(ComunidadVotacion, con_fecha.get_json()["votacion"]["id"])
    assert vida.votar(db.session, panel.t.id, panel.mirador, votacion.id, {"unidad": "3B", "opcion": 0})["votacion"]["plazo_vencido"] is False
    votacion.cierra_el = hoy_local() - timedelta(days=1)
    db.session.flush()
    with pytest.raises(ComunidadError) as fuera:
        vida.votar(db.session, panel.t.id, panel.mirador, votacion.id, {"unidad": "3B", "opcion": 1})
    assert fuera.value.code == "votacion_cerrada"
