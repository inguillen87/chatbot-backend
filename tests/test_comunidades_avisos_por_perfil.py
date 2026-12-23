"""A notice for owners reaches owners only — on every surface a neighbour reads, and by WhatsApp."""
from models import db
from models_comunidades import ComunidadEnvio, ComunidadPersona
from services import comunidades as service
from services import comunidades_operacion as operacion
from services.comunidades_conversacion import responder
from services.comunidades_vecino import vista
from tests.test_comunidades_historial import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def _textos(resultado):
    return " ".join(m["texto"] for m in resultado["mensajes"])


def test_un_aviso_para_propietarios_no_lo_ve_el_inquilino(panel):
    t, c = panel.t.id, panel.mirador
    service.cargar_personas(db.session, t, c, [
        {"nombre": "Dueña Demo", "rol": "propietario", "unidad": "3B", "telefono": "+54 9 261 555 0101"},
        {"nombre": "Inquilino Demo", "rol": "inquilino", "unidad": "3B", "telefono": "+54 9 261 555 0102"}])
    db.session.commit()
    base = f"/api/v1/comunidades/{c}/avisos{panel.q}"
    for cuerpo in ({"titulo": "Corte de agua", "cuerpo": "Martes de 9 a 13."},
                   {"titulo": "Asamblea extraordinaria", "cuerpo": "Se vota la obra del frente.", "destinatarios": "propietarios"},
                   {"titulo": "Renovación de contratos", "cuerpo": "Traé tu contrato vigente.", "destinatarios": "inquilinos"}):
        assert panel.client.post(base, headers=panel.auth, json=cuerpo).status_code in (200, 201)
    assert panel.client.post(base, headers=panel.auth, json={"titulo": "x", "cuerpo": "y", "destinatarios": "vecinos"}).status_code == 400

    personas = {p.rol: p for p in db.session.query(ComunidadPersona).filter_by(comunidad_id=c)}
    unidad = personas["propietario"].unidad_id
    ve = lambda rol: " ".join(m["texto"] for m in vista(db.session, t, c, unidad, rol=rol)["mensajes"] if m["tipo"] == "aviso")
    # Only two notices fit in the chat view; what matters is who may see which.
    assert "Asamblea extraordinaria" in ve("propietario") and "Renovación de contratos" not in ve("propietario")
    assert "Renovación de contratos" in ve("inquilino") and "Asamblea extraordinaria" not in ve("inquilino")
    # Where nobody can tell who reads (the unit alone), only the notice for everyone.
    assert ve(None) == "📣 Corte de agua\nMartes de 9 a 13."
    chat = lambda persona: _textos(responder(db.session, t, c, unidad, "avisos", {}, persona_id=persona, simular=True))
    assert "Asamblea extraordinaria" in chat(personas["propietario"].id)
    assert "Asamblea extraordinaria" not in chat(personas["inquilino"].id) and "Renovación de contratos" in chat(personas["inquilino"].id)
    assert "Asamblea" not in chat(None) and "Renovación" not in chat(None)

    # By WhatsApp each notice is queued for its people only.
    quien = {p.id: p.rol for p in personas.values()}
    por_aviso = {}
    for envio in db.session.query(ComunidadEnvio).filter_by(comunidad_id=c):
        por_aviso.setdefault(envio.valores[1], set()).add(quien[envio.persona_id])
    assert por_aviso == {"Corte de agua": {"propietario", "inquilino"}, "Asamblea extraordinaria": {"propietario"},
                         "Renovación de contratos": {"inquilino"}}

    lista = {a["titulo"]: a for a in operacion.avisos(db.session, t, c)}
    assert lista["Asamblea extraordinaria"]["destinatarios_texto"] == "Solo propietarios" and lista["Asamblea extraordinaria"]["unidades"] == 1
    assert lista["Corte de agua"]["destinatarios"] == "todos"

    # The personal portal knows the person, so it follows the same rule.
    from services.comunidades import hoy_local
    from services.comunidades_portal import _lugar
    en_portal = lambda rol: str(_lugar(db.session, t, {"comunidad_id": c, "unidad_id": unidad, "rol": rol, "persona_id": personas[rol].id,
                                                      "nombre": personas[rol].nombre, "comunidad": "Edificio Mirador", "unidad": "3B"}, hoy_local()))
    assert "Asamblea extraordinaria" in en_portal("propietario") and "Renovación de contratos" not in en_portal("propietario")
    assert "Asamblea extraordinaria" not in en_portal("inquilino") and "Renovación de contratos" in en_portal("inquilino")
