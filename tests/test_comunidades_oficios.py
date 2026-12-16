"""Red de oficios de confianza: recommendations shared across the administration, and points for them."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_portal as portal
from services import comunidades_proveedores as proveedores
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_red_de_oficios(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Oficios"}).id
    club = service.crear_comunidad(db.session, t.id, {"nombre": "Club Oficios", "tipo": "club"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "U1"}, {"codigo": "U2"}, {"codigo": "U3"}, {"codigo": "U4"}])
    service.cargar_unidades(db.session, t.id, club, [{"codigo": "Socio 1"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550601"},
        {"nombre": "Beto Ejemplo", "unidad": "U2", "telefono": "5491155550602"},
        {"nombre": "Caro Ejemplo", "unidad": "U3", "telefono": "5491155550603"}])
    service.cargar_personas(db.session, t.id, club, [{"nombre": "Eva Ejemplo", "unidad": "Socio 1", "telefono": "5491155550605"}])
    proveedores.guardar_proveedor(db.session, t.id, {"nombre": "Limpiezas Demo SRL", "rubro": "limpieza", "telefono": "11 5555 0699"})
    db.session.commit()
    ana, beto, caro, eva = (portal.token(t.id, f"549115555060{i}") for i in (1, 2, 3, 5))
    url = "/api/v1/comunidades/vecino"

    nuevo = {"comunidad_id": torre, "nombre": "Raúl el plomero", "oficio": "plomero", "telefono": "11 5555-0610", "estrellas": 5,
             "comentario": "Vino en el día y dejó todo limpio."}
    r = panel.client.post(f"{url}/{ana}/oficios", json=nuevo)
    assert r.status_code == 400 and r.get_json()["reason_code"] == "oficio_falta_confirmacion"
    r = panel.client.post(f"{url}/{ana}/oficios", json={**nuevo, "confirmo_contacto_comercial": True})
    assert r.status_code == 201
    raul = r.get_json()["oficio"]["id"]
    # The same phone is the same person: Beto's recommendation lands on Raúl.
    r = panel.client.post(f"{url}/{beto}/oficios", json={**nuevo, "nombre": "Raul", "estrellas": 4, "comentario": None, "confirmo_contacto_comercial": True})
    assert r.get_json()["oficio"] == {"id": raul, "estrellas": 4.5, "recomendaciones": 2}
    r = panel.client.post(f"{url}/{ana}/oficios", json={"comunidad_id": torre, "oficio_id": raul, "estrellas": 4})
    assert r.get_json()["oficio"]["recomendaciones"] == 2  # one per unit

    red = panel.client.get(f"{url}/{eva}/oficios?comunidad_id={club}").get_json()  # another community of the administration
    o = red["oficios"][0]
    assert o["nombre"] == "Raúl el plomero" and o["estrellas"] == 4.0 and o["whatsapp"] == "https://wa.me/5491155550610"
    assert red["de_la_administracion"][0]["nombre"] == "Limpiezas Demo SRL" and red["de_la_administracion"][0]["de_la_administracion"]
    assert "Ejemplo" not in str(red) and "unidad_id" not in str(red)
    assert panel.client.get(f"{url}/{eva}/oficios?comunidad_id={club}&oficio=gasista").get_json()["oficios"] == []

    puntos = portal.vista_portal(db.session, ana)["portal"]["lugares"][0]["participacion"]
    assert puntos["total"] == 10 and any(m["id"] == "buen_dato" and m["ganada"] for m in puntos["medallas"])

    for quien in (ana, beto, caro):
        panel.client.post(f"{url}/{quien}/oficios/{raul}/denunciar", json={"comunidad_id": torre})
    assert panel.client.get(f"{url}/{eva}/oficios?comunidad_id={club}").get_json()["oficios"] == []
    mod = panel.client.get(f"/api/v1/comunidades/oficios?tenant_slug={t.slug}", headers=panel.auth).get_json()
    assert mod["en_revision"] == 1 and mod["oficios"][0]["denuncias"] == 3
    r = panel.client.post(f"/api/v1/comunidades/oficios/{raul}/restaurar?tenant_slug={t.slug}", headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["oficio"]["estado"] == "activo"
