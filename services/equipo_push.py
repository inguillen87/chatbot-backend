"""Notices to the devices of one institution's team: «unanswered questions piled up».

A notice says how many questions the assistant could not answer and nothing about who asked or what
they wrote. It is sealed for the browser that subscribed, so the push service relays text it cannot read.
"""
import json
from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import delete, func, select

from models_demo import EquipoPush
from services import plataforma_push as push

MAX_DISPOSITIVOS = 10
UMBRAL, VENTANA, PAUSA = 3, timedelta(days=7), timedelta(hours=1)
PANEL = "/admin/knowledge"
UI = {
    "notify_title": "Que te avise el celular", "notify_on": "Este dispositivo te avisa",
    "notify_description": "Cuando se juntan {count} preguntas sin respuesta, aunque tengas la plataforma cerrada.",
    "notify_enable": "Activar avisos acá", "notify_enabling": "Activando…", "notify_test": "Mandar una prueba", "notify_disable": "Desactivar",
    "notify_enabled": "Listo. Este dispositivo te avisa cuando se juntan preguntas sin respuesta.",
    "notify_disabled": "Avisos desactivados en este dispositivo.",
    "notify_blocked": "Las notificaciones están bloqueadas en este navegador. Permitilas desde el candado de la barra de direcciones.",
    "notify_not_ready": "La plataforma todavía se está preparando en este dispositivo. Recargá la página y probá otra vez.",
    "notify_failed": "No se pudieron activar los avisos acá. En iPhone, primero agregá la plataforma a la pantalla de inicio.",
    "notify_test_sent": "Aviso de prueba enviado. Tiene que aparecer en unos segundos.",
    "notify_test_failed": "No se pudo entregar el aviso de prueba. Desactivá y volvé a activar.",
    "notify_unsupported": "Este navegador no puede recibir avisos. En el celular, abrí la plataforma con Chrome o agregala a la pantalla de inicio.",
    "notify_push_title": "{name}: preguntas sin respuesta",
    "notify_push_body": "El asistente no pudo responder {count} preguntas. Tocá para ver en qué temas.",
    "notify_push_test": "Aviso de prueba. Así te va a avisar cuando se junten preguntas sin respuesta.",
}


def _utc(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


def _filas(session, tenant_id):
    return session.scalars(select(EquipoPush).where(EquipoPush.tenant_id == tenant_id).order_by(EquipoPush.id).limit(MAX_DISPOSITIVOS)).all()


def dispositivos(session, tenant_id) -> int:
    return int(session.scalar(select(func.count(EquipoPush.id)).where(EquipoPush.tenant_id == tenant_id)) or 0)


def estado(session, tenant_id) -> dict:
    return {"clave": push.clave_publica(), "dispositivos": dispositivos(session, tenant_id), "umbral": UMBRAL,
            "ui": {**UI, "notify_description": UI["notify_description"].replace("{count}", str(UMBRAL))}}


def activo(session, tenant_id, datos) -> dict:
    """Whether this very device is one of the team's: a browser keeps one address for every notice it receives."""
    endpoint = datos.get("endpoint") if isinstance(datos, dict) else None
    return {"activo": isinstance(endpoint, str) and session.scalar(
        select(EquipoPush.id).where(EquipoPush.tenant_id == tenant_id, EquipoPush.endpoint == endpoint)) is not None}


def suscribir(session, tenant_id, datos, *, user_id=None) -> dict:
    datos = datos if isinstance(datos, dict) else {}
    endpoint = push._endpoint(datos.get("endpoint"))
    p256dh, auth = push.claves_del_dispositivo(datos.get("p256dh"), datos.get("auth"))
    fila = session.scalar(select(EquipoPush).where(EquipoPush.tenant_id == tenant_id, EquipoPush.endpoint == endpoint))
    if fila is None:
        if dispositivos(session, tenant_id) >= MAX_DISPOSITIVOS:
            raise push.PushError("push_demasiados_dispositivos", 409)
        session.add(EquipoPush(tenant_id=tenant_id, endpoint=endpoint, p256dh=p256dh, auth=auth,
                               user_id=user_id if type(user_id) is int else None))
    else:
        fila.p256dh, fila.auth = p256dh, auth
    session.flush()
    return {"activo": True, "dispositivos": dispositivos(session, tenant_id)}


def desuscribir(session, tenant_id, datos) -> dict:
    endpoint = datos.get("endpoint") if isinstance(datos, dict) else None
    if isinstance(endpoint, str):
        session.execute(delete(EquipoPush).where(EquipoPush.tenant_id == tenant_id, EquipoPush.endpoint == endpoint))
    return {"activo": False, "dispositivos": dispositivos(session, tenant_id)}


def _repartir(session, filas, aviso, *, post=None) -> int:
    texto, entregados = json.dumps(aviso, ensure_ascii=False, separators=(",", ":")).encode(), 0
    for fila in filas:
        try:
            respuesta = push.enviar(fila.endpoint, push.cifrar(fila.p256dh, fila.auth, texto), post=post)
            if respuesta in (404, 410):
                session.delete(fila)
            elif 200 <= respuesta < 300:
                entregados += 1
            else:
                current_app.logger.warning("equipo_push_rechazado status=%s", respuesta)
        except push.PushError:
            session.delete(fila)
        except Exception:
            current_app.logger.warning("equipo_push_sin_respuesta")
    return entregados


def _aviso(tenant, cuerpo):
    return {"t": UI["notify_push_title"].replace("{name}", str(getattr(tenant, "nombre", "") or "Asistente")[:60]), "b": cuerpo,
            "u": PANEL, "g": f"chatboc-preguntas-{tenant.id}"}


def probar(session, tenant, *, post=None) -> dict:
    return {"entregados": _repartir(session, _filas(session, tenant.id), _aviso(tenant, UI["notify_push_test"]), post=post)}


def avisar_preguntas(session, tenant_id, *, post=None, ahora=None) -> int:
    """Ring the team once enough unanswered questions piled up since the last ring. Never raises."""
    try:
        filas = _filas(session, tenant_id)
        if not filas:
            return 0
        ahora = ahora or datetime.now(timezone.utc)
        ultimo = max((_utc(fila.avisado_en) for fila in filas if fila.avisado_en), default=None)
        if ultimo and ahora - ultimo < PAUSA:
            return 0
        from models import AnalyticsEventV2, TenantProfile
        from services.institutional_assistant_metrics import EVENT_NAME
        desde = max(ultimo, ahora - VENTANA) if ultimo else ahora - VENTANA
        guardados = session.execute(select(AnalyticsEventV2.metadata_payload).where(
            AnalyticsEventV2.tenant_id == tenant_id, AnalyticsEventV2.event_name == EVENT_NAME, AnalyticsEventV2.ts > desde)
            .order_by(AnalyticsEventV2.ts.desc()).limit(500)).scalars().all()
        cuenta = sum(1 for item in guardados if isinstance(item, dict) and item.get("outcome") == "uncovered")
        if cuenta < UMBRAL:
            return 0
        tenant = session.get(TenantProfile, tenant_id)
        if tenant is None:
            return 0
        entregados = _repartir(session, filas, _aviso(tenant, UI["notify_push_body"].replace("{count}", str(cuenta))), post=post)
        for fila in filas:
            if fila not in session.deleted:
                fila.avisado_en = ahora
        return entregados
    except Exception:
        current_app.logger.warning("equipo_push_no_avisado", exc_info=True)
        return 0
