"""The WhatsApp assistant answers about works, trusted trades and the neighbours' market."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_obras as obras
from services import comunidades_oficios as oficios
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    return http


def test_chat_obras_oficios_mercado(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, t, {"nombre": "Torre Chat Vecindario"}).id
    service.cargar_unidades(db.session, t, torre, [{"codigo": "U1"}])
    service.cargar_personas(db.session, t, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155550701"}])
    obra = obras.crear(db.session, t, torre, {"titulo": "Pintura del hall"})["obra"]
    obras.avanzar(db.session, t, torre, obra["id"], {"texto": "Terminaron de lijar.", "avance": 40})
    unidad = service.detalle(db.session, t, torre)["unidades"][0]["id"]
    oficios.recomendar(db.session, t, {"comunidad_id": torre, "unidad_id": unidad, "persona_id": None},
                       {"nombre": "Raúl el plomero", "oficio": "plomero", "telefono": "11 5555-0710", "estrellas": 5,
                        "confirmo_contacto_comercial": True})
    db.session.commit()

    def decir(texto):
        return conversacion.responder_por_telefono(db.session, t, "5491155550701", texto)["mensajes"][0]["texto"]

    texto = decir("¿cómo va la obra del hall?")
    assert "Pintura del hall" in texto and "40 %" in texto and "Terminaron de lijar." in texto
    texto = decir("necesito un plomero")
    assert "Raúl el plomero" in texto and "https://wa.me/5491155550710" in texto and "5.0 ★" in texto
    assert "Todavía nadie recomendó gas" in decir("conocen a un gasista?")
    assert "mercado vecinal" in decir("quiero vender una bici")
