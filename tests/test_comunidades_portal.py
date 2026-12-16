"""Portal del vecino: a personal signed link that opens every place of one phone number, and nothing else."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_expensas as expensas
from services import comunidades_operacion as operacion
from services import comunidades_portal as portal
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_portal_shows_only_my_places(panel):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    club = service.crear_comunidad(db.session, first, {"nombre": "Club Ribera", "tipo": "club"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "50"}, {"codigo": "U2", "coeficiente": "50"}])
    service.cargar_unidades(db.session, first, club, [{"codigo": "Socio 7", "coeficiente": "100"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550101"},
                                                       {"nombre": "Otro Vecino", "unidad": "U2", "telefono": "5491155550202"}])
    service.cargar_personas(db.session, first, club, [{"nombre": "Ana Ejemplo", "unidad": "Socio 7", "telefono": "5491155550101"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Ascensor", "importe": "1000"})
    expensas.emitir(db.session, first, torre, lid)
    operacion.publicar_aviso(db.session, first, torre, {"titulo": "Corte de agua", "cuerpo": "El jueves."})
    operacion.registrar_reclamo(db.session, first, torre, {"asunto": "Pérdida en el pasillo", "unidad": "U1"})
    operacion.registrar_reclamo(db.session, first, torre, {"asunto": "Ruido del vecino", "unidad": "U2"})
    db.session.commit()

    token = portal.token(first, "+54 9 11 5555-0101")
    vista = portal.vista_portal(db.session, token)["portal"]
    assert portal.vista_portal(db.session, vista["renovado"])["portal"]["nombre"] == "Ana"
    assert vista["nombre"] == "Ana" and [l["comunidad"] for l in vista["lugares"]] == ["Club Ribera", "Torre Clara"]
    torre_v = [l for l in vista["lugares"] if l["comunidad"] == "Torre Clara"][0]
    assert torre_v["cuenta"]["saldo"] == "500.00" and torre_v["avisos"][0]["titulo"] == "Corte de agua"
    assert [r["asunto"] for r in torre_v["reclamos"]] == ["Pérdida en el pasillo"]
    texto = str(vista)
    assert "Otro Vecino" not in texto and "Ruido del vecino" not in texto and "5491155550202" not in texto

    for malo in ("x" * 20, token[:-3] + "abc", None):
        with pytest.raises(service.ComunidadError, match="enlace_no_valido"):
            portal.vista_portal(db.session, malo)
    with pytest.raises(service.ComunidadError, match="portal_sin_lugares"):
        portal.vista_portal(db.session, portal.token(second, "5491155550101"))

    # The chat hands out the link to the number that writes.
    out = conversacion.responder_por_telefono(db.session, first, "5491155550101", "quiero mi portal")
    assert "/vecino/" in out["mensajes"][0]["texto"]

    res = panel.client.get(f"/api/v1/comunidades/vecino/{token}")
    assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
    persona = [p for u in service.detalle(db.session, first, torre)["unidades"] for p in u.get("personas", []) if p["nombre"] == "Ana Ejemplo"]
    if persona:
        slug = TenantProfile.query.get(first).slug
        r = panel.client.get(f"/api/v1/comunidades/{torre}/personas/{persona[0]['id']}/portal?tenant_slug={slug}", headers=panel.auth)
        assert r.status_code == 200 and "/vecino/" in r.get_json()["url"]


def test_invitaciones_al_portal(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Invitaciones"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "1A"}, {"codigo": "1B"}, {"codigo": "2A"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "1A", "telefono": "5491155551001"},
        {"nombre": "Ana Ejemplo", "unidad": "1B", "telefono": "5491155551001"}, {"nombre": "Beto Ejemplo", "unidad": "2A"}])
    db.session.commit()
    r = panel.client.get(f"/api/v1/comunidades/{torre}/portal/invitaciones?tenant_slug={t.slug}", headers=panel.auth).get_json()
    assert len(r["invitaciones"]) == 1 and r["sin_telefono"] == 1
    fila = r["invitaciones"][0]
    assert fila["url"] in fila["mensaje"] and fila["mensaje"].startswith("Hola Ana: ya tenés tu portal de vecino de Torre Invitaciones")


def test_codigo_de_retiro_de_paquetes(panel):
    from services import comunidades_porteria as porteria
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Paquetes"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "1A"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "1A", "telefono": "5491155551301"}])
    paquete = porteria.recibir(db.session, t.id, torre, {"unidad": "1A", "descripcion": "Caja de Mercado Libre"})
    db.session.commit()
    lugar = portal.vista_portal(db.session, portal.token(t.id, "5491155551301"))["portal"]["lugares"][0]
    codigo = lugar["paquetes"][0]["codigo"]
    assert len(codigo) == 4 and codigo.isdigit()
    pid = lugar["paquetes"][0]["id"]
    otro = f"{(int(codigo) + 1) % 10000:04d}"
    url = f"/api/v1/comunidades/{torre}/encomiendas/{pid}/entregar?tenant_slug={t.slug}"
    assert panel.client.post(url, headers=panel.auth, json={"codigo": otro}).get_json()["reason_code"] == "encomienda_codigo_incorrecto"
    assert panel.client.post(url, headers=panel.auth, json={"codigo": codigo}).status_code == 201
