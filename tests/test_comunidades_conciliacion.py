"""Bank reconciliation: recognise who paid, register once, never twice."""
import pytest

from models import TenantProfile, db
from models_comunidades import ComunidadPago
from services import comunidades as service
from services import comunidades_conciliacion as conciliacion
from services import comunidades_expensas as expensas
from tests.test_comunidades_proveedores import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401

EXTRACTO = """Fecha;Concepto;Débito;Crédito;Saldo
05/12/2026;TRANSF RECIBIDA UF 2B VARIOS;;3.000,00;10.000,00
06/12/2026;TRANSFERENCIA DE GOMEZ ANA;;2.500,00;12.500,00
07/12/2026;DEPOSITO EFECTIVO;;7.000,00;19.500,00
08/12/2026;DEPOSITO EFECTIVO;;123,45;19.623,45
09/12/2026;PAGO EDESUR;8.000,00;;11.623,45"""


def _edificio():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Banco"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "1A", "coeficiente": "30"}, {"codigo": "2B", "coeficiente": "70"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Gómez", "unidad": "1A"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "10000"})
    expensas.emitir(db.session, first, torre, lid)
    return first, second, torre


def test_statement_lines_are_recognised_by_unit_surname_and_balance(panel):
    first, second, torre = _edificio()
    resultado = conciliacion.conciliar(db.session, first, torre, EXTRACTO)
    por_concepto = {m["descripcion"]: m for m in resultado["movimientos"]}
    assert len(resultado["movimientos"]) == 4  # the debit is not a payment
    assert (por_concepto["TRANSF RECIBIDA UF 2B VARIOS"]["unidad"], por_concepto["TRANSF RECIBIDA UF 2B VARIOS"]["confianza"]) == ("2B", "alta")
    assert por_concepto["TRANSFERENCIA DE GOMEZ ANA"]["unidad"] == "1A"
    # 7.000 is exactly 2B's balance; 123,45 matches nobody.
    efectivo = [m for m in resultado["movimientos"] if m["descripcion"] == "DEPOSITO EFECTIVO"]
    assert [(m["importe"], m["unidad"], m["confianza"]) for m in efectivo] == [("7000.00", "2B", "media"), ("123.45", None, None)]
    assert resultado["resumen"] == {"creditos": 4, "reconocidos": 3, "sin_reconocer": 1, "ya_registrados": 0, "total_reconocido": "12500.00"}
    with pytest.raises(service.ComunidadError):
        conciliacion.conciliar(db.session, second, torre, EXTRACTO)


def test_confirming_registers_once_even_if_uploaded_twice(panel):
    first, _, torre = _edificio()
    movs = [m for m in conciliacion.conciliar(db.session, first, torre, EXTRACTO)["movimientos"] if m["unidad"]]
    pagos = [{"huella": m["huella"], "unidad": m["unidad"], "importe": m["importe"], "fecha": m["fecha"]} for m in movs]
    assert conciliacion.confirmar(db.session, first, torre, {"pagos": pagos}, autor_id=1)["registrados"] == 3
    assert conciliacion.confirmar(db.session, first, torre, {"pagos": pagos})["omitidos"] == 3
    assert ComunidadPago.query.count() == 3
    otra_vez = conciliacion.conciliar(db.session, first, torre, EXTRACTO)
    assert otra_vez["resumen"]["ya_registrados"] == 3 and otra_vez["resumen"]["reconocidos"] == 0
    with pytest.raises(service.ComunidadError, match="conciliacion_campo_invalido"):
        conciliacion.confirmar(db.session, first, torre, {"pagos": [{"huella": "x", "unidad": "1A", "importe": "1"}]})


def test_reconciliation_over_http(panel):
    import io
    first, _, torre = _edificio()
    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    analizado = panel.client.post(f"/api/v1/comunidades/{torre}/conciliacion/analizar" + q, headers=panel.auth,
                                  data={"archivo": (io.BytesIO(EXTRACTO.encode("latin-1")), "extracto.csv")}, content_type="multipart/form-data")
    assert analizado.status_code == 200, analizado.get_json()
    movs = [m for m in analizado.get_json()["movimientos"] if m["unidad"]]
    hecho = panel.client.post(f"/api/v1/comunidades/{torre}/conciliacion/confirmar" + q, headers=panel.auth,
                              json={"pagos": [{"huella": m["huella"], "unidad": m["unidad"], "importe": m["importe"], "fecha": m["fecha"]} for m in movs]})
    assert hecho.status_code == 201 and hecho.get_json()["registrados"] == 3
