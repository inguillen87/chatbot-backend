"""Rendición de cuentas: income, expenses, balances at the close and loose ends for a period."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from services.comunidades_rendicion import rendicion
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_rendicion(panel):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "50"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-10", "vencimiento": "2026-11-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Ascensor", "rubro": "ascensores", "proveedor": "Elevadores", "importe": "1500"})
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Luz", "rubro": "servicios", "importe": "500"})
    expensas.emitir(db.session, first, torre, lid)
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "1000", "fecha": "2026-11-05"})
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "400", "fecha": "2026-11-06", "medio": "efectivo"})
    db.session.commit()

    r = rendicion(db.session, first, torre, "2026-01-01", "2026-12-01")["rendicion"]
    assert r["resumen"] == {"ingresos": "1400.00", "egresos": "2000.00", "resultado": "-600.00", "a_cobrar_al_cierre": "600.00"}
    assert r["egresos_por_rubro"][0] == {"rubro": "ascensores", "importe": "1500.00"}
    assert r["proveedores"] == [{"proveedor": "Elevadores", "importe": "1500.00"}]
    assert {s["unidad"]: s["saldo"] for s in r["saldos"]} == {"U1": "0.00", "U2": "600.00"}
    assert r["saldos"][0]["titular"] == "Ana Ejemplo" and r["pendientes"]["gastos_sin_comprobante"] == 2
    assert [l["periodo"] for l in r["liquidaciones"]] == ["2026-10"]
    # Before the payments, everything was still owed.
    assert rendicion(db.session, first, torre, "2026-01-01", "2026-11-01")["rendicion"]["resumen"]["a_cobrar_al_cierre"] == "2000.00"
    for bad in (("2026-12-01", "2026-01-01"), ("x", None), ("2020-01-01", "2026-12-01")):
        with pytest.raises(service.ComunidadError, match="rendicion_fechas_invalidas"):
            rendicion(db.session, first, torre, *bad)
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        rendicion(db.session, second, torre)
    slug = TenantProfile.query.get(first).slug
    res = panel.client.get(f"/api/v1/comunidades/{torre}/rendicion?tenant_slug={slug}&desde=2026-01-01&hasta=2026-12-01", headers=panel.auth)
    assert res.status_code == 200 and res.get_json()["rendicion"]["resumen"]["ingresos"] == "1400.00"
