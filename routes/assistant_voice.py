"""How the assistant of one organization speaks, for its own team."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from extensions import db, limiter
from routes.admin_market import own_tenant_only
from services.assistant_voice import VoiceSettingsError, apply_voice, read_voice_payload, try_voice, voice_payload
from utils.auth_helpers import token_requerido
from utils.permissions import require_role
from utils.roles import ROLE_SUPERADMIN, ROLE_TENANT_ADMIN, canonical_role
from utils.tenant import require_tenant

assistant_voice_bp = Blueprint("assistant_voice_bp", __name__)


def _private(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    # The notes may describe how the team works: they stay in the session that asked.
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Authorization"
    return response


def _refused(exc: VoiceSettingsError):
    return _private({"error": str(exc), "reason_code": "invalid_voice_settings"}, 400)


@assistant_voice_bp.get("/assistant")
@token_requerido
@require_role("admin", "empleado", "super_admin")
@require_tenant
@own_tenant_only
def read_voice(user, slug):
    return _private(voice_payload(g.tenant_profile, can_edit=canonical_role(user.rol) in {ROLE_TENANT_ADMIN, ROLE_SUPERADMIN}))


@assistant_voice_bp.put("/assistant")
@token_requerido
@require_role("admin", "super_admin")
@require_tenant
@own_tenant_only
def save_voice(user, slug):
    tenant = g.tenant_profile
    try:
        settings = read_voice_payload(request.get_json(silent=True))
    except VoiceSettingsError as exc:
        return _refused(exc)
    current = voice_payload(tenant, can_edit=True)
    if current["name_fixed"]:
        settings["name"] = current["settings"]["name"]
    tenant.configuracion = apply_voice(tenant.configuracion, settings)
    db.session.commit()
    return _private(voice_payload(tenant, can_edit=True))


@assistant_voice_bp.post("/assistant/try")
@limiter.limit("12 per minute")
@token_requerido
@require_role("admin", "super_admin")
@require_tenant
@own_tenant_only
def try_assistant(user, slug):
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    try:
        return _private(try_voice(g.tenant_profile, read_voice_payload(body.get("settings") or {}), body.get("question")))
    except VoiceSettingsError as exc:
        return _refused(exc)
