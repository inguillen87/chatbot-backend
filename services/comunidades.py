"""Communities: structure (communities and their units) for one organization.

Every read and write is scoped by ``tenant_id``. Money is not handled here.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, inspect, select

from models_comunidades import TABLES, Comunidad, ComunidadUnidad

TIPOS = {"consorcio": "departamento", "barrio_cerrado": "lote", "club": "socio"}
TIPOS_UNIDAD = {"departamento", "local", "cochera", "baulera", "lote", "casa", "socio", "otro"}
MAX_UNIDADES = 2000
_CODIGO = re.compile(r"^[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñº°ª .\-/]{1,40}$")
_PAIS, _MONEDA = re.compile(r"^[A-Z]{2}$"), re.compile(r"^[A-Z]{3}$")
CIEN = Decimal("100")


class ComunidadError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def schema_status(bind) -> dict:
    present = set(inspect(bind).get_table_names())
    return {table.name: table.name in present for table in TABLES}


def ensure_schema(bind) -> list[str]:
    """Create only this module's missing tables; never alters an existing one."""
    missing = [table for table in TABLES if not schema_status(bind)[table.name]]
    for table in missing:
        table.create(bind=bind, checkfirst=True)
    return [table.name for table in missing]


def _text(value, limit, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ComunidadError("comunidad_campo_invalido")
    return " ".join(value.split())


def crear_comunidad(session, tenant_id: int, data: dict) -> Comunidad:
    if not isinstance(data, dict) or set(data) - {"nombre", "tipo", "direccion", "localidad", "pais", "moneda", "zona_horaria"}:
        raise ComunidadError("comunidad_campo_invalido")
    tipo = data.get("tipo", "consorcio")
    pais, moneda = data.get("pais", "AR"), data.get("moneda", "ARS")
    if tipo not in TIPOS or not isinstance(pais, str) or not _PAIS.fullmatch(pais) \
            or not isinstance(moneda, str) or not _MONEDA.fullmatch(moneda):
        raise ComunidadError("comunidad_campo_invalido")
    nombre = _text(data.get("nombre"), 200, required=True)
    if session.scalar(select(Comunidad.id).where(Comunidad.tenant_id == tenant_id,
                                                 func.lower(Comunidad.nombre) == nombre.lower())) is not None:
        raise ComunidadError("comunidad_nombre_repetido", 409)
    row = Comunidad(tenant_id=tenant_id, tipo=tipo, nombre=nombre, direccion=_text(data.get("direccion"), 300),
                    localidad=_text(data.get("localidad"), 120), pais=pais, moneda=moneda,
                    zona_horaria=_text(data.get("zona_horaria", "America/Argentina/Buenos_Aires"), 64, required=True))
    session.add(row)
    session.flush()
    return row


def _comunidad(session, tenant_id, comunidad_id):
    row = session.scalar(select(Comunidad).where(Comunidad.id == comunidad_id, Comunidad.tenant_id == tenant_id))
    if row is None:
        raise ComunidadError("comunidad_no_encontrada", 404)
    return row


def _coeficiente(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ComunidadError("unidad_coeficiente_invalido")
    try:
        number = Decimal(str(value).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        raise ComunidadError("unidad_coeficiente_invalido") from None
    if not number.is_finite() or number < 0 or number > CIEN or number != number.quantize(Decimal("0.000001")):
        raise ComunidadError("unidad_coeficiente_invalido")
    return number


def cargar_unidades(session, tenant_id: int, comunidad_id: int, unidades) -> dict:
    """Create or update units by their code, all or nothing.

    The coefficients of the community may not add up to more than 100 %.
    """
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(unidades, list) or not 1 <= len(unidades) <= MAX_UNIDADES:
        raise ComunidadError("unidades_lista_invalida")
    por_defecto = TIPOS[comunidad.tipo]
    existentes = {row.codigo.casefold(): row for row in session.scalars(
        select(ComunidadUnidad).where(ComunidadUnidad.comunidad_id == comunidad.id,
                                      ComunidadUnidad.tenant_id == tenant_id))}
    vistos, creadas, actualizadas = set(), 0, 0
    for item in unidades:
        if not isinstance(item, dict) or set(item) - {"codigo", "tipo", "piso", "coeficiente"}:
            raise ComunidadError("unidad_campo_invalido")
        codigo = item.get("codigo")
        if not isinstance(codigo, str) or not _CODIGO.fullmatch(codigo.strip()):
            raise ComunidadError("unidad_codigo_invalido")
        codigo = " ".join(codigo.split())
        if codigo.casefold() in vistos:
            raise ComunidadError("unidad_codigo_repetido")
        vistos.add(codigo.casefold())
        tipo = item.get("tipo", por_defecto)
        if tipo not in TIPOS_UNIDAD:
            raise ComunidadError("unidad_campo_invalido")
        row = existentes.get(codigo.casefold())
        if row is None:
            row = ComunidadUnidad(tenant_id=tenant_id, comunidad_id=comunidad.id, codigo=codigo)
            session.add(row)
            existentes[codigo.casefold()] = row
            creadas += 1
        else:
            actualizadas += 1
        row.tipo, row.piso = tipo, _text(item.get("piso"), 20)
        if "coeficiente" in item:
            row.coeficiente = _coeficiente(item["coeficiente"])
    total = sum((row.coeficiente or Decimal(0)) for row in existentes.values())
    if total > CIEN:
        raise ComunidadError("unidades_coeficiente_supera_100")
    session.flush()
    return {"creadas": creadas, "actualizadas": actualizadas, "coeficiente_total": str(total)}


def resumen(session, tenant_id: int) -> list[dict]:
    rows = session.execute(select(Comunidad, func.count(ComunidadUnidad.id),
                                  func.coalesce(func.sum(ComunidadUnidad.coeficiente), 0))
        .outerjoin(ComunidadUnidad, ComunidadUnidad.comunidad_id == Comunidad.id)
        .where(Comunidad.tenant_id == tenant_id).group_by(Comunidad.id).order_by(Comunidad.nombre)).all()
    return [{**_publica(comunidad), "unidades": int(count), "coeficiente_total": str(Decimal(str(total)).normalize()
             if total else Decimal(0))} for comunidad, count, total in rows]


def detalle(session, tenant_id: int, comunidad_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    unidades = session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.comunidad_id == comunidad.id,
        ComunidadUnidad.tenant_id == tenant_id).order_by(ComunidadUnidad.codigo)).all()
    return {**_publica(comunidad), "unidades": [{"id": u.id, "codigo": u.codigo, "tipo": u.tipo, "piso": u.piso,
        "coeficiente": None if u.coeficiente is None else str(u.coeficiente)} for u in unidades]}


def _publica(c: Comunidad) -> dict:
    return {"id": c.id, "tipo": c.tipo, "nombre": c.nombre, "direccion": c.direccion, "localidad": c.localidad,
            "pais": c.pais, "moneda": c.moneda, "zona_horaria": c.zona_horaria, "estado": c.estado}
