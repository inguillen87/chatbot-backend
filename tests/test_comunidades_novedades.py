"""Novedades: one public page with the month at a glance, no personal data."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_cuentas as cuentas
from services import comunidades_expensas as expensas
from services import comunidades_obras as obras
from services import comunidades_operacion as operacion
from services import comunidades_vida as vida
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    return http


def test_novedades_del_mes(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, t, {"nombre": "Torre Novedades"}).id
    service.cargar_unidades(db.session, t, torre, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "50"}])
    service.cargar_personas(db.session, t, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155551501"}])
    lid = expensas.abrir_liquidacion(db.session, t, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, t, torre, lid, {"concepto": "Ascensor", "importe": "1000"})
    expensas.emitir(db.session, t, torre, lid)
    obras.crear(db.session, t, torre, {"titulo": "Pintura del hall"})
    operacion.publicar_aviso(db.session, t, torre, {"titulo": "Corte de agua", "cuerpo": "El jueves."})
    v = vida.abrir_votacion(db.session, t, torre, {"pregunta": "¿Pintamos?", "opciones": ["Sí", "No"]})["votacion"]
    vida.votar(db.session, t, torre, v["id"], {"unidad": "U1", "opcion": 0})
    vida.cerrar_votacion(db.session, t, torre, v["id"])
    db.session.commit()

    r = panel.client.get(f"/api/v1/comunidades/novedades/{cuentas.token(t, torre)}")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    n = r.get_json()["novedades"]
    assert n["comunidad"] == "Torre Novedades" and n["gastos"]["total"] == "1000.00" and n["gastos"]["mayor"]["concepto"] == "Ascensor"
    assert n["obras"][0]["titulo"] == "Pintura del hall" and n["avisos"][0]["titulo"] == "Corte de agua"
    assert n["votaciones"][0]["ganadora"] == "Sí"
    assert "Ana" not in str(n) and "5491155551501" not in str(n)
    assert panel.client.get("/api/v1/comunidades/novedades/xxxxxxxxxxxxxx").status_code == 404


def test_el_asistente_manda_las_novedades(panel):
    from services import comunidades_conversacion as conversacion
    t = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, t, {"nombre": "Torre Novedades Chat"}).id
    service.cargar_unidades(db.session, t, torre, [{"codigo": "U1"}])
    service.cargar_personas(db.session, t, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155551601"}])
    db.session.commit()
    texto = conversacion.responder_por_telefono(db.session, t, "5491155551601", "¿hay novedades?")["mensajes"][0]["texto"]
    assert "/novedades/" in texto
