"""Obras: from the vote that decided it to the last photo, the same story for the panel and the portal."""
import io

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_obras as obras
from services import comunidades_portal as portal
from services import comunidades_vida as vida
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


def test_obra_de_punta_a_punta(panel, monkeypatch):
    first = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, first.id, {"nombre": "Torre Obras"}).id
    service.cargar_unidades(db.session, first.id, torre, [{"codigo": "U1", "coeficiente": "100"}])
    service.cargar_personas(db.session, first.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550401"}])
    votacion = vida.abrir_votacion(db.session, first.id, torre, {"pregunta": "¿Pintamos el hall?", "opciones": ["Sí", "No"]})["votacion"]
    db.session.commit()

    res = panel.client.post(f"/api/v1/comunidades/{torre}/obras?tenant_slug={first.slug}", headers=panel.auth,
                            json={"titulo": "Pintura del hall", "presupuesto": "850000", "proveedor": "Pinturas Demo",
                                  "votacion_id": votacion["id"], "fin_estimado": "2027-02-28"})
    assert res.status_code == 201, res.get_json()
    obra = res.get_json()["obra"]
    assert obra["estado"] == "planificada" and obra["presupuesto"] == "850000.00"

    r = panel.client.post(f"/api/v1/comunidades/{torre}/obras/{obra['id']}/novedades?tenant_slug={first.slug}", headers=panel.auth,
                          json={"texto": "Arrancó el lijado de paredes.", "avance": 30})
    o = r.get_json()["obra"]
    assert o["estado"] == "en_curso" and o["inicio"] and o["novedades"][0]["texto"] == "Arrancó el lijado de paredes."

    monkeypatch.setattr("services.private_attachment_storage.private_attachment_storage", lambda: Guardado())
    r = panel.client.post(f"/api/v1/comunidades/{torre}/obras/{obra['id']}/fotos?tenant_slug={first.slug}", headers=panel.auth,
                          data={"momento": "antes", "archivo": (io.BytesIO(JPEG), "hall.jpg")}, content_type="multipart/form-data")
    assert r.status_code == 201 and r.get_json()["obra"]["fotos"][0]["momento"] == "antes"
    assert "r2-private" not in str(r.get_json())
    r = panel.client.post(f"/api/v1/comunidades/{torre}/obras/{obra['id']}/fotos?tenant_slug={first.slug}", headers=panel.auth,
                          data={"momento": "antes", "archivo": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf")}, content_type="multipart/form-data")
    assert r.status_code == 400

    with pytest.raises(service.ComunidadError, match="obra_avance_invalido"):
        obras.avanzar(db.session, first.id, torre, obra["id"], {"texto": "x", "avance": 120})
    fin = obras.avanzar(db.session, first.id, torre, obra["id"], {"texto": "¡Terminada!", "avance": 100})["obra"]
    assert fin["estado"] == "terminada" and fin["terminada_en"]
    db.session.commit()

    lugar = portal.vista_portal(db.session, portal.token(first.id, "5491155550401"))["portal"]["lugares"][0]
    assert lugar["obras"][0]["titulo"] == "Pintura del hall" and lugar["obras"][0]["decidida_en"] == "¿Pintamos el hall?"
    assert len(lugar["obras"][0]["novedades"]) == 3
    monkeypatch.setattr("services.comunidades_cuentas.abrir_archivo", lambda ref: "https://firmado.example/foto")
    token = portal.token(first.id, "5491155550401")
    r = panel.client.get(f"/api/v1/comunidades/vecino/{token}/obras/{torre}/{obra['id']}/fotos/0")
    assert r.status_code == 200 and r.get_json()["url"].startswith("https://")
    r = panel.client.get(f"/api/v1/comunidades/vecino/{token}/obras/{torre}/{obra['id']}/fotos/5")
    assert r.status_code == 404
