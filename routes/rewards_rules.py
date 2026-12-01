from __future__ import annotations

from flask import Blueprint, jsonify, request, g
from flask_cors import cross_origin
from cutover_writer_fence import cutover_writer_view

from config import ALLOWED_ORIGINS
from database import db
from models import TenantProfile, User
from services.tenant_resolver import TenantResolutionError, resolve_tenant_and_user
from utils.auth_helpers import token_requerido

_CORS_ALLOWED_HEADERS = [
    "Content-Type",
    "Authorization",
    "X-Chatboc-Token",
    "X-Entity-Token",
    "X-Chat-Session-Id",
    "X-Anon-Id",
    "Anon-Id",
    "Cache-Control",
    "token",
    "X-Tenant",
    "X-Tenant-Id",
    "X-Widget-Token",
    "X-Whatsapp-Dst",
]


def _cors_kwargs(methods: list[str]) -> dict:
    return {
        "origins": ALLOWED_ORIGINS,
        "supports_credentials": True,
        "allow_headers": _CORS_ALLOWED_HEADERS,
        "methods": methods,
    }


rewards_rules_bp = Blueprint("rewards_rules_bp", __name__, url_prefix="/api/rewards")


def _is_tenant_admin(user: User, tenant: TenantProfile) -> bool:
    if user.rol == "admin":
        return True
    if user.id in {getattr(tenant, "municipio_id", None), getattr(tenant, "pyme_id", None)}:
        return True
    # Superadmins and delegated organization admins manage it like the rest of the panel.
    from utils.roles import is_authorized_superadmin_user
    from utils.tenant_admin_access import can_manage_tenant_control_plane
    try:
        return bool(is_authorized_superadmin_user(user) or can_manage_tenant_control_plane(user, tenant))
    except Exception:
        return False


def _resolve_tenant_user(current_user=None):
    tenant_arg = request.headers.get("X-Tenant") or request.args.get("tenant") or request.args.get("tenant_slug")
    tenant_id = request.headers.get("X-Tenant-Id") or request.args.get("tenant_id")
    widget_token = request.headers.get("X-Widget-Token") or request.args.get("widget_token")
    has_hint = bool(tenant_arg or tenant_id or widget_token or request.headers.get("X-Whatsapp-Dst"))
    if not has_hint:
        raise TenantResolutionError("Tenant requerido")

    tenant, user, _ = resolve_tenant_and_user(
        tenant_slug=tenant_arg,
        tenant_id=tenant_id,
        widget_token=widget_token,
        whatsapp_destination_number=request.headers.get("X-Whatsapp-Dst"),
        current_user=current_user or getattr(g, "current_user", None) or getattr(g, "user", None),
    )
    if tenant is None:
        raise TenantResolutionError("Tenant no encontrado")
    if user is None:
        raise TenantResolutionError("Autenticación requerida")
    return tenant, user


@rewards_rules_bp.route("/rules", methods=["GET", "OPTIONS"], strict_slashes=False)
@cutover_writer_view
@cross_origin(**_cors_kwargs(["GET", "OPTIONS"]))
def get_rules():
    if request.method == "OPTIONS":
        return "", 204

    try:
        tenant, user = _resolve_tenant_user()
    except TenantResolutionError as exc:
        return jsonify({"error": str(exc)}), 400

    if not _is_tenant_admin(user, tenant):
        return jsonify({"error": "Solo administradores pueden ver las reglas"}), 403

    rules = {}
    if isinstance(tenant.configuracion, dict):
        rules = tenant.configuracion.get("rewards_rules") or {}

    return jsonify({"tenant_id": tenant.id, "rules": rules})


@rewards_rules_bp.route("/rules", methods=["PUT", "OPTIONS"], strict_slashes=False)
@cross_origin(**_cors_kwargs(["PUT", "OPTIONS"]))
def update_rules():
    if request.method == "OPTIONS":
        return "", 204

    try:
        tenant, user = _resolve_tenant_user()
    except TenantResolutionError as exc:
        return jsonify({"error": str(exc)}), 400

    if not _is_tenant_admin(user, tenant):
        return jsonify({"error": "Solo administradores pueden actualizar las reglas"}), 403

    payload = request.get_json(silent=True) or {}
    rules = payload.get("rules") if isinstance(payload, dict) else None
    if rules is None or not isinstance(rules, dict):
        return jsonify({"error": "Se requiere objeto 'rules'"}), 400

    configuracion = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    configuracion["rewards_rules"] = rules
    tenant.configuracion = configuracion
    db.session.add(tenant)
    db.session.commit()

    return jsonify({"tenant_id": tenant.id, "rules": rules})


