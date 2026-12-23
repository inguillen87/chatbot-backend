"""Reserve fund balance, news of a claim, and the notices that wait."""
from types import SimpleNamespace

from models import MunicipioTicket, db
from models_comunidades import ComunidadEnvio, ComunidadReclamo, ComunidadUnidad
from services import comunidades_envios as envios
from tests.test_comunidades_envios import _linea, panel  # noqa: F401
from tests.test_comunidades_libro import _periodo
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def test_el_fondo_dice_cuanto_queda_y_no_deja_gastar_de_mas(panel):  # noqa: F811
    t, c = panel.t.id, panel.mirador
    for unidad in db.session.query(ComunidadUnidad).filter_by(comunidad_id=c):
        unidad.coeficiente = 50
    db.session.commit()
    _periodo(t, c, "2026-10", [{"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "20000"}])
    _periodo(t, c, "2026-11", [{"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "9000"}], emitir=False)
    ruta = f"/api/v1/comunidades/{c}/fondo"
    post = lambda cuerpo, extra="": panel.client.post(f"{ruta}{extra}{panel.q}", headers=panel.auth, json=cuerpo)
    assert post({"tipo": "uso", "concepto": "Bomba de agua", "importe": "20000,01"}).get_json()["reason_code"] == "fondo_insuficiente"
    hecho = post({"tipo": "saldo_inicial", "importe": "50000", "fecha": "2026-09-30"}).get_json()["fondo"]
    assert (hecho["saldo"], hecho["inicial"], hecho["aportes"]) == ("70000.00", "50000.00", "20000.00")   # a draft period adds nothing
    assert post({"tipo": "saldo_inicial", "importe": "1"}).get_json()["reason_code"] == "fondo_inicial_ya_cargado"
    uso = post({"tipo": "uso", "concepto": "Bomba de agua", "importe": "60000", "comprobante": "FC 12", "fecha": "2026-12-01"}).get_json()["fondo"]
    assert uso["saldo"] == "10000.00" and uso["movimientos"][0]["comprobante"] == "FC 12"
    for malo in ({"tipo": "uso", "importe": "10"}, {"tipo": "uso", "concepto": "x", "importe": "-5"}, {"tipo": "retiro", "importe": "5"},
                 {"tipo": "uso", "concepto": "x", "importe": "5", "fecha": "2999-01-01"}):
        assert post(malo).status_code == 400
    inicial = next(m for m in uso["movimientos"] if m["tipo"] == "saldo_inicial")["id"]
    assert post({}, f"/{inicial}/anular").status_code == 409          # it would leave the fund below zero
    bomba = uso["movimientos"][0]["id"]
    assert post({}, f"/{bomba}/anular").get_json()["fondo"]["saldo"] == "70000.00"
    assert post({}, "/999999/anular").status_code == 404
    libro = panel.client.get(f"/api/v1/comunidades/{c}/libro{panel.q}", headers=panel.auth).get_json()
    assert libro["fondo"]["saldo"] == "70000.00" and libro["fondo_de_reserva"][0]["acumulado"] == "20000.00"
    historia = panel.client.get(f"/api/v1/comunidades/historial{panel.q}", headers=panel.auth).get_json()["cambios"]
    assert historia[0]["accion"] == "Anuló un movimiento del fondo de reserva"


def _reclamo(panel, codigo="3B", **extra):  # noqa: F811
    unidad = db.session.query(ComunidadUnidad).filter_by(comunidad_id=panel.mirador, codigo=codigo).one()
    creado = panel.client.post(f"/api/v1/comunidades/{panel.mirador}/reclamos{panel.q}", headers=panel.auth,
                               json={"asunto": "Pérdida de agua en el palier", "unidad": codigo}).get_json()["reclamo"]
    ticket = db.session.get(MunicipioTicket, creado["ticket_id"])
    assert ComunidadReclamo.query.filter_by(ticket_id=ticket.id).one().unidad_id == unidad.id
    for clave, valor in extra.items():
        setattr(ticket, clave, valor)
    ComunidadEnvio.query.delete()
    db.session.commit()
    return ticket


def test_cada_cambio_de_un_reclamo_se_avisa_una_vez(panel):  # noqa: F811
    ticket = _reclamo(panel)
    ticket.telefono = ticket.email = None
    ticket.estado = "en_proceso"
    assert envios.por_reclamo(db.session, ticket, 501) == 1 and envios.por_reclamo(db.session, ticket, 501) == 0
    ticket.estado = "cerrado"
    assert envios.por_reclamo(db.session, ticket, 502) == 1
    filas = ComunidadEnvio.query.order_by(ComunidadEnvio.id).all()
    numero = str(ticket.nro_ticket)
    assert [(f.plantilla, f.valores) for f in filas] == [
        ("com_reclamo_actualizado", [numero, "En proceso", "Pérdida de agua en el palier"]),
        ("com_reclamo_resuelto", [numero, "Pérdida de agua en el palier"])]
    # A claim with its own phone already gets the platform's notice.
    ticket.telefono = "5491155550001"
    assert envios.por_reclamo(db.session, ticket, 503) == 0
    ajeno = SimpleNamespace(id=987654, tenant_id=panel.t.id, telefono=None, email=None, nro_ticket=1, asunto="x", estado="cerrado")
    assert envios.por_reclamo(db.session, ajeno, 1) == 0


def test_los_avisos_que_esperan_salen_solos_cuando_hay_numero(panel, monkeypatch):  # noqa: F811
    panel.client.post(f"/api/v1/comunidades/{panel.mirador}/encomiendas{panel.q}", headers=panel.auth,
                      json={"unidad": "3B", "descripcion": "caja"})
    enviados = []
    def post(url, **k):
        enviados.append(url)
        return SimpleNamespace(status_code=200, content=b"{}", json=lambda: {"messages": [{"id": "wamid.x"}]})
    assert envios.despachar_todo(db.session, panel.app.config, post=post)["organizaciones"] == 0 and enviados == []
    assert ComunidadEnvio.query.one().estado == "pendiente"
    _linea(panel)
    monkeypatch.setattr("services.meta_flow_management.resolve_meta_graph_credentials",
                        lambda **k: SimpleNamespace(ready=True, access_token="synthetic", graph_base_url="https://graph.example"))
    assert envios.despachar_todo(db.session, panel.app.config, post=post)["enviados"] == 1
    assert ComunidadEnvio.query.one().estado == "enviado" and len(enviados) == 1
    assert envios.despachar_todo(db.session, panel.app.config, post=post)["enviados"] == 0
