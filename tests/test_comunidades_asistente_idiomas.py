"""The assistant answers a community in Brazil in Portuguese, and falls back to Spanish if translation fails."""
import json

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_idiomas as idiomas
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    return http


def test_asistente_en_portugues(panel, monkeypatch):
    t = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, t, {"nombre": "Condomínio Jardim", "pais": "BR", "moneda": "BRL"}).id
    service.cargar_unidades(db.session, t, torre, [{"codigo": "101"}])
    service.cargar_personas(db.session, t, torre, [{"nombre": "Joana Exemplo", "unidad": "101", "telefono": "5511955551201"}])
    db.session.commit()
    vistos = []

    def falso_llm(sistema, usuario):
        datos = json.loads(usuario)
        vistos.append(datos)
        if "texto" in datos:
            return json.dumps({"es": "¿cuánto debo?"})
        return json.dumps({"mensajes": [{"texto": "PT: " + m["texto"], "botones": ["Botão " + str(i) for i, _ in enumerate(m["botones"])]}
                                        for m in datos["mensajes"]]})

    monkeypatch.setattr(idiomas, "_llm", falso_llm)
    out = conversacion.responder_por_telefono(db.session, t, "5511955551201", "quanto eu devo?")
    assert vistos[0] == {"texto": "quanto eu devo?"}
    assert out["mensajes"][0]["texto"].startswith("PT: ")
    assert all(b["titulo"].startswith("Botão") and len(b["titulo"]) <= 20 for b in out["mensajes"][0]["botones"])
    assert all(b["id"].startswith("vecino_") for b in out["mensajes"][0]["botones"])  # actions stay the same

    # A button tap is not translated; a broken translation leaves Spanish.
    vistos.clear()
    monkeypatch.setattr(idiomas, "_llm", lambda s, u: "no es json")
    out = conversacion.responder_por_telefono(db.session, t, "5511955551201", "vecino_saldo")
    assert not out["mensajes"][0]["texto"].startswith("PT: ")