def _clean_redemptions(raw):
    """Up to 10 benefits: id, label, description, points_cost. Raises ValueError."""
    import re
    if not isinstance(raw, list) or len(raw) > 10:
        raise ValueError("Se aceptan hasta 10 beneficios")
    cleaned, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Beneficio inválido")
        label = " ".join(str(item.get("label") or "").split())
        description = " ".join(str(item.get("description") or "").split())
        try:
            cost = int(item.get("points_cost"))
        except (TypeError, ValueError):
            raise ValueError("Cada beneficio necesita un costo en puntos") from None
        if not 2 <= len(label) <= 60 or len(description) > 140 or not 1 <= cost <= 100000:
            raise ValueError("Revisá nombre (2 a 60), descripción (hasta 140) y puntos (1 a 100000)")
        key = re.sub(r"[^a-z0-9_]", "_", str(item.get("id") or label).lower())[:40].strip("_") or "beneficio"
        while key in seen:
            key = (key[:36] + "_" + str(len(seen)))[:40]
        seen.add(key)
        cleaned.append({"id": key, "label": label, "description": description or None,
                        "points_cost": cost, "type": "benefit", "status": "available"})
    return cleaned


@rewards_rules_bp.route("/redemptions", methods=["GET", "OPTIONS"], strict_slashes=False)
@cutover_writer_view
@cross_origin(**_cors_kwargs(["GET", "OPTIONS"]))
@token_requerido
def get_redemptions(current_user=None):
    if request.method == "OPTIONS":
        return "", 204
    try:
        tenant, user = _resolve_tenant_user(current_user)
    except TenantResolutionError as exc:
        return jsonify({"error": str(exc)}), 400
    if not _is_tenant_admin(user, tenant):
        return jsonify({"error": "Solo administradores pueden ver los beneficios"}), 403
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    items = config.get("rewards_redemptions") if isinstance(config.get("rewards_redemptions"), list) else []
    rules = config.get("rewards_rules") if isinstance(config.get("rewards_rules"), dict) else {}
    return jsonify({"tenant_id": tenant.id, "redemptions": items, "rules": rules})


@rewards_rules_bp.route("/redemptions", methods=["PUT", "OPTIONS"], strict_slashes=False)
@cross_origin(**_cors_kwargs(["PUT", "OPTIONS"]))
@token_requerido
def update_redemptions(current_user=None):
    if request.method == "OPTIONS":
        return "", 204
    try:
        tenant, user = _resolve_tenant_user(current_user)
    except TenantResolutionError as exc:
        return jsonify({"error": str(exc)}), 400
    if not _is_tenant_admin(user, tenant):
        return jsonify({"error": "Solo administradores pueden actualizar los beneficios"}), 403
    payload = request.get_json(silent=True) or {}
    try:
        items = _clean_redemptions(payload.get("redemptions"))
        rules = payload.get("rules")
        clean_rules = None
        if rules is not None:
            if not isinstance(rules, dict):
                raise ValueError("Reglas inválidas")
            clean_rules = {}
            for key in ("welcome_points", "encuesta"):
                if key in rules:
                    value = int(rules[key])
                    if not 0 <= value <= 100000:
                        raise ValueError("Los puntos van de 0 a 100000")
                    clean_rules[key] = value
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400
    from copy import deepcopy
    from sqlalchemy.orm.attributes import flag_modified
    configuracion = deepcopy(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    configuracion["rewards_redemptions"] = items
    if clean_rules is not None:
        configuracion["rewards_rules"] = {**(configuracion.get("rewards_rules") or {}), **clean_rules}
    tenant.configuracion = configuracion
    flag_modified(tenant, "configuracion")
    db.session.add(tenant)
    db.session.commit()
    return jsonify({"tenant_id": tenant.id, "redemptions": items,
                    "rules": configuracion.get("rewards_rules") or {}})
