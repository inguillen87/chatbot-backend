"""Documentos y agenda de la comunidad.

Documents (bylaws, minutes, insurance, plans) live in the private bucket; the panel decides
which ones neighbours see, and nothing is deleted: a document is archived. The agenda holds
what is coming (assembly, maintenance, water cut, fumigation, a gathering) and is published
as a calendar feed anyone in the community can subscribe to from Google, Apple or Outlook.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from models_comunidades import Comunidad, ComunidadDocumento, ComunidadEvento
from services.comunidades import ComunidadError, _comunidad, hoy_local

CATEGORIAS = {"reglamento": ("Reglamento", "📘"), "actas": ("Actas de asamblea", "📝"), "seguros": ("Seguros", "🛡️"),
              "planos": ("Planos", "📐"), "contratos": ("Contratos", "📄"), "balances": ("Balances", "📊"),
              "mantenimiento": ("Mantenimiento", "🔧"), "otros": ("Otros", "📁")}
TIPOS_EVENTO = {"asamblea": ("Asamblea", "🗳️"), "mantenimiento": ("Mantenimiento", "🔧"), "corte": ("Corte de servicio", "🚱"),
                "fumigacion": ("Fumigación", "🪳"), "limpieza": ("Limpieza", "🧽"), "social": ("Encuentro", "🎉"),
                "obra": ("Obra", "🏗️"), "otro": ("Otro", "📌")}


def _texto(valor, largo, codigo, *, obligatorio=False):
    if valor in (None, "") and not obligatorio:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError(codigo)
    return valor.strip()


# --- Documents ------------------------------------------------------------------------------

def _documento(row: ComunidadDocumento) -> dict:
    nombre, emoji = CATEGORIAS.get(row.categoria, CATEGORIAS["otros"])
    return {"id": row.id, "titulo": row.titulo, "categoria": row.categoria, "categoria_texto": nombre, "emoji": emoji,
            "tipo": "pdf" if row.mime == "application/pdf" else "imagen", "tamano_kb": max(1, round((row.tamano or 0) / 1024)),
            "visible_vecinos": row.visible_vecinos, "estado": row.estado,
            "fecha": row.created_at.date().isoformat() if row.created_at else None}


def documentos(session, tenant_id: int, comunidad_id: int, *, solo_vecinos=False) -> list[dict]:
    query = select(ComunidadDocumento).where(ComunidadDocumento.tenant_id == tenant_id, ComunidadDocumento.comunidad_id == comunidad_id,
                                             ComunidadDocumento.estado == "vigente")
    if solo_vecinos:
        query = query.where(ComunidadDocumento.visible_vecinos.is_(True))
    filas = session.scalars(query.order_by(ComunidadDocumento.created_at.desc()).limit(100)).all()
    orden = list(CATEGORIAS)
    return [_documento(r) for r in sorted(filas, key=lambda r: orden.index(r.categoria) if r.categoria in orden else 99)]


def subir(session, tenant_id: int, comunidad_id: int, titulo, categoria, visible, contenido, *, autor_id=None, storage=None) -> dict:
    from services import comunidades_cuentas as cuentas
    _comunidad(session, tenant_id, comunidad_id)
    titulo = _texto(titulo, 200, "documento_titulo_invalido", obligatorio=True)
    categoria = categoria if categoria in CATEGORIAS else "otros"
    if not isinstance(contenido, bytes) or not 0 < len(contenido) <= cuentas.MAX_BYTES:
        raise ComunidadError("documento_archivo_invalido")
    mime = cuentas.formato(contenido)
    if mime is None:
        raise ComunidadError("documento_archivo_invalido")
    ref = cuentas.guardar_archivo(session, tenant_id, contenido, storage=storage)
    row = ComunidadDocumento(tenant_id=tenant_id, comunidad_id=comunidad_id, titulo=" ".join(titulo.split()), categoria=categoria,
                             archivo=ref, mime=mime, tamano=len(contenido), visible_vecinos=visible is not False,
                             estado="vigente", creado_por=autor_id)
    session.add(row)
    session.flush()
    return {"documento": _documento(row)}


def _doc(session, tenant_id, comunidad_id, documento_id, *, bloquear=False) -> ComunidadDocumento:
    query = select(ComunidadDocumento).where(ComunidadDocumento.id == documento_id, ComunidadDocumento.tenant_id == tenant_id,
                                             ComunidadDocumento.comunidad_id == comunidad_id)
    row = session.scalar(query.with_for_update() if bloquear else query)
    if row is None:
        raise ComunidadError("documento_no_encontrado", 404)
    return row


def cambiar(session, tenant_id: int, comunidad_id: int, documento_id: int, accion: str) -> dict:
    row = _doc(session, tenant_id, comunidad_id, documento_id, bloquear=True)
    if accion == "archivar":
        row.estado = "archivado"
    elif accion == "mostrar":
        row.visible_vecinos = True
    elif accion == "ocultar":
        row.visible_vecinos = False
    else:
        raise ComunidadError("documento_campo_invalido")
    session.flush()
    return {"documento": _documento(row)}


def abrir(session, tenant_id: int, comunidad_id: int, documento_id: int, *, vecino=False) -> dict:
    from services.comunidades_cuentas import abrir_archivo
    row = _doc(session, tenant_id, comunidad_id, documento_id)
    if row.estado != "vigente" or (vecino and not row.visible_vecinos):
        raise ComunidadError("documento_no_encontrado", 404)
    return {"url": abrir_archivo(row.archivo)}


# --- Agenda ---------------------------------------------------------------------------------

def _zona(comunidad: Comunidad) -> ZoneInfo:
    try:
        return ZoneInfo(comunidad.zona_horaria or "America/Argentina/Buenos_Aires")
    except Exception:
        return ZoneInfo("America/Argentina/Buenos_Aires")


def _evento(row: ComunidadEvento, zona: ZoneInfo) -> dict:
    nombre, emoji = TIPOS_EVENTO.get(row.tipo, TIPOS_EVENTO["otro"])
    inicio = row.inicio.astimezone(zona) if row.inicio.tzinfo else row.inicio.replace(tzinfo=timezone.utc).astimezone(zona)
    fin = None
    if row.fin is not None:
        fin = row.fin.astimezone(zona) if row.fin.tzinfo else row.fin.replace(tzinfo=timezone.utc).astimezone(zona)
    return {"id": row.id, "titulo": row.titulo, "tipo": row.tipo, "tipo_texto": nombre, "emoji": emoji,
            "inicio": inicio.isoformat(), "fin": fin.isoformat() if fin else None, "lugar": row.lugar, "descripcion": row.descripcion,
            "fecha": inicio.date().isoformat(), "hora": inicio.strftime("%H:%M"), "estado": row.estado}


def _local(valor, zona: ZoneInfo, codigo: str):
    if valor in (None, ""):
        return None
    try:
        momento = datetime.fromisoformat(str(valor))
    except ValueError:
        raise ComunidadError(codigo) from None
    return momento if momento.tzinfo else momento.replace(tzinfo=zona)


def crear_evento(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"titulo", "tipo", "inicio", "fin", "lugar", "descripcion"}:
        raise ComunidadError("evento_campo_invalido")
    zona = _zona(comunidad)
    inicio = _local(data.get("inicio"), zona, "evento_inicio_invalido")
    if inicio is None:
        raise ComunidadError("evento_inicio_invalido")
    fin = _local(data.get("fin"), zona, "evento_fin_invalido")
    if fin is not None and fin <= inicio:
        raise ComunidadError("evento_fin_invalido")
    if inicio.date() < hoy_local() - timedelta(days=1) or inicio.date() > hoy_local() + timedelta(days=730):
        raise ComunidadError("evento_inicio_invalido")
    tipo = data.get("tipo") if data.get("tipo") in TIPOS_EVENTO else "otro"
    row = ComunidadEvento(tenant_id=tenant_id, comunidad_id=comunidad_id,
                          titulo=" ".join(_texto(data.get("titulo"), 200, "evento_titulo_invalido", obligatorio=True).split()),
                          tipo=tipo, inicio=inicio.astimezone(timezone.utc), fin=fin.astimezone(timezone.utc) if fin else None, lugar=_texto(data.get("lugar"), 120, "evento_lugar_invalido"),
                          descripcion=_texto(data.get("descripcion"), 1000, "evento_descripcion_invalida"), estado="vigente",
                          creado_por=autor_id)
    session.add(row)
    session.flush()
    return {"evento": _evento(row, zona)}


def cancelar_evento(session, tenant_id: int, comunidad_id: int, evento_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    row = session.scalar(select(ComunidadEvento).where(ComunidadEvento.id == evento_id, ComunidadEvento.tenant_id == tenant_id,
                                                       ComunidadEvento.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("evento_no_encontrado", 404)
    row.estado = "cancelado"
    session.flush()
    return {"evento": _evento(row, _zona(comunidad))}


def eventos(session, tenant_id: int, comunidad_id: int, *, desde: date | None = None, limite: int = 30, con_cancelados=False) -> list[dict]:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    zona = _zona(comunidad)
    desde = desde or hoy_local()
    corte = datetime.combine(desde, time.min, tzinfo=zona)
    query = select(ComunidadEvento).where(ComunidadEvento.tenant_id == tenant_id, ComunidadEvento.comunidad_id == comunidad_id,
                                          ComunidadEvento.inicio >= corte)
    if not con_cancelados:
        query = query.where(ComunidadEvento.estado == "vigente")
    return [_evento(r, zona) for r in session.scalars(query.order_by(ComunidadEvento.inicio).limit(limite))]


def _ics_texto(valor: str) -> str:
    return valor.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics(session, comunidad: Comunidad, *, dominio: str = "chatboc.ar") -> str:
    """An iCalendar feed of the community's agenda (next year), for Google, Apple or Outlook."""
    filas = session.scalars(select(ComunidadEvento).where(ComunidadEvento.tenant_id == comunidad.tenant_id,
        ComunidadEvento.comunidad_id == comunidad.id, ComunidadEvento.inicio >= datetime.now(timezone.utc) - timedelta(days=30))
        .order_by(ComunidadEvento.inicio).limit(200)).all()
    sello = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Chatboc//Comunidades//ES", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
              f"X-WR-CALNAME:{_ics_texto(comunidad.nombre)}", "X-PUBLISHED-TTL:PT6H"]
    for row in filas:
        inicio = row.inicio if row.inicio.tzinfo else row.inicio.replace(tzinfo=timezone.utc)
        fin = row.fin or (inicio + timedelta(hours=1))
        fin = fin if fin.tzinfo else fin.replace(tzinfo=timezone.utc)
        nombre, emoji = TIPOS_EVENTO.get(row.tipo, TIPOS_EVENTO["otro"])
        lineas += ["BEGIN:VEVENT", f"UID:com-evento-{row.id}@{dominio}", f"DTSTAMP:{sello}",
                   f"DTSTART:{inicio.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
                   f"DTEND:{fin.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
                   f"SUMMARY:{_ics_texto(emoji + ' ' + row.titulo)}", f"CATEGORIES:{_ics_texto(nombre)}",
                   "STATUS:CANCELLED" if row.estado == "cancelado" else "STATUS:CONFIRMED"]
        if row.lugar:
            lineas.append(f"LOCATION:{_ics_texto(row.lugar)}")
        if row.descripcion:
            lineas.append(f"DESCRIPTION:{_ics_texto(row.descripcion)}")
        lineas.append("END:VEVENT")
    lineas.append("END:VCALENDAR")
    return "".join(_plegar(linea) for linea in lineas)


def _plegar(linea: str) -> str:
    """RFC 5545: lines longer than 75 octets continue on the next line after a space."""
    partes, actual = [], ""
    for letra in linea:
        if len((actual + letra).encode("utf-8")) > 73:
            partes.append(actual)
            actual = letra
        else:
            actual += letra
    partes.append(actual)
    return "\r\n ".join(partes) + "\r\n"
