"""The team's devices ring when someone asks to be called; nothing but a browser's push service is ever contacted."""
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app import db
from models_demo import PlataformaPush
from services import plataforma_push as push
from tests.test_demo_enlaces import _headers

FCM = "https://fcm.googleapis.com/fcm/send/synthetic-device-0001"


def test_only_push_services_can_be_registered(client):
    headers = _headers()
    estado = client.get("/api/admin/push", headers=headers).json
    assert len(estado["clave"]) == 87 and estado["dispositivos"] == 0           # an uncompressed P-256 point
    assert client.get("/api/admin/push", headers=headers).json["clave"] == estado["clave"]   # derived, so always the same
    for malo in ("http://fcm.googleapis.com/fcm/send/abcdefgh", "https://example.com/push/abcdefghijk", "https://fcm.googleapis.com.evil.test/x/abcdefgh",
                 "https://user:pw@fcm.googleapis.com/fcm/send/abcdefgh", "https://fcm.googleapis.com:8443/fcm/send/abcdefgh", "https://169.254.169.254/latest/meta-data/x", None, 7):
        assert client.post("/api/admin/push", headers=headers, json={"endpoint": malo}).json == {"reason_code": "push_dispositivo_invalido"}
    for bueno in (FCM, FCM, "https://web.push.apple.com/QGsynthetic-device-0002", "https://updates.push.services.mozilla.com/wpush/v2/synthetic-0003"):
        assert client.post("/api/admin/push", headers=headers, json={"endpoint": bueno}).status_code == 200
    assert PlataformaPush.query.count() == 3
    assert client.post("/api/admin/push/baja", headers=headers, json={"endpoint": FCM}).json == {"activo": False, "dispositivos": 2}
    fresco = client.application.test_client()
    for metodo, ruta in (("GET", "/api/admin/push"), ("POST", "/api/admin/push"), ("POST", "/api/admin/push/baja"), ("POST", "/api/admin/push/probar")):
        assert fresco.open(ruta, method=metodo, json={} if metodo == "POST" else None).status_code in (401, 403)


def test_a_notice_is_signed_carries_no_text_and_forgets_devices_that_left(client):
    _headers()
    db.session.add_all([PlataformaPush(endpoint=FCM), PlataformaPush(endpoint="https://web.push.apple.com/gone-device-0002"),
                        PlataformaPush(endpoint="https://internal.test/never-contacted")])
    db.session.commit()
    llamadas = []
    def post(url, **kw):
        llamadas.append((url, kw))
        return SimpleNamespace(status_code=410 if "gone" in url else 201)
    with client.application.app_context():
        assert push.avisar(db.session, post=post) == 1
        db.session.commit()
        publica = push._clave().public_key()
    assert [url for url, _ in llamadas] == [FCM, "https://web.push.apple.com/gone-device-0002"]      # the foreign address was never called
    url, kw = llamadas[0]
    assert kw["data"] == b"" and kw["allow_redirects"] is False and kw["timeout"] <= 5
    token = kw["headers"]["Authorization"].split("t=")[1].split(",")[0]
    assert jwt.decode(token, publica, algorithms=["ES256"], audience="https://fcm.googleapis.com")["sub"] == "mailto:info@chatboc.ar"
    assert isinstance(publica, ec.EllipticCurvePublicKey)
    assert [fila.endpoint for fila in PlataformaPush.query.all()] == [FCM]


def test_a_request_to_be_called_rings_once_and_survives_a_failed_notice(client, monkeypatch):
    from extensions import limiter
    limiter.reset()
    veces = []
    monkeypatch.setattr(push, "avisar", lambda session, **kw: veces.append(1) or (_ for _ in ()).throw(RuntimeError("push down")))
    publico = client.application.test_client()
    pedir = lambda telefono: publico.post("/api/public/demo-contactos", json={"nombre": "Laura Demo", "telefono": telefono, "sector": "colegios"})  # noqa: E731
    primera = pedir("2615550101")
    assert primera.status_code == 201 and primera.json == {"recibido": True}
    assert pedir("2615550102").status_code == 201 and pedir("2615550101").json == {"recibido": True}
    assert veces == [1]            # the second came within a minute, the third was a repeat


@pytest.mark.parametrize("secreto", ["", "corto"])
def test_without_a_server_secret_nothing_is_signed(client, monkeypatch, secreto):
    with client.application.app_context():
        monkeypatch.setitem(client.application.config, "SECRET_KEY", secreto)
        with pytest.raises(push.PushError) as fallo:
            push.clave_publica()
        assert fallo.value.status == 503
        assert push.avisar(db.session, post=lambda *a, **k: pytest.fail("must not send")) == 0
