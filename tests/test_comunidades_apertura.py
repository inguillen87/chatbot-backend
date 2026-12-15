"""Opening balances: old debts count as overdue, credits as payments, and the first real period compares with nothing."""
from datetime import date

import pytest

from models import TenantProfile, db
from services import comunidades as service
from services import comunidades_apertura as apertura
from services import comunidades_conversacion as chat
from services import comunidades_expensas as expensas
from services import comunidades_vecino as vecino
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


def test_opening_balances_feed_the_books_and_can_be_fixed_until_the_first_period(panel):
    first, second, torre, ids = _torre()
    with pytest.raises(service.ComunidadError, match="apertura_unidad_desconocida"):
        apertura.cargar(db.session, first, torre, {"fecha": "2026-11-30", "saldos": [{"unidad": "Z9", "saldo": "1"}]})
    with pytest.raises(service.ComunidadError, match="apertura_fecha_invalida"):
        apertura.cargar(db.session, first, torre, {"fecha": "2099-01-01", "saldos": [{"unidad": "U1", "saldo": "1"}]})
    hecho = apertura.cargar(db.session, first, torre, {"fecha": "2026-11-30", "saldos": [
        {"unidad": "u1", "saldo": "120.000,50"}, {"unidad": "U2", "saldo": "-5000"}, {"unidad": "U3", "saldo": "0"}]})["apertura"]
    assert (hecho["cargada"], hecho["editable"], hecho["deuda"], hecho["a_favor"]) == (True, True, "120000.50", "5000.00")

    cuenta = {f["unidad"]: f for f in expensas.cuenta_corriente(db.session, first, torre)["unidades"]}
    assert (cuenta["U1"]["saldo"], cuenta["U1"]["vencido"], cuenta["U2"]["saldo"]) == ("120000.50", "120000.50", "-5000.00")
    assert expensas.liquidaciones(db.session, first, torre) == []  # not a period people see
    texto = vecino.vista(db.session, first, torre, ids["U1"], hoy=date(2026, 12, 14))["mensajes"][0]["texto"]
    assert "120.000,50" in texto and "deuda de períodos anteriores" in texto

    # A second load replaces the first one entirely.
    apertura.cargar(db.session, first, torre, {"fecha": "2026-11-30", "saldos": [{"unidad": "U1", "saldo": "100000"}]})
    cuenta = {f["unidad"]: f for f in expensas.cuenta_corriente(db.session, first, torre)["unidades"]}
    assert (cuenta["U1"]["saldo"], cuenta["U2"]["saldo"]) == ("100000.00", "0.00")

    # After the first real period is issued, the opening is fixed and the comparison ignores it.
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-12", "vencimiento": "2026-12-20"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "100000"})
    emitida = expensas.emitir(db.session, first, torre, lid)["liquidacion"]
    assert emitida.get("comparacion") is None
    with pytest.raises(service.ComunidadError, match="apertura_cerrada"):
        apertura.cargar(db.session, first, torre, {"fecha": "2026-11-30", "saldos": [{"unidad": "U1", "saldo": "1"}]})
    with pytest.raises(service.ComunidadError):
        apertura.ver(db.session, second, torre)

    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    assert panel.client.get(f"/api/v1/comunidades/{torre}/expensas/apertura" + q, headers=panel.auth).get_json()["apertura"]["editable"] is False


def test_period_name_for_the_opening():
    assert vecino.periodo_texto("0000-00") == "saldo de inicio" and vecino.periodo_texto("2026-12") == "diciembre de 2026"
