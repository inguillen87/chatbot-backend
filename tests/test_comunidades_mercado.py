"""Marketplace vecinal: neighbours post with consent, see each other's posts, and the administration moderates."""
import io

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_portal as portal
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


class Guardado:
    def generate_key(self, nombre, slug):
        return f"{slug}/{nombre}"

    def upload_file_with_key(self, archivo, key, mime):
        return f"r2-private://bucket/{key}"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_mercado_vecinal(panel, monkeypatch):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Mercado"}).id
    barrio = service.crear_comunidad(db.session, t.id, {"nombre": "Barrio Mercado", "tipo": "barrio_cerrado"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "U1"}, {"codigo": "U2"}, {"codigo": "U3"}, {"codigo": "U4"}])
    service.cargar_unidades(db.session, t.id, barrio, [{"codigo": "L1"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550501"},
        {"nombre": "Beto Ejemplo", "unidad": "U2", "telefono": "5491155550502"},
        {"nombre": "Caro Ejemplo", "unidad": "U3", "telefono": "5491155550503"},
        {"nombre": "Dani Ejemplo", "unidad": "U4", "telefono": "5491155550504"}])
    service.cargar_personas(db.session, t.id, barrio, [{"nombre": "Eva Ejemplo", "unidad": "L1", "telefono": "5491155550505"}])
    db.session.commit()
    ana, beto, caro, dani, eva = (portal.token(t.id, f"549115555050{i}") for i in range(1, 6))
    url = "/api/v1/comunidades/vecino"

    r = panel.client.post(f"{url}/{ana}/mercado", json={"comunidad_id": torre, "tipo": "vendo", "titulo": "Bicicleta rodado 26", "precio": "45000"})
    assert r.status_code == 400 and r.get_json()["reason_code"] == "mercado_falta_consentimiento"
    r = panel.client.post(f"{url}/{ana}/mercado", json={"comunidad_id": torre, "tipo": "vendo", "categoria": "deportes",
        "titulo": "Bicicleta rodado 26", "precio": "45000", "acepto_mostrar_whatsapp": True})
    assert r.status_code == 201
    bici = r.get_json()["publicacion"]["id"]
    r = panel.client.post(f"{url}/{ana}/mercado", json={"comunidad_id": torre, "tipo": "regalo", "titulo": "Plantines de albahaca",
        "precio": "999", "alcance": "administracion", "acepto_mostrar_whatsapp": True})
    plantas = r.get_json()["publicacion"]["id"]

    monkeypatch.setattr("services.private_attachment_storage.private_attachment_storage", lambda: Guardado())
    r = panel.client.post(f"{url}/{ana}/mercado/{bici}/fotos", data={"comunidad_id": str(torre), "archivo": (io.BytesIO(JPEG), "b.jpg")},
                          content_type="multipart/form-data")
    assert r.status_code == 201 and r.get_json()["fotos"] == 1
    r = panel.client.post(f"{url}/{beto}/mercado/{bici}/fotos", data={"comunidad_id": str(torre), "archivo": (io.BytesIO(JPEG), "b.jpg")},
                          content_type="multipart/form-data")
    assert r.status_code == 404  # only the owner adds photos

    vista = panel.client.get(f"{url}/{beto}/mercado?comunidad_id={torre}").get_json()
    titulos = {p["titulo"]: p for p in vista["publicaciones"]}
    assert titulos["Bicicleta rodado 26"]["whatsapp"] == "https://wa.me/5491155550501" and titulos["Bicicleta rodado 26"]["vendedor"] == "Ana"
    assert titulos["Plantines de albahaca"]["precio"] is None  # a gift has no price
    assert "Ejemplo" not in str(vista)
    mias = panel.client.get(f"{url}/{ana}/mercado?comunidad_id={torre}").get_json()
    assert len(mias["mias"]) == 2 and not mias["publicaciones"] and "whatsapp" not in str(mias["mias"])

    # Another community of the administration sees only the administration-wide post.
    lejos = panel.client.get(f"{url}/{eva}/mercado?comunidad_id={barrio}").get_json()
    assert [p["titulo"] for p in lejos["publicaciones"]] == ["Plantines de albahaca"]
    assert panel.client.post(f"{url}/{eva}/mercado/{bici}", json={"comunidad_id": barrio, "accion": "interes"}).status_code == 404

    r = panel.client.post(f"{url}/{beto}/mercado/{bici}", json={"comunidad_id": torre, "accion": "interes"})
    assert r.get_json()["me_interesa"] is True and r.get_json()["interesados"] == 1
    assert panel.client.post(f"{url}/{beto}/mercado/{bici}", json={"comunidad_id": torre, "accion": "cerrar"}).status_code == 404
    assert panel.client.post(f"{url}/{beto}/mercado/{bici}", json={"comunidad_id": torre, "accion": "cerrada"}).status_code == 404

    for quien in (beto, caro, dani):
        panel.client.post(f"{url}/{quien}/mercado/{bici}", json={"comunidad_id": torre, "accion": "denunciar"})
    vista = panel.client.get(f"{url}/{caro}/mercado?comunidad_id={torre}").get_json()
    assert "Bicicleta rodado 26" not in str(vista["publicaciones"])

    mod = panel.client.get(f"/api/v1/comunidades/{torre}/mercado?tenant_slug={t.slug}", headers=panel.auth).get_json()
    assert mod["en_revision"] == 1 and mod["publicaciones"][0]["denuncias"] == 3
    r = panel.client.post(f"/api/v1/comunidades/{torre}/mercado/{bici}/restaurar?tenant_slug={t.slug}", headers=panel.auth)
    assert r.status_code == 201 and r.get_json()["publicacion"]["estado"] == "publicada"
    r = panel.client.post(f"{url}/{ana}/mercado/{bici}", json={"comunidad_id": torre, "accion": "reservada"})
    assert r.get_json()["publicacion"]["estado"] == "reservada"
    monkeypatch.setattr("services.comunidades_cuentas.abrir_archivo", lambda ref: "https://firmado.example/f")
    r = panel.client.get(f"{url}/{beto}/mercado/{bici}/fotos/0?comunidad_id={torre}")
    assert r.status_code == 200 and r.get_json()["url"].startswith("https://")


def test_perdidos_y_encontrados(panel):
    from services import comunidades_conversacion as conversacion
    from services.comunidades_conversacion import _intencion
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Perdidos"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "P1"}, {"codigo": "P2"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "P1", "telefono": "5491155551501"},
                                                      {"nombre": "Beto Ejemplo", "unidad": "P2", "telefono": "5491155551502"}])
    db.session.commit()
    ana, beto = portal.token(t.id, "5491155551501"), portal.token(t.id, "5491155551502")
    url = "/api/v1/comunidades/vecino"

    r = panel.client.post(f"{url}/{ana}/mercado", json={"comunidad_id": torre, "tipo": "perdido", "categoria": "llaves",
        "titulo": "Llavero rojo con 3 llaves", "descripcion": "Entre la cochera y el hall, el martes.", "precio": "500",
        "acepto_mostrar_whatsapp": True})
    assert r.status_code == 201
    llaves = r.get_json()["publicacion"]["id"]
    r = panel.client.post(f"{url}/{beto}/mercado", json={"comunidad_id": torre, "tipo": "encontrado", "titulo": "Anteojos de sol",
        "acepto_mostrar_whatsapp": True})
    assert r.status_code == 201

    vista = panel.client.get(f"{url}/{beto}/mercado?comunidad_id={torre}").get_json()
    p = next(x for x in vista["publicaciones"] if x["id"] == llaves)
    assert p["tipo_texto"] == "Perdí" and p["categoria_texto"] == "Llaves y documentos" and p["precio"] is None
    assert p["whatsapp"].startswith("https://wa.me/") and vista["tipos"]["encontrado"] == "Encontré"
    en = panel.client.get(f"{url}/{beto}/mercado?comunidad_id={torre}&idioma=en").get_json()
    assert next(x for x in en["publicaciones"] if x["id"] == llaves)["tipo_texto"] == "Lost"

    # The owner closes it when it is back.
    r = panel.client.post(f"{url}/{ana}/mercado/{llaves}", json={"comunidad_id": torre, "accion": "cerrada"})
    assert r.status_code in (200, 201)

    assert _intencion("Perdí mis llaves en la cochera") == "vecino_perdidos"
    assert _intencion("encontré un documento en el ascensor") == "vecino_perdidos"
    assert _intencion("hay una pérdida de agua en el baño") != "vecino_perdidos"
    texto = conversacion.responder_por_telefono(db.session, t.id, "5491155551501", "se me perdió el llavero")["mensajes"][0]["texto"]
    assert "perdiste" in texto and "documento" in texto
