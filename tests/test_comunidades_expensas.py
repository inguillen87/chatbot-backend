"""Common costs: exact shares, immutable issued periods, payments and balances, tenant scoping."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from models import AuditEvent, TenantProfile, db
from models_comunidades import ComunidadCargo
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

D = Decimal


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _torre(coeficientes=("33.333333", "33.333333", "33.333334")):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Expensas"})
    service.cargar_unidades(db.session, first, torre.id,
                            [{"codigo": f"U{i + 1}", "coeficiente": c} for i, c in enumerate(coeficientes)])
    service.cargar_personas(db.session, first, torre.id, [{"nombre": "Ana Demo", "unidad": "U1"}])
    db.session.commit()
    return first, second, torre.id


def test_shares_always_add_up_to_the_total_to_the_cent():
    third = {1: D("33.333333"), 2: D("33.333333"), 3: D("33.333334")}
    assert expensas.prorratear(D("100.00"), third) == {1: D("33.33"), 2: D("33.33"), 3: D("33.34")}
    assert expensas.prorratear(D("0.01"), third) == {1: D("0.00"), 2: D("0.00"), 3: D("0.01")}
    for total in ("1234567.89", "0.05", "999.99", "100000000.01"):
        for coefs in (third, {i: D("7.692307") if i < 13 else D("7.692316") for i in range(1, 14)},
                      {1: D("99.999999"), 2: D("0.000001")}):
            parts = expensas.prorratear(D(total), coefs)
            assert sum(parts.values()) == D(total) and all(p >= 0 for p in parts.values())
            assert parts == expensas.prorratear(D(total), dict(reversed(list(coefs.items()))))
    for bad in ({}, {1: D("50")}, {1: D("60"), 2: D("50")}):
        with pytest.raises(service.ComunidadError, match="liquidacion_coeficientes_incompletos"):
            expensas.prorratear(D("10"), bad)
    assert expensas.importe("1.234,56") == D("1234.56") and expensas.importe("1500") == D("1500.00")
    for bad in (0, "-1", "1.005", "abc", None, True, 1.5, "1e3000", "nan"):
        with pytest.raises(service.ComunidadError, match="importe_invalido"):
            expensas.importe(bad)


def test_a_period_goes_from_draft_to_issued_and_then_never_changes(panel):
    first, second, torre = _torre()
    draft = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]
    assert draft["estado"] == "borrador" and draft["total"] == "0.00"
    same = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11"})["liquidacion"]
    assert same["id"] == draft["id"] and same["vencimiento"] == "2026-12-10"
    lid = draft["id"]
    with pytest.raises(service.ComunidadError, match="liquidacion_sin_gastos"):
        expensas.emitir(db.session, first, torre, lid)
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Sueldo encargado", "rubro": "sueldos_y_cargas", "importe": "70000"})
    seen = expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Luz", "rubro": "servicios", "importe": "30000,01", "proveedor": "Energía Demo"})["liquidacion"]
    assert seen["total"] == "100000.01" and [c["importe"] for c in seen["cargos"]] == ["33333.34", "33333.33", "33333.34"]
    assert seen["por_rubro"][0] == {"rubro": "sueldos_y_cargas", "importe": "70000.00"}
    for bad in ({"concepto": "", "importe": "1"}, {"concepto": "x", "importe": "0"}, {"concepto": "x", "importe": "1", "rubro": "viajes"},
                {"concepto": "x", "importe": "1", "tenant_id": second}):
        with pytest.raises(service.ComunidadError):
            expensas.agregar_gasto(db.session, first, torre, lid, bad)
    extra = expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Error", "importe": "5"})["liquidacion"]
    back = expensas.quitar_gasto(db.session, first, torre, lid, extra["gastos"][-1]["id"])["liquidacion"]
    assert back["total"] == "100000.01"
    for wrong in (lambda: expensas.ver_liquidacion(db.session, second, torre, lid),
                  lambda: expensas.emitir(db.session, second, torre, lid)):
        with pytest.raises(service.ComunidadError, match="liquidacion_no_encontrada"):
            wrong()
    issued = expensas.emitir(db.session, first, torre, lid, autor_id=7)["liquidacion"]
    db.session.commit()
    assert issued["estado"] == "emitida" and sum(D(c["importe"]) for c in issued["cargos"]) == D("100000.01")
    for change in (lambda: expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "x", "importe": "1"}),
                   lambda: expensas.quitar_gasto(db.session, first, torre, lid, issued["gastos"][0]["id"]),
                   lambda: expensas.emitir(db.session, first, torre, lid)):
        with pytest.raises(service.ComunidadError, match="liquidacion_ya_emitida"):
            change()
    # Changing coefficients later does not move what was already issued.
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "10"}])
    db.session.commit()
    assert [c["importe"] for c in expensas.ver_liquidacion(db.session, first, torre, lid)["liquidacion"]["cargos"]] == ["33333.34", "33333.33", "33333.34"]
    assert ComunidadCargo.query.count() == 3
    nxt = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-12"})["liquidacion"]
    seen = expensas.agregar_gasto(db.session, first, torre, nxt["id"], {"concepto": "x", "importe": "10"})["liquidacion"]
    assert seen["aviso"] == "coeficientes_incompletos" and seen["cargos"] == []
    with pytest.raises(service.ComunidadError, match="liquidacion_coeficientes_incompletos"):
        expensas.emitir(db.session, first, torre, nxt["id"])
    for bad in ("2026-13", "26-11", "2026-1", None):
        with pytest.raises(service.ComunidadError, match="liquidacion_periodo_invalido"):
            expensas.abrir_liquidacion(db.session, first, torre, {"periodo": bad})


def test_payments_balances_and_overdue_debt(panel):
    first, second, torre = _torre(("50", "30", "20"))
    ayer = (date.today() - timedelta(days=1)).isoformat()
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-10", "vencimiento": ayer})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Todo", "importe": "1000"})
    expensas.emitir(db.session, first, torre, lid)
    pago = expensas.registrar_pago(db.session, first, torre, {"unidad": "u1", "importe": "500", "fecha": ayer, "referencia": "TRF-1"})["pago"]
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "100", "medio": "efectivo"})
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U3", "importe": "250"})
    db.session.commit()
    cuenta = expensas.cuenta_corriente(db.session, first, torre)
    filas = {f["unidad"]: f for f in cuenta["unidades"]}
    assert (filas["U1"]["saldo"], filas["U1"]["vencido"], filas["U1"]["titular"]) == ("0.00", "0.00", "Ana Demo")
    assert (filas["U2"]["saldo"], filas["U2"]["vencido"]) == ("200.00", "200.00")
    assert (filas["U3"]["saldo"], filas["U3"]["vencido"]) == ("-50.00", "0.00")
    assert cuenta["totales"] == {"emitido": "1000.00", "cobrado": "850.00", "a_cobrar": "200.00", "vencido": "200.00",
                                 "unidades_con_deuda_vencida": 1, "cobranza_pct": "85.0"}
    expensas.anular_pago(db.session, first, torre, pago["id"])
    db.session.commit()
    after = expensas.cuenta_corriente(db.session, first, torre)
    assert after["totales"]["cobrado"] == "350.00" and after["totales"]["unidades_con_deuda_vencida"] == 2
    assert after["pagos"][-1]["estado"] == "anulado"
    manana = (date.today() + timedelta(days=1)).isoformat()
    for bad, code in (({"unidad": "U9", "importe": "1"}, "pago_unidad_desconocida"), ({"unidad": "U1", "importe": "0"}, "importe_invalido"),
                      ({"unidad": "U1", "importe": "1", "medio": "trueque"}, "pago_campo_invalido"),
                      ({"unidad": "U1", "importe": "1", "fecha": manana}, "pago_campo_invalido"),
                      ({"unidad": "U1", "importe": "1", "tenant_id": second}, "pago_campo_invalido")):
        with pytest.raises(service.ComunidadError, match=code):
            expensas.registrar_pago(db.session, first, torre, bad)
    with pytest.raises(service.ComunidadError, match="pago_no_encontrado"):
        expensas.anular_pago(db.session, second, torre, pago["id"])
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        expensas.cuenta_corriente(db.session, second, torre)


def test_expenses_over_http_are_audited(panel):
    first, second, torre = _torre(("50", "50"))
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    base = f"/api/v1/comunidades/{torre}/expensas"
    assert panel.client.get(base).status_code in (401, 403)
    assert panel.client.post(base + "/pagos", json={"unidad": "U1", "importe": "1"}).status_code in (401, 403)
    lid = panel.client.post(base + "/liquidaciones" + q, headers=panel.auth, json={"periodo": "2026-11"}).get_json()["liquidacion"]["id"]
    added = panel.client.post(f"{base}/liquidaciones/{lid}/gastos" + q, headers=panel.auth, json={"concepto": "Limpieza", "rubro": "limpieza", "importe": "801.01"})
    assert added.status_code == 201 and [c["importe"] for c in added.get_json()["liquidacion"]["cargos"]] == ["400.51", "400.50"]
    assert panel.client.post(f"{base}/liquidaciones/{lid}/emitir" + q, headers=panel.auth).get_json()["liquidacion"]["estado"] == "emitida"
    assert panel.client.post(f"{base}/liquidaciones/{lid}/emitir" + q, headers=panel.auth).status_code == 409
    paid = panel.client.post(base + "/pagos" + q, headers=panel.auth, json={"unidad": "U1", "importe": "400,51"})
    assert paid.status_code == 201
    seen = panel.client.get(base + q, headers=panel.auth).get_json()
    assert seen["liquidaciones"][0]["periodo"] == "2026-11" and seen["cuenta"]["totales"]["a_cobrar"] == "400.50"
    events = {e.event_type for e in AuditEvent.query.filter(AuditEvent.event_type.like("comunidad_%"))}
    assert {"comunidad_liquidacion_abierta", "comunidad_gasto_agregado", "comunidad_liquidacion_emitida", "comunidad_pago_registrado"} <= events


def test_what_the_neighbour_is_told_matches_the_books(panel):
    from services import comunidades_vecino as vecino
    first, second, torre = _torre(("50", "30", "20"))
    assert vecino.dinero("1234567.5", "ARS") == "$ 1.234.567,50" and vecino.dinero("-50", "USD") == "-US$ 50,00"
    ids = {u["codigo"]: u["id"] for u in service.detalle(db.session, first, torre)["unidades"]}
    empty = vecino.vista(db.session, first, torre, ids["U1"])
    assert "todavía no hay expensas" in empty["mensajes"][0]["texto"] and len(empty["mensajes"][0]["botones"]) == 3
    for periodo, monto in (("2026-10", "1000"), ("2026-11", "1500")):
        lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": periodo, "vencimiento": "2026-12-10"})["liquidacion"]["id"]
        expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Sueldo", "rubro": "sueldos_y_cargas", "importe": "800"})
        expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Ascensor", "rubro": "ascensores", "importe": str(int(monto) - 800)})
        seen = expensas.emitir(db.session, first, torre, lid)["liquidacion"]
    assert seen["comparacion"]["periodo"] == "2026-10" and seen["comparacion"]["variacion_pct"] == "50.0"
    assert seen["comparacion"]["cambios"] == [{"rubro": "ascensores", "diferencia": "500.00"}]
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "750"})
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U3", "importe": "600"})
    db.session.commit()
    debe = vecino.vista(db.session, first, torre, ids["U1"], hoy=date(2026, 12, 13))
    assert debe["saldo"] == "1250.00"
    assert debe["mensajes"][0]["texto"] == "Torre Expensas, unidad U1: tenés $ 1.250,00 para pagar.\nVenció el 10 de diciembre."
    explicada = debe["mensajes"][1]["texto"]
    assert "Tu expensa de noviembre de 2026: $ 750,00." in explicada and "Sueldos del personal: $ 800,00" in explicada
    assert explicada.endswith("Es 50,0 % más que en octubre de 2026, sobre todo por ascensores.")
    assert "estás al día" in vecino.vista(db.session, first, torre, ids["U2"])["mensajes"][0]["texto"]
    assert "$ 100,00 a favor" in vecino.vista(db.session, first, torre, ids["U3"])["mensajes"][0]["texto"]
    with pytest.raises(service.ComunidadError, match="unidad_no_encontrada"):
        vecino.vista(db.session, second, torre, ids["U1"])
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    url = f"/api/v1/comunidades/{torre}/unidades/{ids['U1']}/vecino"
    assert panel.client.get(url).status_code in (401, 403)
    assert panel.client.get(url + q, headers=panel.auth).get_json()["vista"]["unidad"] == "U1"


def test_interest_for_late_payment_is_on_principal_only_and_the_statement_adds_up(panel):
    first, second, torre = _torre(("50", "30", "20"))
    ids = {u["codigo"]: u["id"] for u in service.detalle(db.session, first, torre)["unidades"]}
    for bad in ("-1", "21", "abc", "1.2345", True):
        with pytest.raises(service.ComunidadError, match="interes_invalido"):
            expensas.configurar_interes(db.session, first, torre, {"interes_mensual": bad})
    assert expensas.configurar_interes(db.session, first, torre, {"interes_mensual": "3,5"}) == {"interes_mensual": "3.5"}

    def periodo(nombre, vence, hoy):
        lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": nombre, "vencimiento": vence})["liquidacion"]["id"]
        expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Todo", "importe": "1000"})
        return lid, expensas.emitir(db.session, first, torre, lid, hoy=hoy)["liquidacion"]
    _, octubre = periodo("2026-10", "2026-11-10", date(2026, 11, 1))
    assert octubre["intereses_total"] == "0.00"                       # nothing was overdue yet
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "500"})   # U1 pays in full
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "100"})   # U2 pays part
    lid, noviembre = periodo("2026-11", "2026-12-10", date(2026, 12, 1))
    por = {c["unidad"]: c["interes"] for c in noviembre["cargos"]}
    assert por == {"U1": "0.00", "U2": "7.00", "U3": "7.00"} and noviembre["intereses_total"] == "14.00"
    _, diciembre = periodo("2026-12", "2027-01-10", date(2026, 12, 20))
    # U3 owes 200 + 200 of principal and 7 of interest: the new interest is 3.5 % of 400, not of 407.
    assert {c["unidad"]: c["interes"] for c in diciembre["cargos"]}["U3"] == "14.00"
    cuenta = {f["unidad"]: f["saldo"] for f in expensas.cuenta_corriente(db.session, first, torre)["unidades"]}
    assert cuenta == {"U1": "1017.50", "U2": "824.50", "U3": "621.00"}   # U2: 3.5 % of 500, never of 507
    assert expensas.configurar_interes(db.session, first, torre, {"interes_mensual": ""}) == {"interes_mensual": None}
    db.session.commit()

    doc = expensas.expensa_de_unidad(db.session, first, torre, lid, ids["U2"])["expensa"]
    assert (doc["expensa_del_mes"], doc["interes"], doc["unidad"], doc["titular"]) == ("300.00", "7.00", "U2", None)
    assert doc["periodo"] == "2026-11" and doc["gastos"][0]["rubro_texto"] == "Otros gastos" and doc["comunidad"] == "Torre Expensas"
    assert Decimal(doc["saldo_anterior"]) + Decimal(doc["expensa_del_mes"]) + Decimal(doc["interes"]) == Decimal(doc["saldo"])
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        expensas.expensa_de_unidad(db.session, second, torre, lid, ids["U2"])
    draft = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2027-01"})["liquidacion"]["id"]
    with pytest.raises(service.ComunidadError, match="expensa_no_encontrada"):
        expensas.expensa_de_unidad(db.session, first, torre, draft, ids["U2"])
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    url = f"/api/v1/comunidades/{torre}/expensas/liquidaciones/{lid}/unidades/{ids['U2']}"
    assert panel.client.get(url).status_code in (401, 403)
    assert panel.client.get(url + q, headers=panel.auth).get_json()["expensa"]["interes"] == "7.00"


def test_reminders_list_who_owes_with_a_ready_message(http):
    from models import TenantProfile, db
    from services import comunidades as service
    from services import comunidades_expensas as expensas
    service.ensure_schema(db.engine)
    first = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Aviso"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "1A", "coeficiente": "50"}, {"codigo": "1B", "coeficiente": "50"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Lía Demo", "unidad": "1A", "telefono": "5491155550111"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "1000"})
    expensas.emitir(db.session, first, torre, lid)
    expensas.registrar_pago(db.session, first, torre, {"unidad": "1B", "importe": "500"})
    out = expensas.recordatorios(db.session, first, torre)
    assert [(r["unidad"], r["estado"]) for r in out["recordatorios"]] == [("1A", "vencido")]
    aviso = out["recordatorios"][0]
    assert aviso["telefono"] == "5491155550111" and "Hola Lía" in aviso["mensaje"] and "$ 500,00 vencidos" in aviso["mensaje"]
