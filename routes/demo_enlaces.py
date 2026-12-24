"""Demo links: the platform team creates them; the public page only adds one to a counter."""
from flask import Blueprint, current_app, jsonify, request

from cutover_writer_fence import cutover_writer_fence_enabled
from extensions import limiter
from models import db
from services import demo_enlaces as service
from utils.admin_decorators import super_admin_required
from utils.auth_helpers import token_requerido

demo_enlaces_bp = Blueprint("demo_enlaces", __name__)


@demo_enlaces_bp.after_request
def _sin_cache(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _run(action, status=200):
    try:
        result = action()
        db.session.commit()
        return jsonify(result), status
    except service.DemoEnlaceError as error:
        db.session.rollback()
        return jsonify({"reason_code": error.code}), error.status


@demo_enlaces_bp.get("/api/admin/demo-enlaces")
@token_requerido
@super_admin_required
def listar(current_user):
    return _run(lambda: {"enlaces": service.listar(db.session)})


@demo_enlaces_bp.post("/api/admin/demo-enlaces")
@token_requerido
@super_admin_required
def crear(current_user):
    return _run(lambda: {"enlace": service.crear(db.session, request.get_json(silent=True), autor_id=getattr(current_user, "id", None))}, 201)


@demo_enlaces_bp.post("/api/admin/demo-enlaces/<int:enlace_id>/archivar")
@token_requerido
@super_admin_required
def archivar(current_user, enlace_id):
    return _run(lambda: service.archivar(db.session, enlace_id))


@demo_enlaces_bp.post("/api/public/demo-enlaces/<codigo>/<accion>")
@limiter.limit("30 per minute")
def contar(codigo, accion):
    # Same answer whether the code exists or not. No address, device or session is read or kept.
    try:
        if not cutover_writer_fence_enabled(current_app.config):
            service.contar(db.session, codigo, accion)
            db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("demo_enlace_no_contado accion=%s", accion if accion in service.ACCIONES else "otra")
    return jsonify({"recibido": True}), 200
