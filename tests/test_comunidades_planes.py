"""Payment plans: equal instalments, progress from payments, one plan in force, and the neighbour's chat."""
from datetime import date

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_expensas as expensas
from services import comunidades_planes as planes
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_plan_instalments_progress_and_chat(panel, monkeypatch):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "50"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-10", "vencimiento": "2026-11-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Gastos", "importe": "2000.01"})
    expensas.emitir(db.session, first, torre, lid)
    db.session.commit()

    assert planes.cuotas_de(planes.Decimal("1000.01"), 3) == [planes.Decimal("333.33"), planes.Decimal("333.33"), planes.Decimal("333.35")]
    for bad, code in (({"unidad": "U9", "cuotas": 3}, "plan_unidad_desconocida"), ({"unidad": "U1", "cuotas": 1}, "plan_cuotas_invalidas"),
                      ({"unidad": "U1", "cuotas": "3"}, "plan_cuotas_invalidas"), ({"unidad": "U1", "cuotas": 3, "primera": "2020-01-01"}, "plan_fecha_invalida"),
                      ({"unidad": "U1", "cuotas": 3, "otra": 1}, "plan_campo_invalido")):
        with pytest.raises(service.ComunidadError, match=code):
            planes.crear(db.session, first, torre, bad)
    plan = planes.crear(db.session, first, torre, {"unidad": "u1", "cuotas": 3})["plan"]
    assert (plan["deuda"], plan["importe_cuota"], plan["cuotas_pagadas"], plan["estado"]) == ("1000.01", "333.33", 0, "vigente")
    assert [c["importe"] for c in plan["calendario"]] == ["333.33", "333.33", "333.35"]
    with pytest.raises(service.ComunidadError, match="plan_ya_vigente"):
        planes.crear(db.session, first, torre, {"unidad": "U1", "cuotas": 6})
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        planes.planes(db.session, second, torre)

    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "700"})
    db.session.commit()
    ahora = planes.planes(db.session, first, torre)[0]
    assert ahora["cuotas_pagadas"] == 2 and ahora["proxima"]["numero"] == 3 and ahora["pagado"] == "700.00"

    # The neighbour asks about it in the chat.
    unidad = [u for u in service.detalle(db.session, first, torre)["unidades"] if u["codigo"] == "U1"][0]["id"]
    texto = " ".join(m["texto"] for m in conversacion.responder(db.session, first, torre, unidad, "quiero ver mi plan de pagos", simular=True)["mensajes"])
    assert "3 cuotas" in texto and "2 pagas" in texto
    otra = [u for u in service.detalle(db.session, first, torre)["unidades"] if u["codigo"] == "U2"][0]["id"]
    texto = " ".join(m["texto"] for m in conversacion.responder(db.session, first, torre, otra, "puedo pagar en cuotas?", simular=True)["mensajes"])
    assert "plan de pagos" in texto

    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "300.01"})
    assert planes.planes(db.session, first, torre)[0]["estado"] == "cumplido"
    planes.anular(db.session, first, torre, ahora["id"])
    assert planes.planes(db.session, first, torre) == []

    slug = TenantProfile.query.get(first).slug
    response = panel.client.post(f"/api/v1/comunidades/{torre}/planes?tenant_slug={slug}", headers=panel.auth, json={"unidad": "U2", "cuotas": 4})
    assert response.status_code == 201 and response.get_json()["plan"]["cuotas"] == 4
