"""The ledger shows every income and expense with its document, and never counts what is not firm."""
from datetime import date

from models import db
from models_comunidades import ComunidadUnidad
from services import comunidades as service
from services import comunidades_expensas as expensas
from services.comunidades_vocabulario import adaptar_texto
from tests.test_comunidades_historial import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def _periodo(t, c, periodo, gastos, *, emitir=True):
    liq = expensas.abrir_liquidacion(db.session, t, c, {"periodo": periodo})["liquidacion"]
    for gasto in gastos:
        expensas.agregar_gasto(db.session, t, c, liq["id"], gasto)
    if emitir:
        expensas.emitir(db.session, t, c, liq["id"])
    db.session.commit()
    return liq["id"]


def test_el_libro_muestra_cada_movimiento_con_su_comprobante_y_estado(panel):
    t, c = panel.t.id, panel.mirador
    unidad = db.session.query(ComunidadUnidad).filter_by(comunidad_id=c).one()
    unidad.coeficiente = 100
    db.session.commit()
    _periodo(t, c, "2026-10", [{"concepto": "Limpieza de tanques", "rubro": "mantenimiento", "importe": "80000", "comprobante": "FC-A 0001-00000042", "proveedor": "Aguas Claras"},
                               {"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "20000"}])
    _periodo(t, c, "2026-11", [{"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "25000"}])
    from models_comunidades import ComunidadGasto
    db.session.query(ComunidadGasto).filter_by(concepto="Fondo de reserva", importe=25000).one().comprobante_url = "r2-private://synthetic/key.pdf"
    db.session.commit()
    _periodo(t, c, "2026-12", [{"concepto": "Pintura del hall", "rubro": "mantenimiento", "importe": "500000"}], emitir=False)
    bueno = expensas.registrar_pago(db.session, t, c, {"unidad": "3B", "importe": "100000", "fecha": "2026-11-05", "medio": "transferencia", "referencia": "TRF 7781"})
    malo = expensas.registrar_pago(db.session, t, c, {"unidad": "3B", "importe": "999", "fecha": "2026-11-06", "medio": "efectivo"})
    expensas.anular_pago(db.session, t, c, malo["pago"]["id"])
    db.session.commit()

    vista = panel.client.get(f"/api/v1/comunidades/{c}/libro{panel.q}", headers=panel.auth).get_json()
    por_concepto = {m["concepto"]: m for m in vista["movimientos"]}
    tanques = por_concepto["Limpieza de tanques"]
    assert (tanques["tipo"], tanques["comprobante"], tanques["detalle"], tanques["estado"], tanques["periodo"]) == (
        "egreso", "FC-A 0001-00000042", "Aguas Claras", "liquidado", "2026-10")
    assert por_concepto["Pintura del hall"]["estado"] == "en borrador" and por_concepto["Pintura del hall"]["cuenta"] is False
    pagos = [m for m in vista["movimientos"] if m["tipo"] == "ingreso"]
    assert {(m["importe"], m["estado"], m["comprobante"]) for m in pagos} == {("100000.00", "registrado", "TRF 7781"), ("999.00", "anulado", None)}
    # A draft expense and a voided payment are shown and never added.
    assert vista["totales"]["ingresos"] == "100000.00" and vista["totales"]["egresos"] == "125000.00" and vista["totales"]["resultado"] == "-25000.00"
    assert vista["totales"]["egresos_cantidad"] == 3 and vista["totales"]["egresos_con_comprobante"] == 2
    privado = next(m for m in vista["movimientos"] if m["importe"] == "25000.00")
    assert privado["archivo"] is True and privado["comprobante_url"] is None and "r2-private" not in str(vista)
    assert vista["fondo_de_reserva"] == [{"periodo": "2026-10", "aporte": "20000.00", "acumulado": "20000.00"},
                                         {"periodo": "2026-11", "aporte": "25000.00", "acumulado": "45000.00"}]
    assert bueno["pago"]["id"]

    noviembre = panel.client.get(f"/api/v1/comunidades/{c}/libro{panel.q}&desde=2026-11&hasta=2026-11", headers=panel.auth).get_json()
    assert {m["periodo"] for m in noviembre["movimientos"]} == {"2026-11"} and noviembre["totales"]["egresos"] == "25000.00"
    assert len(noviembre["fondo_de_reserva"]) == 2  # the fund's history does not depend on the filter
    for malo_q in ("&desde=2026-13", "&desde=2026-12&hasta=2026-01", "&desde=noviembre"):
        assert panel.client.get(f"/api/v1/comunidades/{c}/libro{panel.q}{malo_q}", headers=panel.auth).status_code == 400


def test_un_complejo_de_duplex_habla_de_duplex(panel):
    t = panel.t.id
    complejo = service.crear_comunidad(db.session, t, {"nombre": "Complejo Los Aromos", "tipo": "complejo"})
    service.cargar_unidades(db.session, t, complejo.id, [{"codigo": "Dúplex 4"}])
    db.session.commit()
    assert db.session.query(ComunidadUnidad).filter_by(comunidad_id=complejo.id).one().tipo == "duplex"
    assert adaptar_texto("Elegí tu unidad del edificio", "complejo") == "Elegí tu dúplex del complejo"
    assert adaptar_texto("Tu unidad Dúplex 4 está al día", "complejo", proteger=("Dúplex 4",)) == "Tu Dúplex 4 está al día"
