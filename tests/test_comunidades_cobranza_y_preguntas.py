"""Collection steps leave a trail, and frequent questions are answered with the administration's own words."""
from datetime import date, timedelta

from models import db
from models_comunidades import ComunidadPregunta
from services import comunidades_cobranza as cobranza
from services import comunidades_preguntas as faq
from services.comunidades import ComunidadError
from services.comunidades_conversacion import responder
from tests.test_comunidades_historial import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401
import pytest


def test_una_gestion_queda_con_su_compromiso_y_quien_la_hizo(panel):
    base = f"/api/v1/comunidades/{panel.mirador}/cobranza/gestiones{panel.q}"
    manana = (date.today() + timedelta(days=3)).isoformat()
    r = panel.client.post(base, headers=panel.auth, json={"unidad": "3B", "tipo": "llamada", "resultado": "promete_pagar",
                                                          "nota": "Paga  con el aguinaldo", "compromiso_fecha": manana, "compromiso_importe": "50000"})
    assert r.status_code in (200, 201), r.get_json()
    vista = panel.client.get(base, headers=panel.auth).get_json()
    paso = vista["unidades"][0]["gestiones"][0]
    assert (paso["tipo_texto"], paso["resultado_texto"], paso["nota"], paso["compromiso_importe"]) == (
        "Llamada", "Se comprometió a pagar", "Paga con el aguinaldo", "50000.00")
    assert paso["quien"] and paso["compromiso_vencido"] is False
    # A promise needs «se comprometió»; a past date or an unknown unit is refused.
    for malo, codigo in (({"unidad": "3B", "tipo": "llamada", "resultado": "sin_respuesta", "compromiso_fecha": manana}, 400),
                         ({"unidad": "3B", "tipo": "llamada", "resultado": "promete_pagar", "compromiso_fecha": "2020-01-01"}, 400),
                         ({"unidad": "9Z", "tipo": "llamada", "resultado": "otro"}, 404),
                         ({"unidad": "3B", "tipo": "paloma", "resultado": "otro"}, 400)):
        assert panel.client.post(base, headers=panel.auth, json=malo).status_code == codigo
    historia = panel.client.get(f"/api/v1/comunidades/historial{panel.q}", headers=panel.auth).get_json()
    assert historia["cambios"][0]["accion"] == "Registró una gestión de cobro"


def test_el_asistente_responde_con_las_palabras_de_la_administracion_o_calla(panel):
    t, c = panel.t.id, panel.mirador
    faq.guardar(db.session, t, c, {"pregunta": "¿Qué días pasa el recolector de residuos?", "respuesta": "Lunes, miércoles y viernes a las 20 h."})
    faq.guardar(db.session, t, c, {"pregunta": "¿Cuál es el horario de la pileta?", "respuesta": "De 9 a 21 h, todos los días."})
    db.session.commit()
    assert faq.responder(db.session, t, c, "che a que hora abre la pileta? cual es el horario") == "De 9 a 21 h, todos los días."
    assert faq.responder(db.session, t, c, "qué días pasan a buscar los residuos") == "Lunes, miércoles y viernes a las 20 h."
    assert faq.responder(db.session, t, c, "¿puedo tener un perro?") is None       # not loaded: silence, never a guess
    assert faq.responder(db.session, t, c, "hola") is None
    vista = faq.preguntas(db.session, t, c)
    assert [p["consultas"] for p in vista["preguntas"]] == [1, 1] and len(vista["mas_consultadas"]) == 2
    with pytest.raises(ComunidadError):
        faq.guardar(db.session, t, c, {"pregunta": "¿?", "respuesta": "x"})
    # Through the panel, and removed questions stop answering.
    base = f"/api/v1/comunidades/{c}/preguntas"
    r = panel.client.post(base + panel.q, headers=panel.auth, json={"pregunta": "¿Dónde dejo las llaves del SUM?", "respuesta": "En portería."})
    pid = r.get_json()["pregunta"]["id"]
    assert panel.client.delete(f"{base}/{pid}{panel.q}", headers=panel.auth).status_code in (200, 201)
    assert faq.responder(db.session, t, c, "donde dejo las llaves del sum") is None
    assert db.session.get(ComunidadPregunta, pid).estado == "quitada"


def test_en_el_chat_la_pregunta_frecuente_gana_al_no_te_entendi(panel):
    from models_comunidades import ComunidadUnidad
    t, c = panel.t.id, panel.mirador
    unidad = ComunidadUnidad.query.filter_by(comunidad_id=c).first()
    faq.guardar(db.session, t, c, {"pregunta": "¿Cuál es el horario de la pileta?", "respuesta": "De 9 a 21 h, todos los días."})
    db.session.commit()
    dicho = responder(db.session, t, c, unidad.id, "cual es el horario de la pileta")
    assert dicho["mensajes"][0]["texto"] == "De 9 a 21 h, todos los días."
    otro = responder(db.session, t, c, unidad.id, "se puede tener un loro en el balcon")
    assert "No llegué a entenderte" in otro["mensajes"][0]["texto"]
