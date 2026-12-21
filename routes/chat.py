import sys
import os
import hashlib
import hmac
import json
import logging
import random
import re
import uuid  # Added for chat_session_id generation
from copy import deepcopy
from urllib.parse import urljoin
from typing import Any, Dict, List, Optional, Tuple
from collections import OrderedDict

# Add project root to sys.path for this routes file
project_root_chat_routes = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root_chat_routes not in sys.path:
    sys.path.insert(0, project_root_chat_routes)

from flask import Blueprint, request, jsonify, current_app, g, make_response
from sqlalchemy import func, desc
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm.attributes import flag_modified # Importado para flag_modified
from models import User, Rubro, Conversacion, MunicipioTicket, PymeTicket, PymePedido, TenantProfile, TicketComentario, db, ChatSessionContext # Added ChatSessionContext
from utils.db_utils import commit_with_retry, ensure_chat_session_context_schema
from socket_service import socketio # Import socketio
from services.rubro_classification import (
    RUBROS_PUBLICOS,
    normalizar_rubro,
    es_rubro_publico,
)
from services.live_chat_schedule import (
    build_live_chat_status,
    build_live_chat_transport,
    build_tenant_live_chat_status,
)
from services.live_chat_access import (
    LiveChatAccessError,
    attach_ticket_room_access,
    build_ticket_room,
    verify_ticket_room_token,
)
from services.demo_registry import load_demo_rubros, demo_rubro_for_token
from services.education_contracts import (
    build_education_whatsapp_menu_payload,
    build_education_pending_case,
    education_intent_from_action,
    fold_text,
    education_primary_actions,
    education_prompt_for_intent,
    is_education_tenant,
)
from services.common_utils import validar_email, validar_telefono, formatear_telefono_e164
from services.contact_intake import missing_contact_fields, resolve_contact_snapshot
from services.crm_intelligence import record_contact_interaction, resolve_or_create_contact
from services.demo_municipio_runtime import handle_demo_municipio_message
from services.demo_tenant_scope import is_server_demo_tenant
from services.demo_surveys import (
    build_demo_survey_chat_menu,
    resolve_demo_public_frontend_base_url,
)
from services.notifications import enviar_notificacion_sms, enviar_notificacion_whatsapp_con_plantilla
from services.email_service import enviar_email
from services.conversation_resolver import ConversationResolver
from services.audio_transcription_service import (
    _stt_max_audio_bytes,
    transcribe_audio_bytes,
)
from services.tenant_ticket_scope import (
    normalize_municipio_ticket_write_scope,
    resolve_unique_tenant_for_owner,
)
from routes.v2.tenants import decode_demo_session_token
from routes.auth import _first_active_tenant_for_demo
from utils.auth_helpers import (
    anon_o_token_requerido,
    auth_tenant_for_user,
    get_or_create_anon_id,
    obtener_entity_token,
    obtener_token,
    user_from_token,
    widget_owner_from_token,
    _set_anon_cookie,
    _is_jwt_token,
)
from utils.map_config import get_map_config
from utils.response_utils import normalize_response_payload
from datetime import datetime, timedelta

chat_bp = Blueprint("chat_bp", __name__)

DEMO_ACTION_PREFIX = "demo_select_rubro"
DEMO_MENU_PREFIX = "demo_menu"
DEMO_MENU_BACK_ACTION = f"{DEMO_MENU_PREFIX}:back"
DEMO_MENU_HOME_ACTION = f"{DEMO_MENU_PREFIX}:home"
DEMO_MENU_ROOT_ID = "demo_menu_root"
DEMO_SEGMENT_PREFIX = "demo_segment"
DEMO_LEAD_ACTION_ID = "open_demo_form"

# The five advertised web-audio families, including their audio MIME aliases.
# Browser codec parameters are stripped before this allowlist is consulted.
_WEB_AUDIO_MIME_TYPES = frozenset({
    "audio/webm", "audio/ogg", "audio/opus", "audio/mpeg", "audio/mp3",
    "audio/mpga", "audio/wav", "audio/wave", "audio/x-wav", "audio/mp4",
    "audio/m4a", "audio/x-m4a",
})


def _web_audio_error_response(reason_code: str, message: str, status: int):
    """Keep upload/STT failures actionable without exposing file/provider data."""
    return jsonify({
        "error": {"code": status, "message": message},
        "message_body": message,
        "message_type": "text",
        "fuente": "audio_transcription_failed",
        "reason_code": reason_code,
    }), status


def _web_audio_live_context():
    """Read only the existing live-room envelope from multipart audio.

    Do not make form data a global JSON/session/tenant routing source. The
    signed room credential remains the authority; these fields only select
    the same live-chat path already used by JSON messages.
    """
    names = ("ticket_id", "tipo_ticket", "live_chat_access_token", "access_token")
    present = {name for name in names if name in request.form}
    if not present:
        return None, None, {}
    if not {"ticket_id", "tipo_ticket"}.issubset(present):
        raise ValueError("audio_live_context_invalid")
    if any(len(request.form.getlist(name)) != 1 for name in present):
        raise ValueError("audio_live_context_invalid")
    ticket_id, ticket_type = request.form["ticket_id"], request.form["tipo_ticket"]
    if (not re.fullmatch(r"[0-9]{1,19}", ticket_id)
            or not 0 < int(ticket_id) <= 9223372036854775807
            or ticket_type not in {"municipio", "pyme"}):
        raise ValueError("audio_live_context_invalid")
    payload = {name: request.form[name] for name in present
               if name in {"live_chat_access_token", "access_token"}}
    if (any(len(token) > 4096 for token in payload.values())
            or (len(payload) == 2 and payload["live_chat_access_token"] != payload["access_token"])):
        raise ValueError("audio_live_context_invalid")
    return int(ticket_id), ticket_type, payload

_SAFE_LOG_INTERNAL_ID_KEYS = frozenset(
    {
        "attachment_id",
        "context_id",
        "owner_user_id",
        "rubro_id",
        "tenant_id",
        "ticket_id",
        "user_id",
        "viewer_user_id",
    }
)


def _safe_internal_log_id(value: Any) -> Optional[int]:
    """Return only trusted numeric database identifiers for diagnostics."""

    if type(value) is int and value >= 0:
        return value
    return None


