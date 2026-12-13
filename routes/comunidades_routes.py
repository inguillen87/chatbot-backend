"""Panel API for the communities line: an organization's communities and units."""
from __future__ import annotations

import re

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import OperationalError, ProgrammingError

from models import TenantProfile, db
from services import comunidades as service
from services import comunidades_operacion as operacion
from utils.auth_helpers import auth_tenant_for_user, token_requerido
from utils.roles import (
    ROLE_EMPLEADO, ROLE_SUPERADMIN, ROLE_TENANT_ADMIN, canonical_role, is_authorized_superadmin_user,
)

comunidades_bp = Blueprint("comunidades", __name__, url_prefix="/api/v1/comunidades")
_WRITERS = {ROLE_TENANT_ADMIN, ROLE_SUPERADMIN}
_READERS = _WRITERS | {ROLE_EMPLEADO}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


def _error(code, status):
    return jsonify(ok=False, reason_code=code), status


def _context(current_user, actor_principal, *, write):
    """The one active organization of the signed-in panel user, or an error."""
    actor = actor_principal or current_user
    role = canonical_role(getattr(actor, "rol", None))
    if role not in (_WRITERS if write else _READERS):
        return None, _error("comunidades_permiso_requerido", 403)
    if role == ROLE_SUPERADMIN:
        # Platform support works on one explicitly named organization, as itself.
        slug = request.args.get("tenant_slug", "")
        if (not is_authorized_superadmin_user(actor) or not isinstance(slug, str)
                or not _SLUG.fullmatch(slug)):
            return None, _error("comunidades_organizacion_requerida", 403)
        tenant = TenantProfile.query.filter_by(slug=slug).one_or_none()
    else:
        try:
            tenant = auth_tenant_for_user(actor)
        except Exception:
            tenant = None
    if tenant is None or getattr(tenant, "is_active", True) is False:
        return None, _error("comunidades_organizacion_requerida", 403)
    return int(tenant.id), None


def _run(work, *, commit=False):
    try:
        result = work()
        if commit:
            db.session.commit()
        return jsonify(ok=True, **result), (201 if commit else 200)
    except service.ComunidadError as exc:
        db.session.rollback()
        return _error(exc.code, exc.status)
    except (OperationalError, ProgrammingError):
        # The module's tables are created by a platform operation; until then it is not available.
        db.session.rollback()
        return _error("comunidades_no_habilitado", 503)
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Comunidades request failed")
        return _error("comunidades_no_disponible", 503)


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or (request.content_length or 0) > 512 * 1024:
        raise service.ComunidadError("comunidad_campo_invalido")
    return data


def _organizacion(tenant_id):
    from services.comunidades_rubro import is_comunidades
    tenant = db.session.get(TenantProfile, tenant_id)
    return {"nombre": tenant.nombre, "slug": tenant.slug, "linea_comunidades": is_comunidades(tenant)}


@comunidades_bp.get("")
@token_requerido
def listar(current_user, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"comunidades": service.resumen(db.session, tenant_id),
                         "organizacion": _organizacion(tenant_id)})


@comunidades_bp.post("/organizacion/linea")
@token_requerido
def marcar_linea(current_user, actor_principal=None):
    """Platform super admin: make the named organization part of the communities line."""
    actor = actor_principal or current_user
    if canonical_role(getattr(actor, "rol", None)) != ROLE_SUPERADMIN:
        return _error("comunidades_permiso_requerido", 403)
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied

    def work():
        from services.comunidades_rubro import mark_tenant
        mark_tenant(db.session, db.session.get(TenantProfile, tenant_id))
        db.session.flush()
        return {"organizacion": _organizacion(tenant_id)}
    return _run(work, commit=True)


@comunidades_bp.post("")
@token_requerido
def crear(current_user, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: {"comunidad": service._publica(service.crear_comunidad(db.session, tenant_id, _body()))},
                commit=True)


@comunidades_bp.get("/<int:comunidad_id>")
@token_requerido
def ver(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"comunidad": service.detalle(db.session, tenant_id, comunidad_id)})


@comunidades_bp.post("/<int:comunidad_id>/unidades")
@token_requerido
def unidades(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: service.cargar_unidades(db.session, tenant_id, comunidad_id, _body().get("unidades")),
                commit=True)


@comunidades_bp.post("/<int:comunidad_id>/personas")
@token_requerido
def personas(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: service.cargar_personas(db.session, tenant_id, comunidad_id, _body().get("personas")),
                commit=True)


@comunidades_bp.post("/<int:comunidad_id>/personas/<int:persona_id>/baja")
@token_requerido
def baja_persona(current_user, comunidad_id, persona_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: service.dar_de_baja_persona(db.session, tenant_id, comunidad_id, persona_id), commit=True)


@comunidades_bp.get("/tablero")
@token_requerido
def tablero(current_user, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"tablero": operacion.tablero(db.session, tenant_id), "organizacion": _organizacion(tenant_id)})


@comunidades_bp.get("/<int:comunidad_id>/reclamos")
@token_requerido
def listar_reclamos(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"reclamos": operacion.reclamos(db.session, tenant_id, comunidad_id),
                         "categorias": list(operacion.CATEGORIAS)})


@comunidades_bp.post("/<int:comunidad_id>/reclamos")
@token_requerido
def crear_reclamo(current_user, comunidad_id, actor_principal=None):
    # Recording a claim is everyday front-desk work: employees may do it too.
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: operacion.registrar_reclamo(db.session, tenant_id, comunidad_id, _body()), commit=True)


@comunidades_bp.get("/<int:comunidad_id>/avisos")
@token_requerido
def listar_avisos(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"avisos": operacion.avisos(db.session, tenant_id, comunidad_id)})


@comunidades_bp.post("/<int:comunidad_id>/avisos")
@token_requerido
def crear_aviso(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: operacion.publicar_aviso(db.session, tenant_id, comunidad_id, _body(), autor_id=autor),
                commit=True)


@comunidades_bp.post("/<int:comunidad_id>/avisos/<int:aviso_id>/archivar")
@token_requerido
def archivar_aviso(current_user, comunidad_id, aviso_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: operacion.archivar_aviso(db.session, tenant_id, comunidad_id, aviso_id), commit=True)
