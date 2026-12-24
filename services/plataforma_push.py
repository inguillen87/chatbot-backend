"""Notifications to the platform team's own devices (Web Push, without a message body).

The server signs each notice with a key it derives from its own secret, so there is nothing to
configure or store. A notice carries no text: the device shows a fixed sentence and the person
opens the panel to see the rest. Only browsers' push services can be addressed.
"""
import base64
import re
import time
from urllib.parse import urlsplit

import jwt
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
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


def avisar(session, *, post=None, ahora=None) -> int:
    """Ring every registered device. Best effort: it never raises, and a device that left is forgotten."""
    try:
        clave, publica = _clave(), clave_publica()
    except Exception:
        return 0
    enviar, entregados = post or requests.post, 0
    for fila in session.scalars(select(PlataformaPush).order_by(PlataformaPush.id).limit(MAX_DISPOSITIVOS)).all():
        try:
            destino = urlsplit(_endpoint(fila.endpoint))
            firma = jwt.encode({"aud": f"https://{destino.hostname}", "exp": int(ahora or time.time()) + 12 * 3600, "sub": "mailto:info@chatboc.ar"},
                               clave, algorithm="ES256")
            respuesta = enviar(fila.endpoint, data=b"", timeout=4, allow_redirects=False,
                               headers={"TTL": "86400", "Urgency": "high", "Content-Length": "0", "Authorization": f"vapid t={firma}, k={publica}"})
            if respuesta.status_code in (404, 410):
                session.delete(fila)
            elif 200 <= respuesta.status_code < 300:
                entregados += 1
            else:
                current_app.logger.warning("plataforma_push_rechazado status=%s", respuesta.status_code)
        except PushError:
            session.delete(fila)
        except Exception:
            current_app.logger.warning("plataforma_push_sin_respuesta")
    return entregados
