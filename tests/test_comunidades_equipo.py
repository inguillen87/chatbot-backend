"""Employees of the administration: only their communities, and changes only where they «operan»."""
import time

from models import TenantProfile, User, db
from services import comunidades as service
from services import comunidades_equipo as equipo
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from services.auth_session_lifecycle import issue_token
from utils.auth_helpers import auth_session_version
from tests.test_meta_credential_admin import environment, http  # noqa: F401


def _empleado(tenant_id):
    tenant = db.session.get(TenantProfile, tenant_id)
    user = User(email=f"empleada{int(time.time()*1000)}@example.invalid", name="Empleada Demo", tenant_id=tenant_id,
                tenant_slug=tenant.slug, es_empleado=True, rol="empleado")
    user.set_password("synthetic-only-Passw0rd!")
    db.session.add(user)
    db.session.commit()
    token = issue_token({"user_id": user.id, "session_kind": "clerk", "auth_provider": "clerk",
        "clerk_sid": "synthetic-employee-session", "sv": auth_session_version(user), "exp": int(time.time()) + 3600,
        "audience": "tenant_owner", "auth_intent": "tenant_owner"})
    return user, {"Authorization": "Bearer " + token}


def test_an_employee_sees_and_operates_only_where_granted(panel):
    first, _, torre, ids = _torre()
    otra = service.crear_comunidad(db.session, first, {"nombre": "Torre Ajena"}).id
    db.session.commit()
    user, auth = _empleado(first)

    sin = panel.client.get("/api/v1/comunidades", headers=auth)
    assert sin.status_code == 200 and sin.get_json()["comunidades"] == []  # no grant, no access

    equipo.asignar(db.session, first, user.id, [{"comunidad_id": torre, "nivel": "ver"}])
    db.session.commit()
    lista = panel.client.get("/api/v1/comunidades", headers=auth).get_json()["comunidades"]
    assert [c["id"] for c in lista] == [torre]
    assert panel.client.get(f"/api/v1/comunidades/{torre}", headers=auth).status_code == 200
    assert panel.client.get(f"/api/v1/comunidades/{otra}", headers=auth).status_code == 403
    aviso = {"titulo": "Corte de agua", "cuerpo": "Jueves de 9 a 13."}
    assert panel.client.post(f"/api/v1/comunidades/{torre}/avisos", json=aviso, headers=auth).status_code == 403  # only «ver»

    equipo.asignar(db.session, first, user.id, [{"comunidad_id": torre, "nivel": "operar"}])
    db.session.commit()
    assert panel.client.post(f"/api/v1/comunidades/{torre}/avisos", json=aviso, headers=auth).status_code == 201
    assert panel.client.post("/api/v1/comunidades", json={"nombre": "Nueva"}, headers=auth).status_code == 403  # organization-wide
    tablero = panel.client.get("/api/v1/comunidades/tablero", headers=auth).get_json()["tablero"]
    assert tablero["totales"]["comunidades"] == 1 and [c["id"] for c in tablero["comunidades"]] == [torre]
    assert panel.client.get("/api/v1/comunidades/equipo", headers=auth).status_code == 403  # the team is the owner's

    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    vista = panel.client.get("/api/v1/comunidades/equipo" + q, headers=panel.auth).get_json()
    yo = next(m for m in vista["miembros"] if m["id"] == user.id)
    assert yo["rol"] == "empleado" and yo["accesos"] == [{"comunidad_id": torre, "nivel": "operar"}]
    malo = panel.client.post(f"/api/v1/comunidades/equipo/{user.id}/accesos" + q,
                             json={"accesos": [{"comunidad_id": 999999, "nivel": "operar"}]}, headers=panel.auth)
    assert malo.status_code == 400
    ok = panel.client.post(f"/api/v1/comunidades/equipo/{user.id}/accesos" + q, json={"accesos": []}, headers=panel.auth)
    assert ok.status_code == 201
    assert panel.client.get(f"/api/v1/comunidades/{torre}", headers=auth).status_code == 403
