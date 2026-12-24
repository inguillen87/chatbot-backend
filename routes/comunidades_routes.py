"""Panel API for the communities line: an organization's communities and units."""
from __future__ import annotations

import re

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy import select

from models import TenantProfile, db
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_operacion as operacion
from utils.auth_helpers import auth_tenant_for_user, token_requerido
from utils.roles import (
    ROLE_EMPLEADO, ROLE_SUPERADMIN, ROLE_TENANT_ADMIN, canonical_role, is_authorized_superadmin_user,
)

comunidades_bp = Blueprint("comunidades", __name__, url_prefix="/api/v1/comunidades")
_WRITERS = {ROLE_TENANT_ADMIN, ROLE_SUPERADMIN, ROLE_EMPLEADO}  # employees: only where granted (see _context)
_READERS = _WRITERS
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
    g.comunidades_permitidas = None  # None = all of the organization's communities
    if role == ROLE_EMPLEADO:
        # Employees work only on the communities granted to them, and change things only where
        # the grant says «operar». Organization-wide changes stay with the administration.
        from services.comunidades_equipo import accesos_de
        try:
            accesos = accesos_de(db.session, int(tenant.id), int(actor.id))
        except Exception:
            db.session.rollback()
            accesos = {}
        g.comunidades_permitidas = set(accesos)
        comunidad_id = (request.view_args or {}).get("comunidad_id")
        if comunidad_id is None:
            if write:
                return None, _error("comunidades_permiso_requerido", 403)
        elif comunidad_id not in accesos or (write and accesos[comunidad_id] != "operar"):
            return None, _error("comunidades_permiso_requerido", 403)
    if write:
        g.comunidades_cambio = (int(tenant.id), actor.id if type(getattr(actor, "id", None)) is int else None)
    return int(tenant.id), None


def _permitida(comunidad_id) -> bool:
    permitidas = getattr(g, "comunidades_permitidas", None)
    return permitidas is None or comunidad_id in permitidas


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
    return _run(lambda: {"comunidades": [c for c in service.resumen(db.session, tenant_id) if _permitida(c["id"])],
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


@comunidades_bp.post("/copiar")
@token_requerido
def copiar_comunidades(current_user, actor_principal=None):
    """Platform support only: copy communities from another organization into the named one."""
    actor = actor_principal or current_user
    if canonical_role(getattr(actor, "rol", None)) != ROLE_SUPERADMIN:
        return _error("comunidades_permiso_requerido", 403)
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    from services import comunidades_copia as copia

    def trabajo():
        data = _body()
        origen = TenantProfile.query.filter_by(slug=str(data.get("origen") or "")).one_or_none()
        if origen is None:
            raise service.ComunidadError("comunidades_organizacion_requerida", 404)
        ids = data.get("comunidades")
        if ids is not None and (not isinstance(ids, list) or not all(type(i) is int for i in ids)):
            raise service.ComunidadError("comunidad_campo_invalido")
        return copia.copiar(db.session, int(origen.id), tenant_id, ids)
    return _run(trabajo, commit=True)


def _solo_administracion(current_user, actor_principal):
    actor = actor_principal or current_user
    if canonical_role(getattr(actor, "rol", None)) not in (ROLE_TENANT_ADMIN, ROLE_SUPERADMIN):
        return None, _error("comunidades_permiso_requerido", 403)
    return _context(current_user, actor_principal, write=True)


@comunidades_bp.get("/equipo")
@token_requerido
def ver_equipo(current_user, actor_principal=None):
    tenant_id, denied = _solo_administracion(current_user, actor_principal)
    if denied:
        return denied
    from services import comunidades_equipo as equipo
    return _run(lambda: equipo.equipo(db.session, tenant_id))


@comunidades_bp.post("/equipo/<int:user_id>/accesos")
@token_requerido
def asignar_accesos(current_user, user_id, actor_principal=None):
    tenant_id, denied = _solo_administracion(current_user, actor_principal)
    if denied:
        return denied
    from services import comunidades_equipo as equipo
    return _run(lambda: equipo.asignar(db.session, tenant_id, user_id, _body().get("accesos")), commit=True)


@comunidades_bp.get("/altas")
@token_requerido
def altas_pendientes(current_user, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    from services import comunidades_altas as altas
    return _run(lambda: {"pedidos": [p for p in altas.pendientes(db.session, tenant_id) if _permitida(p["comunidad_id"])]})


@comunidades_bp.post("/<int:comunidad_id>/altas/<int:persona_id>/<accion>")
@token_requerido
def resolver_alta(current_user, comunidad_id, persona_id, accion, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    if accion not in ("aprobar", "rechazar"):
        return _error("accion_invalida", 404)
    from services import comunidades_altas as altas
    return _run(lambda: altas.resolver(db.session, tenant_id, comunidad_id, persona_id, accion == "aprobar"), commit=True)


@comunidades_bp.get("/tablero")
@token_requerido
def tablero(current_user, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"tablero": _tablero_permitido(operacion.tablero(db.session, tenant_id), tenant_id),
                         "organizacion": _organizacion(tenant_id)})


@comunidades_bp.get("/tablero/analitica")
@token_requerido
def tablero_analitica(current_user, actor_principal=None):
    """Collection over time, debt by age, late payment per community, top debtors and what is waiting."""
    from services.comunidades_analitica import analitica
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: analitica(db.session, tenant_id, getattr(g, "comunidades_permitidas", None)))


@comunidades_bp.get("/tablero/cierre")
@token_requerido
def tablero_cierre(current_user, actor_principal=None):
    """How every community closed a month (the last finished one unless `mes` says another)."""
    from services.comunidades_cierre import cierre
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"cierre": cierre(db.session, tenant_id, getattr(g, "comunidades_permitidas", None), request.args.get("mes"))})


def _tablero_permitido(tablero: dict, tenant_id: int) -> dict:
    """An employee's dashboard counts only their communities (totals recomputed, nothing else leaks)."""
    if getattr(g, "comunidades_permitidas", None) is None:
        return tablero
    comunidades = [c for c in tablero.get("comunidades", []) if _permitida(c["id"])]
    nombres = {c["nombre"] for c in comunidades}
    from decimal import Decimal
    saldos: dict[str, Decimal] = {}
    for c in comunidades:
        saldos[c["moneda"]] = saldos.get(c["moneda"], Decimal(0)) + Decimal(c["saldo_a_cobrar"])
    return {**tablero, "comunidades": comunidades,
            "pendientes": [p for p in tablero.get("pendientes", []) if _permitida(p["comunidad_id"])],
            "reclamos_recientes": [r for r in tablero.get("reclamos_recientes", []) if r.get("comunidad") in nombres],
            "saldos_a_cobrar": [{"moneda": m, "importe": str(v.quantize(Decimal("0.01")))} for m, v in sorted(saldos.items())],
            "totales": {**tablero.get("totales", {}), "comunidades": len(comunidades),
                        **{k: sum(int(c.get(k, 0) or 0) for c in comunidades)
                           for k in ("unidades", "personas", "reclamos_abiertos", "reclamos_total", "avisos_vigentes")}}}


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
    pedido = _body()

    def registrar():
        hecho = operacion.registrar_reclamo(db.session, tenant_id, comunidad_id, pedido)
        if isinstance(pedido, dict) and pedido.get("origen", "panel") == "panel":
            _avisando("reclamo_recibido", tenant_id, comunidad_id,
                      {"reclamo": {**hecho["reclamo"], "asunto": pedido.get("asunto"), "unidad": pedido.get("unidad")}})
        return hecho
    return _run(registrar, commit=True)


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
    def publicar():
        resultado = operacion.publicar_aviso(db.session, tenant_id, comunidad_id, _body(), autor_id=autor)
        # A scheduled notice tells nobody yet: its messages are queued when its moment comes.
        return resultado if resultado["aviso"]["programado"] else _avisando("aviso_publicado", tenant_id, comunidad_id, resultado)
    return _run(publicar, commit=True)


@comunidades_bp.get("/<int:comunidad_id>/avisos/<int:aviso_id>/lecturas")
@token_requerido
def lecturas_aviso(current_user, comunidad_id, aviso_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: operacion.lecturas(db.session, tenant_id, comunidad_id, aviso_id))