def _safe_value_log_metadata(value: Any) -> Dict[str, Any]:
    """Describe a value without serializing its user-controlled contents."""

    metadata: Dict[str, Any] = {
        "type": type(value).__name__,
        "present": value not in (None, "", b""),
    }
    if isinstance(value, (str, bytes, bytearray)):
        metadata["length"] = len(value)
    elif isinstance(value, dict):
        metadata["key_count"] = len(value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        metadata["item_count"] = len(value)
    return metadata


def _safe_attachment_log_metadata(value: Any) -> Dict[str, Any]:
    metadata = _safe_value_log_metadata(value)
    if not isinstance(value, dict):
        metadata["valid_mapping"] = False
        return metadata

    transcript = next(
        (
            value.get(key)
            for key in ("transcribed_text", "transcript", "transcripcion")
            if isinstance(value.get(key), str)
        ),
        None,
    )
    attachment_id = _safe_internal_log_id(value.get("id"))
    metadata.update(
        {
            "valid_mapping": True,
            "attachment_id": attachment_id,
            "has_url": bool(value.get("url")),
            "has_thumbnail_url": bool(value.get("thumbnail_url")),
            "has_name": bool(value.get("name") or value.get("filename")),
            "has_mime_type": bool(value.get("mime_type") or value.get("mime")),
            "has_transcript": transcript is not None,
            "transcript_length": len(transcript) if transcript is not None else 0,
        }
    )
    return metadata


def _safe_location_log_metadata(value: Any) -> Dict[str, Any]:
    metadata = _safe_value_log_metadata(value)
    if not isinstance(value, dict):
        metadata["valid_mapping"] = False
        return metadata

    has_latitude = value.get("lat") is not None or value.get("latitude") is not None
    has_longitude = value.get("lon") is not None or value.get("lng") is not None or value.get("longitude") is not None
    metadata.update(
        {
            "valid_mapping": True,
            "has_coordinates": bool(has_latitude and has_longitude),
            "has_address": bool(value.get("address") or value.get("formatted_address")),
            "has_label": bool(value.get("label")),
        }
    )
    return metadata


def _safe_payload_log_metadata(value: Any) -> Dict[str, Any]:
    metadata = _safe_value_log_metadata(value)
    if not isinstance(value, dict):
        metadata["valid_mapping"] = False
        return metadata

    body = next(
        (
            value.get(key)
            for key in ("message_body", "respuesta_usuario", "respuesta", "text")
            if isinstance(value.get(key), str)
        ),
        None,
    )
    options = value.get("options_list")
    if not isinstance(options, list):
        options = value.get("botones")
    metadata.update(
        {
            "valid_mapping": True,
            "body_length": len(body) if body is not None else 0,
            "option_count": len(options) if isinstance(options, list) else 0,
            "has_tracking": any(
                bool(value.get(key))
                for key in ("tracking_url", "tracking_link", "url_seguimiento")
            ),
            "has_media": any(
                bool(value.get(key))
                for key in ("audio_url", "image_url", "media_url", "archivo_url")
            ),
            "has_pin": any(bool(value.get(key)) for key in ("pin", "consulta_pin")),
            "has_error": bool(value.get("error")),
        }
    )
    return metadata


def _safe_chat_log_metadata(
    *,
    question: Any = None,
    attachment_info: Any = None,
    location: Any = None,
    payload: Any = None,
    session_id: Any = None,
    anon_id: Any = None,
    error: Optional[BaseException] = None,
    internal_ids: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build allowlisted chat telemetry without PII, secrets or free-form text."""

    metadata: Dict[str, Any] = {}
    if question is not None:
        metadata["question"] = _safe_value_log_metadata(question)
    if attachment_info is not None:
        metadata["attachment"] = _safe_attachment_log_metadata(attachment_info)
    if location is not None:
        metadata["location"] = _safe_location_log_metadata(location)
    if payload is not None:
        metadata["payload"] = _safe_payload_log_metadata(payload)
    if session_id is not None:
        metadata["session"] = _safe_value_log_metadata(session_id)
    if anon_id is not None:
        metadata["anon"] = _safe_value_log_metadata(anon_id)
    if error is not None:
        metadata["error_type"] = type(error).__name__
    if internal_ids:
        safe_ids = {
            key: safe_value
            for key, value in internal_ids.items()
            if key in _SAFE_LOG_INTERNAL_ID_KEYS
            and (safe_value := _safe_internal_log_id(value)) is not None
        }
        if safe_ids:
            metadata["internal_ids"] = safe_ids
    return metadata


def responder_chatboc(*args, **kwargs):
    from services.logic import responder_chatboc as _responder_chatboc

    return _responder_chatboc(*args, **kwargs)


def _normalize_chat_session_id(value: str | None) -> str:
    """Return a stable DB-safe chat session id for varchar(36) storage."""

    candidate = str(value or "").strip()
    if not candidate:
        return str(uuid.uuid4())
    if len(candidate) <= 36:
        return candidate
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:32]
    return f"sid_{digest}"


def _request_json_payload() -> dict:
    payload = request.get_json(silent=True) if request.is_json else None
    return payload if isinstance(payload, dict) else {}


def _resolve_chat_session_id_from_request() -> tuple[str, str | None, str]:
    """Resolve a DB-safe chat session id, preferring explicit short ids.

    Demo tokens are valid routing/session credentials, but they do not fit the
    chat_session_context.chat_session_id VARCHAR(36) column. When a frontend
    only sends demo_session_id, derive a stable sid_* from that token instead
    of opening a fresh UUID per message.
    """

    payload = _request_json_payload()
    explicit_candidates = [
        ("header:X-Chat-Session-Id", request.headers.get("X-Chat-Session-Id")),
        ("query:chat_session_id", request.args.get("chat_session_id")),
        ("query:session_id", request.args.get("session_id")),
        ("payload:chat_session_id", payload.get("chat_session_id")),
        ("payload:session_id", payload.get("session_id")),
    ]
    for source, value in explicit_candidates:
        raw = str(value or "").strip()
        if raw:
            return _normalize_chat_session_id(raw), raw, source

    demo_session_token = _demo_session_token_from_request()
    if demo_session_token:
        return _normalize_chat_session_id(demo_session_token), demo_session_token, "demo_session_id"

    raw_demo_candidate = next(iter(_demo_session_token_candidates_from_request()), None)
    if raw_demo_candidate:
        return _normalize_chat_session_id(raw_demo_candidate), raw_demo_candidate, "demo_session_candidate"

    return _normalize_chat_session_id(None), None, "generated"


def _demo_session_token_from_request() -> str | None:
    for candidate in _demo_session_token_candidates_from_request():
        if decode_demo_session_token(candidate):
            return candidate
    return None


def _demo_session_token_candidates_from_request(*, include_bearer: bool = True) -> list[str]:
    auth_header = request.headers.get("Authorization") or ""
    bearer = ""
    if auth_header.lower().startswith("bearer "):
        bearer = auth_header.split(None, 1)[1].strip()

    payload = _request_json_payload()

    candidates = [
        request.headers.get("X-Demo-Session-Id"),
        request.headers.get("X-Demo-Session"),
        request.args.get("demo_session_id"),
        request.args.get("session"),
        payload.get("demo_session_id"),
        payload.get("session_id"),
        payload.get("session"),
    ]
    if include_bearer:
        candidates.append(bearer)
    normalized = []
    for candidate in candidates:
        candidate = str(candidate or "").strip()
        if candidate:
            normalized.append(candidate)
    return normalized


def _resolve_demo_session_payload() -> dict:
    token = _demo_session_token_from_request()
    payload = decode_demo_session_token(token) if token else None
    return payload if isinstance(payload, dict) else {}


def _demo_session_idempotency_context() -> dict[str, str]:
    """Return non-secret context that binds a request to one demo session.

    Demo credentials supplied through headers or Authorization are not part of
    the query/body canonicalization.  Persist only their digest inside the
    request digest, never the raw bearer value.
    """

    auth_header = request.headers.get("Authorization") or ""
    bearer = (
        auth_header.split(None, 1)[1].strip()
        if auth_header.lower().startswith("bearer ") and " " in auth_header
        else ""
    )
    candidates = [
        ("header:x-demo-session-id", request.headers.get("X-Demo-Session-Id")),
        ("header:x-demo-session", request.headers.get("X-Demo-Session")),
    ]
    if getattr(g, "owner_resolution_source", None) != "jwt_widget_owner":
        candidates.append(("authorization:bearer", bearer))

    for source, candidate in candidates:
        token = str(candidate or "").strip()
        payload = decode_demo_session_token(token) if token else None
        if token and isinstance(payload, dict):
            return {
                "demo_session_source": source,
                "demo_session_token_sha256": hashlib.sha256(
                    token.encode("utf-8")
                ).hexdigest(),
                "demo_session_tenant": str(
                    payload.get("tenant_slug") or ""
                ).strip().lower(),
                "demo_session_sector": str(
                    payload.get("sector") or ""
                ).strip().lower(),
            }
    # Query/form/JSON credentials are already covered by canonical request
    # fields. Omitting empty authorization context preserves existing hashes.
    return {}


def _invalid_demo_session_token_from_request(*, include_bearer: bool = True) -> str | None:
    payload = _request_json_payload()
    # These fields unambiguously claim to carry a demo credential.  Reject a
    # malformed value even when it no longer resembles a JWT (for example, a
    # truncated/tampered token) instead of silently falling back to another
    # tenant credential and reaching an old replay receipt.
    explicit_demo_candidates = (
        request.headers.get("X-Demo-Session-Id"),
        request.headers.get("X-Demo-Session"),
        request.args.get("demo_session_id"),
        payload.get("demo_session_id"),
    )
    for candidate in explicit_demo_candidates:
        normalized = str(candidate or "").strip()
        if normalized and not decode_demo_session_token(normalized):
            return normalized

    for candidate in _demo_session_token_candidates_from_request(include_bearer=include_bearer):
        if _is_jwt_token(candidate) and not decode_demo_session_token(candidate):
            return candidate
    return None


def _demo_session_error_response(reason_code: str, message: str, status_code: int = 400):
    request_id = request.headers.get("X-Request-Id") or getattr(g, "request_id", None) or uuid.uuid4().hex
    g.request_id = request_id
    response = jsonify(
        {
            "contract_version": "shared.error.v1",
            "ok": False,
            "request_id": request_id,
            "reason_code": reason_code,
            "message": message,
            "retryable": False,
            "error": {"code": status_code, "message": message},
        }
    )
    response.status_code = status_code
    response.headers["X-Request-Id"] = request_id
    return response


def _owner_for_tenant_profile(tenant: TenantProfile | None) -> User | None:
    if not tenant:
        return None
    return tenant.municipio or tenant.pyme


def _request_has_demo_evidence(owner_user, context_data) -> bool:
    """Session/rubro/tenant selectors identify a chat, not a sandbox demo."""
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload if isinstance(payload, dict) else request.form
    if (
        payload.get("demo_mode")
        or payload.get("demo_session_id")
        or request.args.get("demo_session_id")
        or request.headers.get("X-Demo-Session-Id")
        or request.headers.get("X-Demo-Session")
        or _demo_session_token_from_request()
        or (getattr(g, "owner_resolution_source", None) != "default_municipio_owner"
            and demo_rubro_for_token(getattr(owner_user, "token", None)))
    ):
        return True
    data = context_data if isinstance(context_data, dict) else {}
    if decode_demo_session_token(data.get("demo_session_id")):
        return True
    # These fields are persisted by _activate_demo_session after a registry
    # selection. Do not erase a real selection just because a slug also arrived.
    key = data.get("demo_key")
    selected_owner_id = data.get("demo_owner_user_id")
    if _owner_context_is_trusted(owner_user, getattr(g, "owner_resolution_source", None)) and selected_owner_id != owner_user.id:
        # A validated entity context deliberately replaced the old selection.
        return False
    return bool(key and selected_owner_id and any(
        option.get("key") == key and option.get("owner_user_id") == selected_owner_id
        for option in _load_demo_rubros()
    ))


def _resolve_regular_chat_tenant(*, owner_user, current_user, anon_id, chat_context):
    """Resolve an explicit public workspace without demo/first-row fallbacks.

    This binds public chat context only; it grants no admin or private-source
    access. Existing authenticated/entity owners must still match the tenant.
    """
    from services.tenant_resolver import resolve_tenant_only, TenantResolutionError
    from services.municipio_chat_idempotency import IdempotencyScopeConflict

    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload if isinstance(payload, dict) else request.form
    bootstrap = payload.get("chat_bootstrap")
    bootstrap = bootstrap if isinstance(bootstrap, dict) else {}
    inner = bootstrap.get("payload")
    inner = inner if isinstance(inner, dict) else {}
    selectors = [str(value).strip().lower() for value in (
        request.headers.get("X-Tenant-Slug"),
        *request.args.getlist("tenant_slug"), *request.args.getlist("tenant"),
        payload.get("tenant_slug"), payload.get("tenant"),
        bootstrap.get("tenant_slug"), inner.get("tenant_slug"),
    ) if value not in (None, "")]
    if not selectors:
        return None
    if len(set(selectors)) != 1:
        raise IdempotencyScopeConflict("El contexto de organización no coincide.")
    if selectors[0] in {"municipio", "pyme"}:
        return None
    try:
        tenant = resolve_tenant_only(
            tenant_slug=selectors[0], require_explicit_slug=True,
            allow_fallback=False, allow_lazy_demo_creation=False,
            allow_context_fallback=False, register_widget_token=False,
        )
    except TenantResolutionError as exc:
        raise IdempotencyScopeConflict("La organización no está disponible.") from exc
    # Generic aliases are discovery selectors, never evidence for clearing a
    # stored demo. The productive path requires the exact canonical slug.
    if tenant.slug.lower() != selectors[0]:
        return None
    owner = tenant.municipio if tenant.tipo == "municipio" else tenant.pyme
    if owner is None or getattr(owner, "tenant_id", None) not in (None, tenant.id):
        raise IdempotencyScopeConflict("El contexto de organización no coincide.")
    source = getattr(g, "owner_resolution_source", None)
    if owner_user is not None and (
        _owner_context_is_trusted(owner_user, source) or source == "jwt_widget_owner"
    ) and owner_user.id != owner.id:
        raise IdempotencyScopeConflict("El contexto de organización no coincide.")
    _assert_municipio_session_context_scope(
        chat_context, tenant_id=tenant.id if chat_context.tenant_id is not None else None,
        current_user=current_user, anon_id=anon_id,
        allow_authenticated_transition=False, bind_authenticated_transition=False,
    )
    # A new/unbound row was selected through the same actor/anonymous identity.
    # Binding it prevents subsequent requests from reusing it for another tenant.
    chat_context.tenant_id = tenant.id
    return tenant


def _owner_plan_limit_for_tenant(owner_user, tenant):
    from services.plan_access import normalize_plan
    from services.plan_config import get_plan_metadata
    from utils.plan_limits import limite_para_usuario
    if tenant is None:
        return limite_para_usuario(owner_user)
    plan = normalize_plan(tenant.plan)
    metadata = get_plan_metadata("gratis" if plan == "free" else plan)
    if metadata is not None:
        return metadata.message_limit
    # An unsupported tenant plan cannot inherit unlimited legacy User.plan.
    legacy_limit = limite_para_usuario(owner_user)
    return legacy_limit if legacy_limit is not None else get_plan_metadata("gratis").message_limit


def _extract_text_value(payload) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload.strip()
    if isinstance(payload, dict):
        for key in ("texto", "text", "pregunta", "value"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _build_demo_lead_prompt(message_body: str, *, pedir_info: str) -> Dict[str, object]:
    return {
        "message_body": message_body,
        "respuesta": message_body,
        "message_type": "interactive_buttons",
        "pedir_info": pedir_info,
        "fuente": "demo_lead_capture",
        "botones": [
            {"texto": "Continuar demo", "action": DEMO_MENU_HOME_ACTION, "action_id": DEMO_MENU_HOME_ACTION},
            {"texto": "Ver rubros", "action": DEMO_MENU_BACK_ACTION, "action_id": DEMO_MENU_BACK_ACTION},
        ],
        "generar_audio": False,
    }


def _notify_superadmin_new_lead(ticket: MunicipioTicket, *, lead_nombre: str, lead_telefono: str, lead_email: str, rubro_demo: str) -> None:
    superadmin_phone = current_app.config.get("SUPERADMIN_LEAD_PHONE", "+5492613168608")
    superadmin_email = current_app.config.get("SUPERADMIN_LEAD_EMAIL") or current_app.config.get("MAIL_FROM_ADDRESS")
    resumen = (
        f"Nuevo lead demo: {lead_nombre} | Tel: {lead_telefono} | Email: {lead_email} | "
        f"Rubro: {rubro_demo} | Ticket #{ticket.nro_ticket}"
    )

    enviar_notificacion_whatsapp_con_plantilla(
        superadmin_phone,
        "Superadmin",
        ticket.nro_ticket,
        categoria="lead_demo",
        mensaje=resumen,
    )
    enviar_notificacion_sms(superadmin_phone, resumen)

    if superadmin_email:
        enviar_email(
            superadmin_email,
            f"Nuevo lead demo #{ticket.nro_ticket}",
            (
                f"<p>Se registró un nuevo prospecto desde la demo pública.</p>"
                f"<ul><li>Nombre: {lead_nombre}</li><li>Teléfono: {lead_telefono}</li>"
                f"<li>Email: {lead_email}</li><li>Rubro: {rubro_demo}</li></ul>"
            ),
            resumen,
        )


def _create_demo_lead_ticket(*, tenant: Optional[TenantProfile], owner_user: Optional[User], anon_id: Optional[str], chat_session_id: str, lead_nombre: str, lead_telefono: str, lead_email: str, rubro_demo: str) -> MunicipioTicket:
    scope = normalize_municipio_ticket_write_scope(
        {
            "tenant_id": getattr(tenant, "id", None),
            "municipio_id": getattr(owner_user, "id", None),
        }
    )

    ticket = MunicipioTicket(
        pregunta="Prospecto generado desde demo pública",
        asunto=f"Lead prospecto demo - {rubro_demo}",
        categoria="lead_demo_prospecto",
        detalles=f"Sesión: {chat_session_id} | Rubro demo: {rubro_demo}",
        nombre_vecino=lead_nombre,
        telefono_vecino=lead_telefono,
        email_vecino=lead_email,
        canal_ingreso="web_demo_widget",
        anon_id=anon_id,
        municipio_id=scope["municipio_id"],
        tenant_id=scope["tenant_id"],
    )
    db.session.add(ticket)
    db.session.flush()
    return ticket


def _persist_core_conversation_messages(
    *,
    tenant_id: Optional[int],
    chat_session_id: Optional[str],
    anon_id: Optional[str],
    actor_user: Optional[User],
    user_message: Optional[str],
    bot_payload: Optional[dict],
) -> None:
    """Persist user + assistant turns into BE-01 conversation core tables."""

    if not tenant_id or not chat_session_id:
        return

    user_text = (user_message or "").strip()
    if not user_text:
        return

    bot_payload = bot_payload or {}
    bot_text = (
        bot_payload.get("respuesta")
        or bot_payload.get("message_body")
        or bot_payload.get("texto")
        or ""
    )
    if isinstance(bot_text, dict):
        bot_text = bot_text.get("text") or bot_text.get("texto") or ""
    bot_text = str(bot_text).strip()

    resolver = ConversationResolver(int(tenant_id))
    resolved = resolver.resolve_or_create(
        chat_session_id=chat_session_id,
        channel="web",
        channel_identity=anon_id or (str(actor_user.id) if actor_user else None),
        user_id=getattr(actor_user, "id", None),
    )
    resolver.append_message(
        conversation_id=resolved.conversation.id,
        channel_session_id=resolved.channel_session.id,
        sender_type="user",
        sender_user_id=getattr(actor_user, "id", None),
        direction="in",
        body=user_text,
        metadata={"source": "routes.chat.ask"},
    )
    if bot_text:
        resolver.append_message(
            conversation_id=resolved.conversation.id,
            channel_session_id=resolved.channel_session.id,
            sender_type="assistant",
            direction="out",
            body=bot_text,
            metadata={
                "source": "routes.chat.ask",
                "fuente": bot_payload.get("fuente"),
                "message_type": bot_payload.get("message_type"),
            },
        )


def _load_demo_rubros() -> List[Dict[str, Optional[str]]]:
    """Recupera la configuración de demos y la enriquece con datos reales."""

    opciones: List[Dict[str, Optional[str]]] = []
    for demo in load_demo_rubros():
        opciones.append(demo.to_internal_dict())
    return opciones


def _extract_demo_key(action_id: Optional[str]) -> Optional[str]:
    if not action_id:
        return None
    value = str(action_id).strip()
    if not value:
        return None

    if ":" in value:
        prefix, candidate = value.split(":", 1)
        if prefix != DEMO_ACTION_PREFIX:
            return None
    elif value.startswith(f"{DEMO_ACTION_PREFIX}_"):
        candidate = value[len(f"{DEMO_ACTION_PREFIX}_"):]
    elif value.startswith(DEMO_ACTION_PREFIX):
        candidate = value[len(DEMO_ACTION_PREFIX):]
        candidate = candidate.lstrip(":_")
    else:
        return None

    candidate = candidate.strip().lower()
    return candidate or None




def _extract_demo_segment(action_id: Optional[str]) -> Optional[str]:
    if not action_id:
        return None
    value = str(action_id).strip().lower()
    if not value:
        return None

    if value.startswith(f"{DEMO_SEGMENT_PREFIX}:"):
        return value.split(":", 1)[1].strip() or None

    if value in {"gobiernos", "gobierno", "sector_publico", "publico"}:
        return "gobiernos"
    if value in {"empresas", "empresa", "pyme", "pymes", "negocios"}:
        return "empresas"

    return None

def _is_init_payload(payload) -> bool:
    if payload is None:
        return True
    if isinstance(payload, str):
        return payload.strip() in ("", "__INIT__")
    if isinstance(payload, dict):
        inner = payload.get("pregunta")
        if inner is None:
            return True
        if isinstance(inner, str) and inner.strip() in ("", "__INIT__"):
            return True
    return False




def _anonymous_session_identities(*values: str | None) -> list[str]:
    identities: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in identities:
            identities.append(text)
    return identities


def _anonymous_message_count(session_id: str, window_minutes: int, *extra_session_ids: str | None) -> int:
    """Count billable anonymous messages in the active window.

    Excludes synthetic init payloads so a frontend handshake (`__INIT__`) does
    not consume quota and immediately block the first real message.
    """

    session_ids = _anonymous_session_identities(session_id, *extra_session_ids)
    if not session_ids:
        return 0

    return (
        Conversacion.query
        .filter(Conversacion.session_id.in_(session_ids))
        .filter(Conversacion.timestamp >= datetime.utcnow() - timedelta(minutes=window_minutes))
        .filter(~Conversacion.pregunta.in_(["", "__INIT__"]))
        .count()
    )




def _should_enforce_owner_plan_limit(*, demo_flow_active: bool, is_init_request: bool, is_public_landing: bool, is_anonymous: bool, has_entity_token: bool) -> bool:
    """Return whether owner plan-limit checks should be applied.

    Public landing demo/widget sessions authenticated via entity token should not
    be blocked by owner plan limits; otherwise prospects hit 403 on first
    interactions and cannot complete the trial experience.
    """

    if demo_flow_active or is_init_request:
        return False

    # Public anonymous web visitors should never be blocked by owner plan
    # counters during discovery. Entity token detection can fail depending on
    # proxy/header transformations, so we intentionally do not require it.
    if is_public_landing and is_anonymous:
        return False

    return True



def _is_public_landing_request() -> bool:
    """Return True when request comes from public marketing site."""

    origin = (request.headers.get("Origin") or "").lower()
    referer = (request.headers.get("Referer") or "").lower()
    landing_source = origin or referer
    return "chatboc.ar" in landing_source and "app.chatboc.ar" not in landing_source


def _extract_entity_token_hint() -> str | None:
    """Best-effort extraction of static entity/widget token from request.

    Public embeds often authenticate with X-Token (static owner/entity token),
    not JWT. We must detect that to avoid applying owner plan-limit guards to
    demo/public prospect sessions.
    """

    candidates = [
        request.args.get("entityToken"),
        request.args.get("owner_token") or request.args.get("ownerToken"),
        request.args.get("widget_token"),
        request.args.get("token"),
        request.headers.get("X-Entity-Token"),
        request.headers.get("X-Owner-Token"),
        request.headers.get("X-Widget-Token"),
        request.headers.get("X-Token"),
    ]

    auth_header = request.headers.get("Authorization") or ""
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header.split(None, 1)[1]
        if bearer_token and not _is_jwt_token(bearer_token):
            candidates.append(bearer_token)

    for candidate in candidates:
        if candidate and str(candidate).strip():
            return str(candidate).strip()

    return None


def _log_widget_request(response, user):
    """Log widget requests without serializing credentials or tenant names."""

    status_code = None
    response_obj = response
    if isinstance(response, tuple):
        response_obj = response[0]
        status_code = response[1] if len(response) > 1 else None
    if status_code is None and hasattr(response_obj, "status_code"):
        status_code = response_obj.status_code

    entity_token = getattr(user, "entity_token", None) if user else None

    current_app.logger.info(
        "WIDGET_REQ path=%s user_id=%s tenant_present=%s has_entity_token=%s status=%s",
        getattr(request, "path", None),
        _safe_internal_log_id(getattr(user, "id", None)) if user else None,
        bool(getattr(user, "tenant_slug", None)) if user else False,
        bool(entity_token),
        status_code,
    )

    return response


def _build_demo_selector_payload(
    opciones: List[Dict[str, Optional[str]]],
    *,
    segment_filter: Optional[str] = None,
) -> Dict[str, object]:
    segment_normalized = (segment_filter or "").strip().lower() or None

    def _segment_of(option: Dict[str, object]) -> str:
        segment_raw = str(option.get("segment") or "").strip().lower()
        if segment_raw.startswith("gob") or str(option.get("tipo_chat") or "").strip().lower() == "municipio":
            return "gobiernos"
        return "empresas"

    groups: OrderedDict[str, List[Dict[str, object]]] = OrderedDict([("gobiernos", []), ("empresas", [])])
    for opcion in opciones:
        groups[_segment_of(opcion)].append(opcion)

    if segment_normalized in groups:
        filtered = groups.get(segment_normalized) or []
        titulo_segmento = "Soluciones para Sector Público" if segment_normalized == "gobiernos" else "Soluciones para Empresas"
        mensaje = f"Perfecto. Elegí el rubro dentro de {titulo_segmento}:"
        botones: List[Dict[str, object]] = []
        for opcion in filtered:
            action_value = f"{DEMO_ACTION_PREFIX}:{opcion['key']}"
            boton = {
                "texto": opcion["label"],
                "action_id": action_value,
                "action": action_value,
                "id": action_value,
            }
            if opcion.get("descripcion"):
                boton["descripcion"] = opcion["descripcion"]
            botones.append(boton)

        back_action = f"{DEMO_SEGMENT_PREFIX}:all"
        botones.append({
            "texto": "⬅️ Volver a categorías",
            "action": back_action,
            "action_id": back_action,
            "id": back_action,
        })
        return {
            "message_body": mensaje,
            "options_list": botones,
            "botones": botones,
            "message_type": "interactive_list",
            "fuente": "demo_selector",
            "demo_selector_mode": "segment_rubros",
            "segment": segment_normalized,
            "generar_audio": True,
        }

    mensaje = current_app.config.get(
        "DEMO_WELCOME_MESSAGE",
        "👋 ¡Bienvenido a la demo de Chatboc! Elegí la experiencia que querés probar:",
    )
    category_buttons = [
        {
            "texto": "Soluciones Para Empresas",
            "action": f"{DEMO_SEGMENT_PREFIX}:empresas",
            "action_id": f"{DEMO_SEGMENT_PREFIX}:empresas",
            "id": f"{DEMO_SEGMENT_PREFIX}:empresas",
            "descripcion": "Retail, salud, logística, fintech y más.",
        },
        {
            "texto": "Soluciones Para Sector Público",
            "action": f"{DEMO_SEGMENT_PREFIX}:gobiernos",
            "action_id": f"{DEMO_SEGMENT_PREFIX}:gobiernos",
            "id": f"{DEMO_SEGMENT_PREFIX}:gobiernos",
            "descripcion": "Municipios, atención ciudadana y trámites.",
        },
    ]

    grouped_sections = []
    for segment_key, entries in groups.items():
        if not entries:
            continue
        section_title = "Soluciones Para Sector Público" if segment_key == "gobiernos" else "Soluciones Para Empresas"
        rows = []
        for entry in entries:
            row_action = f"{DEMO_ACTION_PREFIX}:{entry['key']}"
            rows.append(
                {
                    "id": row_action,
                    "title": entry.get("label") or entry.get("key"),
                    "description": entry.get("descripcion") or "",
                }
            )
        grouped_sections.append({"title": section_title, "rows": rows})

    return {
        "message_body": mensaje,
        "options_list": category_buttons,
        "botones": category_buttons,
        "message_type": "interactive_list",
        "fuente": "demo_selector",
        "demo_selector_mode": "segment_categories",
        "interactive_sections": grouped_sections,
        "generar_audio": True,
    }


def _owner_context_is_trusted(owner_user: Optional[User], resolution_source: Optional[str]) -> bool:
    """Return True when the owner comes from a tenant-specific context.

    We only trust owners that were resolved from explicit auth/entity context or
    that were previously persisted in the same chat session. The generic
    fallback municipality owner used on the public landing must not disable the
    demo selector by itself.
    """

    if not owner_user:
        return False

    return (resolution_source or "").strip().lower() in {
        "jwt_parent_owner",
        "jwt_self_owner",
        "static_entity_token",
        "explicit_entity_token",
        "session_owner_context",
        "demo_session_tenant",
        "public_tenant_context",
    }


def _tenant_profile_chat_type(tenant: Optional[TenantProfile]) -> Optional[str]:
    if not tenant:
        return None
    tipo = (getattr(tenant, "tipo", None) or "").strip().lower()
    if tipo == "municipio":
        return "municipio"
    return "pyme"


def _tenant_slug_aliases(value: object) -> list[str]:
    raw = str(value or "").strip().lower()
    if not raw:
        return []
    candidates = [raw]
    if raw.endswith(".chatboc.ar"):
        candidates.append(raw[: -len(".chatboc.ar")])
    if raw.startswith("www."):
        candidates.append(raw[4:])
    if "." in raw:
        candidates.append(raw.split(".", 1)[0])
    result: list[str] = []
    for candidate in candidates:
        candidate = candidate.strip().lower()
        if candidate and candidate not in result:
            result.append(candidate)
    return result


def _first_education_tenant_for_chat_demo() -> Optional[TenantProfile]:
    query = TenantProfile.query.filter(TenantProfile.is_active.is_(True)).order_by(
        TenantProfile.created_at.asc(),
        TenantProfile.id.asc(),
    )
    from services.demo_pillar_catalog import demo_tenant_preference

    schools = sorted((tenant for tenant in query.all() if is_education_tenant(tenant)), key=demo_tenant_preference)
    if schools:
        return schools[0]
    return _first_active_tenant_for_demo("pyme")


def _demo_sector_from_values(*values: object, tipo_chat: str | None = None) -> str:
    haystack = " ".join(fold_text(value) for value in values if value is not None)
    if any(token in haystack for token in ("comunidades", "consorcio", "barrios_cerrados", "clubes")):
        return "comunidades"
    if any(token in haystack for token in ("educacion", "education", "colegio", "colegios", "escuela", "instituto", "jardin")):
        return "educacion"
    if any(token in haystack for token in ("gobierno", "gobiernos", "municipio", "municipal", "tramite", "reclamo")):
        return "gobierno"
    if (tipo_chat or "").strip().lower() == "municipio":
        return "gobierno"
    return "empresas"


def _resolve_demo_tenant_for_chat(demo_tenant_slug: str | None, sector: str | None) -> Optional[TenantProfile]:
    aliases = _tenant_slug_aliases(demo_tenant_slug)
    for alias in aliases:
        tenant = (
            TenantProfile.query.filter(func.lower(TenantProfile.slug) == alias)
            .order_by(TenantProfile.id.desc())
            .first()
        )
        if tenant:
            return tenant

    inferred_sector = _demo_sector_from_values(sector, demo_tenant_slug)
    if inferred_sector == "educacion":
        return _first_education_tenant_for_chat_demo()
    if inferred_sector == "gobierno":
        return _first_active_tenant_for_demo("municipio")
    if inferred_sector == "empresas":
        return _first_active_tenant_for_demo("pyme")
    return None


def _demo_button(label: str, action_id: str, description: str | None = None) -> dict[str, object]:
    button = {
        "id": action_id,
        "texto": label,
        "label": label,
        "title": label,
        "action": action_id,
        "action_id": action_id,
        "intent": action_id,
        "type": "quick_reply",
        "enabled": True,
    }
    if description:
        button["description"] = description
        button["descripcion"] = description
    return button


def _is_demo_survey_menu_request(action_id: Optional[str], question_text: str | None = None) -> bool:
    raw_action = str(action_id or "").strip()
    if raw_action == "mostrar_menu_encuestas" or raw_action.startswith("mostrar_menu_encuestas::"):
        return True

    folded_action = fold_text(raw_action).replace(" ", "_")
    if folded_action in {
        "encuestas_y_votaciones",
        "encuestas_votaciones",
        "ver_encuestas",
        "ver_votaciones",
        "mostrar_encuestas",
        "mostrar_votaciones",
        "sondeos",
        "encuestas",
        "votaciones",
    }:
        return True

    folded_question = fold_text(question_text or "")
    if not folded_question:
        return False
    return (
        "encuesta" in folded_question
        or "votacion" in folded_question
        or "sondeo" in folded_question
        or "participacion ciudadana" in folded_question
    )


def _normalized_demo_action_buttons(*sources: object, sector: str = "empresas") -> list[dict[str, object]]:
    buttons: list[dict[str, object]] = []
    seen: set[str] = set()

    def add(raw: object) -> None:
        if isinstance(raw, dict):
            label = str(
                raw.get("label")
                or raw.get("texto")
                or raw.get("title")
                or raw.get("text")
                or ""
            ).strip()
            action_id = str(
                raw.get("action_id")
                or raw.get("intent")
                or raw.get("action")
                or raw.get("id")
                or raw.get("key")
                or label
            ).strip()
            description = raw.get("description") or raw.get("descripcion") or raw.get("detail")
        else:
            label = str(raw or "").strip()
            action_id = label
            description = None
        if not label or not action_id:
            return
        key = fold_text(action_id).replace(" ", "_") or fold_text(label).replace(" ", "_")
        if not key or key in seen:
            return
        seen.add(key)
        buttons.append(_demo_button(label, action_id, str(description) if description else None))

    for source in sources:
        if isinstance(source, dict):
            for key in (
                "primary_actions",
                "quick_menu",
                "actions",
                "quick_actions",
                "items",
                "options_list",
                "botones",
                "quick_replies",
            ):
                nested = source.get(key)
                if isinstance(nested, list):
                    for item in nested:
                        add(item)
            if any(k in source for k in ("label", "texto", "title", "action_id", "intent", "id")):
                add(source)
        elif isinstance(source, list):
            for item in source:
                add(item)

    defaults = {
        "educacion": [
            _demo_button("Crear caso escolar", "create_school_case", "Abrir seguimiento escolar con secretaria."),
            _demo_button("Justificar inasistencia", "justify_absence", "Adjuntar motivo, certificado o aviso de ausencia."),
            _demo_button("Hablar con secretaria", "talk_secretary", "Derivar a una persona administrativa."),
        ],
        "gobierno": [
            _demo_button("Crear reclamo", "crear_reclamo", "Contame que paso. Podes adjuntar foto, audio o ubicacion."),
            _demo_button("Consultar estado", "consultar_estado_reclamo", "Busca un reclamo por numero o datos de contacto."),
            _demo_button("Consultar tramite", "consultar_tramite", "Responde desde tramites publicados por el municipio."),
            _demo_button("Hablar con una persona", "derivar_humano", "Deriva a mesa de atencion si esta disponible."),
        ],
        "empresas": [
            _demo_button("Consultar producto", "consultar_producto", "Busca precio, disponibilidad o detalle publicado por el comercio."),
            _demo_button("Crear pedido", "crear_pedido", "Pide datos y confirma el pedido solo con respuesta del backend."),
            _demo_button("Cotizar envio", "cotizar_envio", "Usa direccion o ubicacion enviada por el usuario."),
            _demo_button("Hablar con ventas", "capturar_lead_comercial", "Deriva o registra lead comercial."),
        ],
    }
    for button in defaults.get(sector, defaults["empresas"]):
        key = fold_text(button.get("action_id")).replace(" ", "_")
        if key not in seen:
            seen.add(key)
            buttons.append(button)
    return buttons


def _next_pyme_ticket_number() -> int:
    try:
        current = db.session.query(func.max(PymeTicket.nro_ticket)).scalar()
        return int(current or 0) + 1
    except Exception:
        return int(datetime.utcnow().strftime("%H%M%S"))


def _persist_demo_pyme_ticket(
    *,
    tenant: Optional[TenantProfile],
    owner_user: Optional[User],
    anon_id: Optional[str],
    asunto: str,
    categoria: str,
    pregunta: str,
    estado: str = "nuevo",
    archivo_adjunto_id: object = None,
) -> Optional[PymeTicket]:
    if not owner_user:
        return None
    try:
        ticket = PymeTicket(
            tenant_id=getattr(tenant, "id", None),
            pregunta=pregunta or asunto,
            asunto=asunto[:200],
            categoria=categoria[:100],
            user_id=getattr(owner_user, "id", None),
            estado=estado[:30],
            anon_id=anon_id,
            nro_ticket=_next_pyme_ticket_number(),
            rubro_id=getattr(owner_user, "rubro_id", None),
        )
        db.session.add(ticket)
        db.session.flush()
        comment = TicketComentario(
            pyme_ticket_id=ticket.id,
            comentario=pregunta or asunto,
            anon_id=anon_id,
            origen="widget",
            estado_ticket=estado[:30],
        )
        if archivo_adjunto_id:
            try:
                comment.archivo_adjunto_id = int(archivo_adjunto_id)
            except (TypeError, ValueError):
                pass
        db.session.add(comment)
        return ticket
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.warning(
            "[DEMO_WIDGET_RUNTIME] could not persist pyme ticket error_type=%s",
            type(exc).__name__,
        )
        return None


def _build_demo_ticket_live_chat_contract(
    ticket: Optional[PymeTicket],
    tenant: Optional[TenantProfile],
) -> dict:
    if not ticket or not getattr(ticket, "id", None):
        return {
            "status": "unavailable",
            "availability": "ticket_not_created",
            "access_mode": "none",
        }
    try:
        room = build_ticket_room("pyme", ticket.id)
        return attach_ticket_room_access(
            build_tenant_live_chat_status(tenant, socket_room=room),
            ticket_type="pyme",
            ticket_id=ticket.id,
        )
    except Exception as exc:
        current_app.logger.error(
            "[DEMO_WIDGET_RUNTIME] could not build signed live-chat access "
            "ticket_id=%s error_type=%s",
            _safe_internal_log_id(getattr(ticket, "id", None)),
            type(exc).__name__,
        )
        return {
            "status": "unavailable",
            "availability": "credential_generation_failed",
            "access_mode": "none",
        }


def _persist_demo_pyme_order(
    *,
    tenant: Optional[TenantProfile],
    owner_user: Optional[User],
    question: str,
) -> Optional[PymePedido]:
    if not owner_user:
        return None
    try:
        details = [
            {
                "nombre": "Pedido demo",
                "cantidad": 1,
                "precio": None,
                "source": "demo_widget_runtime",
                "note": question or "Pedido iniciado desde menu demo.",
            }
        ]
        pedido = PymePedido(
            pyme_id=owner_user.id,
            asunto="Pedido demo desde widget",
            detalles=json.dumps(details),
            monto_total=None,
            tenant_id=getattr(tenant, "id", None),
            idempotency_key=f"demo-widget-{uuid.uuid4().hex}",
            channel="widget",
        )
        db.session.add(pedido)
        db.session.flush()
        return pedido
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.warning(
            "[DEMO_WIDGET_RUNTIME] could not persist pyme order error_type=%s",
            type(exc).__name__,
        )
        return None


def _demo_comunidades_response(
    *,
    tenant: Optional[TenantProfile],
    entrada: str,
    contexto_chat: dict,
    attachment_info: Optional[dict],
    request_id: str,
    chat_session_id: Optional[str],
) -> Optional[dict]:
    """Answer the public neighbour demo with the real community engine, in simulation.

    Nothing is written: balances, notices, spaces and votes are read from the invented
    demonstration building, and claims, bookings and votes are only simulated.
    """
    from models_comunidades import Comunidad, ComunidadUnidad
    from services.comunidades_conversacion import responder as responder_comunidad

    tenant_id = getattr(tenant, "id", None)
    if not tenant_id:
        return None
    # The rubro chosen in the widget (gated community, club) picks a community of that kind when the
    # demo organization has one; otherwise the building answers.
    pista = json.dumps([contexto_chat.get(k) for k in ("rubro_context", "demo_metadata", "rubro", "demo_rubro")],
                       default=str, ensure_ascii=False).lower()
    tipo = ("barrio_cerrado" if ("barrios_cerrados" in pista or "barrio_cerrado" in pista)
            else "club" if ('"clubes"' in pista or "subvertical\": \"club" in pista or "clubes" in pista) else None)
    comunidad = (
        Comunidad.query.filter_by(tenant_id=tenant_id, tipo=tipo, estado="activa").order_by(Comunidad.id.asc()).first()
        if tipo else None
    ) or Comunidad.query.filter_by(tenant_id=tenant_id, tipo="consorcio").order_by(Comunidad.id.asc()).first() \
      or Comunidad.query.filter_by(tenant_id=tenant_id).order_by(Comunidad.id.asc()).first()
    if comunidad is None:
        return None
    unidades = (
        ComunidadUnidad.query.filter_by(tenant_id=tenant_id, comunidad_id=comunidad.id)
        .order_by(ComunidadUnidad.id.asc())
        .all()
    )
    if not unidades:
        return None
    # Show the most telling case: a unit that owes, so the balance answer has an amount and a due date.
    unidad = unidades[min(4, len(unidades) - 1)]
    try:
        from decimal import Decimal
        from services.comunidades_expensas import cuenta_corriente

        filas = cuenta_corriente(db.session, tenant_id, comunidad.id).get("unidades") or []
        deudora = max(filas, key=lambda f: Decimal(str(f.get("saldo") or 0)), default=None)
        if deudora and Decimal(str(deudora.get("saldo") or 0)) > 0:
            unidad = next((u for u in unidades if u.id == deudora["unidad_id"]), unidad)
    except Exception:
        db.session.rollback()
    estado = contexto_chat.get("comunidades_demo_estado") if isinstance(contexto_chat, dict) else None
    inicio = {"__INIT__", "initial_greeting", "menu", "menu_principal", "main_menu", "start", "inicio"}
    entrada = "" if str(entrada or "").strip() in inicio else str(entrada or "")
    foto = "foto-demo" if attachment_info else None
    resultado = responder_comunidad(
        db.session, tenant_id, comunidad.id, unidad.id, entrada, estado, simular=True, foto=foto,
    )
    if isinstance(contexto_chat, dict):
        contexto_chat["comunidades_demo_estado"] = resultado.get("estado") or {}
    mensajes = resultado.get("mensajes") or []
    texto = "\n\n".join(str(m.get("texto") or "").strip() for m in mensajes if m.get("texto")).strip()
    botones_raw = next((m.get("botones") for m in reversed(mensajes) if m.get("botones")), []) or []
    botones = [_demo_button(str(b.get("titulo") or ""), str(b.get("id") or "")) for b in botones_raw if b.get("id")]
    payload = {
        "contract_version": "demo.widget_runtime.v1",
        "ok": True,
        "success": True,
        "request_id": request_id,
        "message_body": texto or "¿Qué necesitás?",
        "message_type": "interactive_buttons" if botones else "text",
        "botones": botones,
        "options_list": botones,
        "fuente": "comunidades_widget_demo",
        "data": {
            "sector": "comunidades",
            "tenant_slug": getattr(tenant, "slug", None),
            "chat_id": chat_session_id,
            "derivar": bool(resultado.get("derivar")),
        },
        "skip_audio_generation": True,
    }
    normalize_response_payload(payload)
    return payload


def _demo_widget_runtime_response(
    *,
    sector: str,
    action_id: Optional[str],
    question: object,
    contexto_chat: dict,
    tenant: Optional[TenantProfile],
    owner_user: Optional[User],
    anon_id: Optional[str],
    chat_session_id: Optional[str],
    chat_db_context: Optional[ChatSessionContext],
    attachment_info: Optional[dict],
    demo_session_payload: dict,
) -> Optional[dict]:
    normalized_action = fold_text(action_id).replace(" ", "_")
    question_text = question if isinstance(question, str) else _extract_text_value(question)
    question_text = str(question_text or "").strip()

    education_context = contexto_chat.get("education_context") if isinstance(contexto_chat.get("education_context"), dict) else {}
    education_payload = contexto_chat.get("education") if isinstance(contexto_chat.get("education"), dict) else {}
    demo_metadata = contexto_chat.get("demo_metadata") if isinstance(contexto_chat.get("demo_metadata"), dict) else {}
    rubro_context = contexto_chat.get("rubro_context") if isinstance(contexto_chat.get("rubro_context"), dict) else {}
    default_menu = contexto_chat.get("default_menu") if isinstance(contexto_chat.get("default_menu"), dict) else {}
    buttons = _normalized_demo_action_buttons(
        education_context,
        education_payload,
        demo_metadata,
        rubro_context,
        default_menu,
        contexto_chat.get("demo_quick_actions"),
        sector=sector,
    )

    is_menu_request = normalized_action in {"menu", "menu_principal", "menu_colegio", "main_menu"} or (
        not normalized_action and question_text in {"", "__INIT__"}
    )
    request_id = request.headers.get("X-Request-Id") or getattr(g, "request_id", None) or uuid.uuid4().hex
    g.request_id = request_id

    raw_action = str(action_id or "").strip()
    if _is_demo_survey_menu_request(raw_action, question_text):
        page = 1
        if "::" in raw_action:
            try:
                page = max(1, int(raw_action.rsplit("::", 1)[1]))
            except (TypeError, ValueError):
                page = 1
        menu_payload = build_demo_survey_chat_menu(
            sector=sector or (demo_metadata.get("sector") if isinstance(demo_metadata, dict) else None) or "general",
            tenant_slug=(
                getattr(tenant, "slug", None)
                or contexto_chat.get("demo_resolved_tenant_slug")
                or contexto_chat.get("demo_rubro_clave")
                or "demo"
            ),
            rubro=(
                contexto_chat.get("demo_rubro_clave")
                or contexto_chat.get("rubro_clave")
                or getattr(tenant, "slug", None)
                or "demo"
            ),
            channel=str(contexto_chat.get("channel") or "widget"),
            public_base_url=resolve_demo_public_frontend_base_url(current_app.config),
            page=page,
        )
        message_body = str(menu_payload.get("message_body") or "Estas son las encuestas y votaciones disponibles.").strip()
        payload = {
            "contract_version": "demo.widget_runtime.v1",
            "ok": True,
            "success": True,
            "request_id": request_id,
            "message": message_body,
            "message_body": message_body,
            "message_to_user": message_body,
            "respuesta": message_body,
            "respuesta_usuario": message_body,
            "assistant_message": {"role": "assistant", "content": message_body},
            "messages": [{"role": "assistant", "content": message_body}],
            "message_type": menu_payload.get("message_type") or "interactive_buttons",
            "botones": menu_payload.get("options_list") or [],
            "buttons": menu_payload.get("options_list") or [],
            "quick_replies": menu_payload.get("options_list") or [],
            "options_list": menu_payload.get("options_list") or [],
            "fuente": menu_payload.get("fuente") or "demo_encuestas_menu_v1",
            "data": {
                **(menu_payload.get("data") if isinstance(menu_payload.get("data"), dict) else {}),
                "sector": sector,
                "tenant_slug": getattr(tenant, "slug", None),
                "chat_id": chat_session_id,
            },
            "demo_surveys": menu_payload.get("surveys") or [],
            "pagination": menu_payload.get("pagination") or {},
            "skip_audio_generation": True,
        }
        normalize_response_payload(payload)
        return payload

    if sector == "comunidades":
        return _demo_comunidades_response(
            tenant=tenant,
            entrada=raw_action or question_text,
            contexto_chat=contexto_chat,
            attachment_info=attachment_info,
            request_id=request_id,
            chat_session_id=chat_session_id,
        )

    if sector == "educacion":
        intent = education_intent_from_action(action_id, tenant)
        if is_menu_request or intent == "menu_colegio":
            menu_payload = build_education_whatsapp_menu_payload(
                tenant,
                reduced=True,
                channel=str(contexto_chat.get("channel") or "widget"),
            )
            menu_buttons = menu_payload.get("options_list") or buttons[:6]
            education_payload_context = (
                menu_payload.get("education_context")
                if isinstance(menu_payload.get("education_context"), dict)
                else {}
            )
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": menu_payload.get("message_body")
                or "Estas en la demo escolar. Elegi una opcion para continuar.",
                "message_type": menu_payload.get("message_type") or "interactive_buttons",
                "botones": menu_buttons,
                "options_list": menu_buttons,
                "fuente": "education_widget_menu",
                "data": {
                    "sector": "educacion",
                    "tenant_slug": getattr(tenant, "slug", None),
                    "chat_id": chat_session_id,
                    "education_context": {
                        **education_payload_context,
                        "is_education": True,
                        "tenant_slug": getattr(tenant, "slug", None),
                        "primary_actions": education_primary_actions(),
                    },
                },
            }
            for key in (
                "generar_audio",
                "menu_audio_enabled",
                "audio_text",
                "tts_cache_text",
                "tts_cache_namespace",
                "audio_cache_policy",
                "tts_voice",
                "tts_model",
                "tts_style",
                "tts_speed",
                "menu_key",
                "menu_version",
                "channel",
                "reduced",
            ):
                if key in menu_payload:
                    payload[key] = menu_payload[key]
            normalize_response_payload(payload)
            return payload

        if owner_user and tenant:
            from services.pymes import responder_pyme as _responder_pyme

            direct_payload = {
                "pregunta": question_text,
                "action_id": action_id,
                "education_context": {
                    "is_education": True,
                    "tenant_slug": tenant.slug,
                },
            }
            if attachment_info:
                direct_payload["uploaded_file_info"] = attachment_info
                direct_payload["attachment_info"] = attachment_info
            result = _responder_pyme(
                direct_payload,
                owner_user,
                getattr(owner_user, "rubro", None),
                viewer_user=None,
                chat_db_context=chat_db_context,
                anon_id=anon_id,
                channel="widget",
            )
            if isinstance(result, dict):
                normalize_response_payload(result)
            return result

        intent = intent or "tramites_secretaria"
        prompt = education_prompt_for_intent(intent, tenant)
        pending_case = build_education_pending_case(intent)
        if isinstance(contexto_chat, dict):
            contexto_chat["education_context"] = {
                "is_education": True,
                "tenant_slug": getattr(tenant, "slug", None),
            }
            contexto_chat["education_pending_case"] = pending_case

        status = "esperando_agente_en_vivo" if intent == "derivar_humano" else "awaiting_detail"
        categoria = "secretaria" if intent == "derivar_humano" else str(pending_case.get("category") or "secretaria")
        ticket = None
        if normalized_action in {"talk_secretary", "derivar_humano", "hablar_secretaria", "human_handoff"} or attachment_info or question_text:
            ticket = _persist_demo_pyme_ticket(
                tenant=tenant,
                owner_user=owner_user,
                anon_id=anon_id,
                asunto="Caso escolar desde widget",
                categoria=categoria,
                pregunta=question_text or prompt.get("message_body") or "Caso escolar iniciado desde widget.",
                estado=status,
                archivo_adjunto_id=(attachment_info or {}).get("id") if isinstance(attachment_info, dict) else None,
            )

        ticket_id = getattr(ticket, "id", None)
        ticket_number = getattr(ticket, "nro_ticket", None)
        body = prompt.get("message_body") or "Contame el detalle y lo dejo encaminado."
        if status == "esperando_agente_en_vivo":
            body = "Deje el caso en espera de secretaria. Un administrativo puede tomarlo desde el panel."
        elif ticket_id:
            body = f"Listo, deje abierto el caso escolar #{ticket_number or ticket_id}. Podes sumar detalles o adjuntos."

        live_chat_contract = (
            _build_demo_ticket_live_chat_contract(ticket, tenant)
            if status == "esperando_agente_en_vivo"
            else {}
        )
        payload = {
            "contract_version": "demo.widget_runtime.v1",
            "ok": True,
            "success": True,
            "request_id": request_id,
            "message_body": body,
            "message_type": "interactive_buttons",
            "botones": prompt.get("options_list") or buttons[:3],
            "options_list": prompt.get("options_list") or buttons[:3],
            "fuente": "education_widget_live_handoff" if status == "esperando_agente_en_vivo" else "education_widget_case_prompt",
            "data": {
                "ticket_id": ticket_id,
                "chat_id": f"P-{ticket_number or ticket_id}" if ticket_id else chat_session_id,
                "status": status,
                "live_chat": live_chat_contract,
                "live_chat_access_token": live_chat_contract.get("access_token"),
                "socket_room": live_chat_contract.get("socket_room"),
                "school_case": {
                    **pending_case,
                    "ticket_id": ticket_id,
                    "ticket_number": ticket_number,
                    "tenant_slug": getattr(tenant, "slug", None),
                    "attachment_id": (attachment_info or {}).get("id") if isinstance(attachment_info, dict) else None,
                },
            },
        }
        normalize_response_payload(payload)
        return payload

    if sector == "gobierno":
        if is_menu_request:
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": "Estás en la demo de gobierno. Elegí qué querés probar.",
                "message_type": "interactive_buttons",
                "botones": buttons[:6],
                "options_list": buttons[:6],
                "fuente": "government_widget_menu",
                "data": {
                    "sector": "gobierno",
                    "tenant_slug": getattr(tenant, "slug", None),
                    "chat_id": chat_session_id,
                },
            }
            normalize_response_payload(payload)
            return payload
        return None

    if sector == "empresas":
        # The chosen category leads: its own greeting and its own actions first.
        rubro_buttons = _normalized_demo_action_buttons(rubro_context, {"quick_actions": buttons}, sector=sector)[:6]
        if is_menu_request or (normalized_action == "initial_greeting" and rubro_context.get("welcome")):
            welcome = str(rubro_context.get("welcome") or "").strip()
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": welcome or "Estás en la demo comercial. Elegí qué querés probar.",
                "message_type": "interactive_buttons",
                "botones": rubro_buttons,
                "options_list": rubro_buttons,
                "fuente": "business_widget_menu",
                "data": {
                    "sector": "empresas",
                    "tenant_slug": getattr(tenant, "slug", None),
                    "chat_id": chat_session_id,
                },
            }
            normalize_response_payload(payload)
            return payload

        if normalized_action in {"consultar_producto", "ver_catalogo", "buscar_catalogo", "consultar_precios"}:
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": "¿Qué producto buscás? Escribilo como te salga y te paso precio y disponibilidad.",
                "message_type": "interactive_buttons",
                "botones": buttons[:4],
                "options_list": buttons[:4],
                "fuente": "business_widget_product_lookup",
                "data": {
                    "status": "esperando_producto",
                    "amount_validated": False,
                    "stock_validated": False,
                    "tenant_slug": getattr(tenant, "slug", None),
                },
            }
            normalize_response_payload(payload)
            return payload

        if normalized_action in {"cotizar_envio", "quote_shipping", "calcular_envio"}:
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": "Pasame tu dirección o compartí tu ubicación y te digo cómo y cuándo llega.",
                "message_type": "interactive_buttons",
                "botones": buttons[:4],
                "options_list": buttons[:4],
                "fuente": "business_widget_shipping_quote",
                "data": {
                    "status": "esperando_direccion_envio",
                    "shipping_validated": False,
                    "tenant_slug": getattr(tenant, "slug", None),
                },
            }
            normalize_response_payload(payload)
            return payload

        if normalized_action in {"crear_pedido", "preparar_checkout", "checkout", "create_order"}:
            pedido = _persist_demo_pyme_order(tenant=tenant, owner_user=owner_user, question=question_text)
            order_id = getattr(pedido, "id", None)
            order_number = getattr(pedido, "nro_pedido", None)
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": "Decime qué querés llevar y armo el pedido. Como es una demo, no se cobra ni se despacha nada.",
                "message_type": "interactive_buttons",
                "botones": buttons[:4],
                "options_list": buttons[:4],
                "fuente": "business_widget_order_started",
                "data": {
                    "order_id": order_id,
                    "order_number": order_number,
                    "status": "demo_pending_confirmation",
                    "amount_validated": False,
                    "stock_status": "stock_unknown",
                    "order": {
                        "order_id": order_id,
                        "order_number": order_number,
                        "status": "demo_pending_confirmation",
                        "amount_validated": False,
                        "stock_status": "stock_unknown",
                        "items": [],
                    },
                },
            }
            normalize_response_payload(payload)
            return payload

        if normalized_action in {"derivar_humano", "hablar_asesor", "hablar_ventas", "human_handoff", "capturar_lead_comercial"}:
            ticket = _persist_demo_pyme_ticket(
                tenant=tenant,
                owner_user=owner_user,
                anon_id=anon_id,
                asunto="Handoff comercial desde widget",
                categoria="ventas",
                pregunta=question_text or "Cliente en espera de ventas desde demo widget.",
                estado="esperando_agente_en_vivo",
            )
            live_chat_contract = _build_demo_ticket_live_chat_contract(ticket, tenant)
            payload = {
                "contract_version": "demo.widget_runtime.v1",
                "ok": True,
                "success": True,
                "request_id": request_id,
                "message_body": "Deje la conversacion en espera de ventas para que un administrador pueda tomarla.",
                "message_type": "interactive_buttons",
                "botones": buttons[:4],
                "options_list": buttons[:4],
                "fuente": "business_widget_live_handoff",
                "data": {
                    "ticket_id": getattr(ticket, "id", None),
                    "chat_id": f"P-{getattr(ticket, 'nro_ticket', '')}" if ticket else chat_session_id,
                    "status": "esperando_agente_en_vivo",
                    "live_chat": live_chat_contract,
                    "live_chat_access_token": live_chat_contract.get("access_token"),
                    "socket_room": live_chat_contract.get("socket_room"),
                },
            }
            normalize_response_payload(payload)
            return payload

    if normalized_action in {"registrar_solicitud_operativa", "derivar_humano", "human_handoff"}:
        ticket = _persist_demo_pyme_ticket(
            tenant=tenant,
            owner_user=owner_user,
            anon_id=anon_id,
            asunto="Solicitud operativa desde widget",
            categoria="consulta",
            pregunta=question_text or "Solicitud iniciada desde menu demo.",
            estado="esperando_agente_en_vivo" if normalized_action in {"derivar_humano", "human_handoff"} else "nuevo",
        )
        live_chat_contract = (
            _build_demo_ticket_live_chat_contract(ticket, tenant)
            if normalized_action in {"derivar_humano", "human_handoff"}
            else {}
        )
        payload = {
            "contract_version": "demo.widget_runtime.v1",
            "ok": True,
            "success": True,
            "request_id": request_id,
            "message_body": "Deje registrada la solicitud para que el equipo pueda tomarla con trazabilidad.",
            "message_type": "interactive_buttons",
            "botones": buttons[:4],
            "options_list": buttons[:4],
            "fuente": "generic_widget_operational_request",
            "data": {
                "ticket_id": getattr(ticket, "id", None),
                "chat_id": f"P-{getattr(ticket, 'nro_ticket', '')}" if ticket else chat_session_id,
                "status": getattr(ticket, "estado", None) or "registrada",
                "live_chat": live_chat_contract,
                "live_chat_access_token": live_chat_contract.get("access_token"),
                "socket_room": live_chat_contract.get("socket_room"),
                "request": {"type": "consulta", "tenant_slug": getattr(tenant, "slug", None)},
            },
        }
        normalize_response_payload(payload)
        return payload

    return None


def _should_demo_tenant_override_owner(
    *,
    tenant: Optional[TenantProfile],
    tenant_owner: Optional[User],
    current_owner: Optional[User],
    current_resolution_source: Optional[str],
    requested_tipo_chat: Optional[str],
    is_public_landing: bool,
    demo_request_active: bool,
) -> bool:
    """Allow public demos to follow their selected tenant even with stale widget tokens.

    The public landing can keep a static entity token from a previous demo.
    Without this guard, selecting "colegios" while a municipio token is still
    present makes the backend recover to the municipio owner and mixes menus.
    Authenticated/admin flows are intentionally excluded.
    """

    if not demo_request_active or not is_public_landing or not tenant_owner:
        return False
    if not current_owner:
        return True

    expected_tipo = _tenant_profile_chat_type(tenant)
    requested = (requested_tipo_chat or "").strip().lower()
    current_tipo = (getattr(current_owner, "tipo_chat", None) or "").strip().lower()
    normalized_source = (current_resolution_source or "").strip().lower()

    if getattr(current_owner, "id", None) == getattr(tenant_owner, "id", None):
        return False

    if requested and expected_tipo and requested != expected_tipo:
        return False

    if normalized_source in {"static_entity_token", "explicit_entity_token", "session_owner_context"}:
        return True

    return bool(expected_tipo and current_tipo and current_tipo != expected_tipo)


def _can_restore_session_owner_context(
    *,
    persisted_owner_id: Optional[object],
    persisted_resolution_source: Optional[str],
    is_public_landing: bool,
    is_anonymous: bool,
    has_entity_token: bool,
) -> bool:
    """Return True when a stored owner can safely be revived from chat session state."""

    if not persisted_owner_id:
        return False

    normalized_source = (persisted_resolution_source or "").strip().lower()
    if normalized_source not in {
        "jwt_parent_owner",
        "jwt_self_owner",
        "static_entity_token",
        "explicit_entity_token",
        "session_owner_context",
    }:
        return False

    return True


def _build_widget_ux_context(
    *,
    owner_user: Optional[User],
    resolution_source: Optional[str],
    tipo_chat: Optional[str],
    demo_session_activa: bool,
) -> Dict[str, object]:
    trusted_owner = _owner_context_is_trusted(owner_user, resolution_source)
    owner_tipo_chat = (getattr(owner_user, "tipo_chat", None) or tipo_chat or "").strip().lower() or None
    owner_name = getattr(owner_user, "name", None) if owner_user else None
    tenant_slug = getattr(owner_user, "tenant_slug", None) if owner_user else None

    return {
        "trusted_owner": trusted_owner,
        "owner_resolution_source": resolution_source or "unknown",
        "owner_user_id": getattr(owner_user, "id", None),
        "owner_tipo_chat": owner_tipo_chat,
        "owner_name": owner_name,
        "tenant_slug": tenant_slug,
        "demo_session": bool(demo_session_activa),
        "should_render_demo_shell": bool(demo_session_activa or not trusted_owner),
        "channel_capabilities": {
            "supports_audio_input": True,
            "supports_file_upload": True,
            "supports_image_input": True,
            "supports_location_share": True,
            "supports_realtime": True,
        },
        "recommended_experience": {
            "primary_channel": "widget",
            "intake_mode": "guided",
            "supports_rich_claim_intake": owner_tipo_chat == "municipio",
            "supports_rich_order_intake": owner_tipo_chat == "pyme",
            "supports_confirmation_cards": True,
            "supports_multimodal_intake": True,
            "preferred_handoff_channels": ["widget", "whatsapp", "voice"],
        },
    }


def _first_present_value(*values: Any) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _chat_response_text(payload: Dict[str, Any]) -> str:
    text = _first_present_value(
        payload.get("message"),
        payload.get("message_body"),
        payload.get("respuesta"),
        payload.get("respuesta_usuario"),
        payload.get("message_to_user"),
        payload.get("texto"),
    )
    if isinstance(text, dict):
        text = _first_present_value(text.get("text"), text.get("texto"), text.get("content"))
    return str(text or "").strip()


def _normalize_quick_replies_for_chat_response(payload: Dict[str, Any]) -> list[dict[str, Any]]:
    source = _first_present_value(payload.get("quick_replies"), payload.get("botones"), payload.get("options_list"))
    if not isinstance(source, list):
        return []

    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(source, start=1):
        if isinstance(item, dict):
            label = str(_first_present_value(item.get("label"), item.get("texto"), item.get("title"), item.get("text")) or "").strip()
            action_id = str(_first_present_value(item.get("action_id"), item.get("action"), item.get("id"), item.get("payload"), label) or "").strip()
            if not label:
                continue
            normalized.append(
                {
                    "id": str(_first_present_value(item.get("id"), action_id, f"quick_{index}") or f"quick_{index}"),
                    "label": label,
                    "action_id": action_id or label,
                    "payload": _first_present_value(item.get("payload"), item.get("value"), action_id, label),
                }
            )
        else:
            label = str(item or "").strip()
            if label:
                normalized.append({"id": f"quick_{index}", "label": label, "action_id": label, "payload": label})
    return normalized


def _build_demo_chat_lead_contract(payload: Dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    ticket = payload.get("ticket") if isinstance(payload.get("ticket"), dict) else {}
    lead = payload.get("lead") if isinstance(payload.get("lead"), dict) else {}

    ticket_id = _first_present_value(
        lead.get("ticket_id"),
        payload.get("ticket_id"),
        data.get("ticket_id"),
        ticket.get("id"),
        ticket.get("ticket_id"),
    )
    lead_id = _first_present_value(
        lead.get("lead_id"),
        payload.get("lead_id"),
        data.get("lead_id"),
        ticket_id,
    )
    created = bool(_first_present_value(lead.get("created"), payload.get("lead_created"), ticket_id, lead_id))
    detail_endpoint = _first_present_value(
        lead.get("detail_endpoint"),
        payload.get("detail_endpoint"),
        data.get("detail_endpoint"),
        f"/api/v2/inbox/omnichannel/{ticket_id}" if ticket_id else None,
    )

    return {
        "created": bool(created),
        "lead_id": lead_id,
        "ticket_id": ticket_id,
        "detail_endpoint": detail_endpoint,
    }


def _apply_demo_chat_response_contract(
    payload: Dict[str, Any],
    *,
    chat_session_id: str | None,
    demo_session_active: bool,
) -> None:
    if not demo_session_active or not isinstance(payload, dict):
        return

    legacy_contract = payload.get("contract_version")
    if legacy_contract and legacy_contract != "chat.response.v1":
        payload.setdefault("legacy_contract_version", legacy_contract)

    request_id = (
        request.headers.get("X-Request-Id")
        or getattr(g, "request_id", None)
        or uuid.uuid4().hex
    )
    g.request_id = request_id

    message = _chat_response_text(payload)
    quick_replies = _normalize_quick_replies_for_chat_response(payload)

    payload["contract_version"] = "chat.response.v1"
    payload.setdefault("contract_aliases", ["chat.runtime.v1"])
    payload.setdefault("request_id", request_id)
    conversation_id = chat_session_id or payload.get("chat_session_id") or payload.get("session_id")
    payload.setdefault("conversation_id", conversation_id)
    demo_session_token = _demo_session_token_from_request()
    payload.setdefault(
        "session",
        {
            "chat_session_id": conversation_id,
            "demo_session_id": demo_session_token,
        },
    )
    payload["message"] = message
    if not payload.get("messages"):
        payload["messages"] = [{"role": "assistant", "content": message}] if message else []
    payload.setdefault("assistant_message", {"role": "assistant", "content": message} if message else None)
    payload["quick_replies"] = quick_replies
    payload.setdefault("actions", [])
    payload["lead"] = _build_demo_chat_lead_contract(payload)
    payload.setdefault(
        "runtime_contract",
        {
            "server_side_ai": True,
            "frontend_llm_keys_allowed": False,
            "lead_capture_source": "backend_action_handlers",
        },
    )


def _activate_demo_session(
    contexto_chat: Dict[str, object],
    demo_payload: Dict[str, object],
    *,
    owner_user: Optional[User] = None,
    rubro_obj: Optional[Rubro] = None,
    reset_counter: bool = False,
) -> bool:
    """Populate the session context with the selected demo metadata."""

    if not isinstance(contexto_chat, dict) or not isinstance(demo_payload, dict):
        return False

    changed = False
    existing_key = contexto_chat.get("demo_key")

    def _set(key: str, value: object) -> None:
        nonlocal changed
        if value is None:
            if key in contexto_chat:
                if contexto_chat.get(key) is not None:
                    changed = True
                contexto_chat.pop(key, None)
        else:
            if contexto_chat.get(key) != value:
                contexto_chat[key] = value
                changed = True

    _set("demo_session", True)

    owner_id = getattr(owner_user, "id", None) or demo_payload.get("owner_user_id")
    _set("demo_owner_user_id", owner_id)

    resolved_rubro = rubro_obj or None
    if not resolved_rubro and demo_payload.get("rubro_id"):
        try:
            resolved_rubro = Rubro.query.get(demo_payload["rubro_id"])
        except Exception:
            resolved_rubro = None

    rubro_id_value = getattr(resolved_rubro, "id", None) or demo_payload.get("rubro_id")
    _set("demo_rubro_id", rubro_id_value)

    rubro_clave_value = (
        getattr(resolved_rubro, "clave", None)
        or demo_payload.get("rubro_clave")
    )
    _set("demo_rubro_clave", rubro_clave_value)

    demo_key = demo_payload.get("key")
    _set("demo_key", demo_key)

    prompt_context = demo_payload.get("prompt_context") or demo_payload.get("descripcion")
    _set("demo_prompt_context", prompt_context)

    _set("demo_display_name", demo_payload.get("label"))
    _set("demo_description", demo_payload.get("descripcion"))
    _set("demo_welcome_message", demo_payload.get("welcome_message"))
    _set("demo_tipo_chat", demo_payload.get("tipo_chat"))

    resources = deepcopy(demo_payload.get("resources") or [])
    if contexto_chat.get("demo_resources") != resources:
        contexto_chat["demo_resources"] = resources
        changed = True

    faq_preview = deepcopy(demo_payload.get("faq_preview") or [])
    if contexto_chat.get("demo_faq_preview") != faq_preview:
        contexto_chat["demo_faq_preview"] = faq_preview
        changed = True

    quick_actions = deepcopy(demo_payload.get("quick_actions") or [])
    if contexto_chat.get("demo_quick_actions") != quick_actions:
        contexto_chat["demo_quick_actions"] = quick_actions
        changed = True

    capabilities = deepcopy(demo_payload.get("capabilities") or [])
    if contexto_chat.get("demo_capabilities") != capabilities:
        contexto_chat["demo_capabilities"] = capabilities
        changed = True

    keywords = deepcopy(demo_payload.get("keywords") or [])
    if contexto_chat.get("demo_keywords") != keywords:
        contexto_chat["demo_keywords"] = keywords
        changed = True

    demo_metadata = {
        "key": demo_key,
        "label": demo_payload.get("label"),
        "display_name": demo_payload.get("label"),
        "descripcion": demo_payload.get("descripcion"),
        "description": demo_payload.get("descripcion"),
        "tipo_chat": demo_payload.get("tipo_chat"),
        "owner_user_id": owner_id,
        "rubro_id": rubro_id_value,
        "rubro_clave": rubro_clave_value,
        "segment": demo_payload.get("segment"),
        "subsegment": demo_payload.get("subsegment"),
        "prompt_context": prompt_context,
        "welcome_message": demo_payload.get("welcome_message"),
        "resources": resources,
        "faq_preview": faq_preview,
        "quick_actions": quick_actions,
        "capabilities": capabilities,
        "keywords": keywords,
        "padre_id": demo_payload.get("padre_id"),
    }
    if contexto_chat.get("demo_metadata") != demo_metadata:
        contexto_chat["demo_metadata"] = demo_metadata
        changed = True

    should_reset_counter = reset_counter or existing_key != demo_key
    if should_reset_counter or "demo_message_count" not in contexto_chat:
        _set("demo_message_count", 0)
    if should_reset_counter:
        _set("demo_intro_sent", False)

    return changed


def _demo_metadata_from_context(contexto_chat: Dict[str, object] | None) -> Dict[str, object]:
    """Build the compact demo metadata contract passed into bot responders."""

    if not isinstance(contexto_chat, dict):
        return {}

    stored = contexto_chat.get("demo_metadata")
    metadata: Dict[str, object] = dict(stored) if isinstance(stored, dict) else {}

    mappings = {
        "key": "demo_key",
        "rubro_clave": "demo_rubro_clave",
        "owner_user_id": "demo_owner_user_id",
        "rubro_id": "demo_rubro_id",
        "tipo_chat": "demo_tipo_chat",
        "display_name": "demo_display_name",
        "label": "demo_display_name",
        "descripcion": "demo_description",
        "description": "demo_description",
        "prompt_context": "demo_prompt_context",
        "welcome_message": "demo_welcome_message",
        "resources": "demo_resources",
        "faq_preview": "demo_faq_preview",
        "quick_actions": "demo_quick_actions",
        "capabilities": "demo_capabilities",
        "keywords": "demo_keywords",
    }
    for output_key, context_key in mappings.items():
        value = contexto_chat.get(context_key)
        if value not in (None, "", [], {}):
            metadata.setdefault(output_key, deepcopy(value))

    tool_summary = contexto_chat.get("rubro_tool_summary")
    if isinstance(tool_summary, dict) and tool_summary:
        metadata.setdefault("tool_summary", deepcopy(tool_summary))

    return metadata


def _enrich_demo_response_with_metadata(payload: Dict[str, Any], demo_metadata: Dict[str, object] | None) -> None:
    """Expose curated demo actions/resources when the responder returned a plain text body."""

    if not isinstance(payload, dict) or not isinstance(demo_metadata, dict) or not demo_metadata:
        return

    quick_actions = deepcopy(demo_metadata.get("quick_actions") or [])
    resources = deepcopy(demo_metadata.get("resources") or [])
    faq_preview = deepcopy(demo_metadata.get("faq_preview") or [])

    normalized_actions = []
    if quick_actions:
        for idx, action in enumerate(quick_actions):
            if not isinstance(action, dict):
                continue
            label = str(action.get("texto") or action.get("label") or action.get("title") or "").strip()
            if not label:
                continue
            action_id = str(action.get("action_id") or action.get("id") or f"demo_quick_action_{idx}").strip()
            normalized_actions.append(
                {
                    "id": action_id,
                    "texto": label,
                    "label": label,
                    "type": "quick_reply",
                    "action": action.get("prompt") or action.get("action") or label,
                    "action_id": action_id,
                    "emoji": action.get("emoji"),
                    "prompt": action.get("prompt"),
                    "description": action.get("description") or action.get("descripcion"),
                    "category": action.get("category") or action.get("grupo"),
                }
            )
        if normalized_actions and not payload.get("botones") and not payload.get("options_list"):
            payload["botones"] = normalized_actions
            payload["options_list"] = normalized_actions
        if normalized_actions:
            payload["message_type"] = "interactive_buttons"
            payload.setdefault("interactive_list_sections", _interactive_sections_from_quick_items(normalized_actions))

    menu_sections = payload.get("menu_sections") if isinstance(payload.get("menu_sections"), list) else []
    section_types = {section.get("type") for section in menu_sections if isinstance(section, dict)}
    if quick_actions and "quick_actions" not in section_types:
        menu_sections.append(
            {
                "type": "quick_actions",
                "title": "Acciones sugeridas",
                "items": quick_actions,
            }
        )
    if resources and "resources" not in section_types:
        menu_sections.append(
            {
                "type": "resources",
                "title": "Recursos disponibles",
                "items": resources,
            }
        )
    if faq_preview and "faq_preview" not in section_types:
        menu_sections.append(
            {
                "type": "faq_preview",
                "title": "Consultas frecuentes",
                "items": faq_preview,
            }
        )
    if menu_sections:
        payload["menu_sections"] = menu_sections

    if resources:
        _resources_text, resource_buttons, attachments = _format_demo_resources(resources)
        if attachments and not payload.get("adjuntos"):
            payload["adjuntos"] = attachments
        if resource_buttons:
            existing_buttons = payload.get("botones") if isinstance(payload.get("botones"), list) else []
            existing_ids = {str(btn.get("id") or btn.get("action_id")) for btn in existing_buttons if isinstance(btn, dict)}
            for button in resource_buttons:
                button_id = str(button.get("id") or button.get("action_id"))
                if button_id and button_id not in existing_ids:
                    existing_buttons.append(button)
                    existing_ids.add(button_id)
            if existing_buttons:
                payload["botones"] = existing_buttons
                payload.setdefault("options_list", existing_buttons)


def _build_trial_upgrade_contract(reason_code: str) -> Dict[str, object]:
    return {
        "required": True,
        "reason_code": reason_code,
        "title": "Ya viste la demo real. Sigamos con una prueba guiada.",
        "cta_label": "Dejar datos",
        "lead_capture_endpoint": "/api/public/lead-capture",
        "lead_capture_fields": ["name", "phone_or_email", "message", "tenant_slug", "sector"],
        "cta": {
            "primary": {"id": "open_demo_form", "label": "Dejar mis datos", "action": "open_lead_capture"},
            "secondary": {"id": "login", "label": "Iniciar sesion", "action": "login"},
        },
        "message": "Para seguir usando la demo, dejanos tus datos y activamos una prueba guiada.",
    }


def _build_demo_trial_status(limite: int, usados: int) -> Dict[str, object]:
    """Build the public chat quota contract for an active demo session."""

    limite_normalizado = max(int(limite), 0)
    usados_normalizados = max(int(usados), 0)
    return {
        "trial_usage": {
            "channel": "chat",
            "limit": limite_normalizado,
            "used": usados_normalizados,
            "remaining": max(limite_normalizado - usados_normalizados, 0),
        },
        "trial_policy": {
            "contract_version": "demo.trial_policy.v1",
            "scope": "anonymous_or_sandbox_demo",
            "max_messages": limite_normalizado,
        },
    }


def _build_demo_limit_response(limite: int) -> Dict[str, object]:
    request_id = request.headers.get("X-Request-Id") or getattr(g, "request_id", None) or uuid.uuid4().hex
    g.request_id = request_id
    mensaje = (
        "¡Gracias por probar Chatboc! Llegaste al límite de "
        f"{limite} consultas de la demo interactiva. "
        "Agendá una reunión con nuestro equipo para conocer el potencial completo de la plataforma."
    )
    botones = [
        {
            "texto": "Solicitar Demo Personalizada",
            "action": "open_demo_form",
            "action_id": "open_demo_form",
            "id": "open_demo_form",
        },
        {"texto": "Iniciar Sesión", "action": "login", "action_id": "login", "id": "login"},
        {
            "texto": "Registrarme Gratis",
            "action": "register",
            "action_id": "register",
            "id": "register",
        },
    ]
    return {
        "contract_version": "demo.usage_limit.v1",
        "ok": False,
        "request_id": request_id,
        "error": "demo_limit_reached",
        "reason_code": "demo_message_limit_reached",
        "message": "Llegaste al limite de mensajes gratis de esta demo.",
        "trial_usage": {
            "channel": "chat",
            "limit": limite,
            "used": limite,
            "remaining": 0,
        },
        "trial_policy": {
            "contract_version": "demo.trial_policy.v1",
            "scope": "anonymous_or_sandbox_demo",
            "max_messages": limite,
            "limit_reached_reason_code": "demo_message_limit_reached",
            "upgrade_required_after_limit": True,
        },
        "upgrade": _build_trial_upgrade_contract("demo_message_limit_reached"),
        "respuesta": mensaje,
        "message_body": mensaje,
        "options_list": botones,
        "botones": botones,
        "message_type": "interactive_buttons",
        "fuente": "demo_limit",
        "generar_audio": True,
    }


def _absolute_demo_url(path: Optional[str]) -> Optional[str]:
    """Devuelve una URL absoluta para recursos de la demo."""
    if not path:
        return None

    value = str(path).strip()
    if not value:
        return None

    if value.startswith(("http://", "https://", "data:")):
        return value

    base_url = current_app.config.get("BACKEND_URL") or request.host_url
    if not base_url.endswith("/"):
        base_url = f"{base_url}/"

    return urljoin(base_url, value.lstrip("/"))


def _format_demo_resources(
    resources: List[Dict[str, object]] | None,
) -> Tuple[str, List[Dict[str, object]], List[Dict[str, object]]]:
    """Genera texto, botones y adjuntos a partir de la configuración de recursos."""

    if not resources:
        return "", [], []

    icon_map = {
        "pdf": "📄",
        "document": "📄",
        "image": "🖼️",
        "video": "🎬",
        "spreadsheet": "📊",
        "pricing": "💰",
        "link": "🔗",
        "audio": "🎧",
        "presentation": "🗂️",
    }

    lines: List[str] = []
    buttons: List[Dict[str, object]] = []
    attachments: List[Dict[str, object]] = []

    for idx, raw in enumerate(resources):
        if not isinstance(raw, dict):
            continue

        title_raw = raw.get("title") or raw.get("nombre") or raw.get("label")
        description_raw = raw.get("description") or raw.get("descripcion")
        resource_type = str(raw.get("type") or raw.get("tipo") or "document").strip().lower() or "document"
        icon = icon_map.get(resource_type, "📎")

        title = str(title_raw).strip() if title_raw else None
        description = str(description_raw).strip() if description_raw else None
        cta_text_raw = raw.get("cta_text") or raw.get("cta") or title or "Ver recurso"
        cta_text = str(cta_text_raw).strip() if cta_text_raw else "Ver recurso"

        absolute_url = _absolute_demo_url(raw.get("url") or raw.get("href"))
        thumbnail_url = _absolute_demo_url(raw.get("thumbnail") or raw.get("image"))

        price_raw = raw.get("price") or raw.get("precio") or raw.get("price_text")
        price_text = str(price_raw).strip() if price_raw else None
        highlight_raw = raw.get("highlight") or raw.get("badge") or raw.get("tagline")
        highlight_text = str(highlight_raw).strip() if highlight_raw else None
        availability_raw = raw.get("availability") or raw.get("service_level")
        availability_text = str(availability_raw).strip() if availability_raw else None

        label_for_text = title or cta_text or f"Recurso {idx + 1}"
        detail_badges = [part for part in (highlight_text, price_text) if part]
        header_line = f"{icon} {label_for_text}"
        if detail_badges:
            header_line += " · " + " · ".join(detail_badges)
        lines.append(header_line)

        for detail_line in (description, availability_text):
            if detail_line:
                lines.append(f"   {detail_line}")
        lines.append("")

        action_id_raw = raw.get("action_id") or raw.get("id")
        if isinstance(action_id_raw, str) and action_id_raw.strip():
            action_id = action_id_raw.strip()
        else:
            slug_source = f"{label_for_text}-{idx}"
            slug = re.sub(r"[^a-z0-9]+", "_", slug_source.lower()).strip("_")
            action_id = slug or f"demo_resource_{idx}"

        if absolute_url:
            button_entry = {
                "id": action_id,
                "texto": f"{icon} {cta_text}",
                "type": raw.get("button_type") or "url",
                "url": absolute_url,
                "action_id": action_id,
                "action": absolute_url,
            }
            detail_for_button = [
                part
                for part in (
                    highlight_text,
                    description,
                    availability_text,
                    price_text,
                )
                if part
            ]
            if detail_for_button:
                button_entry["description"] = " · ".join(detail_for_button)
            elif description:
                button_entry["description"] = description
            if highlight_text:
                button_entry["badge"] = highlight_text
            buttons.append(button_entry)

        attachment_entry: Dict[str, object] = {
            "titulo": label_for_text,
            "descripcion": description,
            "tipo": resource_type,
        }
        if cta_text:
            attachment_entry["cta"] = cta_text
        if price_text:
            attachment_entry["precio"] = price_text
        if highlight_text:
            attachment_entry["badge"] = highlight_text
        if absolute_url:
            attachment_entry["url"] = absolute_url
        if thumbnail_url:
            attachment_entry["thumbnail"] = thumbnail_url
        if action_id:
            attachment_entry["id"] = action_id

        attachments.append(attachment_entry)

    text_block = "\n".join(lines).strip()
    return text_block, buttons, attachments


def _next_id(base_id: str) -> str:
    """Generate a predictable unique ID if collision occurs in a local scope."""
    match = re.search(r"_(\d+)$", base_id)
    if match:
        num = int(match.group(1)) + 1
        return re.sub(r"_(\d+)$", f"_{num}", base_id)
    return f"{base_id}_2"


def _process_entries(
    raw_entries: List[Dict[str, object]] | None,
    menu_id: str,
    title: Optional[str],
    description: Optional[str],
    parent: Optional[str],
) -> Dict[str, object]:
    """Procesa recursivamente una lista de acciones/opciones."""

    registry: Dict[str, Dict[str, object]] = {}
    items: List[Dict[str, object]] = []
    groups: "OrderedDict[Optional[str], List[Dict[str, object]]]" = OrderedDict()
    category_order: List[Optional[str]] = []
    used_ids: Set[str] = set()
    prompt_examples: List[str] = []

    if parent:
        items.append({
            "id": "back",
            "label": "Volver",
            "texto": "⬅️ Volver",
            "action": DEMO_MENU_BACK_ACTION,
            "type": "system",
        })

    if raw_entries and isinstance(raw_entries, list):
        for idx, raw in enumerate(raw_entries):
            if not isinstance(raw, dict):
                continue

            emoji = raw.get("emoji") or raw.get("icon")
            label_raw = raw.get("texto") or raw.get("label") or raw.get("title") or raw.get("name")
            if not label_raw:
                label_raw = f"Opción {idx + 1}"
            label = str(label_raw).strip()
            if not label:
                continue

            display_text = f"{emoji} {label}" if emoji and not label.startswith(str(emoji)) else label
            description_raw = raw.get("description") or raw.get("descripcion")
            description_text = str(description_raw).strip() if description_raw else None

            category_raw = raw.get("category") or raw.get("grupo") or raw.get("section")
            category_text = str(category_raw).strip() if category_raw else None
            if category_text not in groups:
                groups[category_text] = []
                category_order.append(category_text)

            prompt_raw = raw.get("prompt") or raw.get("question") or raw.get("payload")
            prompt_text = str(prompt_raw).strip() if prompt_raw else None
            if prompt_text:
                normalized_prompt = prompt_text
                if normalized_prompt not in prompt_examples:
                    prompt_examples.append(normalized_prompt)

            base_id = raw.get("id") or raw.get("action_id") or raw.get("key") or f"{menu_id}_{idx + 1}"
            candidate = str(base_id)
            candidate_id = re.sub(r"[^a-z0-9]+", "_", candidate.lower()).strip("_")
            if not candidate_id:
                candidate_id = f"{menu_id}_{idx + 1}"
            if candidate_id in used_ids:
                candidate_id = _next_id(candidate_id)
            else:
                used_ids.add(candidate_id)

            item_entry: Dict[str, object] = {
                "id": candidate_id,
                "label": label,
                "texto": display_text,
                "description": description_text,
                "category": category_text,
                "emoji": emoji,
            }

            submenu_entries = raw.get("submenu") or raw.get("children") or raw.get("items")
            submenu_title = raw.get("submenu_title")
            submenu_description = raw.get("submenu_description")

            if submenu_entries:
                child_base_id = raw.get("menu_id") or f"{candidate_id}_menu"
                child_slug = re.sub(r"[^a-z0-9]+", "_", str(child_base_id).lower()).strip("_")
                if not child_slug:
                    child_slug = f"{candidate_id}_submenu"
                if child_slug in used_ids or child_slug in registry:
                    child_slug = _next_id(child_slug)
                else:
                    used_ids.add(child_slug)

                child_title = submenu_title or display_text
                child_desc = submenu_description or description_text
                child_menu = _process_entries(submenu_entries, child_slug, child_title, child_desc, menu_id)
                registry[child_slug] = child_menu

                item_entry["type"] = "menu"
                item_entry["menu_id"] = child_slug
                item_entry["action"] = f"{DEMO_MENU_PREFIX}:{child_slug}"
            else:
                action_raw = raw.get("action")
                action_text = str(action_raw).strip() if isinstance(action_raw, str) else None
                if action_text:
                    resolved_action = action_text
                elif prompt_text:
                    resolved_action = prompt_text
                else:
                    resolved_action = label
                item_entry["action"] = resolved_action
                item_entry["type"] = raw.get("type") or "quick_reply"
                if prompt_text:
                    item_entry["prompt"] = prompt_text

            groups[category_text].append(item_entry)
            items.append(item_entry)

        return {
            "id": menu_id,
            "title": title or "Menú",
            "description": description,
            "items": items,
            "groups": groups,
            "category_order": category_order,
            "parent": parent,
        }

    root_menu = _process_entries(quick_actions, DEMO_MENU_ROOT_ID, "Menú principal", None, None)
    registry[DEMO_MENU_ROOT_ID] = root_menu

    return registry, DEMO_MENU_ROOT_ID, prompt_examples


def _format_menu_items(
    menu_entry: Optional[Dict[str, object]],
) -> Tuple[str, str, List[str], List[Dict[str, object]], List[Dict[str, object]], List[Dict[str, object]]]:
    """Genera texto y botones para un menú navegable."""

    if not menu_entry:
        return "", "", [], [], []

    groups: "OrderedDict[Optional[str], List[Dict[str, object]]]" = menu_entry.get("groups") or OrderedDict()
    category_order: List[Optional[str]] = menu_entry.get("category_order") or []

    lines: List[str] = []
    for category in category_order:
        items = groups.get(category) or []
        if not items:
            continue
        if category:
            lines.append(str(category))
        for item in items:
            label = str(item.get("texto") or item.get("label") or "").strip()
            if not label:
                continue
            description = str(item.get("description") or "").strip()
            indicator = " ⮕" if str(item.get("type") or "").lower() == "menu" else ""
            lines.append(f"   ◾ {label}{indicator}")
            if description:
                lines.append(f"      {description}")
        lines.append("")

    menu_text = "\n".join(line for line in lines if line).strip()

    prompt_lines: List[str] = []
    seen_prompts: set[str] = set()
    for item in menu_entry.get("items", []):
        prompt = item.get("prompt")
        if prompt and prompt not in seen_prompts:
            prompt_lines.append(f'• "{prompt}"')
            seen_prompts.add(prompt)
    prompt_text = "\n".join(prompt_lines)

    buttons: List[Dict[str, object]] = []
    quick_items: List[Dict[str, object]] = []
    grouped_sections: List[Dict[str, object]] = []

    for idx, item in enumerate(menu_entry.get("items", [])):
        item_id = item.get("id") or f"menu_item_{idx}"
        action_value = item.get("action") or item.get("prompt") or item.get("label")
        button: Dict[str, object] = {
            "texto": item.get("texto") or item.get("label") or "Opción",
            "action": action_value,
            "id": item_id,
            "type": item.get("type") or "quick_reply",
        }
        if item.get("type") == "menu":
            button["action_id"] = action_value
            button["id"] = action_value
        else:
            button["action_id"] = item_id
        description = item.get("description")
        if description:
            button["description"] = description
        buttons.append(button)

        quick_item: Dict[str, object] = {
            "id": item_id,
            "texto": item.get("texto") or item.get("label") or "Opción",
            "description": description,
            "action": action_value,
            "type": item.get("type") or "quick_reply",
        }
        if item.get("prompt"):
            quick_item["prompt"] = item.get("prompt")
        if item.get("emoji"):
            quick_item["emoji"] = item.get("emoji")
        if item.get("category"):
            quick_item["category"] = item.get("category")
        if item.get("type") == "menu" and item.get("menu_id"):
            quick_item["menu_id"] = item.get("menu_id")
        quick_items.append({k: v for k, v in quick_item.items() if v})

    for category in category_order:
        items = groups.get(category) or []
        if not items:
            continue
        group_entry: Dict[str, object] = {
            "title": category or "Opciones disponibles",
            "category": category,
            "items": [],
        }
        for item in items:
            group_item: Dict[str, object] = {
                "id": item.get("id"),
                "texto": item.get("texto") or item.get("label") or "Opción",
                "description": item.get("description"),
                "action": item.get("action") or item.get("prompt") or item.get("label"),
                "type": item.get("type") or "quick_reply",
            }
            if item.get("prompt"):
                group_item["prompt"] = item.get("prompt")
            if item.get("emoji"):
                group_item["emoji"] = item.get("emoji")
            if item.get("category"):
                group_item["category"] = item.get("category")
            if item.get("type") == "menu" and item.get("menu_id"):
                group_item["menu_id"] = item.get("menu_id")
            group_entry["items"].append({k: v for k, v in group_item.items() if v})
        grouped_sections.append(group_entry)

    return menu_text, prompt_text, prompt_lines, buttons, quick_items, grouped_sections


def _interactive_sections_from_quick_items(
    quick_items: List[Dict[str, object]] | None,
) -> List[Dict[str, object]]:
    if not quick_items:
        return []

    rows_by_category: "OrderedDict[str, List[Dict[str, str]]]" = OrderedDict()

    for item in quick_items:
        row_id = item.get("id") or item.get("action")
        title = item.get("texto")
        if not row_id or not title:
            continue
        category = item.get("category") or "Menú principal"
        if category not in rows_by_category:
            rows_by_category[category] = []
        desc_parts: List[str] = []
        if item.get("description"):
            desc_parts.append(str(item["description"]))
        if item.get("prompt"):
            prompt_text = str(item["prompt"])
            if prompt_text and prompt_text not in desc_parts:
                desc_parts.append(prompt_text)
        rows_by_category[category].append({
            "id": row_id,
            "title": str(title),
            "description": " · ".join(desc_parts) if desc_parts else "",
        })

    sections: List[Dict[str, object]] = []
    for category, rows in rows_by_category.items():
        sections.append({
            "title": category,
            "rows": rows
        })
    return sections


def _format_demo_capabilities(capabilities: List[str] | None) -> str:
    if not capabilities:
        return ""

    lines: List[str] = []
    seen: set[str] = set()
    for text in capabilities:
        if not isinstance(text, str):
            continue
        normalized = text.strip().lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        bullet = text if text.startswith("•") else f"• {text}"
        lines.append(bullet)

    return "\n".join(lines)


def _format_demo_faq_preview(faq_preview: List[Dict[str, object]] | None) -> str:
    if not faq_preview:
        return ""

    lines: List[str] = []
    for raw in faq_preview:
        if not isinstance(raw, dict):
            continue

        question = str(raw.get("pregunta") or raw.get("question") or "").strip()
        if not question:
            continue
        answer = str(raw.get("respuesta") or raw.get("answer") or "").strip()
        line = f"• ❓ {question}"
        if answer:
            line += f" → {answer}"
        lines.append(line)

    return "\n".join(lines)

def _parse_request(tipo_chat_fijo: str | None = None):
    def _normalizar_tipo_chat(valor: str | None) -> str | None:
        if not valor:
            return None
        valor = str(valor).strip().lower()
        sinonimos = {
            "pymes": "pyme",
            "pyme": "pyme",
            "municipios": "municipio",
            "municipio": "municipio",
            "muni": "municipio",
        }
        return sinonimos.get(valor)

    try:
        data = request.get_json()
        if not isinstance(data, dict):
            raise TypeError("El cuerpo debe ser JSON")

        pregunta = data.get("pregunta")
        attachment_info = data.get("attachmentInfo") or data.get("attachment_info")
        location = data.get("location")
        raw_action = data.get("action") or data.get("action_id")

        # If the question is empty (or not provided) and there's no extra payload
        # (location, attachment or quick action), it's the initial message from the widget.
        if (
            not location
            and not attachment_info
            and not raw_action
            and (pregunta is None or str(pregunta).strip() == "")
        ):
            pregunta = "__INIT__"

        if tipo_chat_fijo:
            tipo_chat = tipo_chat_fijo
        else:
            tipo_chat = _normalizar_tipo_chat(data.get("tipo_chat"))

        contexto_previo = data.get("contexto_previo")
        rubro_id = data.get("rubro_id")
        rubro_clave = data.get("rubro_clave") or data.get("rubro")

        if tipo_chat not in ("pyme", "municipio"):
            rubro_obj_tmp = None
            try:
                if rubro_id:
                    rubro_obj_tmp = Rubro.query.get(int(rubro_id))
                elif rubro_clave:
                    rubro_obj_tmp = Rubro.query.filter(func.lower(Rubro.clave) == func.lower(str(rubro_clave))).first()
            except Exception:
                rubro_obj_tmp = None

            if rubro_obj_tmp:
                tipo_chat = "municipio" if es_rubro_publico(rubro_obj_tmp) else "pyme"
            else:
                raise ValueError("'tipo_chat' debe ser 'pyme' o 'municipio'")

        ticket_id = data.get("ticket_id")
        tipo_ticket = data.get("tipo_ticket")
        profile_name = data.get("nombre_usuario") or data.get("profile_name")
        action_id = raw_action

        if isinstance(pregunta, dict):
            action_id = action_id or pregunta.get("action") or pregunta.get("action_id")


        if attachment_info:
            if not isinstance(attachment_info, dict) or not all(k in attachment_info for k in ['id', 'url']):
                current_app.logger.warning(
                    "attachmentInfo validado de forma laxa attachment_metadata=%s",
                    _safe_attachment_log_metadata(attachment_info),
                )
                # raise ValueError("El campo 'attachmentInfo' es inválido o le faltan campos requeridos.")

        if isinstance(attachment_info, dict):
            attachment_info = dict(attachment_info)
            attachment_info.setdefault("source", "web_upload")

        normalized_location = None
        if location:
            if not isinstance(location, dict):
                raise ValueError("El campo 'location' es inválido.")

            lat_value = location.get("lat")
            lon_value = location.get("lon")
            if lat_value is None:
                lat_value = location.get("latitude")
            if lon_value is None:
                lon_value = location.get("longitude")
            if lon_value is None:
                lon_value = location.get("lng")

            if lat_value is None or lon_value is None:
                raise ValueError("El campo 'location' es inválido.")

            try:
                lat_float = float(lat_value)
                lon_float = float(lon_value)
            except (TypeError, ValueError):
                raise ValueError("El campo 'location' es inválido.")

            normalized_location = {
                "latitude": lat_float,
                "longitude": lon_float,
                "lat": lat_float,
                "lon": lon_float,
            }

            accuracy = location.get("accuracy")
            if accuracy is not None:
                try:
                    normalized_location["accuracy"] = float(accuracy)
                except (TypeError, ValueError):
                    normalized_location["accuracy"] = accuracy

            address = location.get("address") or location.get("label")
            if address:
                normalized_location["address"] = address

            source = location.get("source")
            if source:
                normalized_location["source"] = source

            for extra_key in ("name", "description"):
                if location.get(extra_key):
                    normalized_location[extra_key] = location[extra_key]

            normalized_location.update({
                key: value
                for key, value in location.items()
                if key not in normalized_location and value is not None
            })

            location = normalized_location

        return (
            pregunta,
            contexto_previo,
            tipo_chat,
            rubro_id,
            rubro_clave,
            attachment_info,
            location,
            ticket_id,
            tipo_ticket,
            profile_name,
            action_id,
            None,
        )

    except (TypeError, ValueError) as e:
        current_app.logger.warning(
            "Error al parsear /ask error_type=%s",
            type(e).__name__,
        )
        return (
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            jsonify({"error": {"code": 400, "message": str(e)}}), # NEW FORMAT
        )
    except Exception as e:
        current_app.logger.error(
            "Error inesperado al parsear /ask error_type=%s",
            type(e).__name__,
        )
        return (
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            jsonify({"error": {"code": 400, "message": "Formato JSON inválido"}}), # NEW FORMAT
        )

def _authenticate_and_get_user():
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ")[1]
        if token:
            return User.query.filter_by(token=token).first()
    return None


def _municipio_idempotency_tenant(
    *,
    current_user: Optional[User],
    owner_user: Optional[User],
) -> Optional[TenantProfile]:
    """Resolve the same server-owned tenant boundary used by municipal chat."""

    request_payload = _request_json_payload()
    demo_payload = _resolve_demo_session_payload()
    owner_resolution_source = str(
        getattr(g, "owner_resolution_source", "") or ""
    ).strip().lower()
    public_demo_can_override = bool(
        _is_public_landing_request()
        and owner_resolution_source
        in {
            "anonymous",
            "default_municipio_owner",
            "static_entity_token",
            "explicit_entity_token",
            "session_owner_context",
        }
    )
    demo_tenant_slug = str(
        demo_payload.get("tenant_slug")
        or demo_payload.get("tenant")
        or (
            request.headers.get("X-Tenant-Slug")
            or request.args.get("tenant_slug")
            or request.args.get("tenant")
            or request_payload.get("tenant_slug")
            if public_demo_can_override
            else ""
        )
        or ""
    ).strip().lower()
    if demo_tenant_slug and public_demo_can_override:
        demo_tenant = _resolve_demo_tenant_for_chat(
            demo_tenant_slug,
            demo_payload.get("sector") or request_payload.get("sector"),
        )
        if demo_tenant is not None:
            return demo_tenant

    request_tenant = getattr(g, "tenant_profile", None) or getattr(
        g, "current_tenant", None
    )
    if isinstance(request_tenant, TenantProfile):
        return request_tenant

    for actor in (owner_user, current_user):
        if actor is None:
            continue
        tenant_id = getattr(actor, "tenant_id", None)
        if tenant_id:
            tenant = db.session.get(TenantProfile, tenant_id)
            if tenant is not None:
                return tenant
        actor_id = getattr(actor, "id", None)
        if not actor_id:
            continue
        try:
            resolution = resolve_unique_tenant_for_owner(actor_id)
        except ValueError:
            continue
        if resolution.status == "unique" and resolution.tenant is not None:
            return resolution.tenant

    if demo_tenant_slug:
        return _resolve_demo_tenant_for_chat(
            demo_tenant_slug,
            demo_payload.get("sector") or request_payload.get("sector"),
        )
    return None


def _municipio_idempotency_request_hash() -> str:
    from services.municipio_chat_idempotency import canonical_request_hash

    query_items = list(request.args.items(multi=True))
    authorization_context = _demo_session_idempotency_context()
    if request.is_json:
        json_payload = request.get_json(silent=True)
        if json_payload is not None:
            return canonical_request_hash(
                endpoint="/api/ask/municipio",
                query_items=query_items,
                json_payload=json_payload,
                authorization_context=authorization_context,
            )
        # Invalid JSON and the JSON literal ``null`` both deserialize to None
        # under Flask's silent parser.  Hash the real bytes so distinct invalid
        # bodies cannot collapse into the same empty-body identity.
        return canonical_request_hash(
            endpoint="/api/ask/municipio",
            query_items=query_items,
            raw_body=request.get_data(cache=True),
            authorization_context=authorization_context,
        )

    if request.form or request.files:
        form_items = [
            (key, list(request.form.getlist(key)))
            for key in sorted(request.form.keys())
        ]
        file_items: list[dict[str, Any]] = []
        for field in sorted(request.files.keys()):
            for uploaded in request.files.getlist(field):
                stream = uploaded.stream
                position = stream.tell()
                digest = hashlib.sha256()
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                stream.seek(position)
                file_items.append(
                    {
                        "field": field,
                        "filename": uploaded.filename or "",
                        "content_type": uploaded.content_type or "",
                        "sha256": digest.hexdigest(),
                    }
                )
        return canonical_request_hash(
            endpoint="/api/ask/municipio",
            query_items=query_items,
            form_items=form_items,
            file_items=file_items,
            authorization_context=authorization_context,
        )

    return canonical_request_hash(
        endpoint="/api/ask/municipio",
        query_items=query_items,
        raw_body=request.get_data(cache=True),
        authorization_context=authorization_context,
    )


def _municipio_idempotency_error_response(
    *,
    reason_code: str,
    message: str,
    status_code: int,
    retryable: bool,
):
    from services.municipio_chat_idempotency import CONTRACT_VERSION

    request_id = (
        request.headers.get("X-Request-Id")
        or getattr(g, "request_id", None)
        or uuid.uuid4().hex
    )
    g.request_id = request_id
    response = jsonify(
        {
            "contract_version": "shared.error.v1",
            "idempotency_contract_version": CONTRACT_VERSION,
            "ok": False,
            "request_id": request_id,
            "reason_code": reason_code,
            "message": message,
            "retryable": retryable,
            "error": {"code": status_code, "message": message},
        }
    )
    response.status_code = status_code
    response.headers["X-Request-Id"] = request_id
    response.headers["X-Chat-Idempotency-Contract"] = CONTRACT_VERSION
    response.headers["X-Idempotency-Status"] = "rejected"
    response.headers["Idempotency-Replayed"] = "false"
    if retryable:
        response.headers["Retry-After"] = "1"
    return response


def _apply_municipio_idempotency_headers(response, *, replayed: bool):
    from services.municipio_chat_idempotency import CONTRACT_VERSION

    response.headers["X-Chat-Idempotency-Contract"] = CONTRACT_VERSION
    response.headers["X-Idempotency-Status"] = "replayed" if replayed else "accepted"
    response.headers["Idempotency-Replayed"] = "true" if replayed else "false"
    response.headers.setdefault("Cache-Control", "private, no-store")
    return response


def _assert_municipio_session_context_scope(
    existing_context: ChatSessionContext,
    *,
    tenant_id: int | None,
    current_user: Optional[User],
    anon_id: Optional[str],
    allow_authenticated_transition: bool,
    bind_authenticated_transition: bool,
) -> bool:
    """Validate tenant and actor ownership for one existing chat context.

    An authenticated user may claim their immediately preceding anonymous
    session only by proving the exact anonymous identifier.  No request may
    reuse another citizen's context merely because both belong to one tenant.
    """

    from services.municipio_chat_idempotency import IdempotencyScopeConflict

    if tenant_id is not None:
        try:
            existing_tenant_id = int(existing_context.tenant_id)
        except (TypeError, ValueError):
            existing_tenant_id = None
        if existing_tenant_id != int(tenant_id):
            raise IdempotencyScopeConflict(
                "La sesion indicada no pertenece al alcance validado. "
                "No se realizo ninguna accion."
            )

    try:
        existing_user_id = (
            int(existing_context.user_id)
            if existing_context.user_id is not None
            else None
        )
    except (TypeError, ValueError):
        existing_user_id = None
    try:
        actor_user_id = (
            int(getattr(current_user, "id", None))
            if current_user is not None and getattr(current_user, "id", None) is not None
            else None
        )
    except (TypeError, ValueError):
        actor_user_id = None

    expected_anon_id = str(anon_id or "").strip()
    existing_anon_id = str(existing_context.anon_id or "").strip()
    anonymous_identity_matches = bool(
        expected_anon_id
        and existing_anon_id
        and hmac.compare_digest(
            existing_anon_id.encode("utf-8"),
            expected_anon_id.encode("utf-8"),
        )
    )

    if actor_user_id is None:
        if existing_user_id is not None or not anonymous_identity_matches:
            raise IdempotencyScopeConflict(
                "La sesion indicada no pertenece al alcance validado. "
                "No se realizo ninguna accion."
            )
        return False

    if existing_user_id == actor_user_id:
        return False
    if (
        existing_user_id is None
        and allow_authenticated_transition
        and anonymous_identity_matches
    ):
        if bind_authenticated_transition:
            existing_context.user_id = actor_user_id
            db.session.add(existing_context)
            return True
        return False

    raise IdempotencyScopeConflict(
        "La sesion indicada no pertenece al alcance validado. "
        "No se realizo ninguna accion."
    )


def _assert_existing_municipio_session_tenant(
    *,
    chat_session_id: str,
    tenant_id: int,
    current_user: Optional[User],
    anon_id: Optional[str],
    for_update: bool = False,
    bind_authenticated_transition: bool = False,
) -> bool:
    """Fail closed before a keyed request can read a global session row."""

    ensure_chat_session_context_schema(db.session)
    query = ChatSessionContext.query.filter_by(
        chat_session_id=chat_session_id
    )
    if for_update:
        query = query.with_for_update()
    existing_context = query.one_or_none()
    if existing_context is None:
        return False
    return _assert_municipio_session_context_scope(
        existing_context,
        tenant_id=tenant_id,
        current_user=current_user,
        anon_id=anon_id,
        allow_authenticated_transition=True,
        bind_authenticated_transition=bind_authenticated_transition,
    )


def _municipio_chat_with_idempotency(
    *,
    current_user: Optional[User],
    owner_user: Optional[User],
    anon_id: Optional[str],
):
    """Execute or exactly replay one Idempotency-Key municipal chat turn."""

    from services.municipio_chat_idempotency import (
        IdempotencyPayloadConflict,
        IdempotencyReconciliationRequired,
        IdempotencyReplayUnavailable,
        IdempotencyRequestInProgress,
        IdempotencyResponseExpired,
        IdempotencyScopeConflict,
        InvalidIdempotencyKey,
        build_identity,
        claim_or_replay,
        complete_receipt,
        discard_processing_receipt,
        execution_lock,
        maybe_expire_completed_response_snapshots,
        replay_snapshot,
        validate_idempotency_key,
    )

    raw_key = request.headers.get("Idempotency-Key")
    if raw_key in (None, ""):
        try:
            return _procesar_chat(
                "municipio",
                current_user=current_user,
                owner_user=owner_user,
                anon_id=anon_id,
            )
        except IdempotencyScopeConflict as exc:
            db.session.rollback()
            return _demo_session_error_response(exc.reason_code, str(exc), 409)

    invalid_demo_session_token = _invalid_demo_session_token_from_request(
        include_bearer=getattr(g, "owner_resolution_source", None) != "jwt_widget_owner"
    )
    if invalid_demo_session_token:
        return _municipio_idempotency_error_response(
            reason_code="demo_session_expired",
            message="La sesion de demo no es valida o vencio. Inicia una demo nueva.",
            status_code=400,
            retryable=False,
        )

    try:
        idempotency_key = validate_idempotency_key(raw_key)
    except InvalidIdempotencyKey as exc:
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=str(exc),
            status_code=400,
            retryable=False,
        )

    tenant = _municipio_idempotency_tenant(
        current_user=current_user,
        owner_user=owner_user,
    )
    if tenant is None:
        return _municipio_idempotency_error_response(
            reason_code="municipio_chat_idempotency_scope_unavailable",
            message=(
                "No se pudo validar el tenant para ejecutar este mensaje de forma "
                "idempotente. No se realizo ninguna accion."
            ),
            status_code=422,
            retryable=False,
        )

    chat_session_id, _, chat_session_source = _resolve_chat_session_id_from_request()
    try:
        _assert_existing_municipio_session_tenant(
            chat_session_id=chat_session_id,
            tenant_id=tenant.id,
            current_user=current_user,
            anon_id=anon_id,
        )
    except IdempotencyScopeConflict as exc:
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=str(exc),
            status_code=409,
            retryable=False,
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.error(
            "Municipal idempotency session scope unavailable."
        )
        return _municipio_idempotency_error_response(
            reason_code="municipio_chat_idempotency_scope_unavailable",
            message=(
                "No se pudo validar la sesion de forma segura. "
                "No se realizo ninguna accion."
            ),
            status_code=503,
            retryable=False,
        )

    if current_user is not None and getattr(current_user, "id", None):
        actor_kind = "user"
        actor_id = current_user.id
    else:
        normalized_anon_id = str(anon_id or "").strip()
        actor_kind = "session"
        actor_id = (
            json.dumps(
                [chat_session_id, normalized_anon_id],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if chat_session_source != "generated"
            else normalized_anon_id
        )
    if not actor_id or (
        current_user is None and not str(anon_id or "").strip()
    ):
        return _municipio_idempotency_error_response(
            reason_code="municipio_chat_idempotency_actor_unavailable",
            message=(
                "No se pudo validar la sesion para ejecutar este mensaje de forma "
                "idempotente. No se realizo ninguna accion."
            ),
            status_code=422,
            retryable=False,
        )

    try:
        identity = build_identity(
            tenant_id=tenant.id,
            actor_kind=actor_kind,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            request_hash=_municipio_idempotency_request_hash(),
        )
    except (TypeError, ValueError):
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code="invalid_municipio_chat_idempotency_request",
            message=(
                "El request no se pudo normalizar de forma segura para "
                "idempotencia. No se realizo ninguna accion."
            ),
            status_code=400,
            retryable=False,
        )

    claimed_receipt_id = None
    try:
        with execution_lock(identity):
            maybe_expire_completed_response_snapshots()
            actor_transitioned = _assert_existing_municipio_session_tenant(
                chat_session_id=chat_session_id,
                tenant_id=tenant.id,
                current_user=current_user,
                anon_id=anon_id,
                for_update=True,
                bind_authenticated_transition=True,
            )
            decision = claim_or_replay(identity)
            if decision.replayed:
                if actor_transitioned:
                    db.session.commit()
                payload, status_code, response_request_id = replay_snapshot(
                    decision.receipt_id
                )
                response = jsonify(payload)
                response.status_code = status_code
                if response_request_id:
                    response.headers["X-Request-Id"] = response_request_id
                return _apply_municipio_idempotency_headers(
                    response,
                    replayed=True,
                )

            effect_key = f"chat:{identity.lock_digest}"
            claimed_receipt_id = decision.receipt_id
            response = make_response(
                _procesar_chat(
                    "municipio",
                    current_user=current_user,
                    owner_user=owner_user,
                    anon_id=anon_id,
                    _idempotency_receipt_id=decision.receipt_id,
                    _idempotency_effect_key=effect_key,
                    _idempotency_tenant_id=tenant.id,
                )
            )
            response_payload = response.get_json(silent=True)
            if not isinstance(response_payload, (dict, list)):
                raise IdempotencyReplayUnavailable(
                    "Municipal chat returned a non-JSON response."
                )
            complete_receipt(
                decision.receipt_id,
                response_json=response_payload,
                response_status=response.status_code,
                response_request_id=response.headers.get("X-Request-Id"),
            )
            return _apply_municipio_idempotency_headers(
                response,
                replayed=False,
            )
    except IdempotencyScopeConflict as exc:
        db.session.rollback()
        if claimed_receipt_id is not None:
            try:
                discard_processing_receipt(claimed_receipt_id)
            except Exception as discard_exc:
                db.session.rollback()
                current_app.logger.error(
                    "Municipal idempotency scope rejection could not discard "
                    "reservation error_type=%s",
                    type(discard_exc).__name__,
                )
                return _municipio_idempotency_error_response(
                    reason_code="municipio_chat_idempotency_replay_unavailable",
                    message=(
                        "La ejecucion fue bloqueada y no se repetira "
                        "automaticamente."
                    ),
                    status_code=503,
                    retryable=False,
                )
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=str(exc),
            status_code=409,
            retryable=False,
        )
    except IdempotencyPayloadConflict as exc:
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=str(exc),
            status_code=409,
            retryable=False,
        )
    except IdempotencyRequestInProgress as exc:
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=(
                "El mensaje con esta Idempotency-Key sigue en proceso. "
                "Reintenta sin cambiar el payload."
            ),
            status_code=425,
            retryable=True,
        )
    except IdempotencyReconciliationRequired as exc:
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=(
                "La ejecucion anterior termino sin una respuesta verificable. "
                "No se repetiran acciones automaticamente; se requiere conciliacion."
            ),
            status_code=503,
            retryable=False,
        )
    except IdempotencyResponseExpired as exc:
        db.session.rollback()
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=str(exc),
            status_code=410,
            retryable=False,
        )
    except IdempotencyReplayUnavailable as exc:
        db.session.rollback()
        current_app.logger.error(
            "Municipal chat idempotency replay unavailable error_type=%s",
            type(exc).__name__,
        )
        return _municipio_idempotency_error_response(
            reason_code=exc.reason_code,
            message=(
                "La ejecucion quedo reservada pero su respuesta no esta disponible. "
                "No se repetiran acciones automaticamente."
            ),
            status_code=503,
            retryable=False,
        )

def _procesar_chat(
    tipo_chat_fijo: str | None = None,
    current_user=None,
    owner_user=None,
    anon_id: str | None = None,
    _idempotency_receipt_id: int | None = None,
    _idempotency_effect_key: str | None = None,
    _idempotency_tenant_id: int | None = None,
): 
    channel = "web"  # Define channel for this processing function
    original_user_payload = None
    audio_live_payload = None
    # --- Session and Context Initialization ---
    invalid_demo_session_token = _invalid_demo_session_token_from_request(
        include_bearer=getattr(g, "owner_resolution_source", None) != "jwt_widget_owner"
    )
    if invalid_demo_session_token:
        return _demo_session_error_response(
            "demo_session_expired",
            "La sesion de demo no es valida o vencio. Inicia una demo nueva.",
            400,
        )

    chat_session_id_header, raw_chat_session_id_header, chat_session_source = _resolve_chat_session_id_from_request()
    if not raw_chat_session_id_header:
        current_app.logger.warning(
            "Chat session id not found; generated new session_metadata=%s",
            _safe_value_log_metadata(chat_session_id_header),
        )
    elif raw_chat_session_id_header != chat_session_id_header:
        current_app.logger.info(
            "Normalized overlong chat session candidate source=%s original_length=%s "
            "session_metadata=%s",
            chat_session_source,
            len(raw_chat_session_id_header),
            _safe_value_log_metadata(chat_session_id_header),
        )
    else:
        current_app.logger.info(
            "Using chat session id source=%s session_metadata=%s",
            chat_session_source,
            _safe_value_log_metadata(chat_session_id_header),
        )

    def _emit_socket_payload(payload: object) -> None:
        """Emite un mensaje por Socket.IO si hay una sesión web activa."""

        if channel == "web" and chat_session_id_header:
            normalize_response_payload(payload)

            socketio.emit('message', payload, room=chat_session_id_header)
            current_app.logger.debug(
                "Emitting socket message (early return) metadata=%s",
                _safe_chat_log_metadata(
                    session_id=chat_session_id_header,
                    payload=payload,
                ),
            )

    actor_principal = current_user

    if _idempotency_tenant_id is not None:
        try:
            _idempotency_tenant_id = int(_idempotency_tenant_id)
        except (TypeError, ValueError) as exc:
            from services.municipio_chat_idempotency import IdempotencyScopeConflict

            raise IdempotencyScopeConflict(
                "El tenant idempotente no es valido."
            ) from exc
        if _idempotency_tenant_id <= 0:
            from services.municipio_chat_idempotency import IdempotencyScopeConflict

            raise IdempotencyScopeConflict(
                "El tenant idempotente no es valido."
            )

    # Failsafe: make sure schema is aligned even if migrations lag behind
    ensure_chat_session_context_schema(db.session)
    try:
        chat_context_query = ChatSessionContext.query.filter_by(
            chat_session_id=chat_session_id_header
        )
        if (
            tipo_chat_fijo == "municipio"
            and _idempotency_tenant_id is None
            and current_user is not None
        ):
            chat_context_query = chat_context_query.with_for_update()
        chat_context_obj = chat_context_query.first()
    except ProgrammingError as exc:
        current_app.logger.warning(
            "[CHAT] tenant_id missing when querying chat_session_context; "
            "retrying after safeguard error_type=%s",
            type(exc).__name__,
        )
        db.session.rollback()
        ensure_chat_session_context_schema(db.session)
        try:
            chat_context_obj = ChatSessionContext.query.filter_by(
                chat_session_id=chat_session_id_header
            ).first()
        except ProgrammingError as exc_retry:
            current_app.logger.error(
                "[CHAT] Error accediendo a chat_session_context "
                "schema_mismatch error_type=%s",
                type(exc_retry).__name__,
            )
            db.session.rollback()
            return (
                jsonify(
                    {
                        "error": {"code": 500, "message": "Estamos ajustando el servicio. Por favor, reintentá en unos minutos."} # NEW FORMAT
                    }
                ),
                200,
            )
    except SQLAlchemyError as exc:
        current_app.logger.error(
            "[CHAT] Error de base de datos obteniendo el contexto de sesión "
            "error_type=%s",
            type(exc).__name__,
        )
        db.session.rollback()
        return (
            jsonify({"error": {"code": 500, "message": "Hubo un problema momentáneo. Probá de nuevo en breve."}}), # NEW FORMAT
            200,
        )

    if chat_context_obj is not None and (
        tipo_chat_fijo == "municipio" or _idempotency_tenant_id is not None
    ):
        actor_transitioned = _assert_municipio_session_context_scope(
            chat_context_obj,
            tenant_id=_idempotency_tenant_id,
            current_user=current_user,
            anon_id=anon_id,
            allow_authenticated_transition=_idempotency_tenant_id is None,
            bind_authenticated_transition=_idempotency_tenant_id is None,
        )
        if actor_transitioned:
            db.session.commit()

    if not chat_context_obj:
        current_app.logger.info(
            "No ChatSessionContext found; creating one session_metadata=%s",
            _safe_value_log_metadata(chat_session_id_header),
        )
        initial_context_data = {
            "source_chat_session_id": raw_chat_session_id_header,
        } if raw_chat_session_id_header and raw_chat_session_id_header != chat_session_id_header else {}
        initial_context_data["chat_session_id"] = chat_session_id_header
        initial_context_data["chat_session_source"] = chat_session_source
        raw_demo_session_token_for_context = next(iter(_demo_session_token_candidates_from_request()), None)
        demo_session_payload_for_context = decode_demo_session_token(raw_demo_session_token_for_context) if raw_demo_session_token_for_context else {}
        if raw_demo_session_token_for_context:
            initial_context_data["demo_session_id"] = raw_demo_session_token_for_context
        if isinstance(demo_session_payload_for_context, dict) and demo_session_payload_for_context:
            initial_context_data["demo_session_payload"] = demo_session_payload_for_context
        chat_context_obj = ChatSessionContext(
            chat_session_id=chat_session_id_header,
            tenant_id=_idempotency_tenant_id,
            user_id=getattr(actor_principal, 'id', None),
            anon_id=anon_id if not actor_principal else None,
            context_data=initial_context_data
        )
        db.session.add(chat_context_obj)
        try:
            commit_with_retry(db.session)
            current_app.logger.info(
                "ChatSessionContext inicial guardado context_id=%s",
                _safe_internal_log_id(getattr(chat_context_obj, "id", None)),
            )
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(
                "Error guardando ChatSessionContext inicial context_id=%s error_type=%s",
                _safe_internal_log_id(getattr(chat_context_obj, "id", None)),
                type(e).__name__,
            )
            return (
                jsonify({"error": {"code": 500, "message": "Error de base de datos"}}), # NEW FORMAT
                500,
            )

    # --- Request Parsing (Audio or JSON) ---
    if 'audio_file' in request.files:
        audio_file = request.files['audio_file']
        if not audio_file.filename:
            return _web_audio_error_response(
                "audio_file_empty", "El audio está vacío. Grabá uno nuevo o escribí tu consulta.", 400)
        mime_type = str(audio_file.content_type or "").split(';', 1)[0].strip().lower()
        if mime_type not in _WEB_AUDIO_MIME_TYPES:
            return _web_audio_error_response(
                "audio_type_unsupported", "Ese formato de audio no es compatible. Grabá uno nuevo o escribí tu consulta.", 415)
        try:
            ticket_id, tipo_ticket, audio_live_payload = _web_audio_live_context()
        except ValueError:
            return _web_audio_error_response(
                "audio_live_context_invalid", "No pude confirmar el chat de destino. Volvé al chat e intentá de nuevo.", 400)
        if ticket_id is not None:
            live_chat_token = audio_live_payload.get("live_chat_access_token") or audio_live_payload.get("access_token")
            try:
                verify_ticket_room_token(str(live_chat_token or ""),
                    expected_room=build_ticket_room(tipo_ticket, ticket_id))
            except LiveChatAccessError:
                # Do not send an invalid human-chat recording to the STT
                # provider or silently turn it into a bot question.
                return jsonify({"error": {"code": 403, "message": "Acceso al chat no valido."}}), 403
        max_audio_bytes = _stt_max_audio_bytes()
        try:
            # Read at most one byte beyond the real adapter's clamped limit.
            # Werkzeug may spool multipart data; this handler creates no named
            # file and never uses the client filename for disk/provider paths.
            audio_bytes = audio_file.stream.read(max_audio_bytes + 1)
            if not audio_bytes:
                return _web_audio_error_response(
                    "audio_file_empty", "El audio está vacío. Grabá uno nuevo o escribí tu consulta.", 400)
            if len(audio_bytes) > max_audio_bytes:
                return _web_audio_error_response(
                    "audio_file_too_large", "El audio es demasiado grande. Grabá uno más corto o escribí tu consulta.", 413)
            # Generic web uploads deliberately retain the existing configured
            # content cache and provider fallback. This is not the private Meta
            # pilot contract and does not grant access to that admission path.
            pregunta = transcribe_audio_bytes(audio_bytes, mime_type)
        except Exception as exc:
            current_app.logger.warning("Web audio transcription failed error_type=%s", type(exc).__name__)
            pregunta = None
        if not isinstance(pregunta, str) or not pregunta.strip():
            return _web_audio_error_response(
                "audio_transcription_failed", "No pude transcribir el audio. Grabá uno nuevo o escribí tu consulta.", 400)
        pregunta = pregunta.strip()
        if not isinstance(chat_context_obj.context_data, dict):
            chat_context_obj.context_data = {}
        chat_context_obj.context_data['source_is_audio'] = True

        # Other form metadata retains neutral defaults. The signed live-room
        # envelope above is the only additional multipart parser contract.
        contexto_previo = None
        tipo_chat = tipo_chat_fijo or 'municipio'
        rubro_id = request.form.get('rubro_id')
        rubro_clave = request.form.get('rubro_clave')
        attachment_info = None
        uploaded_file_info = None
        archivo_adjunto_id = None
        location = None
        profile_name = (request.cookies.get("nombre_usuario") or request.cookies.get("profile_name")
                        or chat_context_obj.context_data.get("profile_name"))
        action_id = None
        original_user_payload = pregunta
    else:
        # chat_context_obj.context_data.pop('source_is_audio', None) # This was moved to after the check
        try:
            (
                pregunta,
                contexto_previo,
                tipo_chat,
                rubro_id,
                rubro_clave,
                attachment_info,
                location,
                ticket_id,
                tipo_ticket,
                profile_name,
                action_id,
                error_response,
            ) = _parse_request(tipo_chat_fijo)
            if error_response:
                return error_response, 400
            original_user_payload = pregunta

            # Fallback to cookies or stored session context if profile name not provided in JSON
            if not profile_name:
                profile_name = request.cookies.get("nombre_usuario") or request.cookies.get("profile_name")
            if not profile_name and chat_context_obj and chat_context_obj.context_data:
                profile_name = chat_context_obj.context_data.get("profile_name")

            # Si la solicitud solo contenía una ubicación, creamos una pregunta sintética para que el backend la procese.
            if not pregunta and location:
                pregunta = "[Ubicación compartida por el usuario]"
        except Exception as e:
            current_app.logger.error(
                "Error parsing request in _procesar_chat error_type=%s",
                type(e).__name__,
            )
            return jsonify({"error": {"code": 400, "message": f"Invalid request format: {e}"}}), 400 # NEW FORMAT

        current_app.logger.debug(
            "Parsed request metadata=%s",
            {
                **_safe_chat_log_metadata(
                    question=pregunta,
                    attachment_info=attachment_info,
                    location=location,
                    internal_ids={
                        "rubro_id": rubro_id,
                        "ticket_id": ticket_id,
                    },
                ),
                "tipo_chat_valid": (
                    isinstance(tipo_chat, str)
                    and tipo_chat in {"municipio", "pyme"}
                ),
                "has_rubro_clave": bool(rubro_clave),
                "tipo_ticket_valid": (
                    isinstance(tipo_ticket, str)
                    and tipo_ticket in {"municipio", "pyme"}
                ),
            },
        )

    # --- Intercept messages for active live chats ---
    if ticket_id and tipo_ticket and pregunta:
        from models import MunicipioTicket, PymeTicket
        from services.ticket_service import servicio_tickets

        if tipo_ticket not in {"municipio", "pyme"}:
            return jsonify({"error": {"code": 400, "message": "Tipo de ticket invalido."}}), 400

        expected_room = build_ticket_room(tipo_ticket, ticket_id)
        request_payload = audio_live_payload if audio_live_payload is not None else _request_json_payload()
        live_chat_token = request_payload.get("live_chat_access_token") or request_payload.get("access_token")
        try:
            verify_ticket_room_token(str(live_chat_token or ""), expected_room=expected_room)
        except LiveChatAccessError as exc:
            current_app.logger.warning(
                "Live chat widget write rejected ticket_type_valid=%s "
                "ticket_id=%s error_type=%s",
                isinstance(tipo_ticket, str)
                and tipo_ticket in {"municipio", "pyme"},
                _safe_internal_log_id(ticket_id),
                type(exc).__name__,
            )
            return jsonify({"error": {"code": 403, "message": "Acceso al chat no valido."}}), 403

        TicketModel = MunicipioTicket if tipo_ticket == "municipio" else PymeTicket
        # Use with_for_update to lock the row during the check and update
        ticket = db.session.query(TicketModel).filter_by(id=ticket_id).with_for_update().first()

        if ticket and ticket.estado in ["esperando_agente_en_vivo", "en_proceso", "en_vivo"]:
            comentario_data = {
                "comentario": pregunta,
                "user_id": getattr(current_user, "id", None),
                "anon_id": anon_id if not current_user else None,
                "es_admin": False,
                "origen": "widget",
            }

            if attachment_info:
                archivo_id = attachment_info.get('id')
                comentario_data['archivo_adjunto_id'] = archivo_id
                if not pregunta.strip():
                    comentario_data['comentario'] = f"[Archivo adjunto: {attachment_info.get('name', 'archivo')}]"
                else:
                    comentario_data['comentario'] += f" [Archivo: {attachment_info.get('name', 'archivo')}]"

            nuevo_comentario = servicio_tickets.crear_comentario(
                ticket_id=ticket_id,
                tipo_ticket=tipo_ticket,
                comentario_data=comentario_data
            )

            if nuevo_comentario:
                commit_with_retry(db.session) # Commit the new comment
                current_app.logger.info(
                    "User message for active ticket %s persisted through scoped realtime delivery",
                    _safe_internal_log_id(getattr(ticket, "id", None)),
                )
                return jsonify({"status": "message_sent_to_live_chat"}), 200
            else:
                db.session.rollback()
                return jsonify({"error": {"code": 500, "message": "Failed to save user message for live chat"}}), 500 # NEW FORMAT

    try:
        # --- User and Role Determination ---
        is_anonymous = not actor_principal
        viewer_obj = current_user # El que mira
        owner_resolution_source = getattr(g, "owner_resolution_source", "anonymous")

        if is_anonymous and not anon_id:
            # This case should ideally not be reached if anon_o_token_requerido is working correctly,
            # as it should have generated an anon_id. This is a safeguard.
            current_app.logger.warning("anon_id no fue provisto a _procesar_chat para un usuario anónimo. El decorador podría no estar funcionando como se espera.")
            return jsonify({"error": {"code": 401, "message": "No se pudo identificar la sesión anónima."}}), 401 # NEW FORMAT

        is_init_request = _is_init_payload(original_user_payload)
        message_count_this_session = 0

        demo_evidence = _request_has_demo_evidence(owner_user, chat_context_obj.context_data)
        regular_tenant = None
        if not demo_evidence:
            from services.plan_access import tenant_is_demo_context
            from services.municipio_chat_idempotency import IdempotencyScopeConflict
            try:
                resolved_tenant = _resolve_regular_chat_tenant(
                    owner_user=owner_user, current_user=current_user, anon_id=anon_id,
                    chat_context=chat_context_obj,
                )
                if resolved_tenant is not None and tenant_is_demo_context(resolved_tenant):
                    demo_evidence = True
                    owner_user = _owner_for_tenant_profile(resolved_tenant)
                    owner_resolution_source = "public_tenant_context"
                else:
                    regular_tenant = resolved_tenant
            except IdempotencyScopeConflict:
                return _demo_session_error_response(
                    "chat_tenant_scope_conflict",
                    "No pudimos confirmar la organización de esta conversación. Iniciá un chat nuevo.",
                    403,
                )
        if regular_tenant is not None:
            owner_user = _owner_for_tenant_profile(regular_tenant)
            owner_resolution_source = "public_tenant_context"
            rubro_id = getattr(owner_user, "rubro_id", None)
            rubro_clave = getattr(getattr(owner_user, "rubro", None), "clave", None)
            data = chat_context_obj.context_data
            # Old ordinary requests were marked v2_demo merely for carrying a
            # tenant/session selector. Clear only that proven contamination;
            # preserve all quotas, including the historical demo counter.
            if (
                isinstance(data, dict)
                and data.get("demo_session_source") == "v2_demo"
                and isinstance(data.get("demo_key"), str)
                and data["demo_key"] in {regular_tenant.slug, rubro_clave}
            ):
                for key in (
                    "demo_session", "demo_session_source", "demo_key",
                    "demo_rubro_clave", "demo_sector", "demo_tipo_chat",
                    "demo_resolved_tenant_slug", "demo_metadata",
                ):
                    data.pop(key, None)
                flag_modified(chat_context_obj, "context_data")

        if is_anonymous:
            # Lógica para usuarios anónimos
            public_trial_active = bool(
                demo_evidence
                or (_is_public_landing_request() and regular_tenant is None)
                or request.args.get("demo_session_id")
                or request.headers.get("X-Demo-Session-Id")
            )
            if public_trial_active:
                max_messages = current_app.config.get(
                    "DEMO_ANONYMOUS_MAX_MESSAGES_PER_SESSION",
                    current_app.config.get("DEMO_MAX_MESSAGES_PER_SESSION") or 10,
                )
                session_timeout_minutes = current_app.config.get("DEMO_ANONYMOUS_SESSION_TIMEOUT_MINUTES", 24 * 60)
            else:
                max_messages = current_app.config.get("ANONYMOUS_MAX_MESSAGES_PER_SESSION", 50)
                session_timeout_minutes = current_app.config.get("ANONYMOUS_SESSION_TIMEOUT_MINUTES", 15)
            try:
                max_messages = max(1, int(max_messages))
            except (TypeError, ValueError):
                max_messages = 10 if public_trial_active else 50
            try:
                session_timeout_minutes = max(1, int(session_timeout_minutes))
            except (TypeError, ValueError):
                session_timeout_minutes = 24 * 60 if public_trial_active else 15

            anonymous_session_ids = _anonymous_session_identities(anon_id, chat_session_id_header)
            last_message_time = None
            if anonymous_session_ids:
                last_message_time = (
                    db.session.query(func.max(Conversacion.timestamp))
                    .filter(Conversacion.session_id.in_(anonymous_session_ids))
                    .scalar()
                )

            session_expired = False
            if last_message_time:
                if datetime.utcnow() - last_message_time > timedelta(minutes=session_timeout_minutes):
                    session_expired = True
                    current_app.logger.info(
                        "Sesión anónima expirada; reiniciando conteo anon_metadata=%s",
                        _safe_value_log_metadata(anon_id),
                    )

            if not session_expired:
                message_count_this_session = _anonymous_message_count(
                    anon_id,
                    session_timeout_minutes,
                    chat_session_id_header,
                )

                current_app.logger.info(
                    "Usuario anónimo message_count=%s limit=%s anon_metadata=%s",
                    message_count_this_session,
                    max_messages,
                    _safe_value_log_metadata(anon_id),
                )

                if message_count_this_session >= max_messages and not is_init_request:
                    reason_code = "anonymous_trial_limit_reached" if public_trial_active else "anonymous_message_limit_reached"
                    request_id = request.headers.get("X-Request-Id") or getattr(g, "request_id", None) or uuid.uuid4().hex
                    g.request_id = request_id
                    limit_payload = {
                        "contract_version": "demo.usage_limit.v1" if public_trial_active else "shared.usage_limit.v1",
                        "ok": False,
                        "request_id": request_id,
                        "reason_code": reason_code,
                        "message": "Llegaste al limite de mensajes gratis de esta demo." if public_trial_active else "Alcanzaste el limite de mensajes para usuarios invitados.",
                        "trial_usage": {
                            "channel": "chat",
                            "limit": max_messages,
                            "used": max_messages,
                            "remaining": 0,
                        },
                        "trial_policy": {
                            "contract_version": "demo.trial_policy.v1",
                            "scope": "anonymous_or_sandbox_demo" if public_trial_active else "anonymous_public_chat",
                            "max_messages": max_messages,
                            "window_minutes": session_timeout_minutes,
                            "limit_reached_reason_code": reason_code,
                            "upgrade_required_after_limit": True,
                        },
                        "upgrade": _build_trial_upgrade_contract(reason_code),
                        "error": {"code": 403, "message": "Alcanzaste el límite de mensajes para usuarios invitados."}, # NEW FORMAT
                        "respuesta": "Alcanzaste el límite de mensajes para usuarios invitados. Para continuar, por favor inicia sesión o regístrate.",
                        "botones": [
                            {"texto": "Iniciar Sesión", "action": "login"},
                            {"texto": "Registrarme Gratis", "action": "register"}
                        ]
                    }
                    normalize_response_payload(limit_payload)
                    return jsonify(limit_payload), 403
        else:
            # Lógica para usuarios autenticados
            current_app.logger.info(
                "Usuario autenticado user_id=%s",
                _safe_internal_log_id(getattr(actor_principal, "id", None)),
            )
            # No se aplican límites de mensajes para usuarios autenticados
            # Si el usuario está logueado, usar su ubicación guardada si no se proporciona una nueva
            if not location and actor_principal.latitud and actor_principal.longitud:
                location = {"lat": actor_principal.latitud, "lon": actor_principal.longitud}

        rubro_obj_global = None
        owner_del_bot = None
        rubro_para_log = None

        if chat_context_obj and chat_context_obj.context_data is None:
            chat_context_obj.context_data = {}

        contexto_chat = chat_context_obj.context_data if chat_context_obj else {}
        if not isinstance(contexto_chat, dict):
            contexto_chat = {}
            if chat_context_obj:
                chat_context_obj.context_data = contexto_chat

        request_payload = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(request_payload, dict):
            request_payload = {}
        chat_bootstrap_payload = request_payload.get("chat_bootstrap") if isinstance(request_payload.get("chat_bootstrap"), dict) else {}
        chat_bootstrap_inner_payload = (
            chat_bootstrap_payload.get("payload")
            if isinstance(chat_bootstrap_payload.get("payload"), dict)
            else {}
        )
        demo_metadata_from_payload = (
            request_payload.get("demo_metadata")
            if isinstance(request_payload.get("demo_metadata"), dict)
            else chat_bootstrap_payload.get("demo_metadata")
            if isinstance(chat_bootstrap_payload.get("demo_metadata"), dict)
            else chat_bootstrap_inner_payload.get("demo_metadata")
            if isinstance(chat_bootstrap_inner_payload.get("demo_metadata"), dict)
            else {}
        )
        rubro_context_from_payload = (
            request_payload.get("rubro_context")
            if isinstance(request_payload.get("rubro_context"), dict)
            else chat_bootstrap_payload.get("rubro_context")
            if isinstance(chat_bootstrap_payload.get("rubro_context"), dict)
            else chat_bootstrap_inner_payload.get("rubro_context")
            if isinstance(chat_bootstrap_inner_payload.get("rubro_context"), dict)
            else {}
        )
        rubro_tools_from_payload = (
            request_payload.get("rubro_tools")
            if isinstance(request_payload.get("rubro_tools"), dict)
            else chat_bootstrap_payload.get("rubro_tools")
            if isinstance(chat_bootstrap_payload.get("rubro_tools"), dict)
            else chat_bootstrap_inner_payload.get("rubro_tools")
            if isinstance(chat_bootstrap_inner_payload.get("rubro_tools"), dict)
            else {}
        )
        rubro_tool_summary_from_payload = (
            request_payload.get("rubro_tool_summary")
            if isinstance(request_payload.get("rubro_tool_summary"), dict)
            else chat_bootstrap_payload.get("rubro_tool_summary")
            if isinstance(chat_bootstrap_payload.get("rubro_tool_summary"), dict)
            else chat_bootstrap_inner_payload.get("rubro_tool_summary")
            if isinstance(chat_bootstrap_inner_payload.get("rubro_tool_summary"), dict)
            else {}
        )
        workspace_payload = request_payload.get("workspace") if isinstance(request_payload.get("workspace"), dict) else {}
        education_context_from_payload = (
            request_payload.get("education_context")
            if isinstance(request_payload.get("education_context"), dict)
            else request_payload.get("education_profile")
            if isinstance(request_payload.get("education_profile"), dict)
            else workspace_payload.get("education_profile")
            if isinstance(workspace_payload.get("education_profile"), dict)
            else {}
        )
        education_from_payload = (
            request_payload.get("education")
            if isinstance(request_payload.get("education"), dict)
            else workspace_payload.get("education")
            if isinstance(workspace_payload.get("education"), dict)
            else {}
        )
        default_menu_from_payload = (
            request_payload.get("default_menu")
            if isinstance(request_payload.get("default_menu"), dict)
            else workspace_payload.get("default_menu")
            if isinstance(workspace_payload.get("default_menu"), dict)
            else chat_bootstrap_payload.get("default_menu")
            if isinstance(chat_bootstrap_payload.get("default_menu"), dict)
            else {}
        )
        if (
            rubro_tool_summary_from_payload
            and isinstance(demo_metadata_from_payload, dict)
            and not demo_metadata_from_payload.get("tool_summary")
        ):
            demo_metadata_from_payload = {**demo_metadata_from_payload, "tool_summary": rubro_tool_summary_from_payload}
        effective_tenant_marker = (
            request.headers.get("X-Tenant-Slug")
            or request.args.get("tenant_slug")
            or request.args.get("tenant")
            or request_payload.get("tenant_slug")
            or chat_bootstrap_payload.get("tenant_slug")
            or chat_bootstrap_inner_payload.get("tenant_slug")
        )
        effective_rubro_marker = (
            request_payload.get("rubro")
            or request_payload.get("rubro_clave")
            or request_payload.get("rubro_slug")
            or chat_bootstrap_inner_payload.get("rubro")
            or chat_bootstrap_inner_payload.get("rubro_clave")
        )
        demo_session_token = _demo_session_token_from_request()
        raw_demo_session_token = demo_session_token or next(iter(_demo_session_token_candidates_from_request()), None)
        demo_session_payload = decode_demo_session_token(demo_session_token) if demo_session_token else {}
        if not isinstance(demo_session_payload, dict):
            demo_session_payload = {}
        if not demo_session_payload and isinstance(contexto_chat, dict):
            persisted_demo_token = contexto_chat.get("demo_session_id")
            persisted_demo_payload = decode_demo_session_token(persisted_demo_token)
            if isinstance(persisted_demo_payload, dict):
                demo_session_payload = persisted_demo_payload
        has_chat_session_marker = bool(request.headers.get("X-Chat-Session-Id"))
        has_demo_context_marker = bool(
            request_payload.get("demo_mode")
            or request_payload.get("demo_session_id")
            or request_payload.get("session_id")
            or request.headers.get("X-Demo-Session-Id")
            or request.headers.get("X-Demo-Session")
            or effective_tenant_marker
            or effective_rubro_marker
            or demo_session_payload
        )
        suppress_legacy_demo_selector = bool(has_demo_context_marker or has_chat_session_marker)
        demo_request_active = demo_evidence
        demo_tenant_slug = str(
            demo_session_payload.get("tenant_slug")
            or request_payload.get("tenant_slug")
            or chat_bootstrap_payload.get("tenant_slug")
            or chat_bootstrap_inner_payload.get("tenant_slug")
            or request.args.get("tenant_slug")
            or request.headers.get("X-Tenant-Slug")
            or ""
        ).strip().lower()
        tenant_for_demo = None

        if has_demo_context_marker or demo_request_active:
            if demo_request_active:
                contexto_chat["demo_session"] = True
                contexto_chat["demo_session_source"] = "v2_demo"
                if demo_session_payload:
                    contexto_chat["demo_sector"] = demo_session_payload.get("sector")
                    contexto_chat["demo_rubro_clave"] = demo_session_payload.get("rubro") or demo_session_payload.get("tenant_slug")
                    contexto_chat["demo_key"] = demo_session_payload.get("rubro") or demo_session_payload.get("tenant_slug")
                elif not contexto_chat.get("demo_key") and (effective_rubro_marker or demo_tenant_slug):
                    contexto_chat["demo_rubro_clave"] = effective_rubro_marker or demo_tenant_slug
                    contexto_chat["demo_key"] = effective_rubro_marker or demo_tenant_slug
            if demo_request_active and demo_metadata_from_payload:
                contexto_chat["demo_metadata"] = demo_metadata_from_payload
                if demo_metadata_from_payload.get("key"):
                    contexto_chat["demo_key"] = demo_metadata_from_payload.get("key")
                if demo_metadata_from_payload.get("rubro_clave"):
                    contexto_chat["demo_rubro_clave"] = demo_metadata_from_payload.get("rubro_clave")
            if rubro_context_from_payload:
                contexto_chat["rubro_context"] = rubro_context_from_payload
            if rubro_tools_from_payload:
                contexto_chat["rubro_tools"] = rubro_tools_from_payload
            if rubro_tool_summary_from_payload:
                contexto_chat["rubro_tool_summary"] = rubro_tool_summary_from_payload
            if education_context_from_payload:
                contexto_chat["education_context"] = education_context_from_payload
            if education_from_payload:
                contexto_chat["education"] = education_from_payload
            if default_menu_from_payload:
                contexto_chat["default_menu"] = default_menu_from_payload

            if demo_request_active and demo_tenant_slug:
                demo_sector_marker = (
                    demo_session_payload.get("sector")
                    or request_payload.get("sector")
                    or request_payload.get("active_vertical")
                    or chat_bootstrap_inner_payload.get("sector")
                    or contexto_chat.get("demo_sector")
                )
                tenant_for_demo = _resolve_demo_tenant_for_chat(demo_tenant_slug, demo_sector_marker)
                if tenant_for_demo:
                    demo_tenant_slug = tenant_for_demo.slug
                    contexto_chat["demo_resolved_tenant_slug"] = tenant_for_demo.slug
                    if is_education_tenant(tenant_for_demo):
                        contexto_chat["demo_sector"] = "educacion"
                        contexto_chat["education_context"] = {
                            **(contexto_chat.get("education_context") if isinstance(contexto_chat.get("education_context"), dict) else {}),
                            "is_education": True,
                            "tenant_slug": tenant_for_demo.slug,
                        }
                tenant_owner = _owner_for_tenant_profile(tenant_for_demo)
                demo_tenant_chat_type = _tenant_profile_chat_type(tenant_for_demo)
                if demo_tenant_chat_type:
                    contexto_chat["demo_tipo_chat"] = demo_tenant_chat_type
                should_use_demo_owner = bool(
                    tenant_owner
                    and (
                        not _owner_context_is_trusted(owner_user, owner_resolution_source)
                        or _should_demo_tenant_override_owner(
                            tenant=tenant_for_demo,
                            tenant_owner=tenant_owner,
                            current_owner=owner_user,
                            current_resolution_source=owner_resolution_source,
                            requested_tipo_chat=tipo_chat_fijo or tipo_chat,
                            is_public_landing=_is_public_landing_request(),
                            demo_request_active=demo_request_active,
                        )
                    )
                )
                if should_use_demo_owner:
                    owner_user = tenant_owner
                    owner_resolution_source = "demo_session_tenant"
                    contexto_chat["resolved_owner_user_id"] = tenant_owner.id
                    contexto_chat["resolved_owner_tipo_chat"] = (
                        demo_tenant_chat_type
                        or getattr(tenant_owner, "tipo_chat", None)
                        or getattr(tenant_for_demo, "tipo", None)
                        or tipo_chat
                    )
                    contexto_chat["resolved_owner_resolution_source"] = owner_resolution_source
                    if not rubro_clave:
                        rubro_clave = (
                            demo_session_payload.get("rubro")
                            or request_payload.get("rubro")
                            or request_payload.get("rubro_clave")
                            or chat_bootstrap_inner_payload.get("rubro")
                            or chat_bootstrap_inner_payload.get("rubro_clave")
                            or demo_tenant_slug
                        )
                    if not rubro_id and getattr(tenant_owner, "rubro_id", None):
                        rubro_id = tenant_owner.rubro_id

            if chat_context_obj:
                data = chat_context_obj.context_data if isinstance(chat_context_obj.context_data, dict) else {}
                if raw_demo_session_token:
                    data["demo_session_id"] = raw_demo_session_token
                if demo_session_payload:
                    data["demo_session_payload"] = demo_session_payload
                if demo_request_active and demo_metadata_from_payload:
                    data["demo_metadata"] = demo_metadata_from_payload
                if rubro_context_from_payload:
                    data["rubro_context"] = rubro_context_from_payload
                if rubro_tools_from_payload:
                    data["rubro_tools"] = rubro_tools_from_payload
                if rubro_tool_summary_from_payload:
                    data["rubro_tool_summary"] = rubro_tool_summary_from_payload
                if education_context_from_payload:
                    data["education_context"] = education_context_from_payload
                if education_from_payload:
                    data["education"] = education_from_payload
                if default_menu_from_payload:
                    data["default_menu"] = default_menu_from_payload
                chat_context_obj.context_data = data
                flag_modified(chat_context_obj, "context_data")

        is_public_landing = _is_public_landing_request()
        explicit_entity_token = bool(obtener_entity_token())

        persisted_owner_id = contexto_chat.get("resolved_owner_user_id") if isinstance(contexto_chat, dict) else None
        persisted_owner_resolution_source = (
            contexto_chat.get("resolved_owner_resolution_source")
            if isinstance(contexto_chat, dict)
            else None
        )
        if (
            _can_restore_session_owner_context(
                persisted_owner_id=persisted_owner_id,
                persisted_resolution_source=persisted_owner_resolution_source,
                is_public_landing=is_public_landing,
                is_anonymous=is_anonymous,
                has_entity_token=explicit_entity_token,
            )
            and (
            not owner_user
            or owner_resolution_source == "default_municipio_owner"
            )
        ):
            persisted_owner = db.session.get(User, persisted_owner_id)
            if persisted_owner:
                owner_user = persisted_owner
                owner_resolution_source = "session_owner_context"

        demo_session_activa = bool(
            demo_request_active
            or (isinstance(contexto_chat, dict) and contexto_chat.get("demo_session"))
        )

        def _sync_demo_session_flag() -> None:
            """Refresh the local flag after mutating the demo state."""

            nonlocal demo_session_activa
            demo_session_activa = bool(
                isinstance(contexto_chat, dict) and contexto_chat.get("demo_session")
            )

        tipo_chat_normalized = (tipo_chat or "").strip().lower()
        is_municipal_request = tipo_chat_normalized == "municipio"

        def _update_tipo_flags() -> None:
            nonlocal tipo_chat_normalized, is_municipal_request, tipo_chat
            tipo_chat_normalized = (tipo_chat or "").strip().lower()
            is_municipal_request = tipo_chat_normalized == "municipio"
            if tipo_chat and tipo_chat != tipo_chat_normalized:
                tipo_chat = tipo_chat_normalized

        def _set_tipo_chat(value) -> None:
            nonlocal tipo_chat
            if value is None:
                return
            normalized_value = str(value).strip().lower()
            if not normalized_value:
                return
            tipo_chat = normalized_value
            _update_tipo_flags()

        demo_tipo_chat_override = None
        if demo_request_active and _is_public_landing_request() and isinstance(contexto_chat, dict):
            demo_tipo_chat_override = (contexto_chat.get("demo_tipo_chat") or "").strip().lower() or None

        owner_tipo_chat = (getattr(owner_user, "tipo_chat", None) or "").strip().lower()
        if demo_tipo_chat_override in {"pyme", "municipio"}:
            owner_tipo_chat = demo_tipo_chat_override
        if tipo_chat_fijo and owner_tipo_chat and tipo_chat_fijo != owner_tipo_chat:
            current_app.logger.info(
                "[CHAT] endpoint_mismatch auto-recovered: requested=%s owner_tipo=%s owner_id=%s",
                tipo_chat_fijo,
                owner_tipo_chat,
                _safe_internal_log_id(getattr(owner_user, "id", None)),
            )
            _set_tipo_chat(owner_tipo_chat)
        if owner_tipo_chat in {"pyme", "municipio"} and owner_tipo_chat != tipo_chat_normalized:
            current_app.logger.info(
                "[CHAT] Ajustando tipo_chat a '%s' basado en owner_user %s (valor previo: '%s')",
                owner_tipo_chat,
                _safe_internal_log_id(getattr(owner_user, "id", None)),
                tipo_chat_normalized or "",
            )
            _set_tipo_chat(owner_tipo_chat)
        else:
            _update_tipo_flags()

        # Enforce Demo Flow for Public Origin or Missing Auth
        # If we are on the public site and don't have a valid user context, force the demo selector
        # If on public landing and no explicit owner (or leaked owner context from cookie that we stripped),
        # force tenant hint to generic so demo flow triggers.
        if is_public_landing and not owner_user and not demo_session_activa:
             # Default to municipality demo logic if no specific context
             # This effectively overrides any 'junin' slug that might have leaked in query params
             # unless an entity token validated it.
             pass

        tenant_slug_hint = (
            request.args.get("tenant_slug")
            or request.args.get("tenant")
            or ""
        ).strip().lower()

        # If on public landing, force 'municipio' generic flow if specific tenant access is attempted without token
        if is_public_landing and tenant_slug_hint not in ("municipio", "pyme") and not request.args.get("entityToken"):
             current_app.logger.warning(
                 "Public landing access to specific tenant without entityToken; "
                 "forcing demo flow tenant_hint_present=%s",
                 bool(tenant_slug_hint),
             )
             tenant_slug_hint = "municipio"

        force_demo_selector_flow = (
            not actor_principal
            and tenant_slug_hint in {"municipio", "pyme"}
            and not _owner_context_is_trusted(owner_user, owner_resolution_source)
            and not demo_session_activa
            and not suppress_legacy_demo_selector
        )

        should_show_public_demo_selector = (
            is_public_landing
            and is_anonymous
            and not _owner_context_is_trusted(owner_user, owner_resolution_source)
            and not demo_session_activa
            and not suppress_legacy_demo_selector
            and (is_init_request or message_count_this_session == 0)
        )

        if regular_tenant is None and is_municipal_request and not demo_request_active and not force_demo_selector_flow and isinstance(contexto_chat, dict):
            demo_keys_to_clear = (
                "demo_session",
                "demo_owner_user_id",
                "demo_rubro_id",
                "demo_rubro_clave",
                "demo_tipo_chat",
                "demo_key",
                "demo_prompt_context",
                "demo_display_name",
                "demo_description",
                "demo_welcome_message",
                "demo_resources",
                "demo_faq_preview",
                "demo_quick_actions",
                "demo_capabilities",
                "demo_keywords",
                "demo_intro_sent",
            )
            cleared_demo_state = False
            for key in demo_keys_to_clear:
                if key in contexto_chat:
                    contexto_chat.pop(key, None)
                    cleared_demo_state = True
            if cleared_demo_state and chat_context_obj:
                flag_modified(chat_context_obj, "context_data")
                _sync_demo_session_flag()

        if (
            owner_user
            and isinstance(contexto_chat, dict)
            and _owner_context_is_trusted(owner_user, owner_resolution_source)
        ):
            contexto_chat["resolved_owner_user_id"] = owner_user.id
            contexto_chat["resolved_owner_tipo_chat"] = (
                demo_tipo_chat_override
                or getattr(owner_user, "tipo_chat", None)
                or tipo_chat
                or ""
            ).strip().lower() or None
            contexto_chat["resolved_owner_resolution_source"] = owner_resolution_source
            if chat_context_obj:
                flag_modified(chat_context_obj, "context_data")

        is_demo_selection_event = False
        demo_options: Optional[List[Dict[str, Optional[str]]]] = None

        token_from_request = obtener_token()
        demo_match_from_token = demo_rubro_for_token(token_from_request)
        demo_payload_from_token: Optional[Dict[str, object]] = None

        if not owner_user and demo_match_from_token:
            demo_payload_from_token = demo_match_from_token.to_internal_dict()

            owner_candidate = None
            if demo_match_from_token.owner_user_id:
                owner_candidate = User.query.get(demo_match_from_token.owner_user_id)

            rubro_candidate = None
            if demo_match_from_token.rubro_id:
                rubro_candidate = Rubro.query.get(demo_match_from_token.rubro_id)

            if not rubro_candidate and owner_candidate:
                rubro_candidate = getattr(owner_candidate, "rubro", None)

            if owner_candidate:
                owner_user = owner_candidate
                owner_del_bot = owner_candidate

            if rubro_candidate:
                rubro_obj_global = rubro_candidate
                rubro_para_log = (
                    getattr(rubro_candidate, "nombre", None)
                    or getattr(rubro_candidate, "clave", None)
                    or rubro_para_log
                )
                rubro_id = rubro_candidate.id
                if getattr(rubro_candidate, "clave", None):
                    rubro_clave = rubro_candidate.clave

            if demo_match_from_token.tipo_chat:
                _set_tipo_chat(demo_match_from_token.tipo_chat)

            if demo_payload_from_token:
                changed = _activate_demo_session(
                    contexto_chat,
                    demo_payload_from_token,
                    owner_user=owner_candidate,
                    rubro_obj=rubro_candidate,
                    reset_counter=False,
                )
                if changed and chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
            _sync_demo_session_flag()

        owner_user_rubro_id = getattr(owner_user, "rubro_id", None)

        if rubro_id:
            rubro_obj_global = Rubro.query.get(rubro_id)
            if rubro_obj_global:
                rubro_para_log = rubro_obj_global.nombre or rubro_obj_global.clave
                if owner_user and owner_user_rubro_id == rubro_obj_global.id:
                    owner_del_bot = owner_user
                else:
                    owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, empresa_id=None).first()
                    if not owner_del_bot:
                        owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, rol='admin').first()
        elif rubro_clave:
            rubro_obj_global = Rubro.query.filter(func.lower(Rubro.clave) == func.lower(rubro_clave)).first()
            if rubro_obj_global:
                rubro_para_log = rubro_obj_global.nombre or rubro_obj_global.clave
                if owner_user and owner_user_rubro_id == rubro_obj_global.id:
                    owner_del_bot = owner_user
                else:
                    owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, empresa_id=None).first()
                    if not owner_del_bot:
                        owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, rol='admin').first()
        elif actor_principal and actor_principal.rubro_id:
            rubro_obj_global = Rubro.query.get(actor_principal.rubro_id)
            if rubro_obj_global:
                rubro_para_log = rubro_obj_global.nombre or rubro_obj_global.clave
            if actor_principal.empresa_id is None:
                owner_del_bot = actor_principal
            else:
                if rubro_obj_global:
                    owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, empresa_id=None).first()
                    if not owner_del_bot:
                        owner_del_bot = User.query.filter_by(rubro_id=rubro_obj_global.id, rol='admin').first()

        if not owner_del_bot and owner_user:
            owner_del_bot = owner_user
            if not rubro_obj_global:
                rubro_obj_global = getattr(owner_user, "rubro", None)
                if rubro_obj_global:
                    rubro_para_log = rubro_para_log or getattr(rubro_obj_global, "nombre", None) or getattr(rubro_obj_global, "clave", None)
                    if not rubro_id:
                        rubro_id = rubro_obj_global.id
                    if not rubro_clave and getattr(rubro_obj_global, "clave", None):
                        rubro_clave = rubro_obj_global.clave

        # Recuperar el owner de una demo previamente seleccionada si no vino en la request
        if (
            (not is_municipal_request or force_demo_selector_flow)
            and not owner_del_bot
            and isinstance(contexto_chat, dict)
            and contexto_chat.get("demo_owner_user_id")
        ):
            owner_del_bot = User.query.get(contexto_chat["demo_owner_user_id"])
            if owner_del_bot:
                if not rubro_obj_global:
                    rubro_id_saved = contexto_chat.get("demo_rubro_id")
                    if rubro_id_saved:
                        rubro_obj_global = Rubro.query.get(rubro_id_saved)
                        if rubro_obj_global:
                            rubro_para_log = getattr(rubro_obj_global, "nombre", None) or getattr(rubro_obj_global, "clave", None)
                            rubro_id = rubro_obj_global.id
                            if getattr(rubro_obj_global, "clave", None):
                                rubro_clave = rubro_obj_global.clave
                    if not rubro_obj_global and contexto_chat.get("demo_rubro_clave"):
                        rubro_clave = contexto_chat.get("demo_rubro_clave")
                        rubro_obj_global = Rubro.query.filter_by(clave=rubro_clave).first()
                        if rubro_obj_global:
                            rubro_para_log = getattr(rubro_obj_global, "nombre", None) or getattr(rubro_obj_global, "clave", None)
                            if not rubro_id:
                                rubro_id = rubro_obj_global.id
                            if not rubro_clave and getattr(rubro_obj_global, "clave", None):
                                rubro_clave = rubro_obj_global.clave
                    _set_tipo_chat(contexto_chat.get("demo_tipo_chat", tipo_chat))

        if owner_del_bot and getattr(owner_del_bot, "token", None):
            demo_match = demo_rubro_for_token(owner_del_bot.token)
            if demo_match:
                demo_payload = demo_match.to_internal_dict()
                if not rubro_obj_global and demo_match.rubro_id:
                    rubro_obj_global = Rubro.query.get(demo_match.rubro_id) or rubro_obj_global
                if rubro_obj_global and not rubro_para_log:
                    rubro_para_log = getattr(rubro_obj_global, "nombre", None) or getattr(rubro_obj_global, "clave", None)
                rubro_id = getattr(rubro_obj_global, "id", rubro_id)
                if demo_payload.get("rubro_clave") and not rubro_clave:
                    rubro_clave = demo_payload.get("rubro_clave")
                if demo_payload.get("tipo_chat"):
                    _set_tipo_chat(demo_payload.get("tipo_chat"))
                changed = _activate_demo_session(
                    contexto_chat,
                    demo_payload,
                    owner_user=owner_del_bot,
                    rubro_obj=rubro_obj_global,
                    reset_counter=False,
                )
                if changed and chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
                _sync_demo_session_flag()

        if not is_municipal_request or force_demo_selector_flow or should_show_public_demo_selector:
            demo_key = _extract_demo_key(action_id)
            if not demo_key and isinstance(original_user_payload, dict):
                demo_key = _extract_demo_key(original_user_payload.get("action") or original_user_payload.get("action_id"))

            segment_key = _extract_demo_segment(action_id)
            if not segment_key and isinstance(original_user_payload, dict):
                segment_key = _extract_demo_segment(original_user_payload.get("action") or original_user_payload.get("action_id"))
            if not segment_key and isinstance(original_user_payload, str):
                segment_key = _extract_demo_segment(original_user_payload)

            if segment_key:
                demo_options = demo_options or _load_demo_rubros()
                if segment_key == "all":
                    selector_payload = _build_demo_selector_payload(demo_options)
                else:
                    selector_payload = _build_demo_selector_payload(demo_options, segment_filter=segment_key)
                _emit_socket_payload(selector_payload)
                return jsonify(selector_payload), 200

            if not demo_key and isinstance(original_user_payload, str):
                user_text = original_user_payload.strip().lower()
                if user_text:
                    demo_options = _load_demo_rubros()
                    for opcion in demo_options:
                        candidatos = {
                            opcion["key"],
                            opcion["label"].strip().lower(),
                            (opcion.get("rubro_clave") or "").strip().lower(),
                        }
                        if user_text in candidatos:
                            demo_key = opcion["key"]
                            break

            if demo_key:
                demo_options = demo_options or _load_demo_rubros()
                selected_demo = next((opt for opt in demo_options if opt["key"] == demo_key), None)
                if not selected_demo:
                    selector_payload = _build_demo_selector_payload(demo_options)
                    selector_payload["message_body"] = (
                        "No pude reconocer esa demo. Elegí una de las opciones disponibles para continuar."
                    )
                    _emit_socket_payload(selector_payload)
                    return jsonify(selector_payload), 200

                owner_del_bot = User.query.get(selected_demo["owner_user_id"])
                rubro_obj_global = Rubro.query.get(selected_demo["rubro_id"]) if selected_demo.get("rubro_id") else None
                if owner_del_bot and not rubro_obj_global:
                    rubro_obj_global = owner_del_bot.rubro

                if not owner_del_bot or not rubro_obj_global:
                    current_app.logger.error(
                        "[demo] La demo seleccionada no cuenta con usuario o rubro "
                        "configurado demo_key_present=%s",
                        bool(demo_key),
                    )
                    demo_options = demo_options or _load_demo_rubros()
                    selector_payload = _build_demo_selector_payload(demo_options)
                    selector_payload["message_body"] = (
                        "La demo seleccionada no está disponible en este momento. Elegí otra opción para continuar."
                    )
                    _emit_socket_payload(selector_payload)
                    return jsonify(selector_payload), 200

                rubro_para_log = selected_demo["label"]
                _set_tipo_chat(selected_demo.get("tipo_chat"))
                rubro_id = getattr(rubro_obj_global, "id", rubro_id)
                if getattr(rubro_obj_global, "clave", None):
                    rubro_clave = rubro_obj_global.clave

                changed = _activate_demo_session(
                    contexto_chat,
                    selected_demo,
                    owner_user=owner_del_bot,
                    rubro_obj=rubro_obj_global,
                    reset_counter=True,
                )
                if changed and chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
                _sync_demo_session_flag()

                pregunta = "__INIT__"
                original_user_payload = "__INIT__"
                action_id = None
                is_demo_selection_event = True

            if not owner_del_bot or should_show_public_demo_selector:
                demo_options = demo_options or _load_demo_rubros()
                if demo_options:
                    contexto_chat["demo_session"] = True
                    contexto_chat.pop("demo_owner_user_id", None)
                    contexto_chat.pop("demo_rubro_id", None)
                    contexto_chat.pop("demo_tipo_chat", None)
                    contexto_chat.pop("demo_key", None)
                    contexto_chat.pop("demo_prompt_context", None)
                    contexto_chat.pop("demo_display_name", None)
                    contexto_chat.pop("demo_description", None)
                    contexto_chat.pop("demo_welcome_message", None)
                    contexto_chat.pop("demo_resources", None)
                    contexto_chat.pop("demo_faq_preview", None)
                    contexto_chat.pop("demo_quick_actions", None)
                    contexto_chat.pop("demo_capabilities", None)
                    contexto_chat.pop("demo_keywords", None)
                    contexto_chat.pop("demo_metadata", None)
                    contexto_chat.pop("demo_intro_sent", None)
                    flag_modified(chat_context_obj, "context_data")
                    _sync_demo_session_flag()
                    selector_payload = _build_demo_selector_payload(demo_options)
                    try:
                        commit_with_retry(db.session)
                    except Exception as e_commit:
                        db.session.rollback()
                        current_app.logger.error(
                            "Error guardando la selección de demo error_type=%s "
                            "session_metadata=%s",
                            type(e_commit).__name__,
                            _safe_value_log_metadata(chat_session_id_header),
                        )
                    _emit_socket_payload(selector_payload)
                    return jsonify(selector_payload), 200

        # Demo lead capture flow (prospect intake)
        if isinstance(contexto_chat, dict):
            lead_state = str(contexto_chat.get("demo_lead_capture_state") or "").strip().lower()
            lead_text = _extract_text_value(original_user_payload)
            lead_chat_session_id = _normalize_chat_session_id(request.headers.get("X-Chat-Session-Id"))
            rubro_demo_label = str(
                contexto_chat.get("demo_display_name")
                or rubro_para_log
                or (getattr(rubro_obj_global, "nombre", None) if rubro_obj_global else "Demo Chatboc")
            )

            if action_id == DEMO_LEAD_ACTION_ID and not lead_state:
                contexto_chat["demo_lead_capture_state"] = "waiting_name"
                if chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
                payload = _build_demo_lead_prompt(
                    "¡Excelente! Para que un asesor te contacte y arme una demo personalizada, ¿cuál es tu nombre?",
                    pedir_info="nombre",
                )
                try:
                    commit_with_retry(db.session)
                except Exception as e_commit:
                    db.session.rollback()
                    current_app.logger.error(
                        "Error guardando estado de captura de lead demo error_type=%s",
                        type(e_commit).__name__,
                    )
                _emit_socket_payload(payload)
                return jsonify(payload), 200

            if lead_state == "waiting_name" and lead_text:
                contexto_chat["demo_lead_nombre"] = lead_text[:150]
                contexto_chat["demo_lead_capture_state"] = "waiting_phone"
                if chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
                payload = _build_demo_lead_prompt(
                    "¡Gracias! Ahora pasame tu teléfono con código de área (ej: +549...)",
                    pedir_info="telefono",
                )
                try:
                    commit_with_retry(db.session)
                except Exception as e_commit:
                    db.session.rollback()
                    current_app.logger.error(
                        "Error guardando estado de captura de lead demo error_type=%s",
                        type(e_commit).__name__,
                    )
                _emit_socket_payload(payload)
                return jsonify(payload), 200

            if lead_state == "waiting_phone" and lead_text:
                telefono_ok = validar_telefono(lead_text)
                if not telefono_ok:
                    payload = _build_demo_lead_prompt(
                        "Ese teléfono no parece válido. ¿Podés reenviarlo incluyendo código de área?",
                        pedir_info="telefono",
                    )
                    _emit_socket_payload(payload)
                    return jsonify(payload), 200
                contexto_chat["demo_lead_telefono"] = formatear_telefono_e164(lead_text)
                contexto_chat["demo_lead_capture_state"] = "waiting_email"
                if chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")
                payload = _build_demo_lead_prompt(
                    "Perfecto. ¿Cuál es tu email para enviarte propuesta, catálogo y seguimiento?",
                    pedir_info="email",
                )
                try:
                    commit_with_retry(db.session)
                except Exception as e_commit:
                    db.session.rollback()
                    current_app.logger.error(
                        "Error guardando estado de captura de lead demo error_type=%s",
                        type(e_commit).__name__,
                    )
                _emit_socket_payload(payload)
                return jsonify(payload), 200

            if lead_state == "waiting_email" and lead_text:
                if not validar_email(lead_text):
                    payload = _build_demo_lead_prompt(
                        "Ese email no parece válido. ¿Podés escribirlo nuevamente?",
                        pedir_info="email",
                    )
                    _emit_socket_payload(payload)
                    return jsonify(payload), 200

                lead_nombre = str(contexto_chat.get("demo_lead_nombre") or "Prospecto Demo").strip()
                lead_telefono = str(contexto_chat.get("demo_lead_telefono") or "").strip()
                lead_email = lead_text.strip().lower()

                lead_ticket = _create_demo_lead_ticket(
                    tenant=tenant_for_demo,
                    owner_user=owner_del_bot,
                    anon_id=anon_id,
                    chat_session_id=lead_chat_session_id,
                    lead_nombre=lead_nombre,
                    lead_telefono=lead_telefono,
                    lead_email=lead_email,
                    rubro_demo=rubro_demo_label,
                )
                _notify_superadmin_new_lead(
                    lead_ticket,
                    lead_nombre=lead_nombre,
                    lead_telefono=lead_telefono,
                    lead_email=lead_email,
                    rubro_demo=rubro_demo_label,
                )

                contexto_chat["demo_lead_capture_state"] = "completed"
                contexto_chat["demo_lead_ticket_id"] = lead_ticket.id
                if chat_context_obj:
                    flag_modified(chat_context_obj, "context_data")

                payload = {
                    "message_body": (
                        "¡Listo! Ya registré tus datos y un asesor te contacta a la brevedad. "
                        f"Tu código de seguimiento es #{lead_ticket.nro_ticket}."
                    ),
                    "respuesta": (
                        "¡Listo! Ya registré tus datos y un asesor te contacta a la brevedad. "
                        f"Tu código de seguimiento es #{lead_ticket.nro_ticket}."
                    ),
                    "fuente": "demo_lead_capture",
                    "message_type": "interactive_buttons",
                    "botones": [
                        {"texto": "Seguir explorando", "action": DEMO_MENU_HOME_ACTION, "action_id": DEMO_MENU_HOME_ACTION},
                        {"texto": "Ver rubros", "action": DEMO_MENU_BACK_ACTION, "action_id": DEMO_MENU_BACK_ACTION},
                    ],
                    "generar_audio": False,
                }
                try:
                    commit_with_retry(db.session)
                except Exception as e_commit:
                    db.session.rollback()
                    current_app.logger.error(
                        "Error guardando estado de captura de lead demo error_type=%s",
                        type(e_commit).__name__,
                    )
                _emit_socket_payload(payload)
                return jsonify(payload), 200

        if not owner_del_bot and rubro_obj_global:
            current_app.logger.warning(
                "Rubro encontrado sin User owner asociado rubro_id=%s has_display_name=%s",
                _safe_internal_log_id(getattr(rubro_obj_global, "id", None)),
                bool(rubro_para_log),
            )

        if rubro_obj_global:
            nombre_rubro_log = rubro_para_log or getattr(rubro_obj_global, "nombre", None) or getattr(rubro_obj_global, "clave", "N/A")
            owner_id_log = _safe_internal_log_id(getattr(owner_del_bot, "id", None))
            current_app.logger.info(
                "Usando rubro para la lógica del bot rubro_id=%s owner_id=%s "
                "has_display_name=%s",
                _safe_internal_log_id(getattr(rubro_obj_global, "id", None)),
                owner_id_log,
                bool(nombre_rubro_log),
            )
        else:
            current_app.logger.info("No se pudo determinar un rubro/owner específico para la lógica del bot. Se usará lógica genérica si aplica (ej. para rubros públicos por defecto).")
            if tipo_chat == "pyme" and not demo_session_activa and not is_anonymous:
                 return jsonify({"error": {"code": 400, "message": "rubro_required"}, "message": "No se especificó un rubro válido para la PyME."}), 400 # NEW FORMAT

        if isinstance(contexto_chat, dict) and contexto_chat.get("demo_key") and not contexto_chat.get("demo_session"):
            contexto_chat["demo_session"] = True
            _sync_demo_session_flag()
            if chat_context_obj:
                flag_modified(chat_context_obj, "context_data")

        demo_flow_active = bool(
            demo_session_activa
            or (isinstance(contexto_chat, dict) and contexto_chat.get("demo_session"))
            or (isinstance(contexto_chat, dict) and contexto_chat.get("demo_key"))
            or demo_payload_from_token
            or demo_match_from_token
        )

        if (
            not demo_flow_active
            and owner_del_bot
            and getattr(owner_del_bot, "token", None)
            and demo_rubro_for_token(owner_del_bot.token)
        ):
            demo_flow_active = True

        has_entity_token = bool(_extract_entity_token_hint())
        if owner_del_bot and _should_enforce_owner_plan_limit(
            demo_flow_active=demo_flow_active,
            is_init_request=is_init_request,
            is_public_landing=is_public_landing and regular_tenant is None,
            is_anonymous=is_anonymous,
            has_entity_token=has_entity_token,
        ):
            limite = _owner_plan_limit_for_tenant(owner_del_bot, regular_tenant)
            if limite is not None and owner_del_bot.preguntas_usadas >= limite:
                request_id = request.headers.get("X-Request-Id") or getattr(g, "request_id", None) or uuid.uuid4().hex
                g.request_id = request_id
                message = f"El bot alcanzo el limite de preguntas de su plan ({limite})."
                limit_payload = {
                    "contract_version": "shared.usage_limit.v1",
                    "ok": False,
                    "success": False,
                    "request_id": request_id,
                    "reason_code": "owner_plan_limit_reached",
                    "message": message,
                    "message_body": message,
                    "respuesta": message,
                    "trial_usage": {
                        "channel": "chat",
                        "limit": limite,
                        "used": owner_del_bot.preguntas_usadas,
                        "remaining": 0,
                    },
                    "upgrade": _build_trial_upgrade_contract("owner_plan_limit_reached"),
                    "error": {"code": 403, "message": message},
                }
                normalize_response_payload(limit_payload)
                return jsonify(limit_payload), 403

        demo_limit = current_app.config.get("DEMO_MAX_MESSAGES_PER_SESSION", 0)
        incrementar_demo = (
            demo_flow_active
            and demo_limit
            and demo_limit > 0
            and not is_demo_selection_event
            and not _is_init_payload(original_user_payload)
        )

        if incrementar_demo:
            conteo_actual = int(contexto_chat.get("demo_message_count", 0)) + 1
            contexto_chat["demo_message_count"] = conteo_actual
            flag_modified(chat_context_obj, "context_data")
            if conteo_actual > demo_limit:
                respuesta_limite = _build_demo_limit_response(demo_limit)
                try:
                    commit_with_retry(db.session)
                except Exception as e_commit:
                    db.session.rollback()
                    current_app.logger.error(
                        "Error al guardar el límite de la demo error_type=%s "
                        "session_metadata=%s",
                        type(e_commit).__name__,
                        _safe_value_log_metadata(chat_session_id_header),
                    )
                _emit_socket_payload(respuesta_limite)
                return jsonify(respuesta_limite), 403

        # The logic for file analysis has been moved to the upload endpoint.
        # The chat endpoint is only responsible for passing the attachmentInfo.
        analisis_archivo_resultado = None

        current_app.logger.info(
            "Usando Chat Session ID resuelto previamente source=%s session_metadata=%s",
            chat_session_source,
            _safe_value_log_metadata(chat_session_id_header),
        )

        # Cargar o crear el contexto de la base de datos
        if not chat_context_obj:
            chat_context_obj = ChatSessionContext.query.filter_by(chat_session_id=chat_session_id_header).first()

        if not chat_context_obj:
            current_app.logger.info(f"No se encontró ChatSessionContext. Creando uno nuevo.")
            initial_context_data = {
                "source_chat_session_id": raw_chat_session_id_header,
            } if raw_chat_session_id_header and raw_chat_session_id_header != chat_session_id_header else {}
            initial_context_data["chat_session_id"] = chat_session_id_header
            initial_context_data["chat_session_source"] = chat_session_source
            demo_session_token_for_context = _demo_session_token_from_request()
            raw_demo_session_token_for_context = demo_session_token_for_context or next(iter(_demo_session_token_candidates_from_request()), None)
            demo_session_payload_for_context = decode_demo_session_token(demo_session_token_for_context) if demo_session_token_for_context else {}
            if raw_demo_session_token_for_context:
                initial_context_data["demo_session_id"] = raw_demo_session_token_for_context
            if isinstance(demo_session_payload_for_context, dict) and demo_session_payload_for_context:
                initial_context_data["demo_session_payload"] = demo_session_payload_for_context
            chat_context_obj = ChatSessionContext(
                chat_session_id=chat_session_id_header,
                tenant_id=_idempotency_tenant_id,
                user_id=getattr(actor_principal, 'id', None), # Asociar con usuario logueado si existe
                anon_id=anon_id if not actor_principal else None, # Asociar con anon_id si no hay usuario logueado
                context_data=initial_context_data
            )
            db.session.add(chat_context_obj)
            # No hacer commit aquí todavía, se hará después de procesar el chat
        else:
            if tipo_chat_fijo == "municipio" or _idempotency_tenant_id is not None:
                _assert_municipio_session_context_scope(
                    chat_context_obj,
                    tenant_id=_idempotency_tenant_id,
                    current_user=current_user,
                    anon_id=anon_id,
                    allow_authenticated_transition=False,
                    bind_authenticated_transition=False,
                )
            current_app.logger.info(
                "ChatSessionContext cargado context_id=%s user_id=%s has_anon_id=%s",
                _safe_internal_log_id(getattr(chat_context_obj, "id", None)),
                _safe_internal_log_id(getattr(chat_context_obj, "user_id", None)),
                bool(getattr(chat_context_obj, "anon_id", None)),
            )
            if chat_context_obj.context_data is None:
                chat_context_obj.context_data = {}
            if isinstance(chat_context_obj.context_data, dict):
                chat_context_obj.context_data.setdefault("chat_session_id", chat_session_id_header)
                chat_context_obj.context_data.setdefault("chat_session_source", chat_session_source)


            # Detect if user just logged in with this session
            if actor_principal and chat_context_obj.user_id == actor_principal.id and not chat_context_obj.context_data.get("user_was_present_before", False):
                chat_context_obj.context_data["just_logged_in_flag"] = True
                current_app.logger.info(
                    "User just logged in; setting just_logged_in_flag user_id=%s "
                    "session_metadata=%s",
                    _safe_internal_log_id(getattr(actor_principal, "id", None)),
                    _safe_value_log_metadata(chat_session_id_header),
                )

            # This flag should be set to True if an authenticated user is present.
            chat_context_obj.context_data["user_was_present_before"] = bool(actor_principal)

        if chat_context_obj and chat_context_obj.context_data.get('just_logged_in_flag'):
            if contexto_chat.get("estado_conversacion") == "ESPERANDO_NOMBRE_INICIAL":
                 current_app.logger.info("User just logged in and was pending name. Clearing ESPERANDO_NOMBRE_INICIAL state.")
                 contexto_chat.pop("estado_conversacion", None)
                 flag_modified(chat_context_obj, "context_data")

        cached_response = contexto_chat.get("last_bot_response") if isinstance(contexto_chat, dict) else None
        cached_question = contexto_chat.get("last_user_message") if isinstance(contexto_chat, dict) else None
        cached_action_id = contexto_chat.get("last_user_action_id") if isinstance(contexto_chat, dict) else None
        cached_at_raw = contexto_chat.get("last_user_message_time") if isinstance(contexto_chat, dict) else None
        current_action_id = str(action_id or "").strip()
        previous_action_id = str(cached_action_id or "").strip()
        if (
            isinstance(cached_response, dict)
            and cached_question == pregunta
            and previous_action_id == current_action_id
            and isinstance(cached_at_raw, str)
        ):
            try:
                cached_at = datetime.fromisoformat(cached_at_raw)
                if datetime.utcnow() - cached_at.replace(tzinfo=None) <= timedelta(seconds=30):
                    replay_payload = deepcopy(cached_response)
                    message_body = replay_payload.get("message_body")
                    respuesta = replay_payload.get("respuesta")
                    if message_body and not respuesta:
                        replay_payload["respuesta"] = message_body
                    elif respuesta and not message_body:
                        replay_payload["message_body"] = respuesta
                    if incrementar_demo:
                        replay_payload.update(_build_demo_trial_status(demo_limit, conteo_actual))
                    normalize_response_payload(replay_payload)
                    _emit_socket_payload(replay_payload)
                    return jsonify(replay_payload), 200
            except (TypeError, ValueError):
                pass

        uploaded_file_info = None
        archivo_adjunto_id = None

        if attachment_info:
            file_id = attachment_info.get("id")
            if file_id:
                archivo_adjunto_id = file_id
                # Fetch metadata if needed, but for now just passing the ID is sufficient for logic
                uploaded_file_info = attachment_info

        demo_runtime_result = None
        if (
            demo_flow_active
            and tipo_chat == "municipio"
            and current_app.config.get("DEMO_MUNICIPIO_RUNTIME_ENABLED", True)
        ):
            try:
                registered_demo_selection = bool(
                    isinstance(contexto_chat, dict)
                    and contexto_chat.get("demo_key")
                    and contexto_chat.get("demo_owner_user_id")
                    and any(
                        option.get("key") == contexto_chat.get("demo_key")
                        and option.get("owner_user_id") == contexto_chat.get("demo_owner_user_id")
                        for option in _load_demo_rubros()
                    )
                )
                verified_demo_tenant = tenant_for_demo
                if verified_demo_tenant is None and registered_demo_selection:
                    verified_demo_tenant = _resolve_demo_tenant_for_chat(
                        str(
                            contexto_chat.get("demo_resolved_tenant_slug")
                            or contexto_chat.get("demo_key")
                            or ""
                        ),
                        str(contexto_chat.get("demo_sector") or "gobierno"),
                    )
                has_server_verified_demo_session = bool(
                    demo_session_payload or registered_demo_selection
                )
                if (
                    not has_server_verified_demo_session
                    or not is_server_demo_tenant(verified_demo_tenant)
                ):
                    verified_demo_tenant = None
                demo_runtime_result = handle_demo_municipio_message(
                    question=pregunta,
                    action_id=action_id,
                    attachment_info=uploaded_file_info or attachment_info,
                    location=location,
                    chat_db_context=chat_context_obj,
                    owner_user=owner_del_bot,
                    anon_id=anon_id,
                    chat_session_id=chat_session_id_header,
                    demo_session_payload=demo_session_payload if isinstance(demo_session_payload, dict) else {},
                    verified_demo_tenant=verified_demo_tenant,
                )
            except Exception as demo_runtime_exc:
                current_app.logger.warning(
                    "[DEMO_MUNICIPIO_RUNTIME] skipped error_type=%s session_metadata=%s",
                    type(demo_runtime_exc).__name__,
                    _safe_value_log_metadata(chat_session_id_header),
                )

        v2_widget_runtime_request = bool(
            request_payload.get("demo_mode")
            or request_payload.get("tenant_slug")
            or request.headers.get("X-Demo-Session-Id")
            or request.headers.get("X-Tenant-Slug")
            or demo_session_payload
        )
        if (
            demo_flow_active
            and demo_runtime_result is None
            and v2_widget_runtime_request
            and current_app.config.get("DEMO_WIDGET_RUNTIME_ENABLED", True)
        ):
            try:
                runtime_tenant = tenant_for_demo
                if not runtime_tenant:
                    runtime_tenant_slug = (
                        contexto_chat.get("demo_resolved_tenant_slug")
                        or contexto_chat.get("demo_rubro_clave")
                        or demo_tenant_slug
                        if isinstance(contexto_chat, dict)
                        else demo_tenant_slug
                    )
                    runtime_tenant = _resolve_demo_tenant_for_chat(
                        str(runtime_tenant_slug or ""),
                        str((contexto_chat or {}).get("demo_sector") or demo_session_payload.get("sector") or ""),
                    )
                runtime_sector = _demo_sector_from_values(
                    (contexto_chat or {}).get("demo_sector"),
                    demo_session_payload.get("sector"),
                    getattr(runtime_tenant, "vertical", None),
                    getattr(runtime_tenant, "subvertical", None),
                    getattr(runtime_tenant, "slug", None),
                    rubro_clave,
                    tipo_chat=tipo_chat,
                )
                if runtime_tenant and is_education_tenant(runtime_tenant):
                    runtime_sector = "educacion"
                    contexto_chat["education_context"] = {
                        **(contexto_chat.get("education_context") if isinstance(contexto_chat.get("education_context"), dict) else {}),
                        "is_education": True,
                        "tenant_slug": runtime_tenant.slug,
                    }
                    if tipo_chat != "pyme":
                        tipo_chat = "pyme"
                demo_runtime_result = _demo_widget_runtime_response(
                    sector=runtime_sector,
                    action_id=action_id,
                    question=pregunta,
                    contexto_chat=contexto_chat,
                    tenant=runtime_tenant,
                    owner_user=owner_del_bot,
                    anon_id=anon_id,
                    chat_session_id=chat_session_id_header,
                    chat_db_context=chat_context_obj,
                    attachment_info=uploaded_file_info or attachment_info,
                    demo_session_payload=demo_session_payload if isinstance(demo_session_payload, dict) else {},
                )
            except Exception as demo_widget_exc:
                current_app.logger.warning(
                    "[DEMO_WIDGET_RUNTIME] skipped error_type=%s session_metadata=%s",
                    type(demo_widget_exc).__name__,
                    _safe_value_log_metadata(chat_session_id_header),
                )

        # --- Core Chat Logic Execution ---
        demo_metadata_for_responder = _demo_metadata_from_context(contexto_chat) if demo_flow_active else {}
        if demo_runtime_result is not None:
            resultado = demo_runtime_result
        else:
            education_context_for_responder = (
                contexto_chat.get("education_context")
                if isinstance(contexto_chat, dict) and isinstance(contexto_chat.get("education_context"), dict)
                else None
            )
            registration_fields = request.get_json(silent=True) if request.is_json else request.form
            registration_consent = {
                key: registration_fields[key] for key in ("acepto_terminos", "acepta_marketing")
                if registration_fields and key in registration_fields
            }
            resultado = responder_chatboc(
                pregunta,
                owner_user=owner_del_bot,
                current_user=actor_principal,
                contexto_previo=contexto_previo,
                tipo_chat=tipo_chat,
                rubro_id=rubro_id,
                rubro_clave=rubro_clave,
                rubro_obj=rubro_obj_global,
                uploaded_file_info=uploaded_file_info,
                location=location,
                chat_db_context=chat_context_obj,
                chat_session_uuid=chat_session_id_header,
                channel=channel,
                action_id=action_id,
                anon_id=anon_id,
                source_is_audio_request=audio_live_payload is not None,
                idempotency_key=_idempotency_effect_key,
                tenant_id=_idempotency_tenant_id,
                demo_metadata=demo_metadata_for_responder or None,
                education_context=education_context_for_responder,
                **({"registration_consent": registration_consent} if registration_consent and tipo_chat == "pyme" else {}),
            )

        # Después de que responder_chatboc y sus sub-funciones hayan modificado chat_context_obj.context_data,
        # limpiamos el flag temporal 'just_logged_in_flag' si existe, para que no afecte a futuros mensajes.
        if chat_context_obj and chat_context_obj.context_data.get('just_logged_in_flag'):
             chat_context_obj.context_data.pop('just_logged_in_flag', None)
             flag_modified(chat_context_obj, "context_data")

        # Access metadata used by the response contract.
        es_publico = es_rubro_publico(rubro_obj_global) if rubro_obj_global else (tipo_chat == "municipio")

        if isinstance(resultado, tuple):
            # Handle error cases where responder_chatboc returns a tuple
            error_message, status_code = resultado
            return jsonify(error_message), status_code

        if (audio_live_payload is not None and isinstance(resultado, dict)
            and resultado.get('fuente') == 'audio_transcription_failed'
            and resultado.get('reason_code') == 'tdf_audio_question_too_long'):
            return _web_audio_error_response('tdf_audio_question_too_long',
                resultado['message_body'], 400)

        if not isinstance(resultado, dict):
            # Fallback for unexpected response types
            current_app.logger.error(f"Unexpected response type from responder_chatboc: {type(resultado)}")
            resultado = {"message_body": "Ocurrió un error inesperado en el servidor."}


        # Add metadata to the response
        message_body = resultado.get("message_body") if isinstance(resultado, dict) else None
        respuesta = resultado.get("respuesta") if isinstance(resultado, dict) else None
        if message_body and not respuesta:
            resultado["respuesta"] = message_body
        elif respuesta and not message_body:
            resultado["message_body"] = respuesta

        resultado["es_publico"] = es_publico
        if owner_del_bot:
            resultado["preguntas_usadas"] = owner_del_bot.preguntas_usadas
            resultado["limite_preguntas"] = _owner_plan_limit_for_tenant(owner_del_bot, regular_tenant)

        if not resultado.get("messages") and resultado.get("message_body"):
             resultado["messages"] = [{
                 "role": "assistant",
                 "content": resultado["message_body"]
             }]

        if isinstance(resultado, dict):
            _enrich_demo_response_with_metadata(resultado, demo_metadata_for_responder)

            if incrementar_demo:
                resultado.update(_build_demo_trial_status(demo_limit, conteo_actual))

            audio_url = resultado.get("audio_url")
            if audio_url and channel == "web" and "audio" not in resultado:
                resultado["audio"] = {"link": audio_url}

            resultado["ux_context"] = _build_widget_ux_context(
                owner_user=owner_del_bot or owner_user,
                resolution_source=owner_resolution_source,
                tipo_chat=tipo_chat,
                demo_session_activa=demo_session_activa,
            )

        normalize_response_payload(resultado)
        _apply_demo_chat_response_contract(
            resultado,
            chat_session_id=chat_session_id_header,
            demo_session_active=demo_session_activa,
        )
        # The demo contract can add button aliases after the first generic
        # normalization pass.  Finalize those aliases before the durable
        # response snapshot so a replay is byte-for-byte equivalent at the
        # JSON contract level to the first HTTP response.
        normalize_response_payload(resultado)

        # Si el usuario es anónimo y la acción requiere datos personales, pedir solo los faltantes.
        if is_anonymous and resultado and resultado.get("accion_backend") in ["crear_reclamo", "iniciar_reclamo"]:
            datos_estructura = resultado.get("datos_estructura") if isinstance(resultado.get("datos_estructura"), dict) else {}
            contacto = resolve_contact_snapshot(
                datos=datos_estructura,
                profile_name=(chat_context_obj.context_data or {}).get("profile_name") if chat_context_obj and isinstance(chat_context_obj.context_data, dict) else None,
                anon_id=anon_id,
            )
            faltan_contactos = missing_contact_fields(contacto)
            if faltan_contactos:
                resultado['pedir_info'] = faltan_contactos
                if not resultado.get("message_body"):
                    resultado["message_body"] = (
                        "Para continuar con tu reclamo, necesito estos datos: "
                        + ", ".join(faltan_contactos)
                        + "."
                    )

        # Guardar datos del último mensaje para evitar duplicados
        if chat_context_obj:
            chat_context_obj.context_data["last_user_message"] = pregunta
            chat_context_obj.context_data["last_user_action_id"] = str(action_id or "").strip() or None
            chat_context_obj.context_data["last_user_message_time"] = datetime.utcnow().isoformat()
            chat_context_obj.context_data["last_bot_response"] = resultado
            flag_modified(chat_context_obj, "context_data")

        # Persistencia BE-01 conversation core (compatibilidad temporal con chat_session_id)
        try:
            tenant_for_conversation = (
                _idempotency_tenant_id
                or getattr(chat_context_obj, "tenant_id", None)
                or getattr(owner_del_bot, "tenant_id", None)
                or getattr(actor_principal, "tenant_id", None)
            )
            _persist_core_conversation_messages(
                tenant_id=tenant_for_conversation,
                chat_session_id=chat_session_id_header,
                anon_id=anon_id,
                actor_user=actor_principal,
                user_message=pregunta,
                bot_payload=resultado if isinstance(resultado, dict) else {},
            )
            if tenant_for_conversation:
                tenant_for_crm = TenantProfile.query.get(tenant_for_conversation)
                if tenant_for_crm:
                    context_data = chat_context_obj.context_data if chat_context_obj and isinstance(chat_context_obj.context_data, dict) else {}
                    contact = resolve_or_create_contact(
                        tenant_for_crm,
                        phone=(
                            context_data.get("telefono_usuario")
                            or context_data.get("telefono")
                            or context_data.get("phone")
                        ),
                        email=(
                            context_data.get("email")
                            or context_data.get("email_usuario")
                            or context_data.get("correo")
                        ),
                        external_id=anon_id or chat_session_id_header,
                        name=(
                            context_data.get("profile_name")
                            or context_data.get("nombre")
                            or context_data.get("nombre_usuario")
                        ),
                        legacy_user=actor_principal,
                        contact_type="neighbor" if tipo_chat == "municipio" else ("lead" if demo_session_activa else "customer"),
                        source="web_widget",
                    )
                    record_contact_interaction(
                        tenant=tenant_for_crm,
                        contact=contact,
                        message_body=pregunta,
                        channel="widget",
                        direction="inbound",
                        source="web_widget",
                        metadata={
                            "event_type": "widget_inbound",
                            "chat_session_id": chat_session_id_header,
                            "anon_id": anon_id,
                            "action_id": action_id,
                            "owner_user_id": getattr(owner_del_bot, "id", None),
                            "actor_user_id": getattr(actor_principal, "id", None),
                            "demo_session": bool(demo_session_activa),
                            "bot_fuente": resultado.get("fuente") if isinstance(resultado, dict) else None,
                        },
                        emit=True,
                    )
        except Exception as conversation_err:
            current_app.logger.warning(
                "[BE01/CRM] conversation persistence skipped error_type=%s "
                "session_metadata=%s",
                type(conversation_err).__name__,
                _safe_value_log_metadata(chat_session_id_header),
            )

        # This commit is for User.preguntas_usadas and ChatSessionContext primarily
        try:
            if _idempotency_receipt_id is not None:
                from services.municipio_chat_idempotency import complete_receipt

                response_snapshot = json.loads(current_app.json.dumps(resultado))
                complete_receipt(
                    _idempotency_receipt_id,
                    response_json=response_snapshot,
                    response_status=200,
                    response_request_id=(
                        resultado.get("request_id")
                        if isinstance(resultado, dict)
                        else None
                    ),
                    commit=False,
                )
            commit_with_retry(db.session)
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(
                "Error during final commit error_type=%s",
                type(e).__name__,
            )
            return jsonify({"error": {"code": 500, "message": "Error interno del servidor al guardar la sesión."}}), 500 # NEW FORMAT

        # Emit the result via Socket.IO if the channel is web
        if channel == "web" and chat_session_id_header:
            normalize_response_payload(resultado)

            socketio.emit('message', resultado, room=chat_session_id_header)
            current_app.logger.debug(
                "Emitting socket message metadata=%s",
                _safe_chat_log_metadata(
                    session_id=chat_session_id_header,
                    payload=resultado,
                ),
            )
            current_app.logger.info(
                "Emitted socket event 'message' session_metadata=%s",
                _safe_value_log_metadata(chat_session_id_header),
            )

        current_app.logger.debug(
            "Returning HTTP response payload_metadata=%s",
            _safe_payload_log_metadata(resultado),
        )
        response = jsonify(resultado)
        if isinstance(resultado, dict) and resultado.get("request_id"):
            response.headers["X-Request-Id"] = str(resultado["request_id"])
        return response, 200

    except Exception as e:
        db.session.rollback()
        actor_for_log = locals().get("actor_principal")
        owner_for_log = locals().get("owner_del_bot")
        viewer_for_log = locals().get("viewer_obj")
        error_metadata = _safe_chat_log_metadata(
            question=locals().get("pregunta"),
            attachment_info=(
                locals().get("uploaded_file_info")
                if locals().get("uploaded_file_info") is not None
                else locals().get("attachment_info")
            ),
            location=locals().get("location"),
            payload=locals().get("resultado"),
            session_id=(
                locals().get("session_chat_id")
                if locals().get("session_chat_id") is not None
                else locals().get("chat_session_id_header")
            ),
            anon_id=locals().get("anon_id"),
            error=e,
            internal_ids={
                "rubro_id": locals().get("rubro_id"),
                "user_id": getattr(actor_for_log, "id", None),
                "owner_user_id": getattr(owner_for_log, "id", None),
                "viewer_user_id": getattr(viewer_for_log, "id", None),
                "attachment_id": locals().get("archivo_adjunto_id"),
            },
        )
        current_app.logger.error(
            "Error crítico en _procesar_chat metadata=%s",
            error_metadata,
        )
        public_or_demo = bool(
            locals().get("demo_request_active")
            or locals().get("demo_session_activa")
            or _is_public_landing_request()
        )
        if public_or_demo:
            request_id = (
                request.headers.get("X-Request-Id")
                or getattr(g, "request_id", None)
                or uuid.uuid4().hex
            )
            g.request_id = request_id
            message = "La conversacion sigue disponible en modo normal. Reintenta el mensaje o elegi una accion del demo."
            fallback = {
                "contract_version": "chat.runtime_fallback.v1",
                "respuesta_usuario": message,
                "message_body": message,
                "respuesta": message,
                "fuente": "chat_runtime_fallback",
                "retryable": True,
                "request_id": request_id,
                "actions": [],
                "ticket": None,
                "error": {
                    "code": 200,
                    "message": "chat_runtime_degraded",
                    "reason_code": "chat_runtime_degraded",
                },
                "botones": [
                    {"texto": "Crear ticket", "action": "crear_ticket", "action_id": "crear_ticket"},
                    {"texto": "Consultar estado", "action": "consultar_estado", "action_id": "consultar_estado"},
                    {"texto": "Hablar con una persona", "action": "derivar_humano", "action_id": "derivar_humano"},
                ],
            }
            response = jsonify(fallback)
            response.status_code = 200
            response.headers["X-Request-Id"] = request_id
            return response
        return jsonify({"error": {"code": 500, "message": "Error interno del servidor."}}), 500 # NEW FORMAT

@chat_bp.route("/ask", methods=["POST", "OPTIONS"])
@chat_bp.route("/api/ask", methods=["POST", "OPTIONS"])
@anon_o_token_requerido
def ask(current_user=None, anon_id=None, owner_user=None):
    user = owner_user or current_user
    response = _procesar_chat(current_user=current_user, owner_user=user, anon_id=anon_id)
    return _log_widget_request(response, user)

@chat_bp.route("/ask/pyme", methods=["POST", "OPTIONS"])
@chat_bp.route("/api/ask/pyme", methods=["POST", "OPTIONS"])
@anon_o_token_requerido
def ask_pyme(current_user=None, anon_id=None, owner_user=None):
    user = owner_user or current_user

    # Fix: Frontend sends /ask/pyme even for municipalities (tenant-forced).
    # Redirect to municipio logic if the owner is a municipality.
    tipo_chat_efectivo = "pyme"
    if user and getattr(user, 'tipo_chat', None) == 'municipio':
        current_app.logger.info(f"Redirecting /ask/pyme request to municipio logic for user {user.id}")
        tipo_chat_efectivo = "municipio"

    response = _procesar_chat(tipo_chat_efectivo, current_user=current_user, owner_user=user, anon_id=anon_id)
    return _log_widget_request(response, user)

@chat_bp.route("/ask/municipio", methods=["POST", "OPTIONS"])
@chat_bp.route("/api/ask/municipio", methods=["POST", "OPTIONS"])
@anon_o_token_requerido
def ask_municipio(current_user=None, anon_id=None, owner_user=None):
    user = owner_user or current_user
    response = _municipio_chat_with_idempotency(
        current_user=current_user,
        owner_user=user,
        anon_id=anon_id,
    )
    return _log_widget_request(response, user)


@chat_bp.route("/profile-name", methods=["POST", "OPTIONS"])
def set_profile_name():
    """Store the visitor's profile name in cookies and session context."""
    if request.method == "OPTIONS":
        return jsonify({}), 200

    data = request.get_json(silent=True) or {}
    profile_name = data.get("nombre_usuario") or data.get("profile_name")
    if not profile_name:
        return jsonify({"error": {"code": 400, "message": "'nombre_usuario' requerido"}}), 400 # NEW FORMAT

    resp = jsonify({"profile_name": profile_name})
    resp.set_cookie(
        "nombre_usuario",
        profile_name,
        max_age=60 * 60 * 24 * 30,
        samesite=current_app.config.get("SESSION_COOKIE_SAMESITE", "None"),
        secure=current_app.config.get("SESSION_COOKIE_SECURE", True),
    )

    raw_chat_session_id = request.headers.get("X-Chat-Session-Id")
    chat_session_id = _normalize_chat_session_id(raw_chat_session_id) if raw_chat_session_id else None
    if chat_session_id:
        from services.tenant_resolver import tenant_by_exact_widget_token
        from services.municipio_chat_idempotency import IdempotencyScopeConflict
        entity = obtener_entity_token() or obtener_token()
        if _is_jwt_token(entity):
            tenant = auth_tenant_for_user(widget_owner_from_token(entity))
        else:
            tenant = tenant_by_exact_widget_token(entity) if entity else None
        anon_id = get_or_create_anon_id()
        chat_context_obj = ChatSessionContext.query.filter_by(chat_session_id=chat_session_id).first()
        if not chat_context_obj:
            chat_context_obj = ChatSessionContext(
                chat_session_id=chat_session_id,
                tenant_id=tenant.id if tenant else None,
                anon_id=anon_id if tenant else None,
                context_data={
                    "source_chat_session_id": raw_chat_session_id,
                } if raw_chat_session_id and raw_chat_session_id != chat_session_id else {},
            )
            db.session.add(chat_context_obj)
        elif chat_context_obj.tenant_id or chat_context_obj.anon_id or chat_context_obj.user_id:
            if chat_context_obj.tenant_id and (not tenant or tenant.id != chat_context_obj.tenant_id):
                return jsonify({"error": "La sesión no corresponde a esta organización."}), 409
            try:
                _assert_municipio_session_context_scope(
                    chat_context_obj, tenant_id=chat_context_obj.tenant_id,
                    current_user=getattr(g, "viewer", None), anon_id=anon_id,
                    allow_authenticated_transition=False, bind_authenticated_transition=False,
                )
            except IdempotencyScopeConflict as exc:
                return jsonify({"error": str(exc)}), 409
        if chat_context_obj.context_data is None:
            chat_context_obj.context_data = {}
        chat_context_obj.context_data["profile_name"] = profile_name
        flag_modified(chat_context_obj, "context_data")
        commit_with_retry(db.session)
        if tenant:
            resp.headers["X-Anon-Id"] = anon_id
            _set_anon_cookie(resp, anon_id)

    return resp, 200

@chat_bp.route("/widget/attention", methods=["GET"])
def widget_attention():
    opciones = current_app.config.get("ATTENTION_BUBBLE_CHOICES")
    default_choices = (
        "¡Hola! ¿Necesitas ayuda?",
        "¿Te ayudo a encontrar algo?",
        "¿Querés que te guíe?",
    )

    if opciones:
        mensaje = random.choice(opciones)
    else:
        texto_unico = current_app.config.get("ATTENTION_BUBBLE_TEXT")
        if texto_unico:
            mensaje = texto_unico
        else:
            mensaje = random.choice(default_choices)
    return jsonify({"mensaje": mensaje})


@chat_bp.route("/widget/config", methods=["GET"])
def widget_config():
    token = obtener_token()
    if not token:
        return jsonify({"error": {"code": 400, "message": "Token requerido"}}), 400 # NEW FORMAT

    user = widget_owner_from_token(token) or user_from_token(token)
    if not user:
        user = User.query.filter_by(token=token).first()
    if not user:
        return jsonify({"error": {"code": 404, "message": "Token inválido"}}), 404 # NEW FORMAT

    tenant = auth_tenant_for_user(user)
    config = {
        "nombre_empresa": (tenant.nombre if tenant else user.nombre_empresa) or "",
        "logo_url": user.logo_url or "",
        "color_primario": user.color_primario or "#000000",
        "color_secundario": user.color_secundario or "#FFFFFF",
        "badge_tipo": user.badge_tipo or "",
        "widget_icon_url": user.widget_icon_url or "",
        "widget_animation": user.widget_animation or "",
    }

    return jsonify(config)

def _live_chat_schedule_public_response(status: dict, realtime_config: Optional[dict] = None):
    status.setdefault("contract_version", "live_chat.schedule.v1")
    status.setdefault("enabled", False)
    status.setdefault("available", False)
    transport = status.get("transport") if isinstance(status.get("transport"), dict) else None
    if transport is None:
        transport = build_live_chat_transport(status, config_override=realtime_config)
        status["transport"] = transport
    socket_enabled = bool(transport.get("socket_enabled"))
    fallback_mode = transport.get("fallback_mode") or "http_chat"
    status["socket_transport_hint"] = "socket_io_enabled" if socket_enabled else "disabled"
    status["socket_transports"] = list(transport.get("transports") or [])
    status["socket_fallback_enabled"] = bool(socket_enabled and transport.get("http_fallback_enabled"))
    status["socket_enabled"] = socket_enabled
    status["socket_url"] = transport.get("socket_url")
    status["socket_path"] = transport.get("socket_path")
    status["realtime"] = socket_enabled
    status["fallback_mode"] = fallback_mode
    response = jsonify(status)
    origin = request.headers.get("Origin")
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type,Authorization,X-Tenant-Slug,X-Widget-Token,"
            "X-Chat-Session-Id,X-Demo-Session-Id,X-Anon-Id,Anon-Id,Idempotency-Key"
        )
        response.headers["Access-Control-Allow-Methods"] = "GET,OPTIONS"
        response.headers["Access-Control-Expose-Headers"] = "X-Request-Id"
    response.headers.setdefault("X-Request-Id", uuid.uuid4().hex)
    return response


@chat_bp.route("/live-chat/schedule", methods=["GET", "OPTIONS"])
@chat_bp.route("/api/live-chat/schedule", methods=["GET", "OPTIONS"])
def live_chat_schedule():
    if request.method == "OPTIONS":
        return _live_chat_schedule_public_response({"ok": True})

    tenant_slug = str(request.args.get("tenant_slug") or request.args.get("tenant") or "").strip().lower()
    try:
        if tenant_slug:
            tenant = TenantProfile.query.filter_by(slug=tenant_slug).first()
            if tenant and isinstance(tenant.configuracion, dict):
                schedule_cfg = tenant.configuracion.get("live_chat_schedule")
                if isinstance(schedule_cfg, dict):
                    status = build_live_chat_status(schedule_override=schedule_cfg)
                    status["tenant_slug"] = tenant.slug
                    status["source"] = "tenant_config"
                    return _live_chat_schedule_public_response(status, tenant.configuracion)
    except Exception as exc:
        current_app.logger.warning(
            "[live_chat_schedule] tenant lookup failed tenant_hint_present=%s error_type=%s",
            bool(tenant_slug),
            type(exc).__name__,
        )

    status = build_live_chat_status()
    status["source"] = "global_config"
    return _live_chat_schedule_public_response(status)

@chat_bp.route("/config/google-maps-key", methods=["GET"])
def google_maps_key():
    return jsonify(get_map_config())


@chat_bp.route("/api/map/config", methods=["GET", "OPTIONS"])
@chat_bp.route("/map/config", methods=["GET", "OPTIONS"])
def public_map_config():
    if request.method == "OPTIONS":
        return "", 204

    payload = dict(get_map_config() or {})
    payload.setdefault("contract_version", "public.map_config.v1")
    response = jsonify(payload)
    response.headers.setdefault("Cache-Control", "public, max-age=300")
    return response
