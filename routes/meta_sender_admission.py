"""Platform super admin: see and switch the admission of each Meta WhatsApp number.

``canary`` (default) keeps a number limited to its configured contacts; ``open``
lets it serve anyone. The switch never touches credentials, the provider or a
contact: it writes one audited flag on the number's own row.
"""
from __future__ import annotations

import json

from flask import Blueprint, current_app, request
from sqlalchemy import select

from cutover_writer_fence import cutover_writer_fence_enabled
from models import AuditEvent, ProviderConnection, ProviderSender, TenantProfile, db
from routes.meta_credential_admin import RequestDenied, _authenticate
from services.meta_sender_admission import (
    ADMISSION_KEY, CANARY, OPEN, SenderAdmissionError, set_sender_admission,
)
from utils.meta_credential_http import response

CONTRACT = "chatboc.meta_sender_admission.v1"
meta_sender_admission_bp = Blueprint("meta_sender_admission", __name__, url_prefix="/api/internal/meta-senders")


def _error(code, status):
    return response({"contract": CONTRACT, "ok": False, "reason_code": code}, status)


def _mode(metadata):
    return OPEN if isinstance(metadata, dict) and metadata.get(ADMISSION_KEY) == OPEN else CANARY


# Also POST: a cookie-authenticated panel can only prove its origin on a non-GET request.
@meta_sender_admission_bp.post("/estado")
@meta_sender_admission_bp.get("")
def list_senders():
    try:
        _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    rows = db.session.execute(select(
        ProviderSender.id, ProviderSender.tenant_id, ProviderSender.display_name, ProviderSender.phone_number,
        ProviderSender.status, ProviderSender.metadata_json, ProviderConnection.environment, TenantProfile.nombre,
    ).join(ProviderConnection, ProviderConnection.id == ProviderSender.provider_connection_id)
        .join(TenantProfile, TenantProfile.id == ProviderSender.tenant_id)
        .where(ProviderSender.channel == "whatsapp", ProviderConnection.provider == "meta",
               ProviderSender.phone_number_id.isnot(None))
        .order_by(ProviderSender.tenant_id, ProviderSender.id).limit(500)).all()
    return response({"contract": CONTRACT, "ok": True, "senders": [{
        "sender_id": row.id, "tenant_id": row.tenant_id, "tenant_name": row.nombre,
        "display_name": row.display_name, "phone_number": row.phone_number, "status": row.status,
        "environment": row.environment, "admission": _mode(row.metadata_json)} for row in rows]})


@meta_sender_admission_bp.post("/<int:sender_id>/admission")
def switch(sender_id):
    try:
        actor = _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    if cutover_writer_fence_enabled(current_app.config):
        return _error("meta_sender_admission_writes_fenced", 503)
    try:
        raw = request.get_data(cache=False)
        body = json.loads(raw.decode("utf-8")) if len(raw) <= 1024 else None
        if (not isinstance(body, dict) or set(body) != {"tenant_id", "mode"}
                or type(body["tenant_id"]) is not int or body["mode"] not in (CANARY, OPEN)):
            raise ValueError
    except (ValueError, UnicodeError, TypeError, RecursionError):
        return _error("meta_sender_admission_request_invalid", 400)
    try:
        before = _mode(db.session.scalar(select(ProviderSender.metadata_json).where(ProviderSender.id == sender_id)))
        mode = set_sender_admission(db.session, sender_id=sender_id, tenant_id=body["tenant_id"], mode=body["mode"])
        db.session.add(AuditEvent(tenant_id=body["tenant_id"], actor_user_id=actor.actor_id,
            event_type="meta_sender_admission_changed", resource_type="provider_sender",
            resource_id=str(sender_id), details={"from": before, "to": mode}))
        db.session.commit()
    except SenderAdmissionError as exc:
        db.session.rollback()
        return _error(exc.code, 404 if exc.code.endswith("sender_unknown") else 400)
    except Exception:
        db.session.rollback()
        return _error("meta_sender_admission_unavailable", 503)
    return response({"contract": CONTRACT, "ok": True, "sender_id": sender_id, "admission": mode})