@comunidades_bp.post("/<int:comunidad_id>/avisos/<int:aviso_id>/archivar")
@token_requerido
def archivar_aviso(current_user, comunidad_id, aviso_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: operacion.archivar_aviso(db.session, tenant_id, comunidad_id, aviso_id), commit=True)


def _avisando(evento: str, tenant_id: int, comunidad_id: int, resultado):
    """Queues the WhatsApp notice this event calls for; the operation's own result is untouched."""
    from services.comunidades_envios import por_evento
    if por_evento(db.session, evento, tenant_id, comunidad_id, resultado):
        g.comunidades_avisos = tenant_id
    return resultado


_SIN_HISTORIAL = {"simular_conversacion", "analizar_extracto", "leer_factura", "envios_whatsapp_despachar"}


@comunidades_bp.after_request
def _dejar_historial(response):
    """Every change made from the panel leaves who, what and when (the pilot administration's
    first requirement: «que se pueda identificar quién cargó o modificó un dato y cuándo»).
    Only successful writes; the record holds the action and the community, never the content."""
    cambio = getattr(g, "comunidades_cambio", None)
    accion = (request.endpoint or "").rsplit(".", 1)[-1]
    if not cambio or request.method not in ("POST", "PUT", "PATCH", "DELETE") or response.status_code >= 400 \
            or accion in _SIN_HISTORIAL:
        return response
    try:
        from models import AuditEvent
        comunidad_id = (request.view_args or {}).get("comunidad_id")
        db.session.add(AuditEvent(tenant_id=cambio[0], actor_user_id=cambio[1], event_type=("comunidad_" + accion)[:80],
                                  resource_type="comunidades",
                                  details={"comunidad_id": comunidad_id if type(comunidad_id) is int else None}))
        db.session.commit()
    except Exception:
        db.session.rollback()
    return response


