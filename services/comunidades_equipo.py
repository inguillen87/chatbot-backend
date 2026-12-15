"""The administration's team: which communities each employee may see or operate.

An administration with hundreds of buildings has people who work on some of them. The
owner (tenant admin) sees and does everything; an employee sees only the communities
granted to them, and changes things only where the grant says «operar». No grant means
no access: the safe default for a new employee.
"""
from __future__ import annotations

from sqlalchemy import select

from models import User
from models_comunidades import Comunidad, ComunidadAcceso
from services.comunidades import ComunidadError

NIVELES = ("ver", "operar")


def accesos_de(session, tenant_id: int, user_id: int) -> dict[int, str]:
    return {cid: nivel for cid, nivel in session.execute(select(ComunidadAcceso.comunidad_id, ComunidadAcceso.nivel)
        .where(ComunidadAcceso.tenant_id == tenant_id, ComunidadAcceso.user_id == user_id)).all()}


def equipo(session, tenant_id: int) -> dict:
    comunidades = session.execute(select(Comunidad.id, Comunidad.nombre, Comunidad.tipo).where(
        Comunidad.tenant_id == tenant_id).order_by(Comunidad.nombre)).all()
    # Plain columns only: the User model eagerly loads collections we do not need here.
    personas = session.execute(select(User.id, User.name, User.email, User.rol, User.es_empleado)
        .where(User.tenant_id == tenant_id).order_by(User.name)).all()
    miembros = []
    for user in personas:
        rol = str(user.rol or "")
        if rol not in ("admin", "empleado") and not user.es_empleado:
            continue
        es_admin = rol == "admin" and not user.es_empleado
        miembros.append({"id": user.id, "nombre": user.name, "email": user.email,
                         "rol": "administrador" if es_admin else "empleado",
                         "accesos": [] if es_admin else [{"comunidad_id": c, "nivel": n}
                                                          for c, n in sorted(accesos_de(session, tenant_id, user.id).items())]})
    return {"miembros": miembros,
            "comunidades": [{"id": cid, "nombre": nombre, "tipo": tipo} for cid, nombre, tipo in comunidades]}


def asignar(session, tenant_id: int, user_id: int, accesos) -> dict:
    """Replaces the employee's grants with the given list."""
    user = session.get(User, user_id)
    if user is None or user.tenant_id != tenant_id:
        raise ComunidadError("equipo_persona_no_encontrada", 404)
    if str(getattr(user, "rol", "")) == "admin" and not getattr(user, "es_empleado", False):
        raise ComunidadError("equipo_administrador_ve_todo")
    if not isinstance(accesos, list) or len(accesos) > 2000:
        raise ComunidadError("equipo_accesos_invalidos")
    propias = set(session.scalars(select(Comunidad.id).where(Comunidad.tenant_id == tenant_id)))
    nuevos: dict[int, str] = {}
    for item in accesos:
        if not isinstance(item, dict) or set(item) - {"comunidad_id", "nivel"}:
            raise ComunidadError("equipo_accesos_invalidos")
        cid, nivel = item.get("comunidad_id"), item.get("nivel")
        if type(cid) is not int or cid not in propias or nivel not in NIVELES:
            raise ComunidadError("equipo_accesos_invalidos")
        nuevos[cid] = nivel
    actuales = {a.comunidad_id: a for a in session.scalars(select(ComunidadAcceso).where(
        ComunidadAcceso.tenant_id == tenant_id, ComunidadAcceso.user_id == user_id))}
    for cid, fila in actuales.items():
        if cid not in nuevos:
            session.delete(fila)
        else:
            fila.nivel = nuevos[cid]
    for cid, nivel in nuevos.items():
        if cid not in actuales:
            session.add(ComunidadAcceso(tenant_id=tenant_id, user_id=user_id, comunidad_id=cid, nivel=nivel))
    session.flush()
    return {"accesos": [{"comunidad_id": c, "nivel": n} for c, n in sorted(nuevos.items())]}
