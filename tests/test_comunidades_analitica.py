"""The administration's dashboard numbers: debt by age, monthly collection, late payment and debtors."""
from datetime import date

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from services.comunidades_analitica import analitica
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_debt_by_age_collection_and_debtors(panel):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "50"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1"}])
    for periodo, vence in (("2026-09", "2026-10-10"), ("2026-11", "2026-12-10")):
        lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": periodo, "vencimiento": vence})["liquidacion"]["id"]
        expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Gastos", "importe": "2000"})
        expensas.emitir(db.session, first, torre, lid)
    # U2 pays its September share: what is left is November (5 days late). U1 owes both (66 days for the oldest).
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "1000", "fecha": "2026-10-05"})
    db.session.commit()

    datos = analitica(db.session, first, hoy=date(2026, 12, 15))["analitica"]
    tramos = {t["tramo"]: t for t in datos["antiguedad"]}
    assert tramos["61-90"] == {"tramo": "61-90", "importe": "1000.00", "unidades": 1}
    assert tramos["0-30"]["importe"] == "2000.00" and tramos["0-30"]["unidades"] == 1
    assert datos["morosidad"] == {"unidades_morosas": 2, "unidades": 2, "vencido": "3000.00", "pct": "100.0", "referencia_pct": "17"}
    assert datos["deudores"][0]["unidad"] == "U1" and datos["deudores"][0]["titular"] == "Ana Ejemplo" and datos["deudores"][0]["dias"] == 66
    serie = {m["periodo"]: m for m in datos["cobranza_mensual"]}
    assert serie["2026-09"]["emitido"] == "2000.00" and serie["2026-10"]["cobrado"] == "1000.00"
    assert datos["por_comunidad"][0]["cobranza_pct"] == "25.0"
    assert datos["pendientes"]["gastos_sin_comprobante"] == 1

    # Another organization and an employee without the community see nothing of it.
    assert analitica(db.session, second)["analitica"]["por_comunidad"] == []
    assert analitica(db.session, first, set())["analitica"]["deudores"] == []
    slug = TenantProfile.query.get(first).slug
    response = panel.client.get(f"/api/v1/comunidades/tablero/analitica?tenant_slug={slug}", headers=panel.auth)
    assert response.status_code == 200 and response.get_json()["analitica"]["morosidad"]["unidades_morosas"] == 2
