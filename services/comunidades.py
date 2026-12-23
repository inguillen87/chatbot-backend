"""Communities: structure (communities and their units) for one organization.

Every read and write is scoped by ``tenant_id``. Money is not handled here.
"""
from __future__ import annotations

from datetime import date, datetime

import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, inspect, select

from models_comunidades import TABLES, Comunidad, ComunidadPersona, ComunidadUnidad

TIPOS = {"consorcio": "departamento", "barrio_cerrado": "lote", "complejo": "duplex", "club": "socio"}
TIPOS_UNIDAD = {"departamento", "local", "cochera", "baulera", "lote", "casa", "duplex", "socio", "otro"}
MAX_UNIDADES = 2000
_CODIGO = re.compile(r"^[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñº°ª .\-/]{1,40}$")
_PAIS, _MONEDA = re.compile(r"^[A-Z]{2}$"), re.compile(r"^[A-Z]{3}$")
CIEN = Decimal("100")
# Who a person is for the community. A person may hold more than one role, one row each.
ROLES = ("propietario", "inquilino", "conviviente", "consejo", "encargado", "administracion", "proveedor")
ROLES_SIN_UNIDAD = {"consejo", "encargado", "administracion", "proveedor"}
MAX_PERSONAS = 5000
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[A-Za-z]{2,24}$")


class ComunidadError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def schema_status(bind) -> dict:
    present = set(inspect(bind).get_table_names())
    return {table.name: table.name in present for table in TABLES}


def hoy_local() -> date:
    """Today where the communities are, not on the server's clock (UTC is already tomorrow at 21:00)."""
    from zoneinfo import ZoneInfo
    from flask import current_app, has_app_context
    zona = "America/Argentina/Buenos_Aires"
    if has_app_context():
        zona = str(current_app.config.get("COMUNIDADES_TIMEZONE") or zona)
    return datetime.now(ZoneInfo(zona)).date()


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


