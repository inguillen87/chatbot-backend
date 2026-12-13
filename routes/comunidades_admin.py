"""Platform super admin: make the «Comunidades» line of business available.

One idempotent operation that writes catalogue rows in the existing ``rubro``
table. It needs no schema change and touches no organization, user or contact.
"""
from __future__ import annotations

from flask import Blueprint, current_app
from sqlalchemy import select

from cutover_writer_fence import cutover_writer_fence_enabled
from models import AuditEvent, Rubro, TenantProfile, db
from routes.meta_credential_admin import RequestDenied, _authenticate
from services.comunidades_rubro import KEYS, ensure_comunidades_rubros
from utils.meta_credential_http import response

CONTRACT = "chatboc.comunidades_rubro.v1"
comunidades_admin_bp = Blueprint("comunidades_admin", __name__, url_prefix="/api/internal/comunidades")


def _error(code, status):
    return response({"contract": CONTRACT, "ok": False, "reason_code": code}, status)


def _rows():
    rows = db.session.execute(select(Rubro.id, Rubro.clave, Rubro.nombre, Rubro.padre_id)
                              .where(Rubro.clave.in_(KEYS)).order_by(Rubro.id)).all()
    return [{"id": row.id, "clave": row.clave, "nombre": row.nombre, "padre_id": row.padre_id} for row in rows]


# The panel signs in with a cookie, and browsers send no Origin on a same-origin GET:
# the read is also offered as POST so the cookie path can prove its origin.
@comunidades_admin_bp.post("/rubro/estado")
@comunidades_admin_bp.get("/rubro")
def status():
    try:
        _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    rows = _rows()
    return response({"contract": CONTRACT, "ok": True, "ready": len(rows) == len(KEYS), "rubros": rows})


@comunidades_admin_bp.post("/rubro")
def ensure():
    try:
        actor = _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    if cutover_writer_fence_enabled(current_app.config):
        return _error("comunidades_rubro_writes_fenced", 503)
    try:
        created = ensure_comunidades_rubros(db.session)
        new = sorted(key for key, was_created in created.items() if was_created)
        tenant_id = db.session.scalar(select(TenantProfile.id).order_by(TenantProfile.id).limit(1))
        if new and tenant_id is not None:
            # The audit table is tenant-scoped; a platform change is filed under the first organization.
            db.session.add(AuditEvent(tenant_id=tenant_id, actor_user_id=actor.actor_id,
                event_type="comunidades_rubro_created", resource_type="rubro", details={"claves": new}))
        db.session.commit()
    except Exception:
        db.session.rollback()
        return _error("comunidades_rubro_unavailable", 503)
    return response({"contract": CONTRACT, "ok": True, "ready": True, "created": new, "rubros": _rows()})


@comunidades_admin_bp.post("/esquema/estado")
@comunidades_admin_bp.get("/esquema")
def schema_status():
    try:
        _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    from services.comunidades import schema_status as status_of
    tables = status_of(db.engine)
    # Where this runtime is connected, so the module's tables are created in the right place.
    # Server name and database name only: never the user, the password or the full URL.
    url = db.engine.url
    return response({"contract": CONTRACT, "ok": True, "ready": all(tables.values()), "tables": tables,
                     "database": {"host": url.host, "name": url.database}})


@comunidades_admin_bp.post("/esquema")
def schema_ensure():
    """Create the module's own missing tables. Additive only: no existing table is altered."""
    try:
        actor = _authenticate()
    except RequestDenied as exc:
        return _error(exc.code, exc.status)
    if cutover_writer_fence_enabled(current_app.config):
        return _error("comunidades_esquema_writes_fenced", 503)
    from services.comunidades import ensure_schema, schema_status as status_of
    try:
        created = ensure_schema(db.engine)
        tenant_id = db.session.scalar(select(TenantProfile.id).order_by(TenantProfile.id).limit(1))
        if created and tenant_id is not None:
            db.session.add(AuditEvent(tenant_id=tenant_id, actor_user_id=actor.actor_id,
                event_type="comunidades_esquema_created", resource_type="schema", details={"tables": created}))
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        # Only the error class: never SQL, parameters or connection details.
        original = getattr(exc, "orig", None)
        state = str(getattr(original, "pgcode", None) or getattr(original, "sqlstate", None) or "")
        state = state if len(state) == 5 and state.isalnum() else "none"
        current_app.logger.warning("Comunidades schema operation failed error_type=%s sqlstate=%s",
                                   type(exc).__name__, state)
        reason = "comunidades_esquema_sin_permiso" if state == "42501" else "comunidades_esquema_unavailable"
        return response({"contract": CONTRACT, "ok": False, "reason_code": reason,
                         "error_type": type(exc).__name__, "sqlstate": state}, 503)
    tables = status_of(db.engine)
    return response({"contract": CONTRACT, "ok": True, "ready": all(tables.values()), "created": created, "tables": tables})
