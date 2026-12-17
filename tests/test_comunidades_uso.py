"""Uso del portal: what the administration shows the assembly, month by month, without naming anyone."""
from datetime import date

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_operacion as operacion
from services import comunidades_portal as portal
from services import comunidades_vida as vida
from services.comunidades import hoy_local
from services.comunidades_uso import uso
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_uso_del_portal(panel):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Uso"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": f"U{i}", "coeficiente": "25"} for i in range(1, 5)])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155551101"},
                                                       {"nombre": "Beto Ejemplo", "unidad": "U2", "telefono": "5491155551102"}])
    hoy = hoy_local()
    periodo = f"{hoy.year:04d}-{hoy.month:02d}"
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": periodo, "vencimiento": hoy.isoformat()})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Gastos", "importe": "4000"})
    expensas.emitir(db.session, first, torre, lid)
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "1000", "fecha": hoy.isoformat()})
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U2", "importe": "500", "fecha": hoy.isoformat()})
    aviso = operacion.publicar_aviso(db.session, first, torre, {"titulo": "Corte de agua", "cuerpo": "Jueves de 9 a 12."})
    aviso_id = aviso["aviso"]["id"] if isinstance(aviso, dict) and "aviso" in aviso else aviso["id"]
    votacion = vida.abrir_votacion(db.session, first, torre, {"pregunta": "¿Pintamos el hall?", "opciones": ["Sí", "No"]})["votacion"]
    db.session.commit()

    token = portal.token(first, "5491155551101")
    portal.votar(db.session, token, {"comunidad_id": torre, "votacion_id": votacion["id"], "opcion": 0})
    portal.leer_avisos(db.session, token, {"comunidad_id": torre, "avisos": [aviso_id]})
    portal.leer_avisos(db.session, portal.token(first, "5491155551102"), {"comunidad_id": torre, "avisos": [aviso_id]})
    db.session.commit()

    datos = uso(db.session, first, hoy=hoy, comunidad_id=torre)
    assert len(datos["meses"]) == 6 and datos["meses"][-1] == periodo and datos["unidades"] == 4
    assert datos["activos"][-1] == {"periodo": periodo, "unidades": 2, "pct": 50}
    assert datos["pago_a_termino"][-1] == {"periodo": periodo, "al_dia": 1, "unidades": 4, "pct": 25}
    assert datos["participacion"]["votaron"] == 1 and datos["participacion"]["pct"] == 25
    assert datos["avisos"][0]["titulo"] == "Corte de agua" and datos["avisos"][0]["pct"] == 50
    assert datos["resumen"]["activos"] == 2 and datos["resumen"]["avisos_pct"] == 50 and datos["resumen"]["pago_a_termino_pct"] == 25
    assert "Ana" not in str(datos) and "U1" not in str(datos)  # never names a unit or a person

    # Another organization, an employee without the community, or someone else's community see nothing of it.
    assert uso(db.session, second, hoy=hoy)["unidades"] == 0
    assert uso(db.session, first, set(), hoy=hoy)["comunidades"] == []
    with pytest.raises(service.ComunidadError):
        uso(db.session, second, hoy=hoy, comunidad_id=torre)
    slug = TenantProfile.query.get(first).slug
    r = panel.client.get(f"/api/v1/comunidades/tablero/uso?tenant_slug={slug}&comunidad_id={torre}", headers=panel.auth)
    assert r.status_code == 200 and r.get_json()["resumen"]["activos"] == 2
    r = panel.client.get(f"/api/v1/comunidades/tablero/uso?tenant_slug={slug}", headers=panel.auth)
    assert r.status_code == 200 and any(c["id"] == torre for c in r.get_json()["comunidades"])
