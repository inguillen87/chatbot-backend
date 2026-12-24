"""Demo links: the platform team creates them; the public page only adds one to a counter."""
from flask import Blueprint, current_app, jsonify, request

from cutover_writer_fence import cutover_writer_fence_enabled
from extensions import limiter
from models import db
from services import demo_enlaces as service
from services import plataforma_push as push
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
    return _run(lambda: {"enlaces": service.listar(db.session), "uso": service.uso(db.session), "contactos": service.contactos(db.session)})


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


@demo_enlaces_bp.post("/api/admin/demo-contactos/<int:contacto_id>/borrar")
@token_requerido
@super_admin_required
def borrar_contacto(current_user, contacto_id):
    return _run(lambda: service.borrar_contacto(db.session, contacto_id))


@demo_enlaces_bp.post("/api/public/demo-uso/<sector>/<accion>")
@limiter.limit("30 per minute")
def contar_uso(sector, accion):
    # A total per day and demo. No address, device or session is read or kept.
    try:
        if not cutover_writer_fence_enabled(current_app.config):
            service.contar_uso(db.session, sector, accion)
            db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("demo_uso_no_contado")
    return jsonify({"recibido": True}), 200


@demo_enlaces_bp.post("/api/public/demo-contactos")
@limiter.limit("5 per minute; 20 per day")
def pedir_contacto():
    if cutover_writer_fence_enabled(current_app.config):
        return jsonify({"reason_code": "demo_contacto_no_disponible"}), 503
    try:
        resultado = service.pedir_contacto(db.session, request.get_json(silent=True))
        db.session.commit()
    except service.DemoEnlaceError as error:
        db.session.rollback()
        return jsonify({"reason_code": error.code}), error.status
    if resultado.pop("avisar", False):
        try:  # the request is already saved: a notice that fails changes nothing for the visitor
            push.avisar(db.session)
            db.session.commit()
        except Exception:
            db.session.rollback()
    return jsonify(resultado), 201


def _push(action):
    try:
        result = action()
        db.session.commit()
        return jsonify(result), 200
    except push.PushError as error:
        db.session.rollback()
        return jsonify({"reason_code": error.code}), error.status


@demo_enlaces_bp.get("/api/admin/push")
@token_requerido
@super_admin_required
def push_estado(current_user):
    return _push(lambda: {"clave": push.clave_publica(), "dispositivos": push.dispositivos(db.session)})


@demo_enlaces_bp.post("/api/admin/push")
@token_requerido
@super_admin_required
def push_activar(current_user):
    return _push(lambda: push.suscribir(db.session, (request.get_json(silent=True) or {}).get("endpoint"), user_id=getattr(current_user, "id", None)))


@demo_enlaces_bp.post("/api/admin/push/baja")
@token_requerido
@super_admin_required
def push_baja(current_user):
    return _push(lambda: push.desuscribir(db.session, (request.get_json(silent=True) or {}).get("endpoint")))


@demo_enlaces_bp.post("/api/admin/push/probar")
@limiter.limit("6 per minute")
@token_requerido
@super_admin_required
def push_probar(current_user):
    return _push(lambda: {"entregados": push.avisar(db.session)})
