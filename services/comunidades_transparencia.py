"""Transparency: sanctions with date and reason, and a read-only view for the owners' council.

The council view answers «what is the money spent on and is the administration answering?»
without exposing anyone: no names, no phones, and no unit's debt, only totals.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from models import MunicipioTicket
from services.comunidades_operacion import aviso_a_la_vista
from models_comunidades import (Comunidad, ComunidadAviso, ComunidadEnlaceConsejo, ComunidadLiquidacion,
                                ComunidadReclamo, ComunidadSancion, ComunidadUnidad)
from services.comunidades import ComunidadError, _comunidad, _text, hoy_local
from services.comunidades_expensas import cuenta_corriente, importe as _importe, ver_liquidacion
from services.comunidades_operacion import CERRADOS
from services.comunidades_vida import _unidad, votaciones

TIPOS = ("apercibimiento", "multa")


def registrar_sancion(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"unidad", "tipo", "motivo", "importe", "fecha"}:
        raise ComunidadError("sancion_campo_invalido")
    tipo = data.get("tipo", "apercibimiento")
    try:
        motivo = _text(data.get("motivo"), 300, required=True)
        fecha = date.fromisoformat(data["fecha"]) if data.get("fecha") else hoy_local()
    except (ComunidadError, ValueError, TypeError):
        raise ComunidadError("sancion_campo_invalido") from None
    if tipo not in TIPOS or fecha > hoy_local() or (tipo == "apercibimiento" and data.get("importe") not in (None, "")):
        raise ComunidadError("sancion_campo_invalido")
    monto = _importe(data.get("importe"), code="sancion_campo_invalido") if tipo == "multa" else None
    unidad = _unidad(session, tenant_id, comunidad_id, codigo=data.get("unidad"))
    row = ComunidadSancion(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id, tipo=tipo, motivo=motivo,
                           importe=monto, fecha=fecha, registrada_por=autor_id if type(autor_id) is int else None)
    session.add(row)
    session.flush()
    return {"sancion": _sancion(row, unidad.codigo)}


def anular_sancion(session, tenant_id: int, comunidad_id: int, sancion_id: int) -> dict:
    row = session.scalar(select(ComunidadSancion).where(ComunidadSancion.id == sancion_id,
        ComunidadSancion.tenant_id == tenant_id, ComunidadSancion.comunidad_id == comunidad_id))
    if row is None:
        raise ComunidadError("sancion_no_encontrada", 404)
    if row.liquidacion_id is not None:
        # Issued statements never change: a billed fine is reversed with a credit, not erased.
        raise ComunidadError("sancion_ya_liquidada", 409)
    row.estado = "anulada"
    session.flush()
    return {"sancion": _sancion(row, None)}


def sanciones(session, tenant_id: int, comunidad_id: int) -> list[dict]:
    rows = session.execute(select(ComunidadSancion, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadSancion.unidad_id)
        .where(ComunidadSancion.tenant_id == tenant_id, ComunidadSancion.comunidad_id == comunidad_id)
        .order_by(ComunidadSancion.fecha.desc(), ComunidadSancion.id.desc()).limit(100)).all()
    return [_sancion(row, codigo) for row, codigo in rows]


def _sancion(row, codigo) -> dict:
    return {"id": row.id, "unidad": codigo, "tipo": row.tipo, "motivo": row.motivo, "fecha": row.fecha.isoformat(),
            "importe": None if row.importe is None else str(Decimal(row.importe).quantize(Decimal("0.01"))), "estado": row.estado,
            "liquidada": row.liquidacion_id is not None}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def crear_enlace_consejo(session, tenant_id: int, comunidad_id: int) -> dict:
    """A new link; any earlier one stops working. The secret is returned once and never stored."""
    _comunidad(session, tenant_id, comunidad_id)
    for row in session.scalars(select(ComunidadEnlaceConsejo).where(ComunidadEnlaceConsejo.tenant_id == tenant_id,
            ComunidadEnlaceConsejo.comunidad_id == comunidad_id, ComunidadEnlaceConsejo.estado == "activo")):
        row.estado = "revocado"
    token = secrets.token_urlsafe(32)
    session.add(ComunidadEnlaceConsejo(tenant_id=tenant_id, comunidad_id=comunidad_id, token_hash=_hash(token)))
    session.flush()
    return {"token": token}


def revocar_enlace_consejo(session, tenant_id: int, comunidad_id: int) -> dict:
    n = 0
    for row in session.scalars(select(ComunidadEnlaceConsejo).where(ComunidadEnlaceConsejo.tenant_id == tenant_id,
            ComunidadEnlaceConsejo.comunidad_id == comunidad_id, ComunidadEnlaceConsejo.estado == "activo")):
        row.estado, n = "revocado", n + 1
    session.flush()
    return {"revocados": n}


def enlace_activo(session, tenant_id: int, comunidad_id: int) -> bool:
    return session.scalar(select(ComunidadEnlaceConsejo.id).where(ComunidadEnlaceConsejo.tenant_id == tenant_id,
        ComunidadEnlaceConsejo.comunidad_id == comunidad_id, ComunidadEnlaceConsejo.estado == "activo").limit(1)) is not None


def vista_consejo(session, token) -> dict:
    """The council's page for whoever holds a live link. Unknown and revoked links look the same."""
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        raise ComunidadError("enlace_no_valido", 404)
    enlace = session.scalar(select(ComunidadEnlaceConsejo).where(ComunidadEnlaceConsejo.token_hash == _hash(token),
                                                                 ComunidadEnlaceConsejo.estado == "activo"))
    if enlace is None:
        raise ComunidadError("enlace_no_valido", 404)
    tenant_id, comunidad_id = enlace.tenant_id, enlace.comunidad_id
    comunidad = session.scalar(select(Comunidad).where(Comunidad.id == comunidad_id, Comunidad.tenant_id == tenant_id))
    cuenta = cuenta_corriente(session, tenant_id, comunidad_id)["totales"]
    emitidas = session.scalars(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad_id, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo != "0000-00")
        .order_by(ComunidadLiquidacion.periodo.desc()).limit(6)).all()
    mes = None
    if emitidas:
        detalle = ver_liquidacion(session, tenant_id, comunidad_id, emitidas[0].id)["liquidacion"]
        mes = {key: detalle[key] for key in ("periodo", "total", "vencimiento", "por_rubro", "comparacion")}
        from services.comunidades_cuentas import disponible
        mes["gastos"] = [{**{key: g[key] for key in ("id", "concepto", "rubro", "proveedor", "comprobante", "importe")},
                          # A private receipt is only ever opened through the short-lived link of «Cuentas claras».
                          "comprobante_url": g["comprobante_url"] if str(g["comprobante_url"] or "").startswith("https://") else None,
                          "con_comprobante": disponible(g["comprobante_url"])}
                         for g in detalle["gastos"]]
    tickets = session.execute(select(MunicipioTicket.asunto, MunicipioTicket.categoria, MunicipioTicket.estado, MunicipioTicket.fecha)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id == comunidad_id,
               MunicipioTicket.tenant_id == tenant_id).order_by(MunicipioTicket.id.desc()).limit(50)).all()
    ahora = datetime.now(timezone.utc)
    def dias(fecha):
        if fecha is None:
            return None
        fecha = fecha if fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)
        return max(0, (ahora - fecha).days)
    abiertos = [{"asunto": a, "categoria": c, "dias_abierto": dias(f)} for a, c, e, f in tickets
                if str(e or "").strip().lower() not in CERRADOS]
    avisos = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id,
        ComunidadAviso.comunidad_id == comunidad_id, ComunidadAviso.estado == "publicado", aviso_a_la_vista(),
        ComunidadAviso.destinatarios == "todos")
        .order_by(ComunidadAviso.publicado_en.desc()).limit(5)).all()
    try:
        from services.comunidades_cuentas import token as cuentas_token
        cuentas = cuentas_token(tenant_id, comunidad_id)
    except Exception:
        cuentas = None
    return {"consejo": {
        "comunidad": comunidad.nombre, "moneda": comunidad.moneda, "cuentas_token": cuentas,
        "cobranza": {key: cuenta[key] for key in ("emitido", "cobrado", "a_cobrar", "vencido", "cobranza_pct", "unidades_con_deuda_vencida")},
        "mes": mes, "historial": [{"periodo": l.periodo, "total": str(Decimal(l.total or 0).quantize(Decimal("0.01")))} for l in reversed(emitidas)],
        "reclamos": {"abiertos": abiertos[:20], "abiertos_total": len(abiertos), "resueltos": len(tickets) - len(abiertos)},
        "avisos": [{"titulo": a.titulo, "cuerpo": a.cuerpo, "publicado_en": a.publicado_en.isoformat() if a.publicado_en else None} for a in avisos],
        "votaciones": [{key: v[key] for key in ("pregunta", "estado", "opciones", "participacion_pct", "unidades_que_votaron", "unidades_total")}
                       for v in votaciones(session, tenant_id, comunidad_id)[:5]]}}
