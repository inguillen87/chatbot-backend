"""Who read each notice: recorded the first time a unit sees it in the chat, never in a simulation."""
from datetime import date

from models import TenantProfile, db
from models_comunidades import ComunidadAvisoLectura
from services import comunidades as service
from services import comunidades_conversacion as chat
from services import comunidades_operacion as operacion
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

HOY = date(2026, 12, 15)


def test_reading_notices_in_the_chat_is_counted_once_per_unit(panel):
    first, second, torre, ids = _torre()
    aviso = operacion.publicar_aviso(db.session, first, torre, {"titulo": "Corte de agua", "cuerpo": "Jueves de 9 a 13."})["aviso"]
    assert operacion.avisos(db.session, first, torre)[0]["leido_por"] == 0

    chat.responder(db.session, first, torre, ids["U1"], "vecino_avisos", {}, simular=True, hoy=HOY)
    assert ComunidadAvisoLectura.query.count() == 0  # the demo never writes

    for _ in range(2):
        hecho = chat.responder(db.session, first, torre, ids["U1"], "vecino_avisos", {}, hoy=HOY)
    assert "Corte de agua" in hecho["mensajes"][0]["texto"]
    chat.responder(db.session, first, torre, ids["U2"], "vecino_avisos", {}, hoy=HOY)
    listado = operacion.avisos(db.session, first, torre)[0]
    assert (listado["leido_por"], listado["unidades"]) == (2, len(service.detalle(db.session, first, torre)["unidades"]))

    detalle = operacion.lecturas(db.session, first, torre, aviso["id"])
    assert [l["unidad"] for l in detalle["leyeron"]] == ["U1", "U2"] and "U3" in detalle["faltan"]
    assert operacion.marcar_leidos(db.session, second, ids["U1"], [aviso["id"]]) == 0  # another organization's unit

    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    resp = panel.client.get(f"/api/v1/comunidades/{torre}/avisos/{aviso['id']}/lecturas" + q, headers=panel.auth)
    assert resp.status_code == 200 and resp.get_json()["faltan"]
