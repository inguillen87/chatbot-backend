"""Communities day to day: claims placed in a community, notices and the administrator's board."""
import pytest

from models import MunicipioTicket, TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_operacion as operacion
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _setup():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Operación", "direccion": "Calle 1", "localidad": "Ciudad Demo"})
    vacia = service.crear_comunidad(db.session, first, {"nombre": "Barrio Vacío", "tipo": "barrio_cerrado"})
    ajena = service.crear_comunidad(db.session, second, {"nombre": "Ajena"})
    service.cargar_unidades(db.session, first, torre.id, [{"codigo": "1A", "coeficiente": "60"}, {"codigo": "1B", "coeficiente": "40"}])
    service.cargar_personas(db.session, first, torre.id, [
        {"nombre": "Ana Demo", "unidad": "1A", "telefono": "5491155550101"}, {"nombre": "Raúl Demo", "rol": "encargado"}])
    db.session.commit()
    return first, second, torre.id, vacia.id, ajena.id


def test_claims_are_created_by_the_ticket_engine_and_placed_in_their_community(panel):
    first, second, torre, vacia, ajena = _setup()
    ana = service.detalle(db.session, first, torre)["unidades"][0]["personas"][0]["id"]
    done = operacion.registrar_reclamo(db.session, first, torre, {
        "asunto": "Ascensor detenido", "categoria": "Ascensor", "unidad": "1a", "persona_id": ana})
    db.session.commit()
    ticket = db.session.get(MunicipioTicket, done["reclamo"]["ticket_id"])
    assert ticket.tenant_id == first and ticket.categoria and ticket.nombre_vecino == "Ana Demo"
    assert ticket.canal_ingreso == "Panel" and ticket.datos_extra["unidad"] == "1A"
    operacion.registrar_reclamo(db.session, first, torre, {"asunto": "Luz del palier"})
    db.session.commit()
    listed = operacion.reclamos(db.session, first, torre)
    assert [(r["asunto"], r["unidad"], r["abierto"]) for r in listed] == [("Luz del palier", None, True), ("Ascensor detenido", "1A", True)]
    for bad, code in (({"asunto": ""}, "comunidad_campo_invalido"), ({"asunto": "X", "categoria": "Inventada"}, "reclamo_campo_invalido"),
                      ({"asunto": "X", "unidad": "9Z"}, "reclamo_unidad_desconocida"),
                      ({"asunto": "X", "persona_id": 999999}, "reclamo_persona_desconocida"),
                      ({"asunto": "X", "unidad": "1B", "persona_id": ana}, "reclamo_persona_desconocida"),
                      ({"asunto": "X", "tenant_id": second}, "reclamo_campo_invalido")):
        with pytest.raises(service.ComunidadError, match=code):
            operacion.registrar_reclamo(db.session, first, torre, bad)
    for wrong in (lambda: operacion.registrar_reclamo(db.session, first, ajena, {"asunto": "X"}),
                  lambda: operacion.reclamos(db.session, second, torre)):
        with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
            wrong()
    assert MunicipioTicket.query.filter_by(tenant_id=first).count() == 2

    # A claim that arrives by a channel is placed by who wrote it, only when that is unambiguous.
    suelto = MunicipioTicket(tenant_id=first, asunto="Por WhatsApp", pregunta="x", estado="nuevo")
    db.session.add(suelto)
    db.session.commit()
    assert operacion.ubicar_reclamo_por_telefono(db.session, second, suelto.id, "5491155550101") is False
    assert operacion.ubicar_reclamo_por_telefono(db.session, first, suelto.id, "5491100000000") is False
    assert operacion.ubicar_reclamo_por_telefono(db.session, first, suelto.id, "+54 9 11 5555-0101") is True
    assert operacion.ubicar_reclamo_por_telefono(db.session, first, suelto.id, "5491155550101") is False
    db.session.commit()
    assert operacion.reclamos(db.session, first, torre)[0]["unidad"] == "1A"

    ticket.estado = "resuelto"
    db.session.commit()
    board = operacion.tablero(db.session, first)
    assert board["totales"] == {"unidades": 2, "personas": 2, "reclamos_abiertos": 2, "reclamos_total": 3,
                                "avisos_vigentes": 0, "comunidades": 2}
    fila = {c["nombre"]: c for c in board["comunidades"]}
    assert fila["Torre Operación"]["coeficientes_completos"] and fila["Torre Operación"]["unidades_sin_personas"] == 1
    assert fila["Barrio Vacío"]["reclamos_total"] == 0
    assert {(p["comunidad"], p["tarea"]) for p in board["pendientes"]} == {
        ("Barrio Vacío", "cargar_unidades"), ("Torre Operación", "cargar_personas")}
    assert [r["asunto"] for r in board["reclamos_recientes"]] == ["Por WhatsApp", "Luz del palier"]
    assert operacion.tablero(db.session, second)["totales"]["reclamos_total"] == 0


def test_notices_and_board_over_http(panel):
    first, second, torre, vacia, ajena = _setup()
    slug = db.session.get(TenantProfile, first).slug
    q = "?tenant_slug=" + slug
    base = f"/api/v1/comunidades/{torre}"
    assert panel.client.get("/api/v1/comunidades/tablero").status_code in (401, 403)
    made = panel.client.post(base + "/avisos" + q, headers=panel.auth, json={"titulo": "Corte de agua", "cuerpo": "Mañana de 9 a 12."})
    assert made.status_code == 201
    aviso = made.get_json()["aviso"]["id"]
    for bad in ({"titulo": "", "cuerpo": "x"}, {"titulo": "x", "cuerpo": " "}, {"titulo": "x", "cuerpo": "y", "estado": "z"}):
        assert panel.client.post(base + "/avisos" + q, headers=panel.auth, json=bad).get_json()["reason_code"] == "aviso_campo_invalido"
    assert panel.client.post(f"/api/v1/comunidades/{ajena}/avisos" + q, headers=panel.auth,
                             json={"titulo": "x", "cuerpo": "y"}).status_code == 404
    assert [a["titulo"] for a in panel.client.get(base + "/avisos" + q, headers=panel.auth).get_json()["avisos"]] == ["Corte de agua"]
    created = panel.client.post(base + "/reclamos" + q, headers=panel.auth, json={"asunto": "Portón roto", "categoria": "Seguridad"})
    assert created.status_code == 201 and created.get_json()["reclamo"]["nro_ticket"]
    board = panel.client.get("/api/v1/comunidades/tablero" + q, headers=panel.auth).get_json()
    assert board["tablero"]["totales"]["avisos_vigentes"] == 1 and board["tablero"]["totales"]["reclamos_abiertos"] == 1
    assert board["organizacion"]["slug"] == slug
    assert panel.client.post(f"{base}/avisos/{aviso}/archivar" + q, headers=panel.auth).status_code == 201
    assert panel.client.get(base + "/avisos" + q, headers=panel.auth).get_json()["avisos"] == []
    assert panel.client.post(f"/api/v1/comunidades/{vacia}/avisos/{aviso}/archivar" + q, headers=panel.auth).status_code == 404
