"""Actividades e inscripciones: classes and activities with places, a waiting list and a roster.

The administration (or the club's office) creates each activity: when, where, who runs it, how many
places and, if any, the monthly fee shown for information. A neighbour signs up the people of their
own unit by name (themselves, a child) from the portal. When it is full they join the waiting list,
and whoever is first moves in the moment a place frees up. Neighbours see how many places are left,
never who else is signed up; the roster is for the administration. No payment is taken here.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models_comunidades import ComunidadActividad, ComunidadInscripcion, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad

VIVAS = ("inscripta", "espera")
POR_UNIDAD = 6  # people one unit can have signed up to the same activity


def _texto(valor, largo, *, requerido=False):
    texto = " ".join(str(valor or "").split())
    if (requerido and not texto) or len(texto) > largo:
        raise ComunidadError("actividad_campo_invalido")
    return texto or None


def _inscripciones(session, tenant_id: int, ids: list[int]) -> dict[int, list]:
    salida: dict[int, list] = {i: [] for i in ids}
    if ids:
        for row in session.scalars(select(ComunidadInscripcion).where(ComunidadInscripcion.tenant_id == tenant_id,
                ComunidadInscripcion.actividad_id.in_(ids), ComunidadInscripcion.estado.in_(VIVAS)).order_by(ComunidadInscripcion.id)):
            salida[row.actividad_id].append(row)
    return salida


def _vista(row, inscripciones: list, *, unidad_id: int | None = None, unidades: dict | None = None) -> dict:
    adentro = [i for i in inscripciones if i.estado == "inscripta"]
    espera = [i for i in inscripciones if i.estado == "espera"]
    vista = {"id": row.id, "nombre": row.nombre, "detalle": row.detalle, "horario": row.horario, "lugar": row.lugar,
             "a_cargo": row.a_cargo, "cupo": row.cupo, "cuota": str(row.cuota) if row.cuota is not None else None, "estado": row.estado,
             "inscriptos": len(adentro), "en_espera": len(espera),
             "quedan": None if row.cupo is None else max(0, row.cupo - len(adentro))}
    if unidad_id is not None:
        vista["mias"] = [{"id": i.id, "nombre": i.nombre, "estado": i.estado,
                          "puesto": espera.index(i) + 1 if i.estado == "espera" else None}
                         for i in inscripciones if i.unidad_id == unidad_id]
    if unidades is not None:
        vista["lista"] = [{"id": i.id, "nombre": i.nombre, "unidad": unidades.get(i.unidad_id), "estado": i.estado} for i in inscripciones]
    return vista


def de_comunidad(session, tenant_id: int, comunidad_id: int, *, unidad_id: int | None = None, panel: bool = False) -> list[dict]:
    estados = ("activa", "pausada") if panel else ("activa",)
    rows = session.scalars(select(ComunidadActividad).where(ComunidadActividad.tenant_id == tenant_id,
        ComunidadActividad.comunidad_id == comunidad_id, ComunidadActividad.estado.in_(estados))
        .order_by(ComunidadActividad.nombre, ComunidadActividad.id).limit(60)).all()
    inscripciones = _inscripciones(session, tenant_id, [r.id for r in rows])
    unidades = None
    if panel:
        unidades = dict(session.execute(select(ComunidadUnidad.id, ComunidadUnidad.codigo).where(
            ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad_id)).all())
    return [_vista(r, inscripciones[r.id], unidad_id=unidad_id, unidades=unidades) for r in rows]


def crear(session, tenant_id: int, comunidad_id: int, data) -> dict:
    if not isinstance(data, dict) or set(data) - {"nombre", "detalle", "horario", "lugar", "a_cargo", "cupo", "cuota"}:
        raise ComunidadError("actividad_campo_invalido")
    _comunidad(session, tenant_id, comunidad_id)
    cupo, cuota = data.get("cupo"), None
    if cupo is not None and (isinstance(cupo, bool) or not isinstance(cupo, int) or not 1 <= cupo <= 5000):
        raise ComunidadError("actividad_campo_invalido")
    if data.get("cuota") not in (None, ""):
        try:
            cuota = Decimal(str(data["cuota"]).replace(",", ".").strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise ComunidadError("actividad_campo_invalido") from None
        if isinstance(data["cuota"], bool) or not cuota.is_finite() or not 0 <= cuota < Decimal("1e12"):
            raise ComunidadError("actividad_campo_invalido")
    row = ComunidadActividad(tenant_id=tenant_id, comunidad_id=comunidad_id, nombre=_texto(data.get("nombre"), 120, requerido=True),
                             detalle=_texto(data.get("detalle"), 300), horario=_texto(data.get("horario"), 120),
                             lugar=_texto(data.get("lugar"), 120), a_cargo=_texto(data.get("a_cargo"), 120), cupo=cupo, cuota=cuota)
    session.add(row)
    session.flush()
    return {"actividad": _vista(row, [], unidades={})}


def _actividad(session, tenant_id, comunidad_id, actividad_id, *, bloquear=False):
    consulta = select(ComunidadActividad).where(ComunidadActividad.id == actividad_id, ComunidadActividad.tenant_id == tenant_id,
                                                ComunidadActividad.comunidad_id == comunidad_id)
    row = session.scalar(consulta.with_for_update() if bloquear else consulta)
    if row is None or row.estado == "cerrada":
        raise ComunidadError("actividad_no_encontrada", 404)
    return row


def cambiar(session, tenant_id: int, comunidad_id: int, actividad_id: int, accion: str) -> dict:
    """Pause (no new sign-ups), resume, or close for good."""
    if accion not in ("pausar", "activar", "cerrar"):
        raise ComunidadError("actividad_campo_invalido")
    row = _actividad(session, tenant_id, comunidad_id, actividad_id, bloquear=True)
    row.estado = {"pausar": "pausada", "activar": "activa", "cerrar": "cerrada"}[accion]
    session.flush()
    return {"estado": row.estado}


def inscribir(session, tenant_id: int, comunidad_id: int, unidad_id: int, actividad_id: int, nombre) -> dict:
    row = _actividad(session, tenant_id, comunidad_id, actividad_id, bloquear=True)
    if row.estado != "activa":
        raise ComunidadError("actividad_pausada", 409)
    nombre = _texto(nombre, 120, requerido=True)
    vivas = _inscripciones(session, tenant_id, [row.id])[row.id]
    propias = [i for i in vivas if i.unidad_id == unidad_id]
    if any(i.nombre.lower() == nombre.lower() for i in propias):
        raise ComunidadError("inscripcion_repetida", 409)
    if len(propias) >= POR_UNIDAD:
        raise ComunidadError("inscripcion_demasiadas", 409)
    adentro = sum(1 for i in vivas if i.estado == "inscripta")
    estado = "espera" if row.cupo is not None and adentro >= row.cupo else "inscripta"
    session.add(ComunidadInscripcion(tenant_id=tenant_id, comunidad_id=comunidad_id, actividad_id=row.id, unidad_id=unidad_id,
                                     nombre=nombre, estado=estado))
    session.flush()
    return _vista(row, _inscripciones(session, tenant_id, [row.id])[row.id], unidad_id=unidad_id)


def baja(session, tenant_id: int, comunidad_id: int, actividad_id: int, inscripcion_id: int, *, unidad_id: int | None = None) -> dict:
    """Drops a sign-up (the neighbour their own, the administration anyone's); the first one waiting takes the place."""
    row = _actividad(session, tenant_id, comunidad_id, actividad_id, bloquear=True)
    vivas = _inscripciones(session, tenant_id, [row.id])[row.id]
    inscripcion = next((i for i in vivas if i.id == inscripcion_id and (unidad_id is None or i.unidad_id == unidad_id)), None)
    if inscripcion is None:
        raise ComunidadError("inscripcion_no_encontrada", 404)
    liberaba = inscripcion.estado == "inscripta"
    inscripcion.estado = "baja"
    promovida = None
    if liberaba:
        promovida = next((i for i in vivas if i.estado == "espera"), None)
        if promovida is not None:
            promovida.estado = "inscripta"
    session.flush()
    vista = _vista(row, _inscripciones(session, tenant_id, [row.id])[row.id], unidad_id=unidad_id)
    return {"actividad": vista, "entro": promovida.nombre if promovida is not None else None}
