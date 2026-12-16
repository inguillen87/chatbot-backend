"""Vehículos y mascotas: what each unit registers for the gate and the administration.

Neighbours add and remove their own from the portal. The administration (and the gate, through
the panel) can search a plate across the community. Nobody else sees them.
"""
from __future__ import annotations

import re

from sqlalchemy import select

from models_comunidades import ComunidadRegistro, ComunidadUnidad
from services.comunidades import ComunidadError

TIPOS = {"vehiculo": ("Vehículo", "🚗"), "mascota": ("Mascota", "🐾")}
MAXIMO_POR_UNIDAD = 10


def patente(valor: str) -> str:
    """Plates compared without spaces, dashes or case: «ab 123 cd» = «AB123CD»."""
    return re.sub(r"[^A-Z0-9]", "", str(valor or "").upper())


def _vista(row: ComunidadRegistro, unidad: str | None = None) -> dict:
    nombre, emoji = TIPOS.get(row.tipo, ("Otro", "📌"))
    return {"id": row.id, "tipo": row.tipo, "tipo_texto": nombre, "emoji": emoji, "nombre": row.nombre, "detalle": row.detalle,
            "unidad_id": row.unidad_id, "unidad": unidad}


def de_unidad(session, tenant_id: int, unidad_id: int) -> list[dict]:
    return [_vista(r) for r in session.scalars(select(ComunidadRegistro).where(ComunidadRegistro.tenant_id == tenant_id,
            ComunidadRegistro.unidad_id == unidad_id, ComunidadRegistro.estado == "activo").order_by(ComunidadRegistro.tipo, ComunidadRegistro.id))]


def agregar(session, tenant_id: int, comunidad_id: int, unidad_id: int, data: dict) -> dict:
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "tipo", "nombre", "detalle"}:
        raise ComunidadError("registro_campo_invalido")
    tipo = data.get("tipo")
    if tipo not in TIPOS:
        raise ComunidadError("registro_campo_invalido")
    nombre, detalle = data.get("nombre"), data.get("detalle")
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre.strip()) > 40:
        raise ComunidadError("registro_nombre_invalido")
    if detalle is not None and (not isinstance(detalle, str) or len(detalle.strip()) > 120):
        raise ComunidadError("registro_campo_invalido")
    nombre = patente(nombre) if tipo == "vehiculo" else " ".join(nombre.split())
    if tipo == "vehiculo" and not 5 <= len(nombre) <= 10:
        raise ComunidadError("registro_patente_invalida")
    cuantos = len(de_unidad(session, tenant_id, unidad_id))
    if cuantos >= MAXIMO_POR_UNIDAD:
        raise ComunidadError("registro_demasiados", 409)
    row = ComunidadRegistro(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad_id, tipo=tipo, nombre=nombre,
                            detalle=(" ".join(detalle.split()) or None) if detalle else None, estado="activo")
    session.add(row)
    session.flush()
    return {"registro": _vista(row)}


def quitar(session, tenant_id: int, unidad_id: int, registro_id: int) -> dict:
    row = session.scalar(select(ComunidadRegistro).where(ComunidadRegistro.id == registro_id, ComunidadRegistro.tenant_id == tenant_id,
                                                         ComunidadRegistro.unidad_id == unidad_id).with_for_update())
    if row is None:
        raise ComunidadError("registro_no_encontrado", 404)
    row.estado = "baja"
    session.flush()
    return {"registro": {"id": row.id, "estado": row.estado}}


def de_comunidad(session, tenant_id: int, comunidad_id: int, *, buscar: str | None = None) -> dict:
    query = (select(ComunidadRegistro, ComunidadUnidad.codigo).join(ComunidadUnidad, ComunidadUnidad.id == ComunidadRegistro.unidad_id)
             .where(ComunidadRegistro.tenant_id == tenant_id, ComunidadRegistro.comunidad_id == comunidad_id, ComunidadRegistro.estado == "activo"))
    filas = [_vista(r, codigo) for r, codigo in session.execute(query.order_by(ComunidadUnidad.codigo, ComunidadRegistro.tipo).limit(1000))]
    if buscar:
        clave, texto = patente(buscar), " ".join(str(buscar).lower().split())
        filas = [f for f in filas if (clave and clave in patente(f["nombre"])) or texto in f["nombre"].lower() or texto in (f["detalle"] or "").lower()]
    return {"registros": filas[:300], "vehiculos": sum(1 for f in filas if f["tipo"] == "vehiculo"),
            "mascotas": sum(1 for f in filas if f["tipo"] == "mascota")}
