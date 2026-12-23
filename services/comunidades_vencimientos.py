"""Vencimientos: the recurring duties of a building, with a traffic light.

Fire extinguishers, water tank cleaning, pest control, lift maintenance, insurance, earthing
measurement... each has a due date and, usually, a period. Marking one as done records when
(and a note) in its history and moves the due date by its period, so nothing silently expires.
Which duties apply and how often depends on the city's rules: the list below is a starting
point that the administration adjusts.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from sqlalchemy import select

from models_comunidades import Comunidad, ComunidadVencimiento
from services.comunidades import ComunidadError, _comunidad, hoy_local

TIPOS = {
    "matafuegos": ("Recarga de matafuegos", "🧯", 12),
    "tanques": ("Limpieza de tanques de agua", "💧", 6),
    "desinfeccion": ("Desinfección y desratización", "🪳", 6),
    "ascensores": ("Mantenimiento de ascensores", "🛗", 1),
    "puesta_tierra": ("Medición de puesta a tierra", "⚡", 12),
    "seguro": ("Seguro integral del consorcio", "🛡️", 12),
    "art": ("ART del personal", "👷", 12),
    "caldera": ("Revisión de caldera y gas", "🔥", 12),
    "fachada": ("Inspección de fachada", "🏢", 60),
    "otro": ("Otro vencimiento", "📌", None),
}
SUGERIDOS = {"consorcio": ["matafuegos", "tanques", "desinfeccion", "ascensores", "puesta_tierra", "seguro"],
             "barrio_cerrado": ["matafuegos", "desinfeccion", "puesta_tierra", "seguro", "art"],
             "complejo": ["matafuegos", "tanques", "desinfeccion", "puesta_tierra", "seguro"],
             "club": ["matafuegos", "desinfeccion", "puesta_tierra", "seguro", "art"]}
AVISO_DIAS = 30


def sumar_meses(dia: date, meses: int) -> date:
    mes = dia.month - 1 + meses
    anio, mes = dia.year + mes // 12, mes % 12 + 1
    return date(anio, mes, min(dia.day, calendar.monthrange(anio, mes)[1]))


def semaforo(vence: date, hoy: date) -> str:
    if vence < hoy:
        return "vencido"
    return "pronto" if vence <= hoy + timedelta(days=AVISO_DIAS) else "al_dia"


def _vista(row: ComunidadVencimiento, hoy: date, comunidad: str | None = None) -> dict:
    nombre, emoji, _ = TIPOS.get(row.tipo, TIPOS["otro"])
    historial = row.historial or []
    return {"id": row.id, "comunidad_id": row.comunidad_id, "comunidad": comunidad, "tipo": row.tipo, "tipo_texto": nombre, "emoji": emoji,
            "titulo": row.titulo, "vence": row.vence.isoformat(), "dias": (row.vence - hoy).days, "semaforo": semaforo(row.vence, hoy),
            "cada_meses": row.cada_meses, "proveedor": row.proveedor, "ultimo": historial[-1] if historial else None,
            "veces": len(historial)}


def vencimientos(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    hoy = hoy or hoy_local()
    filas = session.scalars(select(ComunidadVencimiento).where(ComunidadVencimiento.tenant_id == tenant_id,
        ComunidadVencimiento.comunidad_id == comunidad_id, ComunidadVencimiento.estado == "vigente")
        .order_by(ComunidadVencimiento.vence)).all()
    cargados = {r.tipo for r in filas}
    return {"vencimientos": [_vista(r, hoy) for r in filas],
            "sugeridos": [{"tipo": t, "texto": TIPOS[t][0], "emoji": TIPOS[t][1], "cada_meses": TIPOS[t][2]}
                          for t in SUGERIDOS.get(comunidad.tipo, SUGERIDOS["consorcio"]) if t not in cargados],
            "tipos": {k: {"texto": v[0], "emoji": v[1], "cada_meses": v[2]} for k, v in TIPOS.items()}}


def crear(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"tipo", "titulo", "vence", "cada_meses", "proveedor"}:
        raise ComunidadError("vencimiento_campo_invalido")
    tipo = data.get("tipo") if data.get("tipo") in TIPOS else "otro"
    try:
        vence = date.fromisoformat(str(data.get("vence")))
    except ValueError:
        raise ComunidadError("vencimiento_fecha_invalida") from None
    if not hoy_local() - timedelta(days=3650) <= vence <= hoy_local() + timedelta(days=3650):
        raise ComunidadError("vencimiento_fecha_invalida")
    cada = data.get("cada_meses", TIPOS[tipo][2])
    if cada in ("", None):
        cada = None
    elif type(cada) is not int or not 1 <= cada <= 120:
        raise ComunidadError("vencimiento_periodo_invalido")
    titulo = data.get("titulo") or TIPOS[tipo][0]
    proveedor = data.get("proveedor")
    if not isinstance(titulo, str) or not titulo.strip() or len(titulo) > 200 or (proveedor is not None and (not isinstance(proveedor, str) or len(proveedor) > 200)):
        raise ComunidadError("vencimiento_campo_invalido")
    row = ComunidadVencimiento(tenant_id=tenant_id, comunidad_id=comunidad_id, tipo=tipo, titulo=" ".join(titulo.split()), vence=vence,
                               cada_meses=cada, proveedor=(" ".join(proveedor.split()) or None) if proveedor else None,
                               estado="vigente", historial=[], creado_por=autor_id)
    session.add(row)
    session.flush()
    return {"vencimiento": _vista(row, hoy_local())}


def _fila(session, tenant_id, comunidad_id, vencimiento_id) -> ComunidadVencimiento:
    row = session.scalar(select(ComunidadVencimiento).where(ComunidadVencimiento.id == vencimiento_id,
        ComunidadVencimiento.tenant_id == tenant_id, ComunidadVencimiento.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("vencimiento_no_encontrado", 404)
    return row


def hecho(session, tenant_id: int, comunidad_id: int, vencimiento_id: int, data: dict | None = None) -> dict:
    """Done: recorded in the history; the next due date moves by its period (or the duty ends if it has none)."""
    data = data if isinstance(data, dict) else {}
    if set(data) - {"fecha", "nota"}:
        raise ComunidadError("vencimiento_campo_invalido")
    row = _fila(session, tenant_id, comunidad_id, vencimiento_id)
    hoy = hoy_local()
    try:
        fecha = date.fromisoformat(data["fecha"]) if data.get("fecha") else hoy
    except ValueError:
        raise ComunidadError("vencimiento_fecha_invalida") from None
    if fecha > hoy:
        raise ComunidadError("vencimiento_fecha_invalida")
    nota = data.get("nota")
    if nota is not None and (not isinstance(nota, str) or len(nota) > 300):
        raise ComunidadError("vencimiento_campo_invalido")
    row.historial = list(row.historial or []) + [{"fecha": fecha.isoformat(), "nota": (nota or "").strip() or None}]
    if row.cada_meses:
        row.vence = sumar_meses(fecha, row.cada_meses)
    else:
        row.estado = "cumplido"
    session.flush()
    return {"vencimiento": _vista(row, hoy)}


def quitar(session, tenant_id: int, comunidad_id: int, vencimiento_id: int) -> dict:
    row = _fila(session, tenant_id, comunidad_id, vencimiento_id)
    row.estado = "baja"
    session.flush()
    return {"vencimiento": {"id": row.id, "estado": row.estado}}


def tablero(session, tenant_id: int, permitidas, *, hoy: date | None = None) -> dict:
    """Across communities: what is overdue and what is due in the next 30 days."""
    hoy = hoy or hoy_local()
    query = select(ComunidadVencimiento, Comunidad.nombre).join(Comunidad, Comunidad.id == ComunidadVencimiento.comunidad_id).where(
        ComunidadVencimiento.tenant_id == tenant_id, ComunidadVencimiento.estado == "vigente",
        ComunidadVencimiento.vence <= hoy + timedelta(days=AVISO_DIAS))
    if permitidas is not None:
        query = query.where(ComunidadVencimiento.comunidad_id.in_(permitidas or {-1}))
    filas = [_vista(r, hoy, nombre) for r, nombre in session.execute(query.order_by(ComunidadVencimiento.vence).limit(50))]
    return {"vencimientos": filas, "vencidos": sum(1 for f in filas if f["semaforo"] == "vencido"),
            "pronto": sum(1 for f in filas if f["semaforo"] == "pronto")}
