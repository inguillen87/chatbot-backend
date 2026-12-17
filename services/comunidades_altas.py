"""Neighbours who sign themselves up from WhatsApp.

A number that is not linked to any unit is not turned away: the chat asks for the
unit, the name and whether they own or rent, and leaves a pending request. The
administration approves it in the panel with one click, and from then on that
number is the neighbour's identity. Nothing is answered about a unit until then.
"""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy import func, select

from models_comunidades import Comunidad, ComunidadPersona, ComunidadUnidad
from services.comunidades import ComunidadError, telefono_normalizado

ROLES = (("propietario", "Propietario/a"), ("inquilino", "Inquilino/a"))
MAX_PENDIENTES = 500
_RUIDO = re.compile(r"\b(piso|depto|dpto|departamento|unidad|uf|lote|casa|nro|numero|n)\b")


def clave_unidad(texto) -> str:
    """«3º B», «3B», «piso 3 depto b» and «3-b» all become «3b»."""
    plano = str(texto or "").replace("º", " ").replace("ª", " ").replace("°", " ")
    plano = unicodedata.normalize("NFKD", plano).encode("ascii", "ignore").decode().casefold()
    plano = _RUIDO.sub(" ", plano)
    return re.sub(r"[^a-z0-9]", "", plano)


def _pedido(p: ComunidadPersona, unidad: str | None, comunidad: str) -> dict:
    return {"id": p.id, "nombre": p.nombre, "rol": p.rol, "telefono": p.telefono, "unidad_id": p.unidad_id,
            "unidad": unidad, "comunidad_id": p.comunidad_id, "comunidad": comunidad, "estado": p.estado,
            "creado": p.created_at.isoformat() if p.created_at else None}


def comunidades_activas(session, tenant_id: int) -> list[tuple[int, str]]:
    return [(row.id, row.nombre) for row in session.scalars(select(Comunidad).where(
        Comunidad.tenant_id == tenant_id, Comunidad.estado == "activa").order_by(Comunidad.nombre))]


def buscar_unidad(session, tenant_id: int, comunidad_id: int, texto) -> tuple[int, str] | None:
    buscada = clave_unidad(texto)
    if not buscada:
        return None
    for row in session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
                                                             ComunidadUnidad.comunidad_id == comunidad_id)):
        if clave_unidad(row.codigo) == buscada:
            return row.id, row.codigo
    return None


def pedido_abierto(session, tenant_id: int, telefono: str) -> ComunidadPersona | None:
    digits = telefono_normalizado(telefono)
    return session.scalar(select(ComunidadPersona).where(ComunidadPersona.tenant_id == tenant_id,
        ComunidadPersona.telefono == digits, ComunidadPersona.estado == "pendiente").limit(1))


def solicitar(session, tenant_id: int, telefono: str, comunidad_id: int, unidad_id: int, nombre: str, rol: str) -> dict:
    digits = telefono_normalizado(telefono)
    nombre = " ".join(str(nombre or "").split())[:200]
    if digits is None:
        raise ComunidadError("persona_telefono_invalido")
    if len(nombre) < 2:
        raise ComunidadError("persona_nombre_invalido")
    if rol not in dict(ROLES):
        raise ComunidadError("persona_rol_invalido")
    unidad = session.scalar(select(ComunidadUnidad).where(ComunidadUnidad.id == unidad_id,
        ComunidadUnidad.comunidad_id == comunidad_id, ComunidadUnidad.tenant_id == tenant_id))
    if unidad is None:
        raise ComunidadError("unidad_no_encontrada", 404)
    previo = pedido_abierto(session, tenant_id, digits)
    if previo is None:
        total = session.scalar(select(func.count(ComunidadPersona.id)).where(
            ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.estado == "pendiente")) or 0
        if total >= MAX_PENDIENTES:
            raise ComunidadError("altas_demasiadas_pendientes", 429)
        previo = ComunidadPersona(tenant_id=tenant_id, telefono=digits, estado="pendiente")
        session.add(previo)
    previo.comunidad_id, previo.unidad_id, previo.nombre, previo.rol = comunidad_id, unidad.id, nombre, rol
    session.flush()
    comunidad = session.get(Comunidad, comunidad_id)
    return {"pedido": _pedido(previo, unidad.codigo, comunidad.nombre if comunidad else "")}


def pendientes(session, tenant_id: int, comunidad_id: int | None = None) -> list[dict]:
    query = (select(ComunidadPersona, ComunidadUnidad.codigo, Comunidad.nombre)
             .join(Comunidad, Comunidad.id == ComunidadPersona.comunidad_id)
             .outerjoin(ComunidadUnidad, ComunidadUnidad.id == ComunidadPersona.unidad_id)
             .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.estado == "pendiente",
                    Comunidad.tenant_id == tenant_id)
             .order_by(ComunidadPersona.created_at, ComunidadPersona.id))
    if comunidad_id is not None:
        query = query.where(ComunidadPersona.comunidad_id == comunidad_id)
    return [_pedido(p, unidad, comunidad) for p, unidad, comunidad in session.execute(query).all()]


def resolver(session, tenant_id: int, comunidad_id: int, persona_id: int, aprobar: bool) -> dict:
    row = session.scalar(select(ComunidadPersona).where(ComunidadPersona.id == persona_id,
        ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.tenant_id == tenant_id))
    if row is None:
        raise ComunidadError("persona_no_encontrada", 404)
    if row.estado != "pendiente":
        raise ComunidadError("alta_ya_resuelta", 409)
    row.estado = "activa" if aprobar else "rechazada"
    session.flush()
    unidad = session.get(ComunidadUnidad, row.unidad_id) if row.unidad_id else None
    comunidad = session.get(Comunidad, row.comunidad_id)
    return {"pedido": _pedido(row, unidad.codigo if unidad else None, comunidad.nombre if comunidad else "")}


