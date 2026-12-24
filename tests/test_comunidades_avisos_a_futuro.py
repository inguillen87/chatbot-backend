"""A notice written today for another day: nobody sees it or hears of it until its moment comes."""
from datetime import datetime, timedelta, timezone

from models import db
from models_comunidades import ComunidadAviso, ComunidadEnvio, ComunidadPersona
from services import comunidades_operacion as operacion
from services.comunidades_vecino import vista
from tests.test_comunidades_envios import panel  # noqa: F401
from tests.test_meta_credential_admin import http, environment  # noqa: F401


def _en(horas):
    return (datetime.now(timezone.utc) + timedelta(hours=horas)).isoformat()


def test_un_aviso_programado_espera_su_momento_en_todas_partes(panel):
    t, c = panel.t.id, panel.mirador
    base = f"/api/v1/comunidades/{c}/avisos{panel.q}"
    antes = ComunidadEnvio.query.count()
    r = panel.client.post(base, headers=panel.auth, json={"titulo": "Corte de agua", "cuerpo": "El jueves de 9 a 12.", "programado_para": _en(30)})
    assert r.status_code in (200, 201), r.get_json()
    assert r.get_json()["aviso"]["programado"] is True
    assert ComunidadEnvio.query.count() == antes                                  # nobody is told yet

    # The administration sees it waiting; a neighbour does not, on the chat nor in the count of the board.
    lista = operacion.avisos(db.session, t, c)
    assert [(a["titulo"], a["programado"]) for a in lista] == [("Corte de agua", True)]
    unidad = db.session.query(ComunidadPersona).filter_by(comunidad_id=c).first().unidad_id
    assert not [m for m in vista(db.session, t, c, unidad)["mensajes"] if m["tipo"] == "aviso"]
    tablero = {x["id"]: x for x in operacion.tablero(db.session, t)["comunidades"]}
    assert tablero[c]["avisos_vigentes"] == 0
    assert operacion.marcar_leidos(db.session, t, unidad, [lista[0]["id"]]) == 0  # it cannot be read before it exists for them

    # The job runs before the moment: nothing. At the moment: queued once, and it is in view.
    assert operacion.avisar_programados(db.session) == 0 and ComunidadEnvio.query.count() == antes
    despues = datetime.now(timezone.utc) + timedelta(hours=31)
    assert operacion.avisar_programados(db.session, ahora=despues) == 1
    db.session.commit()
    nuevos = ComunidadEnvio.query.count() - antes
    assert nuevos >= 1 and all(e.valores[1] == "Corte de agua" for e in ComunidadEnvio.query.order_by(ComunidadEnvio.id.desc()).limit(nuevos))
    assert operacion.avisar_programados(db.session, ahora=despues) == 0 and ComunidadEnvio.query.count() == antes + nuevos
    aviso = ComunidadAviso.query.one()
    aviso.publicado_en = datetime.now(timezone.utc) - timedelta(minutes=1)        # its moment has come
    db.session.commit()
    assert [m["texto"] for m in vista(db.session, t, c, unidad)["mensajes"] if m["tipo"] == "aviso"] == ["📣 Corte de agua\nEl jueves de 9 a 12."]
    assert operacion.avisos(db.session, t, c)[0]["programado"] is False


def test_un_aviso_programado_que_se_archiva_no_avisa_a_nadie(panel):
    c = panel.mirador
    base = f"/api/v1/comunidades/{c}/avisos{panel.q}"
    antes = ComunidadEnvio.query.count()
    aviso = panel.client.post(base, headers=panel.auth, json={"titulo": "Fumigación", "cuerpo": "Sábado a la mañana.", "programado_para": _en(5)}).get_json()["aviso"]
    assert panel.client.post(f"/api/v1/comunidades/{c}/avisos/{aviso['id']}/archivar{panel.q}", headers=panel.auth, json={}).status_code in (200, 201)
    assert operacion.avisar_programados(db.session, ahora=datetime.now(timezone.utc) + timedelta(hours=6)) == 0
    assert ComunidadEnvio.query.count() == antes and ComunidadAviso.query.one().avisar_pendiente is False


def test_solo_se_programa_para_un_momento_claro_y_cercano(panel):
    base = f"/api/v1/comunidades/{panel.mirador}/avisos{panel.q}"
    cuerpo = {"titulo": "Aviso", "cuerpo": "Texto."}
    for malo in ("mañana", "2027-01-05T09:00:00", _en(-1), _en(24 * 120), _en(0)):   # no zone, past, too far, right now
        r = panel.client.post(base, headers=panel.auth, json={**cuerpo, "programado_para": malo})
        assert r.status_code == 400 and r.get_json()["reason_code"] == "aviso_fecha_invalida", (malo, r.get_json())
    # Without a moment it is published at once, as always.
    ahora = panel.client.post(base, headers=panel.auth, json=cuerpo).get_json()["aviso"]
    assert ahora["programado"] is False and ComunidadAviso.query.one().avisar_pendiente is False
