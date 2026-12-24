"""Demo links: only the platform team makes them, and opening one adds one and nothing else."""
from app import db
from models import User
from models_demo import DemoEnlace
from tests.auth_test_utils import clerk_superadmin_headers


def _headers():
    sa = User(name="Plataforma", email="sa-demos@chatboc.ar", rol="super_admin")
    sa.set_password("Synthetic123")
    db.session.add(sa)
    db.session.commit()
    return clerk_superadmin_headers(sa)


def test_creates_counts_and_archives(client):
    headers = _headers()
    made = client.post("/api/admin/demo-enlaces", headers=headers, json={
        "sector": "municipios", "datos": {"ciudad": " Junín ", "provincia": "Mendoza", "departamento": ""}, "cliente": "Intendencia <b>"})
    assert made.status_code == 201, made.json
    enlace = made.json["enlace"]
    assert enlace["datos"] == {"ciudad": "Junín", "provincia": "Mendoza"} and enlace["cliente"] == "Intendencia b"
    assert len(enlace["codigo"]) == 8 and (enlace["aperturas"], enlace["ultima_apertura"]) == (0, None)

    ruta = f"/api/public/demo-enlaces/{enlace['codigo']}"
    for accion in ("abrir", "abrir", "probar", "contacto", "borrar"):
        assert client.post(f"{ruta}/{accion}", headers={"User-Agent": "Synthetic/1"}).json == {"recibido": True}
    assert client.post("/api/public/demo-enlaces/zzzzzzzz/abrir").json == {"recibido": True}  # says nothing about what exists
    visto = client.get("/api/admin/demo-enlaces", headers=headers)
    assert visto.headers["Cache-Control"] == "private, no-store"
    fila = visto.json["enlaces"][0]
    assert (fila["aperturas"], fila["pruebas"], fila["contactos"]) == (2, 1, 1) and fila["ultima_apertura"]
    # The table has no column where a visitor could be kept.
    assert not {"ip", "user_agent", "session_id", "telefono", "email"} & set(DemoEnlace.__table__.columns.keys())

    assert client.post(f"/api/admin/demo-enlaces/{enlace['id']}/archivar", headers=headers).status_code == 200
    client.post(f"{ruta}/abrir")
    db.session.expire_all()
    assert db.session.get(DemoEnlace, enlace["id"]).aperturas == 2
    assert client.get("/api/admin/demo-enlaces", headers=headers).json["enlaces"] == []
    assert client.post("/api/admin/demo-enlaces/999999/archivar", headers=headers).status_code == 404


def test_rejects_unknown_data_and_people_without_platform_access(client):
    headers = _headers()
    for malo in ({"sector": "otros", "datos": {"nombre": "x"}}, {"sector": "comercios", "datos": {"nombre": "x", "url": "y"}},
                 {"sector": "comercios", "datos": {"nombre": "///"}}, {"sector": "colegios", "datos": {"nombre": 5}}, {"sector": "colegios"}, None):
        assert client.post("/api/admin/demo-enlaces", headers=headers, json=malo).status_code == 400
    for metodo, ruta in (("get", "/api/admin/demo-enlaces"), ("post", "/api/admin/demo-enlaces"), ("post", "/api/admin/demo-enlaces/1/archivar")):
        respuesta = client.application.test_client().open(ruta, method=metodo.upper(), json={} if metodo == "post" else None)
        assert respuesta.status_code in (401, 403), (ruta, respuesta.status_code, respuesta.json)


def test_an_organization_administrator_cannot_see_them(client):
    from tests.test_super_admin_access_support import _platform
    from utils.auth_helpers import generar_token
    _platform(client, "demo-ajena")
    dueno = User.query.filter_by(email="owner@demo-ajena.invalid").one()
    headers = {"Authorization": f"Bearer {generar_token(dueno.id, dueno.rol, dueno.tipo_chat, dueno.municipio_id, dueno.pyme_id)}"}
    fresco = client.application.test_client()
    assert fresco.get("/api/admin/demo-enlaces", headers=headers).status_code == 403
