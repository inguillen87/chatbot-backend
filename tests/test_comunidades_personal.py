"""Staff of a community: who works there and what happened, with dates and who loaded it."""
from datetime import date, timedelta

from tests.test_comunidades_historial import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def test_el_personal_queda_con_sus_novedades_y_quien_las_cargo(panel):
    base = f"/api/v1/comunidades/{panel.mirador}/personal"
    post = lambda ruta, cuerpo: panel.client.post(f"{ruta}{panel.q}", headers=panel.auth, json=cuerpo)
    alta = post(base, {"nombre": "  Ramón   Encargado Demo ", "puesto": "encargado", "ingreso": "2019-03-01", "horario": "Lunes a viernes de 7 a 15"})
    assert alta.status_code in (200, 201), alta.get_json()
    ramon = alta.get_json()["empleado"]["id"]
    otra = post(base, {"nombre": "Limpieza Demo", "puesto": "limpieza"}).get_json()["empleado"]["id"]
    hoy = date.today()
    assert post(f"{base}/novedades", {"empleado_id": ramon, "tipo": "vacaciones", "desde": (hoy - timedelta(days=1)).isoformat(),
                                      "hasta": (hoy + timedelta(days=5)).isoformat(), "nota": "Lo cubre el suplente"}).status_code in (200, 201)
    assert post(f"{base}/novedades", {"empleado_id": otra, "tipo": "recibo_entregado", "desde": hoy.isoformat()}).status_code in (200, 201)
    for malo, codigo in (({"nombre": "", "puesto": "encargado"}, 400), ({"nombre": "X", "puesto": "astronauta"}, 400),
                         ({"nombre": "X", "ingreso": "2999-01-01"}, 400)):
        assert post(base, malo).status_code == codigo
    for malo, codigo in (({"empleado_id": ramon, "tipo": "vacaciones", "desde": "2026-12-10", "hasta": "2026-12-01"}, 400),
                         ({"empleado_id": ramon, "tipo": "recibo_entregado", "desde": "2026-12-10", "hasta": "2026-12-11"}, 400),
                         ({"empleado_id": 999999, "tipo": "ausencia", "desde": "2026-12-10"}, 404),
                         ({"empleado_id": ramon, "tipo": "paseo", "desde": "2026-12-10"}, 400)):
        assert post(f"{base}/novedades", malo).status_code == codigo

    vista = panel.client.get(f"{base}{panel.q}", headers=panel.auth).get_json()
    por_nombre = {e["nombre"]: e for e in vista["empleados"]}
    r = por_nombre["Ramón Encargado Demo"]
    assert (r["puesto_texto"], r["ingreso"], r["ausente_hoy"], r["recibo_del_mes"]) == ("Encargado/a", "2019-03-01", True, False)
    assert r["novedades"][0]["tipo_texto"] == "Vacaciones" and r["novedades"][0]["nota"] == "Lo cubre el suplente" and r["novedades"][0]["quien"]
    assert por_nombre["Limpieza Demo"]["recibo_del_mes"] is True and por_nombre["Limpieza Demo"]["ausente_hoy"] is False
    assert vista["resumen"] == {"activos": 2, "ausentes_hoy": 1, "recibos_del_mes": 1}

    assert post(f"{base}/{otra}/baja", {}).status_code in (200, 201)
    despues = panel.client.get(f"{base}{panel.q}", headers=panel.auth).get_json()
    assert [e["nombre"] for e in despues["empleados"]] == ["Ramón Encargado Demo"]
    assert post(f"{base}/novedades", {"empleado_id": otra, "tipo": "ausencia", "desde": hoy.isoformat()}).status_code == 400
    historia = panel.client.get(f"/api/v1/comunidades/historial{panel.q}", headers=panel.auth).get_json()
    assert historia["cambios"][0]["accion"] == "Dio de baja a un empleado"
