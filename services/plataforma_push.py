"""Notifications to the platform team's own devices (Web Push, without a message body).

The server signs each notice with a key it derives from its own secret, so there is nothing to
configure or store. A notice carries no text: the device shows a fixed sentence and the person
opens the panel to see the rest. Only browsers' push services can be addressed.
"""
import base64
import os
import re
import time
from urllib.parse import urlsplit

import jwt
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app
from sqlalchemy import delete, func, select

from models_demo import PlataformaPush

MAX_DISPOSITIVOS = 20
# The push services of Chrome/Android, Firefox, Safari/iOS and Edge. Nothing else is ever contacted.
_SERVICIOS = re.compile(r"(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|[a-z0-9-]+\.push\.apple\.com|[a-z0-9-]+\.notify\.windows\.com)")
_ORDEN = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


class PushError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _clave():
    secreto = str(current_app.config.get("SECRET_KEY") or "").encode()
    if len(secreto) < 16:
        raise PushError("push_no_disponible", 503)
    semilla = HKDF(algorithm=hashes.SHA256(), length=48, salt=b"chatboc-plataforma-push", info=b"vapid-v1").derive(secreto)
    return ec.derive_private_key(int.from_bytes(semilla, "big") % (_ORDEN - 1) + 1, ec.SECP256R1())


def clave_publica() -> str:
    return _b64(_clave().public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


def _endpoint(value) -> str:
    if not isinstance(value, str) or not 20 <= len(value) <= 1000:
        raise PushError("push_dispositivo_invalido")
    partes = urlsplit(value)
    if (partes.scheme != "https" or partes.username or partes.password or partes.port not in (None, 443)
            or not _SERVICIOS.fullmatch(partes.hostname or "")):
        raise PushError("push_dispositivo_invalido")
    return value


def dispositivos(session) -> int:
    return int(session.scalar(select(func.count(PlataformaPush.id))) or 0)


def suscribir(session, endpoint, *, user_id=None) -> dict:
    endpoint = _endpoint(endpoint)
    if session.scalar(select(PlataformaPush.id).where(PlataformaPush.endpoint == endpoint)) is None:
        if dispositivos(session) >= MAX_DISPOSITIVOS:
            raise PushError("push_demasiados_dispositivos", 409)
        session.add(PlataformaPush(endpoint=endpoint, user_id=user_id if type(user_id) is int else None))
        session.flush()
    return {"activo": True, "dispositivos": dispositivos(session)}


def desuscribir(session, endpoint) -> dict:
    if isinstance(endpoint, str):
        session.execute(delete(PlataformaPush).where(PlataformaPush.endpoint == endpoint))
    return {"activo": False, "dispositivos": dispositivos(session)}


def _hkdf(salt, ikm, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def _desde_b64(value, largo):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,100}", value):
        raise PushError("push_dispositivo_invalido")
    data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(data) != largo:
        raise PushError("push_dispositivo_invalido")
    return data


def claves_del_dispositivo(p256dh, auth):
    """Check what a browser gave to receive text: a P-256 point and a 16-byte secret. Returns them as given."""
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _desde_b64(p256dh, 65))
    except ValueError as error:
        raise PushError("push_dispositivo_invalido") from error
    _desde_b64(auth, 16)
    return p256dh, auth


def cifrar(p256dh, auth, texto: bytes, *, efimera=None, sal=None) -> bytes:
    """Seal a short notice so only that browser reads it (RFC 8291, aes128gcm). The push service sees no text."""
    if len(texto) > 3000:
        raise PushError("push_aviso_largo")
    punto, secreto = _desde_b64(p256dh, 65), _desde_b64(auth, 16)
    efimera = efimera or ec.generate_private_key(ec.SECP256R1())
    propia = efimera.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    compartido = efimera.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), punto))
    ikm = _hkdf(secreto, compartido, b"WebPush: info\x00" + punto + propia, 32)
    sal = sal or os.urandom(16)
    clave, nonce = _hkdf(sal, ikm, b"Content-Encoding: aes128gcm\x00", 16), _hkdf(sal, ikm, b"Content-Encoding: nonce\x00", 12)
    return sal + (4096).to_bytes(4, "big") + bytes([len(propia)]) + propia + AESGCM(clave).encrypt(nonce, texto + b"\x02", None)


def enviar(endpoint, cuerpo=b"", *, post=None, ahora=None) -> int:
    """One signed call to a browser's push service. Returns its status code; raises PushError for a foreign address."""
    clave, publica = _clave(), clave_publica()
    destino = urlsplit(_endpoint(endpoint))
    firma = jwt.encode({"aud": f"https://{destino.hostname}", "exp": int(ahora or time.time()) + 12 * 3600, "sub": "mailto:info@chatboc.ar"},
                       clave, algorithm="ES256")
    cabeceras = {"TTL": "86400", "Urgency": "high", "Content-Length": str(len(cuerpo)), "Authorization": f"vapid t={firma}, k={publica}"}
    if cuerpo:
        cabeceras.update({"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream"})
    return (post or requests.post)(endpoint, data=cuerpo, timeout=4, allow_redirects=False, headers=cabeceras).status_code


def avisar(session, *, post=None, ahora=None) -> int:
    """Ring every registered device. Best effort: it never raises, and a device that left is forgotten."""
    try:
        _clave()
    except Exception:
        return 0
    entregados = 0
    for fila in session.scalars(select(PlataformaPush).order_by(PlataformaPush.id).limit(MAX_DISPOSITIVOS)).all():
        try:
            estado = enviar(fila.endpoint, post=post, ahora=ahora)
            if estado in (404, 410):
                session.delete(fila)
            elif 200 <= estado < 300:
                entregados += 1
            else:
                current_app.logger.warning("plataforma_push_rechazado status=%s", estado)
        except PushError:
            session.delete(fila)
        except Exception:
            current_app.logger.warning("plataforma_push_sin_respuesta")
    return entregados
