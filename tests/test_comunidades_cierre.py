"""The month closes by itself, with what the ledger holds and nothing else."""
from datetime import datetime, timezone

from models import MunicipioTicket, db
from models_comunidades import ComunidadReclamo, ComunidadUnidad
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_fondo as fondo
from services.comunidades_cierre import cierre
from tests.test_comunidades_historial import panel  # noqa: F401
from tests.test_comunidades_libro import _periodo
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def test_el_mes_se_resume_solo(panel, monkeypatch):  # noqa: F811
    from datetime import date
    monkeypatch.setattr("services.comunidades_cierre.hoy_local", lambda: date(2026, 12, 3))
    t, c = panel.t.id, panel.mirador
    unidad = db.session.query(ComunidadUnidad).filter_by(comunidad_id=c).one()
    unidad.coeficiente = 100
    db.session.commit()
    _periodo(t, c, "2026-10", [{"concepto": "Limpieza", "rubro": "mantenimiento", "importe": "80000"},
                               {"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "20000"}])
    _periodo(t, c, "2026-11", [{"concepto": "Ascensor", "rubro": "mantenimiento", "importe": "50000"},
                               {"concepto": "Fondo de reserva", "rubro": "fondo_de_reserva", "importe": "10000"}])
    _periodo(t, c, "2026-12", [{"concepto": "Pintura", "rubro": "mantenimiento", "importe": "900000"}], emitir=False)
    pagar = lambda importe, fecha: expensas.registrar_pago(db.session, t, c, {"unidad": "3B", "importe": importe, "fecha": fecha, "medio": "efectivo"})  # noqa: E731
    pagar("40000", "2026-10-31"); pagar("70000", "2026-11-30"); pagar("5000", "2026-12-01")
    malo = pagar("999", "2026-11-06")
    expensas.anular_pago(db.session, t, c, malo["pago"]["id"])
    fondo.registrar(db.session, t, c, {"tipo": "uso", "concepto": "Bomba", "importe": "12000", "fecha": "2026-11-20"})
    db.session.commit()

    vista = panel.client.get(f"/api/v1/comunidades/tablero/cierre{panel.q}", headers=panel.auth).get_json()["cierre"]
    assert (vista["mes"], vista["anterior"], vista["cerrado"]) == ("2026-11", "2026-10", True)
    fila = next(f for f in vista["comunidades"] if f["id"] == c)
    assert (fila["cobrado"], fila["pagos"], fila["cobrado_antes"]) == ("70000.00", 1, "40000.00")
    assert (fila["gastado"], fila["gastado_antes"]) == ("60000.00", "100000.00")
    assert fila["rubros"][0] == {"rubro": "mantenimiento", "importe": "50000.00"}
    # 100.000 + 60.000 charged − 110.000 paid by the last day of November.
    assert (fila["a_cobrar"], fila["unidades_con_deuda"], fila["fondo"]) == ("50000.00", 1, "18000.00")

    # An unfinished month says it has no issued period; it never shows a draft as spent.
    diciembre = panel.client.get(f"/api/v1/comunidades/tablero/cierre{panel.q}&mes=2026-12", headers=panel.auth).get_json()["cierre"]
    assert diciembre["cerrado"] is False and next(f for f in diciembre["comunidades"] if f["id"] == c)["gastado"] is None
    for malo_q in ("2027-01", "2026-13", "noviembre", "0000-00"):
        assert panel.client.get(f"/api/v1/comunidades/tablero/cierre{panel.q}&mes={malo_q}", headers=panel.auth).status_code == 400
    # An employee sees only their communities, and another organization sees none of these.
    assert cierre(db.session, t, set())["comunidades"] == [] and cierre(db.session, t, {c})["comunidades"][0]["id"] == c
    assert all(f["id"] != c for f in cierre(db.session, t + 999)["comunidades"])


def test_los_reclamos_se_cuentan_en_el_mes_en_que_llegaron(panel, monkeypatch):  # noqa: F811
    from datetime import date
    monkeypatch.setattr("services.comunidades_cierre.hoy_local", lambda: date(2026, 12, 3))
    for _ in range(3):
        assert panel.client.post(f"/api/v1/comunidades/{panel.mirador}/reclamos{panel.q}", headers=panel.auth,
                                 json={"asunto": "Pérdida de agua", "unidad": "3B"}).status_code in (200, 201)
    filas = ComunidadReclamo.query.filter_by(comunidad_id=panel.mirador).order_by(ComunidadReclamo.id).all()
    # 23:30 on November 30th in Argentina is already December in UTC.
    for fila, cuando in zip(filas, (datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc), datetime(2026, 11, 10, tzinfo=timezone.utc),
                                    datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc))):
        fila.created_at = cuando
    db.session.get(MunicipioTicket, filas[1].ticket_id).estado = "resuelto"
    db.session.commit()
    fila = next(f for f in cierre(db.session, panel.t.id)["comunidades"] if f["id"] == panel.mirador)
    assert (fila["reclamos"], fila["reclamos_sin_resolver"], fila["con_datos"]) == (2, 1, True)