@comunidades_bp.get("/<int:comunidad_id>/cobranza/gestiones")
@token_requerido
def ver_gestiones(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_cobranza as cobranza
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: cobranza.gestiones(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/cobranza/gestiones")
@token_requerido
def registrar_gestion(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_cobranza as cobranza
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: cobranza.registrar(db.session, tenant_id, comunidad_id, _body(), autor_id=autor), commit=True)


@comunidades_bp.get("/<int:comunidad_id>/personal")
@token_requerido
def ver_personal(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_personal as staff
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: staff.personal(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/personal")
@token_requerido
def alta_personal(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_personal as staff
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: staff.alta(db.session, tenant_id, comunidad_id, _body()), commit=True)


@comunidades_bp.post("/<int:comunidad_id>/personal/<int:empleado_id>/baja")
@token_requerido
def baja_personal(current_user, comunidad_id, empleado_id, actor_principal=None):
    from services import comunidades_personal as staff
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: staff.baja(db.session, tenant_id, comunidad_id, empleado_id), commit=True)


@comunidades_bp.post("/<int:comunidad_id>/personal/novedades")
@token_requerido
def novedad_personal(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_personal as staff
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    autor = getattr(actor_principal or current_user, "id", None)
    return _run(lambda: staff.novedad(db.session, tenant_id, comunidad_id, _body(), autor_id=autor), commit=True)


@comunidades_bp.post("/<int:comunidad_id>/fondo")
@token_requerido
def registrar_fondo(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_fondo
    return _dinero(current_user, actor_principal, "comunidad_fondo_registrado", lambda tenant_id, actor:
                   comunidades_fondo.registrar(db.session, tenant_id, comunidad_id, _body(), autor_id=actor))


@comunidades_bp.post("/<int:comunidad_id>/fondo/<int:movimiento_id>/anular")
@token_requerido
def anular_fondo(current_user, comunidad_id, movimiento_id, actor_principal=None):
    from services import comunidades_fondo
    return _dinero(current_user, actor_principal, "comunidad_fondo_anulado", lambda tenant_id, actor:
                   comunidades_fondo.anular(db.session, tenant_id, comunidad_id, movimiento_id))


@comunidades_bp.get("/<int:comunidad_id>/libro")
@token_requerido
def ver_libro(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_libro
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: comunidades_libro.libro(db.session, tenant_id, comunidad_id,
                                                desde=request.args.get("desde"), hasta=request.args.get("hasta")))


@comunidades_bp.get("/<int:comunidad_id>/preguntas")
@token_requerido
def ver_preguntas(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_preguntas as faq
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: faq.preguntas(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/preguntas")
@token_requerido
def guardar_pregunta(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_preguntas as faq
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: faq.guardar(db.session, tenant_id, comunidad_id, _body()), commit=True)


@comunidades_bp.put("/<int:comunidad_id>/preguntas/<int:pregunta_id>")
@token_requerido
def cambiar_pregunta(current_user, comunidad_id, pregunta_id, actor_principal=None):
    from services import comunidades_preguntas as faq
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: faq.guardar(db.session, tenant_id, comunidad_id, _body(), pregunta_id), commit=True)


@comunidades_bp.delete("/<int:comunidad_id>/preguntas/<int:pregunta_id>")
@token_requerido
def quitar_pregunta(current_user, comunidad_id, pregunta_id, actor_principal=None):
    from services import comunidades_preguntas as faq
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    return _run(lambda: faq.quitar(db.session, tenant_id, comunidad_id, pregunta_id), commit=True)


@comunidades_bp.get("/historial")
@token_requerido
def ver_historial(current_user, actor_principal=None):
    """Who changed what, and when, across the communities this person may see."""
    from services.comunidades_historial import historial
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    comunidad = request.args.get("comunidad_id", "")
    return _run(lambda: historial(db.session, tenant_id, permitidas=getattr(g, "comunidades_permitidas", None),
                                  comunidad_id=int(comunidad) if comunidad.isdigit() else None))


@comunidades_bp.after_request
def _enviar_avisos_recientes(response):
    """Right after an event queued notices, the first few leave at once (the rest go with the
    panel's button). Only when some community has its own number; a failure here never changes
    the answer the operation already gave."""
    tenant_id = getattr(g, "comunidades_avisos", None)
    if tenant_id is None or response.status_code >= 400:
        return response
    try:
        from services.comunidades_envios import despachar, hay_linea
        if hay_linea(db.session, tenant_id):
            despachar(db.session, tenant_id, current_app.config, limite=3, espera=4)
            db.session.commit()
    except Exception:
        db.session.rollback()
    return response


def _dinero(current_user, actor_principal, event, work):
    """Money operations: administrators only, and every one leaves an audit record."""
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    actor = getattr(actor_principal or current_user, "id", None)

    def audited():
        result = work(tenant_id, actor)
        from models import AuditEvent
        g.comunidades_cambio = None  # this one writes its own, more specific record
        db.session.add(AuditEvent(tenant_id=tenant_id, actor_user_id=actor if type(actor) is int else None,
                                  event_type=event, resource_type="comunidad_expensas",
                                  details={"comunidad_id": request.view_args.get("comunidad_id")}))
        return result
    return _run(audited, commit=True)


@comunidades_bp.get("/<int:comunidad_id>/expensas")
@token_requerido
def ver_expensas(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"liquidaciones": expensas.liquidaciones(db.session, tenant_id, comunidad_id),
                         "cuenta": expensas.cuenta_corriente(db.session, tenant_id, comunidad_id)})


@comunidades_bp.get("/<int:comunidad_id>/expensas/recordatorios")
@token_requerido
def ver_recordatorios(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: expensas.recordatorios(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/expensas/liquidaciones")
@token_requerido
def abrir_liquidacion(current_user, comunidad_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_liquidacion_abierta",
                   lambda tenant_id, actor: expensas.abrir_liquidacion(db.session, tenant_id, comunidad_id, _body()))


@comunidades_bp.get("/<int:comunidad_id>/expensas/liquidaciones/<int:liquidacion_id>")
@token_requerido
def ver_liquidacion(current_user, comunidad_id, liquidacion_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: expensas.ver_liquidacion(db.session, tenant_id, comunidad_id, liquidacion_id))


@comunidades_bp.post("/<int:comunidad_id>/expensas/liquidaciones/<int:liquidacion_id>/gastos")
@token_requerido
def agregar_gasto(current_user, comunidad_id, liquidacion_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_gasto_agregado", lambda tenant_id, actor:
                   expensas.agregar_gasto(db.session, tenant_id, comunidad_id, liquidacion_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/expensas/liquidaciones/<int:liquidacion_id>/gastos/<int:gasto_id>/quitar")
@token_requerido
def quitar_gasto(current_user, comunidad_id, liquidacion_id, gasto_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_gasto_quitado", lambda tenant_id, actor:
                   expensas.quitar_gasto(db.session, tenant_id, comunidad_id, liquidacion_id, gasto_id))


@comunidades_bp.post("/<int:comunidad_id>/expensas/liquidaciones/<int:liquidacion_id>/emitir")
@token_requerido
def emitir_liquidacion(current_user, comunidad_id, liquidacion_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_liquidacion_emitida", lambda tenant_id, actor:
                   _avisando("expensa_emitida", tenant_id, comunidad_id,
                             expensas.emitir(db.session, tenant_id, comunidad_id, liquidacion_id, autor_id=actor)))


@comunidades_bp.post("/<int:comunidad_id>/expensas/pagos")
@token_requerido
def registrar_pago(current_user, comunidad_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_pago_registrado", lambda tenant_id, actor:
                   _avisando("pago_registrado", tenant_id, comunidad_id,
                             expensas.registrar_pago(db.session, tenant_id, comunidad_id, _body(), autor_id=actor)))


@comunidades_bp.get("/<int:comunidad_id>/expensas/apertura")
@token_requerido
def ver_apertura(current_user, comunidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    from services import comunidades_apertura as apertura
    return _run(lambda: apertura.ver(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/expensas/apertura")
@token_requerido
def cargar_apertura(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_apertura as apertura
    return _dinero(current_user, actor_principal, "comunidad_saldos_iniciales",
                   lambda tenant_id, actor: apertura.cargar(db.session, tenant_id, comunidad_id, _body(), autor_id=actor))


@comunidades_bp.get("/<int:comunidad_id>/expensas/pagos/<int:pago_id>/recibo")
@token_requerido
def recibo_pago(current_user, comunidad_id, pago_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    from services import comunidades_recibos as recibos
    return _run(lambda: recibos.recibo(db.session, tenant_id, comunidad_id, pago_id))


@comunidades_bp.post("/<int:comunidad_id>/expensas/pagos/<int:pago_id>/anular")
@token_requerido
def anular_pago(current_user, comunidad_id, pago_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_pago_anulado", lambda tenant_id, actor:
                   expensas.anular_pago(db.session, tenant_id, comunidad_id, pago_id))


@comunidades_bp.get("/<int:comunidad_id>/unidades/<int:unidad_id>/vecino")
@token_requerido
def vista_vecino(current_user, comunidad_id, unidad_id, actor_principal=None):
    """What the neighbour of this unit is told in a conversation, for the administration to preview."""
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    from services import comunidades_vecino
    return _run(lambda: {"vista": comunidades_vecino.vista(db.session, tenant_id, comunidad_id, unidad_id)})


def _vida(current_user, actor_principal, work, *, write=True, commit=True):
    tenant_id, denied = _context(current_user, actor_principal, write=write)
    if denied:
        return denied
    return _run(lambda: work(tenant_id), commit=commit)


@comunidades_bp.get("/<int:comunidad_id>/vida")
@token_requerido
def ver_vida(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: {
        "espacios": vida.espacios(db.session, t, comunidad_id), "reservas": vida.reservas(db.session, t, comunidad_id),
        "votaciones": vida.votaciones(db.session, t, comunidad_id), "turnos": vida.TURNOS}, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/espacios")
@token_requerido
def crear_espacio(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.crear_espacio(db.session, t, comunidad_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/reservas")
@token_requerido
def crear_reserva(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: _avisando(
        "reserva_confirmada", t, comunidad_id, vida.reservar(db.session, t, comunidad_id, _body())), write=False)


@comunidades_bp.post("/<int:comunidad_id>/reservas/<int:reserva_id>/cancelar")
@token_requerido
def cancelar_reserva(current_user, comunidad_id, reserva_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.cancelar_reserva(db.session, t, comunidad_id, reserva_id), write=False)


@comunidades_bp.post("/<int:comunidad_id>/votaciones")
@token_requerido
def abrir_votacion(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: _avisando(
        "votacion_abierta", t, comunidad_id, vida.abrir_votacion(db.session, t, comunidad_id, _body())))


@comunidades_bp.post("/<int:comunidad_id>/votaciones/<int:votacion_id>/votos")
@token_requerido
def registrar_voto(current_user, comunidad_id, votacion_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.votar(db.session, t, comunidad_id, votacion_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/votaciones/<int:votacion_id>/cerrar")
@token_requerido
def cerrar_votacion(current_user, comunidad_id, votacion_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.cerrar_votacion(db.session, t, comunidad_id, votacion_id))


@comunidades_bp.get("/whatsapp/catalogo")
@token_requerido
def catalogo_whatsapp(current_user, actor_principal=None):
    from services.comunidades_whatsapp_catalogo import catalogo
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    from models import TenantProfile
    from services.comunidades_meta import FLOWS_KEY
    tenant = db.session.get(TenantProfile, tenant_id)
    cfg = tenant.configuracion if tenant is not None and isinstance(tenant.configuracion, dict) else {}
    agenda = (cfg.get(FLOWS_KEY) or {}).get("agenda") if isinstance(cfg.get(FLOWS_KEY), dict) else None
    from services.comunidades_meta import estado_publicacion
    try:
        publicacion = estado_publicacion(tenant, current_app.config) if tenant is not None else {"puede_publicar": False, "motivo": None}
    except Exception:
        publicacion = {"puede_publicar": False, "motivo": None}
    visible = {k: (agenda or {}).get(k, v) for k, v in (("enabled", False), ("flow_id", ""), ("draft", False), ("problema", None))}
    from services.comunidades_meta import PUBLICABLES
    guardados = cfg.get(FLOWS_KEY) if isinstance(cfg.get(FLOWS_KEY), dict) else {}
    # Each form of the catalogue that can be published from here, with where it stands.
    formularios = {nombre: {"clave": clave, **{k: (guardados.get(clave) if isinstance(guardados.get(clave), dict) else {}).get(k, v)
                                               for k, v in (("enabled", False), ("flow_id", ""), ("problema", None))}}
                   for clave, (nombre, _meta, _categoria) in PUBLICABLES.items()}
    return jsonify({"ok": True, **catalogo(), "agenda": visible, "publicacion": publicacion, "formularios": formularios})


@comunidades_bp.get("/whatsapp/envios")
@token_requerido
def envios_whatsapp(current_user, actor_principal=None):
    """Automatic notices: what is waiting, what went out, and why something is held."""
    from services.comunidades_envios import cola
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    permitidas = getattr(g, "comunidades_permitidas", None)
    return _run(lambda: cola(db.session, tenant_id, permitidas=permitidas), commit=True)


@comunidades_bp.post("/whatsapp/envios/despachar")
@token_requerido
def envios_whatsapp_despachar(current_user, actor_principal=None):
    """Sends the waiting notices from each community's own number."""
    from services.comunidades_envios import despachar
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    permitidas = getattr(g, "comunidades_permitidas", None)
    return _run(lambda: despachar(db.session, tenant_id, current_app.config, permitidas=permitidas), commit=True)


@comunidades_bp.get("/whatsapp/numeros")
@token_requerido
def numeros_whatsapp(current_user, actor_principal=None):
    """Every WhatsApp number of the organization with the community it answers for."""
    from services.comunidades_numeros import numeros
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    permitidas = getattr(g, "comunidades_permitidas", None)
    return _run(lambda: numeros(db.session, tenant_id, permitidas=permitidas), commit=False)


@comunidades_bp.post("/whatsapp/numeros/<int:sender_id>")
@token_requerido
def numero_whatsapp_asignar(current_user, sender_id, actor_principal=None):
    """Ties a number to one community, or frees it. Only who manages the whole organization."""
    from services.comunidades_numeros import asignar
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    if getattr(g, "comunidades_permitidas", None) is not None:
        return _error("comunidades_no_autorizado", 403)
    data = _body()
    return _run(lambda: asignar(db.session, tenant_id, sender_id, data), commit=True)


@comunidades_bp.post("/whatsapp/flows/agenda/publicar")
@token_requerido
def flow_agenda_publicar(current_user, actor_principal=None):
    """Publishes the agenda Flow in the organization's WhatsApp account from the server and turns it on."""
    from models import TenantProfile
    from services.comunidades_meta import publicar_flow_agenda
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    if getattr(g, "comunidades_permitidas", None) is not None:
        return _error("comunidades_no_autorizado", 403)
    return _run(lambda: publicar_flow_agenda(db.session, db.session.get(TenantProfile, tenant_id), current_app.config), commit=True)


@comunidades_bp.post("/whatsapp/flows/<clave>/publicar")
@token_requerido
def flow_publicar(current_user, clave, actor_principal=None):
    """Publishes one of the other forms (payment, idea, vote) in the organization's WhatsApp account and turns it on."""
    from models import TenantProfile
    from services.comunidades_meta import publicar_flow
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    if getattr(g, "comunidades_permitidas", None) is not None:
        return _error("comunidades_no_autorizado", 403)
    return _run(lambda: publicar_flow(db.session, db.session.get(TenantProfile, tenant_id), current_app.config, clave), commit=True)


@comunidades_bp.post("/whatsapp/flows/agenda")
@token_requerido
def flow_agenda_guardar(current_user, actor_principal=None):
    """The organization's administrator stores the id Meta gave the published agenda Flow."""
    from models import TenantProfile
    from services.comunidades_meta import guardar_flow_agenda
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    if getattr(g, "comunidades_permitidas", None) is not None:
        return _error("comunidades_no_autorizado", 403)
    data = _body()
    return _run(lambda: guardar_flow_agenda(db.session, db.session.get(TenantProfile, tenant_id), data), commit=True)


@comunidades_bp.get("/<int:comunidad_id>/datos")
@token_requerido
def ver_datos_comunidad(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_porteria as porteria
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"datos": porteria.datos(db.session, tenant_id, comunidad_id)})


@comunidades_bp.post("/<int:comunidad_id>/datos")
@token_requerido
def guardar_datos_comunidad(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_porteria as porteria
    return _vida(current_user, actor_principal, lambda t: {"datos": porteria.guardar_datos(db.session, t, comunidad_id, _body())})


@comunidades_bp.get("/<int:comunidad_id>/encomiendas")
@token_requerido
def ver_encomiendas(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_porteria as porteria
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"encomiendas": porteria.pendientes(db.session, tenant_id, comunidad_id)})


@comunidades_bp.post("/<int:comunidad_id>/encomiendas")
@token_requerido
def recibir_encomienda(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_porteria as porteria
    return _vida(current_user, actor_principal, lambda t: _avisando(
        "encomienda_recibida", t, comunidad_id, porteria.recibir(db.session, t, comunidad_id, _body())))


@comunidades_bp.post("/<int:comunidad_id>/encomiendas/<int:encomienda_id>/entregar")
@token_requerido
def entregar_encomienda(current_user, comunidad_id, encomienda_id, actor_principal=None):
    from services import comunidades_porteria as porteria
    datos = request.get_json(silent=True) if request.is_json else None
    codigo = datos.get("codigo") if isinstance(datos, dict) else None
    return _vida(current_user, actor_principal, lambda t: porteria.entregar(db.session, t, comunidad_id, encomienda_id,
                                                                            codigo=codigo if isinstance(codigo, str) else None))


@comunidades_bp.post("/<int:comunidad_id>/conciliacion/analizar")
@token_requerido
def analizar_extracto(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_conciliacion as conciliacion
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    archivo = request.files.get("archivo")
    if archivo is not None:
        crudo = archivo.read(2 * 1024 * 1024 + 1)
        if len(crudo) > 2 * 1024 * 1024:
            return _error("extracto_muy_largo", 400)
        texto = next((crudo.decode(enc) for enc in ("utf-8-sig", "latin-1") if _decodifica(crudo, enc)), "")
    else:
        datos = request.get_json(silent=True)
        texto = datos.get("texto") if isinstance(datos, dict) and isinstance(datos.get("texto"), str) else ""
        if len(texto) > 2 * 1024 * 1024:
            return _error("extracto_muy_largo", 400)
    return _run(lambda: conciliacion.conciliar(db.session, tenant_id, comunidad_id, texto))


def _decodifica(crudo: bytes, encoding: str) -> bool:
    try:
        crudo.decode(encoding)
        return True
    except UnicodeDecodeError:
        return False


@comunidades_bp.post("/<int:comunidad_id>/conciliacion/confirmar")
@token_requerido
def confirmar_conciliacion(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_conciliacion as conciliacion
    return _dinero(current_user, actor_principal, "comunidad_conciliacion_confirmada",
                   lambda tenant_id, actor: conciliacion.confirmar(db.session, tenant_id, comunidad_id, _body(), autor_id=actor))


@comunidades_bp.get("/proveedores")
@token_requerido
def ver_proveedores(current_user, actor_principal=None):
    from services import comunidades_proveedores as prov
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: {"proveedores": prov.proveedores(db.session, tenant_id)})


@comunidades_bp.post("/proveedores")
@token_requerido
def guardar_proveedor(current_user, actor_principal=None):
    from services import comunidades_proveedores as prov
    return _vida(current_user, actor_principal, lambda t: prov.guardar_proveedor(db.session, t, _body()))


@comunidades_bp.get("/<int:comunidad_id>/facturas")
@token_requerido
def ver_facturas(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_proveedores as prov
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: prov.facturas(db.session, tenant_id, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/facturas")
@token_requerido
def cargar_factura(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_proveedores as prov
    return _dinero(current_user, actor_principal, "comunidad_factura_cargada",
                   lambda tenant_id, actor: prov.cargar_factura(db.session, tenant_id, comunidad_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/facturas/<int:factura_id>/<any(aprobar, rechazar):decision>")
@token_requerido
def revisar_factura(current_user, comunidad_id, factura_id, decision, actor_principal=None):
    from services import comunidades_proveedores as prov
    datos = request.get_json(silent=True)
    motivo = datos.get("motivo") if isinstance(datos, dict) else None
    return _dinero(current_user, actor_principal, f"comunidad_factura_{decision}",
                   lambda tenant_id, actor: prov.revisar(db.session, tenant_id, comunidad_id, factura_id, decision,
                                                         autor_id=actor, motivo=motivo))


@comunidades_bp.post("/<int:comunidad_id>/facturas/<int:factura_id>/imputar")
@token_requerido
def imputar_factura(current_user, comunidad_id, factura_id, actor_principal=None):
    from services import comunidades_proveedores as prov
    datos = request.get_json(silent=True)
    liquidacion_id = datos.get("liquidacion_id") if isinstance(datos, dict) else None
    if type(liquidacion_id) is not int:
        return _error("factura_campo_invalido", 400)
    return _dinero(current_user, actor_principal, "comunidad_factura_imputada",
                   lambda tenant_id, actor: prov.imputar(db.session, tenant_id, comunidad_id, factura_id, liquidacion_id))


@comunidades_bp.post("/<int:comunidad_id>/facturas/leer")
@token_requerido
def leer_factura(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_proveedores as prov
    tenant_id, denied = _context(current_user, actor_principal, write=True)
    if denied:
        return denied
    archivo = request.files.get("archivo")
    if archivo is None:
        return _error("factura_archivo_invalido", 400)
    contenido = archivo.read(8 * 1024 * 1024 + 1)
    def work():
        from services.comunidades import _comunidad
        _comunidad(db.session, tenant_id, comunidad_id)
        return prov.leer_factura(contenido)
    return _run(work)


@comunidades_bp.get("/<int:comunidad_id>/visitas")
@token_requerido
def ver_visitas(current_user, comunidad_id, actor_principal=None):
    from datetime import date as _date
    from services import comunidades_vida as vida
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    try:
        fecha = _date.fromisoformat(request.args["fecha"]) if request.args.get("fecha") else None
    except ValueError:
        return _error("visita_fecha_invalida", 400)
    return _run(lambda: {"visitas": vida.visitas(db.session, tenant_id, comunidad_id, fecha=fecha)})


@comunidades_bp.post("/<int:comunidad_id>/visitas")
@token_requerido
def autorizar_visita(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.autorizar_visita(db.session, t, comunidad_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/visitas/<int:visita_id>/ingreso")
@token_requerido
def marcar_ingreso_visita(current_user, comunidad_id, visita_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: _avisando(
        "visita_ingreso", t, comunidad_id, vida.marcar_ingreso(db.session, t, comunidad_id, visita_id)))


@comunidades_bp.post("/<int:comunidad_id>/visitas/codigo")
@token_requerido
def ingreso_visita_por_codigo(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vida as vida
    data = _body()
    if not isinstance(data, dict) or set(data) - {"codigo"}:
        return _error("visita_campo_invalido", 400)
    return _vida(current_user, actor_principal, lambda t: vida.ingreso_por_codigo(db.session, t, comunidad_id, data.get("codigo")))


@comunidades_bp.post("/vecino/<token>/beneficios/<int:beneficio_id>/canje")
def portal_canjear(token, beneficio_id):
    from services.comunidades_portal import canjear
    return _publica(*_run(lambda: canjear(db.session, token, beneficio_id, _body()), commit=True))


@comunidades_bp.get("/<int:comunidad_id>/beneficios")
@token_requerido
def beneficios_panel(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_beneficios as beneficios
    return _vida(current_user, actor_principal, lambda t: {
        "beneficios": beneficios.de_comunidad(db.session, t, comunidad_id, panel=True),
        "canjes": beneficios.canjes_panel(db.session, t, comunidad_id)}, write=False)


@comunidades_bp.post("/<int:comunidad_id>/beneficios")
@token_requerido
def beneficio_crear(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_beneficios as beneficios
    data = _body()
    return _vida(current_user, actor_principal, lambda t: beneficios.crear(db.session, t, comunidad_id, data))


@comunidades_bp.post("/<int:comunidad_id>/beneficios/canjes/usar")
@token_requerido
def beneficio_usar(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_beneficios as beneficios
    data = _body()
    if not isinstance(data, dict) or set(data) - {"codigo"}:
        return _error("canje_codigo_invalido", 400)
    return _vida(current_user, actor_principal, lambda t: beneficios.usar(db.session, t, comunidad_id, data.get("codigo")))


@comunidades_bp.post("/<int:comunidad_id>/beneficios/<int:beneficio_id>/<accion>")
@token_requerido
def beneficio_cambiar(current_user, comunidad_id, beneficio_id, accion, actor_principal=None):
    from services import comunidades_beneficios as beneficios
    return _vida(current_user, actor_principal, lambda t: beneficios.cambiar(db.session, t, comunidad_id, beneficio_id, accion))


@comunidades_bp.post("/vecino/<token>/actividades/<int:actividad_id>/inscripcion")
def portal_inscribir(token, actividad_id):
    from services.comunidades_portal import inscribir
    return _publica(*_run(lambda: inscribir(db.session, token, actividad_id, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/actividades/<int:actividad_id>/inscripcion/<int:inscripcion_id>/baja")
def portal_baja_actividad(token, actividad_id, inscripcion_id):
    from services.comunidades_portal import baja_actividad
    return _publica(*_run(lambda: baja_actividad(db.session, token, actividad_id, inscripcion_id, _body()), commit=True))


@comunidades_bp.get("/<int:comunidad_id>/actividades")
@token_requerido
def actividades_panel(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_actividades as actividades
    return _vida(current_user, actor_principal, lambda t: {"actividades": actividades.de_comunidad(db.session, t, comunidad_id, panel=True)},
                 write=False)


@comunidades_bp.post("/<int:comunidad_id>/actividades")
@token_requerido
def actividad_crear(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_actividades as actividades
    data = _body()
    return _vida(current_user, actor_principal, lambda t: actividades.crear(db.session, t, comunidad_id, data))


@comunidades_bp.post("/<int:comunidad_id>/actividades/<int:actividad_id>/inscripciones/<int:inscripcion_id>/baja")
@token_requerido
def actividad_baja(current_user, comunidad_id, actividad_id, inscripcion_id, actor_principal=None):
    from services import comunidades_actividades as actividades
    return _vida(current_user, actor_principal, lambda t: actividades.baja(db.session, t, comunidad_id, actividad_id, inscripcion_id))


@comunidades_bp.post("/<int:comunidad_id>/actividades/<int:actividad_id>/<accion>")
@token_requerido
def actividad_cambiar(current_user, comunidad_id, actividad_id, accion, actor_principal=None):
    from services import comunidades_actividades as actividades
    return _vida(current_user, actor_principal, lambda t: actividades.cambiar(db.session, t, comunidad_id, actividad_id, accion))


@comunidades_bp.post("/vecino/<token>/propuestas")
def portal_proponer(token):
    from services.comunidades_portal import proponer
    return _publica(*_run(lambda: proponer(db.session, token, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/propuestas/<int:propuesta_id>/apoyo")
def portal_apoyar_propuesta(token, propuesta_id):
    from services.comunidades_portal import apoyar_propuesta
    return _publica(*_run(lambda: apoyar_propuesta(db.session, token, propuesta_id, _body()), commit=True))


@comunidades_bp.get("/<int:comunidad_id>/propuestas")
@token_requerido
def propuestas_panel(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_propuestas as propuestas
    return _vida(current_user, actor_principal, lambda t: {"propuestas": propuestas.de_comunidad(db.session, t, comunidad_id, panel=True)},
                 write=False)


@comunidades_bp.post("/<int:comunidad_id>/propuestas/<int:propuesta_id>/respuesta")
@token_requerido
def propuesta_responder(current_user, comunidad_id, propuesta_id, actor_principal=None):
    from services import comunidades_propuestas as propuestas
    data = _body()
    return _vida(current_user, actor_principal, lambda t: {"propuesta": propuestas.responder(db.session, t, comunidad_id, propuesta_id, data)})


@comunidades_bp.post("/vecino/<token>/visitas")
def portal_autorizar_visita(token):
    from services.comunidades_portal import autorizar_visita as autorizar
    return _publica(*_run(lambda: autorizar(db.session, token, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/visitas/<int:visita_id>/cancelar")
def portal_cancelar_visita(token, visita_id):
    from services.comunidades_portal import cancelar_visita as cancelar
    return _publica(*_run(lambda: cancelar(db.session, token, visita_id, _body()), commit=True))


@comunidades_bp.post("/<int:comunidad_id>/visitas/<int:visita_id>/cancelar")
@token_requerido
def cancelar_visita(current_user, comunidad_id, visita_id, actor_principal=None):
    from services import comunidades_vida as vida
    return _vida(current_user, actor_principal, lambda t: vida.cancelar_visita(db.session, t, comunidad_id, visita_id))


@comunidades_bp.get("/<int:comunidad_id>/votaciones/<int:votacion_id>/acta")
@token_requerido
def acta_votacion(current_user, comunidad_id, votacion_id, actor_principal=None):
    from services import comunidades_vida as vida
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: vida.acta(db.session, tenant_id, comunidad_id, votacion_id))


@comunidades_bp.post("/<int:comunidad_id>/unidades/<int:unidad_id>/conversacion")
@token_requerido
def simular_conversacion(current_user, comunidad_id, unidad_id, actor_principal=None):
    """The neighbour's conversation, tried from the panel. Simulation only: nothing is written or sent."""
    from services import comunidades_conversacion as conversacion
    def work(tenant_id):
        body = _body()
        return {"respuesta": conversacion.responder(db.session, tenant_id, comunidad_id, unidad_id, body.get("entrada"),
                                                    body.get("estado"), simular=True,
                                                    foto="foto-de-prueba" if body.get("foto") is True else None)}
    return _vida(current_user, actor_principal, work, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/expensas/interes")
@token_requerido
def configurar_interes(current_user, comunidad_id, actor_principal=None):
    return _dinero(current_user, actor_principal, "comunidad_interes_configurado", lambda tenant_id, actor:
                   expensas.configurar_interes(db.session, tenant_id, comunidad_id, _body()))


@comunidades_bp.get("/<int:comunidad_id>/expensas/liquidaciones/<int:liquidacion_id>/unidades/<int:unidad_id>")
@token_requerido
def ver_expensa_de_unidad(current_user, comunidad_id, liquidacion_id, unidad_id, actor_principal=None):
    tenant_id, denied = _context(current_user, actor_principal, write=False)
    if denied:
        return denied
    return _run(lambda: expensas.expensa_de_unidad(db.session, tenant_id, comunidad_id, liquidacion_id, unidad_id))


@comunidades_bp.get("/<int:comunidad_id>/transparencia")
@token_requerido
def ver_transparencia(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_transparencia as transparencia
    return _vida(current_user, actor_principal, lambda t: {
        "sanciones": transparencia.sanciones(db.session, t, comunidad_id),
        "enlace_consejo_activo": transparencia.enlace_activo(db.session, t, comunidad_id)}, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/sanciones")
@token_requerido
def crear_sancion(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_transparencia as transparencia
    autor = getattr(actor_principal or current_user, "id", None)
    return _vida(current_user, actor_principal, lambda t: _avisando(
        "sancion_notificada", t, comunidad_id, transparencia.registrar_sancion(db.session, t, comunidad_id, _body(), autor_id=autor)))


@comunidades_bp.post("/<int:comunidad_id>/sanciones/<int:sancion_id>/anular")
@token_requerido
def anular_sancion(current_user, comunidad_id, sancion_id, actor_principal=None):
    from services import comunidades_transparencia as transparencia
    return _vida(current_user, actor_principal, lambda t: transparencia.anular_sancion(db.session, t, comunidad_id, sancion_id))


@comunidades_bp.post("/<int:comunidad_id>/consejo/enlace")
@token_requerido
def crear_enlace_consejo(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_transparencia as transparencia
    return _vida(current_user, actor_principal, lambda t: transparencia.crear_enlace_consejo(db.session, t, comunidad_id))


@comunidades_bp.post("/<int:comunidad_id>/consejo/enlace/revocar")
@token_requerido
def revocar_enlace_consejo(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_transparencia as transparencia
    return _vida(current_user, actor_principal, lambda t: transparencia.revocar_enlace_consejo(db.session, t, comunidad_id))


@comunidades_bp.get("/consejo/<token>")
def vista_consejo(token):
    """Public, read-only: whoever holds a live link sees the council page. No session, no personal data."""
    from services import comunidades_transparencia as transparencia
    response, status = _run(lambda: transparencia.vista_consejo(db.session, token))
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response, status


def _archivo_subido():
    archivo = request.files.get("archivo")
    if archivo is None:
        raise service.ComunidadError("comprobante_archivo_invalido")
    return archivo.read(8 * 1024 * 1024 + 1)


@comunidades_bp.post("/<int:comunidad_id>/gastos/<int:gasto_id>/comprobante")
@token_requerido
def adjuntar_comprobante_gasto(current_user, comunidad_id, gasto_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    return _vida(current_user, actor_principal,
                 lambda t: cuentas.adjuntar_a_gasto(db.session, t, comunidad_id, gasto_id, _archivo_subido()))


@comunidades_bp.post("/<int:comunidad_id>/facturas/<int:factura_id>/comprobante")
@token_requerido
def adjuntar_comprobante_factura(current_user, comunidad_id, factura_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    return _vida(current_user, actor_principal,
                 lambda t: cuentas.adjuntar_a_factura(db.session, t, comunidad_id, factura_id, _archivo_subido()))


@comunidades_bp.get("/<int:comunidad_id>/gastos/<int:gasto_id>/comprobante")
@token_requerido
def ver_comprobante_gasto(current_user, comunidad_id, gasto_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    return _vida(current_user, actor_principal, write=False, commit=False,
                 work=lambda t: cuentas.comprobante_panel(db.session, t, comunidad_id, gasto_id=gasto_id))


@comunidades_bp.get("/<int:comunidad_id>/facturas/<int:factura_id>/comprobante")
@token_requerido
def ver_comprobante_factura(current_user, comunidad_id, factura_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    return _vida(current_user, actor_principal, write=False, commit=False,
                 work=lambda t: cuentas.comprobante_panel(db.session, t, comunidad_id, factura_id=factura_id))


@comunidades_bp.get("/<int:comunidad_id>/cuentas/enlace")
@token_requerido
def enlace_cuentas(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    def work(t):
        service._comunidad(db.session, t, comunidad_id)
        return {"url": cuentas.enlace(t, comunidad_id)}
    return _vida(current_user, actor_principal, work, write=False, commit=False)


def _en_idioma(datos: dict) -> dict:
    """Portal answers with the system's labels in the language the page asks for (es, pt, en)."""
    from services.comunidades_idiomas import IDIOMAS, traducir
    pedido = (request.args.get("idioma") or "")[:2].lower()
    return traducir(datos, pedido) if pedido in IDIOMAS else datos


def _publica(response, status):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response, status


@comunidades_bp.get("/cuentas/<token>")
def vista_cuentas(token):
    """Public, read-only: every expense of the issued months, with its receipt. No personal data."""
    from services import comunidades_cuentas as cuentas
    periodo = request.args.get("periodo")
    return _publica(*_run(lambda: cuentas.vista(db.session, token, periodo if isinstance(periodo, str) else None)))


@comunidades_bp.get("/novedades/<token>")
def vista_novedades(token):
    """Public, read-only: the community's month at a glance, to share in its WhatsApp group. No personal data."""
    from services.comunidades_novedades import novedades
    return _publica(*_run(lambda: novedades(db.session, token)))


@comunidades_bp.get("/cuentas/<token>/gastos/<int:gasto_id>/comprobante")
def comprobante_cuentas(token, gasto_id):
    from services import comunidades_cuentas as cuentas
    return _publica(*_run(lambda: cuentas.ver_comprobante(db.session, token, gasto_id)))


@comunidades_bp.get("/<int:comunidad_id>/planes")
@token_requerido
def ver_planes(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_planes as planes
    return _vida(current_user, actor_principal, lambda t: {"planes": planes.planes(db.session, t, comunidad_id)}, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/planes")
@token_requerido
def crear_plan(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_planes as planes
    return _dinero(current_user, actor_principal, "comunidad_plan_pago_creado",
                   lambda tenant_id, actor: planes.crear(db.session, tenant_id, comunidad_id, _body(), autor_id=actor))


@comunidades_bp.post("/<int:comunidad_id>/planes/<int:plan_id>/anular")
@token_requerido
def anular_plan(current_user, comunidad_id, plan_id, actor_principal=None):
    from services import comunidades_planes as planes
    return _dinero(current_user, actor_principal, "comunidad_plan_pago_anulado",
                   lambda tenant_id, actor: planes.anular(db.session, tenant_id, comunidad_id, plan_id))


@comunidades_bp.get("/<int:comunidad_id>/rendicion")
@token_requerido
def rendicion_de_cuentas(current_user, comunidad_id, actor_principal=None):
    """The period's account: income, expenses, what is owed at the close and the loose ends."""
    from services.comunidades_rendicion import rendicion
    desde, hasta = request.args.get("desde"), request.args.get("hasta")
    return _vida(current_user, actor_principal, lambda t: rendicion(db.session, t, comunidad_id, desde, hasta), write=False, commit=False)


@comunidades_bp.get("/vecino/<token>")
def portal_vecino(token):
    """Public with a personal signed link: the neighbour's places, and nothing of anyone else."""
    from services.comunidades_portal import vista_portal
    return _publica(*_run(lambda: _en_idioma(vista_portal(db.session, token))))


@comunidades_bp.get("/<int:comunidad_id>/obras")
@token_requerido
def ver_obras(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_obras as obras
    return _vida(current_user, actor_principal, lambda t: {"obras": obras.obras(db.session, t, comunidad_id), "estados": obras.ESTADOS},
                 write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/obras")
@token_requerido
def crear_obra(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_obras as obras
    return _vida(current_user, actor_principal,
                 lambda t: obras.crear(db.session, t, comunidad_id, _body(), autor_id=getattr(current_user, "id", None)))


@comunidades_bp.post("/<int:comunidad_id>/obras/<int:obra_id>/presupuestos")
@token_requerido
def obra_presupuesto(current_user, comunidad_id, obra_id, actor_principal=None):
    from services import comunidades_presupuestos as presupuestos
    data = _body()
    return _vida(current_user, actor_principal, lambda t: presupuestos.agregar(db.session, t, comunidad_id, obra_id, data))


@comunidades_bp.post("/<int:comunidad_id>/obras/<int:obra_id>/presupuestos/votar")
@token_requerido
def obra_presupuestos_votar(current_user, comunidad_id, obra_id, actor_principal=None):
    from services import comunidades_presupuestos as presupuestos
    return _vida(current_user, actor_principal, lambda t: presupuestos.votar(db.session, t, comunidad_id, obra_id))


@comunidades_bp.post("/<int:comunidad_id>/obras/<int:obra_id>/presupuestos/<int:presupuesto_id>/<accion>")
@token_requerido
def obra_presupuesto_accion(current_user, comunidad_id, obra_id, presupuesto_id, accion, actor_principal=None):
    from services import comunidades_presupuestos as presupuestos
    if accion not in ("elegir", "quitar"):
        return _error("presupuesto_campo_invalido", 400)
    obrar = presupuestos.elegir if accion == "elegir" else presupuestos.quitar
    return _vida(current_user, actor_principal, lambda t: obrar(db.session, t, comunidad_id, obra_id, presupuesto_id))


@comunidades_bp.post("/<int:comunidad_id>/obras/<int:obra_id>/novedades")
@token_requerido
def avanzar_obra(current_user, comunidad_id, obra_id, actor_principal=None):
    from services import comunidades_obras as obras
    return _vida(current_user, actor_principal, lambda t: obras.avanzar(db.session, t, comunidad_id, obra_id, _body()))


@comunidades_bp.post("/<int:comunidad_id>/obras/<int:obra_id>/fotos")
@token_requerido
def foto_obra(current_user, comunidad_id, obra_id, actor_principal=None):
    from services import comunidades_obras as obras
    return _vida(current_user, actor_principal, lambda t: obras.agregar_foto(
        db.session, t, comunidad_id, obra_id, request.form.get("momento"), _archivo_subido()))


@comunidades_bp.get("/<int:comunidad_id>/obras/<int:obra_id>/fotos/<int:n>")
@token_requerido
def ver_foto_obra(current_user, comunidad_id, obra_id, n, actor_principal=None):
    from services import comunidades_obras as obras
    return _vida(current_user, actor_principal, lambda t: obras.ver_foto(db.session, t, comunidad_id, obra_id, n),
                 write=False, commit=False)


@comunidades_bp.get("/vecino/<token>/obras/<int:comunidad_id>/<int:obra_id>/fotos/<int:n>")
def portal_foto_obra(token, comunidad_id, obra_id, n):
    from services.comunidades_portal import foto_obra
    return _publica(*_run(lambda: foto_obra(db.session, token, comunidad_id, obra_id, n)))


@comunidades_bp.get("/<int:comunidad_id>/vencimientos")
@token_requerido
def ver_vencimientos(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vencimientos as v
    return _vida(current_user, actor_principal, lambda t: v.vencimientos(db.session, t, comunidad_id), write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/vencimientos")
@token_requerido
def crear_vencimiento(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_vencimientos as v
    return _vida(current_user, actor_principal, lambda t: v.crear(db.session, t, comunidad_id, _body(), autor_id=getattr(current_user, "id", None)))


@comunidades_bp.post("/<int:comunidad_id>/vencimientos/<int:vencimiento_id>/hecho")
@token_requerido
def vencimiento_hecho(current_user, comunidad_id, vencimiento_id, actor_principal=None):
    from services import comunidades_vencimientos as v
    datos = request.get_json(silent=True) if request.is_json else None
    return _vida(current_user, actor_principal, lambda t: v.hecho(db.session, t, comunidad_id, vencimiento_id, datos))


@comunidades_bp.post("/<int:comunidad_id>/vencimientos/<int:vencimiento_id>/quitar")
@token_requerido
def vencimiento_quitar(current_user, comunidad_id, vencimiento_id, actor_principal=None):
    from services import comunidades_vencimientos as v
    return _vida(current_user, actor_principal, lambda t: v.quitar(db.session, t, comunidad_id, vencimiento_id))


@comunidades_bp.get("/tablero/prioridades")
@token_requerido
def tablero_prioridades(current_user, actor_principal=None):
    """Today's to-do list for the administration, worked out from the data."""
    from services.comunidades_prioridades import prioridades
    return _vida(current_user, actor_principal, lambda t: prioridades(db.session, t, getattr(g, "comunidades_permitidas", None)),
                 write=False, commit=False)


@comunidades_bp.get("/tablero/vencimientos")
@token_requerido
def tablero_vencimientos(current_user, actor_principal=None):
    from services import comunidades_vencimientos as v
    return _vida(current_user, actor_principal, lambda t: v.tablero(db.session, t, getattr(g, "comunidades_permitidas", None)),
                 write=False, commit=False)


@comunidades_bp.get("/<int:comunidad_id>/documentos")
@token_requerido
def ver_documentos(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_documentos as d
    return _vida(current_user, actor_principal, lambda t: {"documentos": d.documentos(db.session, t, comunidad_id),
                 "categorias": {k: {"texto": v[0], "emoji": v[1]} for k, v in d.CATEGORIAS.items()}}, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/documentos")
@token_requerido
def subir_documento(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_documentos as d
    visible = (request.form.get("visible") or "si").strip().lower() not in ("no", "false", "0")
    return _vida(current_user, actor_principal, lambda t: d.subir(db.session, t, comunidad_id, request.form.get("titulo"),
                 request.form.get("categoria"), visible, _archivo_subido(), autor_id=getattr(current_user, "id", None)))


@comunidades_bp.post("/<int:comunidad_id>/documentos/<int:documento_id>/<accion>")
@token_requerido
def cambiar_documento(current_user, comunidad_id, documento_id, accion, actor_principal=None):
    from services import comunidades_documentos as d
    return _vida(current_user, actor_principal, lambda t: d.cambiar(db.session, t, comunidad_id, documento_id, accion))


@comunidades_bp.get("/<int:comunidad_id>/documentos/<int:documento_id>/archivo")
@token_requerido
def abrir_documento(current_user, comunidad_id, documento_id, actor_principal=None):
    from services import comunidades_documentos as d
    return _vida(current_user, actor_principal, lambda t: d.abrir(db.session, t, comunidad_id, documento_id), write=False, commit=False)


@comunidades_bp.get("/<int:comunidad_id>/agenda")
@token_requerido
def ver_agenda(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_cuentas as cuentas
    from services import comunidades_documentos as d
    def work(t):
        base = str(request.url_root or "").rstrip("/")
        url = f"{base}/api/v1/comunidades/calendario/{cuentas.token(t, comunidad_id)}.ics"
        return {"eventos": d.eventos(db.session, t, comunidad_id, con_cancelados=True), "calendario": url,
                "tipos": {k: {"texto": v[0], "emoji": v[1]} for k, v in d.TIPOS_EVENTO.items()}}
    return _vida(current_user, actor_principal, work, write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/agenda")
@token_requerido
def crear_evento(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_documentos as d
    return _vida(current_user, actor_principal, lambda t: d.crear_evento(db.session, t, comunidad_id, _body(), autor_id=getattr(current_user, "id", None)))


@comunidades_bp.post("/<int:comunidad_id>/agenda/<int:evento_id>/cancelar")
@token_requerido
def cancelar_evento(current_user, comunidad_id, evento_id, actor_principal=None):
    from services import comunidades_documentos as d
    return _vida(current_user, actor_principal, lambda t: d.cancelar_evento(db.session, t, comunidad_id, evento_id))


@comunidades_bp.get("/calendario/<token>.ics")
def calendario_publico(token):
    """The community's agenda as a calendar feed (Google, Apple, Outlook). No personal data."""
    from flask import Response
    from services import comunidades_cuentas as cuentas
    from services import comunidades_documentos as d
    try:
        comunidad = cuentas._abrir(db.session, token)
        cuerpo = d.ics(db.session, comunidad)
    except service.ComunidadError as exc:
        db.session.rollback()
        return _publica(*_error(exc.code, exc.status))
    except Exception:
        db.session.rollback()
        return _publica(*_error("comunidades_no_disponible", 503))
    respuesta = Response(cuerpo, mimetype="text/calendar")
    respuesta.headers["Content-Disposition"] = 'inline; filename="comunidad.ics"'
    respuesta.headers["X-Robots-Tag"] = "noindex, nofollow"
    respuesta.headers["Cache-Control"] = "public, max-age=900"
    return respuesta


@comunidades_bp.get("/vecino/<token>/documentos/<int:comunidad_id>/<int:documento_id>")
def portal_documento(token, comunidad_id, documento_id):
    from services.comunidades_portal import documento_vecino
    return _publica(*_run(lambda: documento_vecino(db.session, token, comunidad_id, documento_id)))


@comunidades_bp.post("/vecino/<token>/registros")
def portal_registrar(token):
    from services.comunidades_portal import registrar
    return _publica(*_run(lambda: registrar(db.session, token, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/registros/<int:registro_id>/quitar")
def portal_quitar_registro(token, registro_id):
    from services.comunidades_portal import quitar_registro
    return _publica(*_run(lambda: quitar_registro(db.session, token, registro_id, _body()), commit=True))


@comunidades_bp.get("/<int:comunidad_id>/registros")
@token_requerido
def ver_registros(current_user, comunidad_id, actor_principal=None):
    """Vehicles and pets of the community; ?buscar= finds a plate however it is written."""
    from services.comunidades import _comunidad
    from services import comunidades_registros as r
    def work(t):
        _comunidad(db.session, t, comunidad_id)
        return r.de_comunidad(db.session, t, comunidad_id, buscar=request.args.get("buscar"))
    return _vida(current_user, actor_principal, work, write=False, commit=False)


@comunidades_bp.get("/vecino/<token>/oficios")
def portal_oficios(token):
    from services.comunidades_portal import oficios
    return _publica(*_run(lambda: _en_idioma(oficios(db.session, token, request.args.get("comunidad_id", type=int), request.args.get("oficio")))))


@comunidades_bp.post("/vecino/<token>/oficios")
def portal_oficios_recomendar(token):
    from services.comunidades_portal import oficios_recomendar
    return _publica(*_run(lambda: oficios_recomendar(db.session, token, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/oficios/<int:oficio_id>/denunciar")
def portal_oficios_denunciar(token, oficio_id):
    from services.comunidades_portal import oficios_denunciar
    return _publica(*_run(lambda: oficios_denunciar(db.session, token, oficio_id, _body()), commit=True))


@comunidades_bp.get("/tablero/participacion")
@token_requerido
def tablero_participacion(current_user, actor_principal=None):
    """How alive each community is in the last 90 days (an employee sees only theirs)."""
    from services.comunidades import hoy_local
    from services.comunidades_participacion import tablero
    return _vida(current_user, actor_principal, lambda t: tablero(db.session, t, getattr(g, "comunidades_permitidas", None), hoy=hoy_local()),
                 write=False, commit=False)


@comunidades_bp.get("/tablero/uso")
@token_requerido
def tablero_uso(current_user, actor_principal=None):
    """Uso del portal, month by month: active units, paid on time, participation, notices read, claims and neighbourhood life."""
    from services.comunidades import hoy_local
    from services.comunidades_uso import uso
    return _vida(current_user, actor_principal, lambda t: uso(db.session, t, getattr(g, "comunidades_permitidas", None),
                 hoy=hoy_local(), comunidad_id=request.args.get("comunidad_id", type=int)), write=False, commit=False)


@comunidades_bp.get("/oficios")
@token_requerido
def ver_oficios(current_user, actor_principal=None):
    from services import comunidades_oficios as o
    return _vida(current_user, actor_principal, lambda t: o.moderacion(db.session, t), write=False, commit=False)


@comunidades_bp.post("/oficios/<int:oficio_id>/<accion>")
@token_requerido
def moderar_oficio(current_user, oficio_id, accion, actor_principal=None):
    from services import comunidades_oficios as o
    def work(t):
        # The network is shared by every community: only someone who sees them all moderates it.
        if getattr(g, "comunidades_permitidas", None) is not None:
            raise service.ComunidadError("comunidad_no_permitida", 403)
        return o.moderar(db.session, t, oficio_id, accion)
    return _vida(current_user, actor_principal, work)


@comunidades_bp.get("/vecino/<token>/mercado")
def portal_mercado(token):
    from services.comunidades_portal import mercado
    comunidad_id = request.args.get("comunidad_id", type=int)
    return _publica(*_run(lambda: _en_idioma(mercado(db.session, token, comunidad_id)), commit=False))


@comunidades_bp.post("/vecino/<token>/mercado")
def portal_mercado_publicar(token):
    from services.comunidades_portal import mercado_publicar
    return _publica(*_run(lambda: mercado_publicar(db.session, token, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/mercado/<int:publicacion_id>")
def portal_mercado_accion(token, publicacion_id):
    from services.comunidades_portal import mercado_accion
    return _publica(*_run(lambda: mercado_accion(db.session, token, publicacion_id, _body()), commit=True))


@comunidades_bp.post("/vecino/<token>/mercado/<int:publicacion_id>/fotos")
def portal_mercado_foto(token, publicacion_id):
    from services.comunidades_portal import mercado_foto
    return _publica(*_run(lambda: mercado_foto(db.session, token, request.form.get("comunidad_id", type=int),
                                               publicacion_id, _archivo_subido()), commit=True))


@comunidades_bp.get("/vecino/<token>/mercado/<int:publicacion_id>/fotos/<int:n>")
def portal_mercado_ver_foto(token, publicacion_id, n):
    from services.comunidades_portal import mercado_ver_foto
    return _publica(*_run(lambda: mercado_ver_foto(db.session, token, request.args.get("comunidad_id", type=int), publicacion_id, n)))


@comunidades_bp.get("/<int:comunidad_id>/mercado")
@token_requerido
def ver_mercado(current_user, comunidad_id, actor_principal=None):
    from services import comunidades_mercado as m
    return _vida(current_user, actor_principal, lambda t: m.moderacion(db.session, t, comunidad_id), write=False, commit=False)


@comunidades_bp.post("/<int:comunidad_id>/mercado/<int:publicacion_id>/<accion>")
@token_requerido
def moderar_mercado(current_user, comunidad_id, publicacion_id, accion, actor_principal=None):
    from services import comunidades_mercado as m
    return _vida(current_user, actor_principal, lambda t: m.moderar(db.session, t, comunidad_id, publicacion_id, accion))


@comunidades_bp.post("/vecino/<token>/votar")
def portal_votar(token):
    from services.comunidades_portal import votar
    return _publica(*_run(lambda: _en_idioma(votar(db.session, token, _body())), commit=True))


@comunidades_bp.post("/vecino/<token>/leidos")
def portal_leidos(token):
    from services.comunidades_portal import leer_avisos
    return _publica(*_run(lambda: leer_avisos(db.session, token, _body()), commit=True))


@comunidades_bp.get("/<int:comunidad_id>/portal/invitaciones")
@token_requerido
def invitaciones_portal(current_user, comunidad_id, actor_principal=None):
    """Everyone's portal link with the invitation text, for the administration to send from its own WhatsApp."""
    from services.comunidades_portal import invitaciones
    return _vida(current_user, actor_principal, lambda t: invitaciones(db.session, t, comunidad_id), write=False, commit=False)


@comunidades_bp.get("/<int:comunidad_id>/personas/<int:persona_id>/portal")
@token_requerido
def enlace_portal_persona(current_user, comunidad_id, persona_id, actor_principal=None):
    """The administration copies a neighbour's portal link to send it by its own means."""
    from models_comunidades import ComunidadPersona
    from services.comunidades_portal import enlace
    def work(t):
        persona = db.session.scalar(select(ComunidadPersona).where(ComunidadPersona.id == persona_id,
            ComunidadPersona.tenant_id == t, ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.estado == "activa"))
        if persona is None or not persona.telefono:
            raise service.ComunidadError("persona_sin_telefono", 404)
        return {"url": enlace(t, persona.telefono)}
    return _vida(current_user, actor_principal, work, write=False, commit=False)