def telefono_normalizado(value):
    """Digits in international form without «+», or None. Never guesses a country code."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ComunidadError("persona_telefono_invalido")
    digits = re.sub(r"[\s().\-]", "", value.strip())
    digits = digits[1:] if digits.startswith("+") else digits
    if not digits.isdigit() or not 8 <= len(digits) <= 15 or digits.startswith("0"):
        raise ComunidadError("persona_telefono_invalido")
    return digits


def cargar_personas(session, tenant_id: int, comunidad_id: int, personas) -> dict:
    """Create or update people of a community, all or nothing.

    A person is matched by unit + name + role, so loading the same list twice
    changes nothing. Owners, tenants and household members belong to a unit.
    """
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(personas, list) or not 1 <= len(personas) <= MAX_PERSONAS:
        raise ComunidadError("personas_lista_invalida")
    unidades = {row.codigo.casefold(): row.id for row in session.scalars(select(ComunidadUnidad).where(
        ComunidadUnidad.comunidad_id == comunidad.id, ComunidadUnidad.tenant_id == tenant_id))}
    existentes = {(row.unidad_id, row.nombre.casefold(), row.rol): row for row in session.scalars(
        select(ComunidadPersona).where(ComunidadPersona.comunidad_id == comunidad.id,
                                       ComunidadPersona.tenant_id == tenant_id))}
    vistos, creadas, actualizadas = set(), 0, 0
    for item in personas:
        if not isinstance(item, dict) or set(item) - {"nombre", "rol", "unidad", "telefono", "email"}:
            raise ComunidadError("persona_campo_invalido")
        nombre, rol = _text(item.get("nombre"), 200, required=True), item.get("rol", "propietario")
        if rol not in ROLES:
            raise ComunidadError("persona_rol_invalido")
        codigo = item.get("unidad")
        if codigo in (None, ""):
            if rol not in ROLES_SIN_UNIDAD:
                raise ComunidadError("persona_unidad_requerida")
            unidad_id = None
        else:
            unidad_id = unidades.get(" ".join(codigo.split()).casefold()) if isinstance(codigo, str) else None
            if unidad_id is None:
                raise ComunidadError("persona_unidad_desconocida")
        email = item.get("email") or None
        if email is not None and (not isinstance(email, str) or not _EMAIL.fullmatch(email.strip())):
            raise ComunidadError("persona_email_invalido")
        clave = (unidad_id, nombre.casefold(), rol)
        if clave in vistos:
            raise ComunidadError("persona_repetida")
        vistos.add(clave)
        row = existentes.get(clave)
        if row is None:
            row = ComunidadPersona(tenant_id=tenant_id, comunidad_id=comunidad.id, unidad_id=unidad_id,
                                   nombre=nombre, rol=rol)
            session.add(row)
            creadas += 1
        else:
            actualizadas += 1
        row.nombre, row.estado = nombre, "activa"
        if "telefono" in item:
            row.telefono = telefono_normalizado(item["telefono"])
        if "email" in item:
            row.email = email.strip().lower() if email else None
    session.flush()
    return {"creadas": creadas, "actualizadas": actualizadas}


def dar_de_baja_persona(session, tenant_id: int, comunidad_id: int, persona_id: int) -> dict:
    """The person stops being part of the community; the row stays for the history of the unit."""
    row = session.scalar(select(ComunidadPersona).where(ComunidadPersona.id == persona_id,
        ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.tenant_id == tenant_id))
    if row is None:
        raise ComunidadError("persona_no_encontrada", 404)
    row.estado = "baja"
    session.flush()
    return {"persona": _persona(row)}


def personas_por_telefono(session, tenant_id: int, telefono: str, *, comunidad_id: int | None = None) -> list[dict]:
    """Who writes from this number, within one organization: every unit and role they hold.

    `comunidad_id`: only what they hold in that community (a WhatsApp number of its own)."""
    try:
        digits = telefono_normalizado(telefono)
    except ComunidadError:
        return []
    if digits is None:
        return []
    rows = session.execute(select(ComunidadPersona, Comunidad.nombre, ComunidadUnidad.codigo)
        .join(Comunidad, Comunidad.id == ComunidadPersona.comunidad_id)
        .outerjoin(ComunidadUnidad, ComunidadUnidad.id == ComunidadPersona.unidad_id)
        .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.telefono == digits,
               ComunidadPersona.estado == "activa", Comunidad.tenant_id == tenant_id)
        .order_by(Comunidad.nombre, ComunidadUnidad.codigo)).all()
    if comunidad_id is not None:
        rows = [row for row in rows if row[0].comunidad_id == comunidad_id]
    return [{"persona_id": p.id, "nombre": p.nombre, "rol": p.rol, "comunidad_id": p.comunidad_id,
             "comunidad": comunidad, "unidad_id": p.unidad_id, "unidad": unidad} for p, comunidad, unidad in rows]


def _persona(p: ComunidadPersona) -> dict:
    return {"id": p.id, "nombre": p.nombre, "rol": p.rol, "unidad_id": p.unidad_id, "telefono": p.telefono,
            "email": p.email, "estado": p.estado}


def resumen(session, tenant_id: int) -> list[dict]:
    rows = session.execute(select(Comunidad, func.count(ComunidadUnidad.id),
                                  func.coalesce(func.sum(ComunidadUnidad.coeficiente), 0))
        .outerjoin(ComunidadUnidad, ComunidadUnidad.comunidad_id == Comunidad.id)
        .where(Comunidad.tenant_id == tenant_id).group_by(Comunidad.id).order_by(Comunidad.nombre)).all()
    personas = dict(session.execute(select(ComunidadPersona.comunidad_id, func.count(ComunidadPersona.id))
        .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.estado == "activa")
        .group_by(ComunidadPersona.comunidad_id)).all())
    return [{**_publica(comunidad), "unidades": int(count), "coeficiente_total": str(Decimal(str(total)).normalize()
             if total else Decimal(0)), "personas": int(personas.get(comunidad.id, 0))}
            for comunidad, count, total in rows]


def detalle(session, tenant_id: int, comunidad_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    unidades = session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.comunidad_id == comunidad.id,
        ComunidadUnidad.tenant_id == tenant_id).order_by(ComunidadUnidad.codigo)).all()
    personas = session.scalars(select(ComunidadPersona).where(ComunidadPersona.comunidad_id == comunidad.id,
        ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.estado == "activa")
        .order_by(ComunidadPersona.nombre, ComunidadPersona.id)).all()
    por_unidad: dict = {}
    for p in personas:
        por_unidad.setdefault(p.unidad_id, []).append(_persona(p))
    return {**_publica(comunidad), "unidades": [{"id": u.id, "codigo": u.codigo, "tipo": u.tipo, "piso": u.piso,
        "coeficiente": None if u.coeficiente is None else str(u.coeficiente),
        "personas": por_unidad.get(u.id, [])} for u in unidades],
        "personas_comunidad": por_unidad.get(None, []), "personas_total": len(personas),
        "unidades_sin_personas": sum(1 for u in unidades if u.id not in por_unidad)}


def _publica(c: Comunidad) -> dict:
    return {"id": c.id, "tipo": c.tipo, "nombre": c.nombre, "direccion": c.direccion, "localidad": c.localidad,
            "pais": c.pais, "moneda": c.moneda, "zona_horaria": c.zona_horaria, "estado": c.estado}
