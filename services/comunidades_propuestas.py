"""Propuestas de vecinos: ideas for the community that other units back, answered by the administration.

Anyone with a place in the community proposes (a few open at a time) and backs other proposals once
per unit. Neighbours never see who proposed or who backed: only the count. When the backing reaches a
quarter of the units the proposal is marked ready to take to the assembly. The administration answers
with a state and a short reply, or hides it.
"""
from __future__ import annotations

import math

from sqlalchemy import func, select

from models_comunidades import ComunidadApoyo, ComunidadPropuesta, ComunidadUnidad
from services.comunidades import ComunidadError

ESTADOS = {"abierta": "Juntando apoyos", "en_estudio": "La administración la está estudiando",
           "aceptada": "Aceptada", "descartada": "No se hará", "oculta": "Oculta"}
VISIBLES = ("abierta", "en_estudio", "aceptada", "descartada")
ABIERTAS_POR_UNIDAD = 3
UMBRAL_ASAMBLEA = 0.25


def _texto(valor, limite, *, requerido=False):
    if valor is None and not requerido:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > limite:
        raise ComunidadError("propuesta_campo_invalido")
    return valor.strip()


def _unidades(session, tenant_id: int, comunidad_id: int) -> dict[int, str]:
    return dict(session.execute(select(ComunidadUnidad.id, ComunidadUnidad.codigo).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id, ComunidadUnidad.estado == "activa")).all())


def _apoyos(session, tenant_id: int, ids: list[int]) -> dict[int, list[int]]:
    salida: dict[int, list[int]] = {i: [] for i in ids}
    if ids:
        for pid, uid in session.execute(select(ComunidadApoyo.propuesta_id, ComunidadApoyo.unidad_id)
                                        .where(ComunidadApoyo.tenant_id == tenant_id, ComunidadApoyo.propuesta_id.in_(ids))):
            salida[pid].append(uid)
    return salida


def _vista(row, apoyos: list[int], total_unidades: int, *, unidad_id: int | None = None, unidades: dict | None = None) -> dict:
    meta = max(1, math.ceil(total_unidades * UMBRAL_ASAMBLEA))
    vista = {"id": row.id, "titulo": row.titulo, "detalle": row.detalle, "estado": row.estado, "estado_texto": ESTADOS.get(row.estado, row.estado),
             "respuesta": row.respuesta, "fecha": row.created_at.date().isoformat() if row.created_at else None,
             "apoyos": len(apoyos), "meta": meta, "para_asamblea": len(apoyos) >= meta}
    if unidad_id is not None:
        vista.update(mia=row.unidad_id == unidad_id, apoyada=unidad_id in apoyos)
    if unidades is not None:
        vista["unidad"] = unidades.get(row.unidad_id)
    return vista


def de_comunidad(session, tenant_id: int, comunidad_id: int, *, unidad_id: int | None = None, panel: bool = False) -> list[dict]:
    """Neighbours see the visible ones (count only); the panel also sees hidden ones and who proposed."""
    estados = tuple(ESTADOS) if panel else VISIBLES
    rows = session.scalars(select(ComunidadPropuesta).where(ComunidadPropuesta.tenant_id == tenant_id,
        ComunidadPropuesta.comunidad_id == comunidad_id, ComunidadPropuesta.estado.in_(estados))
        .order_by(ComunidadPropuesta.created_at.desc(), ComunidadPropuesta.id.desc()).limit(60)).all()
    unidades = _unidades(session, tenant_id, comunidad_id)
    apoyos = _apoyos(session, tenant_id, [r.id for r in rows])
    vistas = [_vista(r, apoyos[r.id], len(unidades), unidad_id=unidad_id, unidades=unidades if panel else None) for r in rows]
    orden = {"abierta": 0, "en_estudio": 1, "aceptada": 2, "descartada": 3, "oculta": 4}
    return sorted(vistas, key=lambda v: (orden.get(v["estado"], 9), -v["apoyos"]))


def proponer(session, tenant_id: int, comunidad_id: int, unidad_id: int, data) -> dict:
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "titulo", "detalle"}:
        raise ComunidadError("propuesta_campo_invalido")
    titulo = _texto(data.get("titulo"), 120, requerido=True)
    detalle = _texto(data.get("detalle"), 1000)
    abiertas = session.scalar(select(func.count(ComunidadPropuesta.id)).where(ComunidadPropuesta.tenant_id == tenant_id,
        ComunidadPropuesta.unidad_id == unidad_id, ComunidadPropuesta.estado.in_(("abierta", "en_estudio")))) or 0
    if abiertas >= ABIERTAS_POR_UNIDAD:
        raise ComunidadError("propuesta_demasiadas", 409)
    row = ComunidadPropuesta(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad_id, titulo=titulo, detalle=detalle)
    session.add(row)
    session.flush()
    return _vista(row, [], len(_unidades(session, tenant_id, comunidad_id)), unidad_id=unidad_id)


def _propuesta(session, tenant_id: int, comunidad_id: int, propuesta_id: int) -> ComunidadPropuesta:
    row = session.scalar(select(ComunidadPropuesta).where(ComunidadPropuesta.id == propuesta_id,
        ComunidadPropuesta.tenant_id == tenant_id, ComunidadPropuesta.comunidad_id == comunidad_id))
    if row is None:
        raise ComunidadError("propuesta_no_encontrada", 404)
    return row


def apoyar(session, tenant_id: int, comunidad_id: int, unidad_id: int, propuesta_id: int) -> dict:
    """Backs it, or takes the backing back if it was already there. Not one's own, and only while it is collecting."""
    row = _propuesta(session, tenant_id, comunidad_id, propuesta_id)
    if row.estado != "abierta":
        raise ComunidadError("propuesta_cerrada", 409)
    if row.unidad_id == unidad_id:
        raise ComunidadError("propuesta_propia", 409)
    existente = session.scalar(select(ComunidadApoyo).where(ComunidadApoyo.propuesta_id == row.id, ComunidadApoyo.unidad_id == unidad_id))
    if existente is not None:
        session.delete(existente)
    else:
        session.add(ComunidadApoyo(tenant_id=tenant_id, propuesta_id=row.id, unidad_id=unidad_id))
    session.flush()
    return _vista(row, _apoyos(session, tenant_id, [row.id])[row.id], len(_unidades(session, tenant_id, comunidad_id)), unidad_id=unidad_id)


def responder(session, tenant_id: int, comunidad_id: int, propuesta_id: int, data) -> dict:
    """The administration moves it along (en estudio, aceptada, no se hará, oculta) with an optional answer."""
    if not isinstance(data, dict) or set(data) - {"estado", "respuesta"} or data.get("estado") not in ESTADOS:
        raise ComunidadError("propuesta_campo_invalido")
    row = _propuesta(session, tenant_id, comunidad_id, propuesta_id)
    row.estado = data["estado"]
    if "respuesta" in data:
        row.respuesta = _texto(data.get("respuesta"), 1000) if data.get("respuesta") else None
    session.flush()
    unidades = _unidades(session, tenant_id, comunidad_id)
    return _vista(row, _apoyos(session, tenant_id, [row.id])[row.id], len(unidades), unidades=unidades)