def _msg(texto, botones=()):
    return {"texto": texto, "botones": [{"id": key, "titulo": titulo} for key, titulo in botones]}


def conversar(session, tenant_id: int, telefono: str, entrada: str, estado: dict | None, *, simular=False,
              comunidad_id: int | None = None) -> dict:
    """The sign-up chat for a number the organization does not know yet.

    `comunidad_id`: the message came to that community's own WhatsApp number, so the sign-up is for it."""
    estado = dict(estado or {})
    entrada = " ".join(str(entrada or "").split())
    fin = lambda texto, nuevo=None, botones=(): {"mensajes": [_msg(texto, botones)], "estado": nuevo or {}, "derivar": False}
    previo = None if simular else pedido_abierto(session, tenant_id, telefono)
    if previo is not None:
        return fin(f"Hola, {previo.nombre.split(' ')[0]}. Tu pedido de alta ya está en la administración. "
                   "Apenas lo confirmen, escribime y te respondo con tus expensas, reclamos y reservas.")
    paso = estado.get("paso")
    comunidades = comunidades_activas(session, tenant_id)
    if comunidad_id is not None:
        comunidades = [item for item in comunidades if item[0] == comunidad_id]
        if estado.get("comunidad_id") not in (None, comunidad_id):
            estado, paso = {}, None  # a step started on another community's number does not carry over
    if not comunidades:
        return {"mensajes": [_msg("Todavía no hay comunidades cargadas. Te paso con la administración.")], "estado": {}, "derivar": True}

    if paso == "alta_comunidad" and entrada.startswith("comunidad_"):
        elegida = next((cid for cid, _ in comunidades if f"comunidad_{cid}" == entrada), None)
        if elegida:
            return fin("¿En qué unidad vivís? Escribila como figura en la expensa, por ejemplo 3º B.",
                       {"paso": "alta_unidad", "comunidad_id": elegida})
    if paso == "alta_unidad" and entrada:
        encontrada = buscar_unidad(session, tenant_id, estado["comunidad_id"], entrada)
        if encontrada is None:
            intentos = int(estado.get("intentos", 0)) + 1
            if intentos >= 3:
                return {"mensajes": [_msg("No encuentro esa unidad. Te paso con la administración para que te sumen.")],
                        "estado": {}, "derivar": True}
            return fin("No encuentro esa unidad. Escribila como figura en la expensa, por ejemplo 3º B o 12.",
                       {**estado, "intentos": intentos})
        return fin(f"Unidad {encontrada[1]}. ¿Cómo te llamás? Nombre y apellido.",
                   {"paso": "alta_nombre", "comunidad_id": estado["comunidad_id"], "unidad_id": encontrada[0]})
    if paso == "alta_nombre" and entrada:
        if len(entrada) < 3 or not re.search(r"[^\W\d_]", entrada):
            return fin("¿Me escribís tu nombre y apellido?", estado)
        if estado.get("rol") in dict(ROLES):
            return conversar(session, tenant_id, telefono, f"alta_{estado['rol']}",
                             {**estado, "paso": "alta_rol", "nombre": entrada[:200]}, simular=simular, comunidad_id=comunidad_id)
        return fin(f"Gracias, {entrada.split(' ')[0]}. ¿Sos propietario/a o inquilino/a?",
                   {**estado, "paso": "alta_rol", "nombre": entrada[:200]},
                   tuple((f"alta_{key}", titulo) for key, titulo in ROLES))
    if paso == "alta_rol" and entrada in ("alta_propietario", "alta_inquilino"):
        if not simular:
            solicitar(session, tenant_id, telefono, estado["comunidad_id"], estado["unidad_id"], estado["nombre"], entrada[5:])
        return fin("Listo. Le pasé tu pedido a la administración. Cuando lo confirmen, este número queda asociado "
                   "a tu unidad y te respondo directo con tus expensas, reclamos, reservas y visitas. ✅")

    if len(comunidades) == 1:
        return fin(f"Hola 👋 Soy el asistente de {comunidades[0][1]}. Este número todavía no está asociado a ninguna "
                   "unidad. Te sumo en un minuto: ¿en qué unidad vivís? Escribila como figura en la expensa, por ejemplo 3º B.",
                   {"paso": "alta_unidad", "comunidad_id": comunidades[0][0]})
    return fin("Hola 👋 Este número todavía no está asociado a ninguna unidad. Te sumo en un minuto: ¿en qué edificio o barrio vivís?",
               {"paso": "alta_comunidad"}, tuple((f"comunidad_{cid}", nombre[:24]) for cid, nombre in comunidades[:10]))


def desde_flow(session, tenant_id: int, telefono: str, datos: dict) -> dict:
    """The sign-up Flow carries the unit and the role; the name is asked next, in the chat."""
    previo = pedido_abierto(session, tenant_id, telefono)
    if previo is not None:
        return conversar(session, tenant_id, telefono, "", {})
    unidad_id = str(datos.get("unidad") or "")
    rol = str(datos.get("rol") or "")
    unidad = session.scalar(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.id == int(unidad_id[1:]))) if re.fullmatch(r"u\d{1,12}", unidad_id) else None
    if unidad is None or rol not in dict(ROLES):
        return conversar(session, tenant_id, telefono, "", {})
    return {"mensajes": [_msg(f"Unidad {unidad.codigo}. ¿Cómo te llamás? Nombre y apellido.")],
            "estado": {"paso": "alta_nombre", "comunidad_id": unidad.comunidad_id, "unidad_id": unidad.id, "rol": rol},
            "derivar": False}
