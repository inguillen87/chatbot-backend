"""An institution's team hears when unanswered questions pile up: a count, sealed for their own browser."""
import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import db
from models import AnalyticsEventV2, TenantProfile, User
from models_demo import EquipoPush
from services import equipo_push, plataforma_push as push
from services.institutional_assistant_metrics import record_question_outcomes
from tests.test_demo_enlaces import _headers

FCM = "https://fcm.googleapis.com/fcm/send/synthetic-team-device-0001"
b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _navegador():
    privada = ec.generate_private_key(ec.SECP256R1())
    punto = privada.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    secreto = bytes(range(16))
    return privada, {"endpoint": FCM, "p256dh": b64(punto), "auth": b64(secreto)}, punto, secreto


def _abrir(privada, punto, secreto, cuerpo):
    """What the browser does with a sealed notice (RFC 8291)."""
    sal, largo, propia = cuerpo[:16], cuerpo[20], cuerpo[21:86]
    assert int.from_bytes(cuerpo[16:20], "big") == 4096 and largo == 65
    hkdf = lambda salt, ikm, info, n: HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
    compartido = privada.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), propia))
    ikm = hkdf(secreto, compartido, b"WebPush: info\x00" + punto + propia, 32)
    claro = AESGCM(hkdf(sal, ikm, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(hkdf(sal, ikm, b"Content-Encoding: nonce\x00", 12), cuerpo[86:], None)
    assert claro.endswith(b"\x02")
    return json.loads(claro[:-1])


def _tenant(slug="equipo-sintetico"):
    titular = User(name="Titular", email=f"{slug}@institucion.test", rol="admin")
    titular.set_password("Synthetic123")
    db.session.add(titular)
    db.session.flush()
    tenant = TenantProfile(slug=slug, nombre="Institución Sintética", tipo="municipio", municipio_id=titular.id)
    db.session.add(tenant)
    db.session.commit()
    return tenant


def _sin_respuesta(tenant_id, veces):
    return record_question_outcomes(tenant_id, "municipio", "web_reader", [
        {"outcome": "uncovered", "node": "inicio", "selected": [], "revision": "a" * 16} for _ in range(veces)])


def test_the_published_vector_of_the_standard_opens():
    # RFC 8291, appendix A.
    de = lambda v: base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))
    efimera = ec.derive_private_key(int.from_bytes(de("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    sellado = push.cifrar("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "BTBZMqHH6r4Tts7J_aSIgg",
                          b"When I grow up, I want to be a watermelon", efimera=efimera, sal=de("DGv6ra1nlYgDCS1FRnbzlw"))
    assert b64(sellado) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                            "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_only_the_institutions_own_team_switches_notices_on(client):
    headers, tenant = _headers(), _tenant()
    _, datos, _, _ = _navegador()
    ruta = f"/api/admin/tenants/{tenant.slug}/institutional-assistant/notices"
    estado = client.get(ruta, headers=headers)
    assert estado.status_code == 200 and estado.headers["Cache-Control"] == "private, no-store"
    assert (len(estado.json["clave"]), estado.json["dispositivos"], estado.json["umbral"]) == (87, 0, 3)
    assert "3 preguntas" in estado.json["ui"]["notify_description"]
    for malo in ({**datos, "endpoint": "https://example.com/push/abcdefghijklmnop"}, {**datos, "p256dh": b64(b"\x04" + bytes(64))},
                 {**datos, "auth": b64(bytes(8))}, {"endpoint": FCM}):
        assert client.post(ruta, headers=headers, json=malo).json == {"reason_code": "push_dispositivo_invalido"}
    for _ in range(2):
        assert client.post(ruta, headers=headers, json=datos).json == {"activo": True, "dispositivos": 1}
    assert client.post(f"{ruta}/state", headers=headers, json={"endpoint": FCM}).json == {"activo": True}
    otro = _tenant("otra-institucion")
    assert client.post(f"/api/admin/tenants/{otro.slug}/institutional-assistant/notices/state", headers=headers, json={"endpoint": FCM}).json == {"activo": False}
    assert client.get(f"/api/admin/tenants/{otro.slug}/institutional-assistant/notices", headers=headers).json["dispositivos"] == 0
    assert client.post(f"{ruta}/off", headers=headers, json={"endpoint": FCM}).json == {"activo": False, "dispositivos": 0}
    fresco = client.application.test_client()
    for metodo, sufijo in (("GET", ""), ("POST", ""), ("POST", "/off"), ("POST", "/state"), ("POST", "/test")):
        assert fresco.open(ruta + sufijo, method=metodo, json=datos if metodo == "POST" else None).status_code in (401, 403)
    assert EquipoPush.query.count() == 0


def test_the_team_is_rung_at_the_third_unanswered_question_and_not_again_until_three_more(client, monkeypatch):
    _headers()
    tenant = _tenant()
    privada, datos, punto, secreto = _navegador()
    llamadas = []
    monkeypatch.setattr(push.requests, "post", lambda url, **kw: llamadas.append((url, kw)) or SimpleNamespace(status_code=201))
    with client.application.app_context():
        assert _sin_respuesta(tenant.id, 3) == 3 and llamadas == []           # nobody asked to be told
        equipo_push.suscribir(db.session, tenant.id, datos)
        db.session.commit()
        assert _sin_respuesta(tenant.id, 1) == 1
    assert len(llamadas) == 1
    url, kw = llamadas[0]
    assert url == FCM and kw["headers"]["Content-Encoding"] == "aes128gcm" and kw["allow_redirects"] is False
    aviso = _abrir(privada, punto, secreto, kw["data"])
    assert aviso == {"t": "Institución Sintética: preguntas sin respuesta", "g": f"chatboc-preguntas-{tenant.id}", "u": "/admin/knowledge",
                     "b": "El asistente no pudo responder 4 preguntas. Tocá para ver en qué temas."}
    assert b"preguntas" not in kw["data"]                                        # the push service relays text it cannot read

    fila = EquipoPush.query.one()
    assert fila.avisado_en is not None
    with client.application.app_context():
        _sin_respuesta(tenant.id, 5)
    assert len(llamadas) == 1                                                    # within the hour: quiet
    fila.avisado_en = datetime.now(timezone.utc) - timedelta(hours=2)
    db.session.commit()
    for evento in AnalyticsEventV2.query.all():                                  # those five happened before the last ring
        evento.ts = datetime.now(timezone.utc) - timedelta(hours=3)
    db.session.commit()
    with client.application.app_context():
        _sin_respuesta(tenant.id, 2)
        assert len(llamadas) == 1                                                # two new ones are not a pile
        _sin_respuesta(tenant.id, 1)
    assert len(llamadas) == 2
    assert _abrir(privada, punto, secreto, llamadas[1][1]["data"])["b"].startswith("El asistente no pudo responder 3 preguntas")


def test_a_device_that_left_is_forgotten_and_a_failed_notice_never_breaks_the_count(client, monkeypatch):
    headers, tenant = _headers(), _tenant()
    _, datos, _, _ = _navegador()
    ruta = f"/api/admin/tenants/{tenant.slug}/institutional-assistant/notices"
    client.post(ruta, headers=headers, json=datos)
    monkeypatch.setattr(push.requests, "post", lambda url, **kw: (_ for _ in ()).throw(RuntimeError("push down")))
    with client.application.app_context():
        assert _sin_respuesta(tenant.id, 3) == 3                                 # counted although nobody could be rung
    assert client.post(f"{ruta}/test", headers=headers).json == {"entregados": 0}
    monkeypatch.setattr(push.requests, "post", lambda url, **kw: SimpleNamespace(status_code=410))
    from extensions import limiter
    limiter.reset()
    assert client.post(f"{ruta}/test", headers=headers).json == {"entregados": 0}
    assert EquipoPush.query.count() == 0
    assert not {"telefono", "pregunta", "texto", "ip"} & set(EquipoPush.__table__.columns.keys())
