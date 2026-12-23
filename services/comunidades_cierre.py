"""How each community closed a month: collected, spent, still owed, claims and reserve fund.

It writes itself from the ledger, so there is nothing to prepare, store or send. By default the
last finished month. Only what the records hold: a month without an issued period says so
instead of showing an expense of zero.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from models import MunicipioTicket
from models_comunidades import (Comunidad, ComunidadCargo, ComunidadFondoMovimiento, ComunidadGasto, ComunidadLiquidacion,
                                ComunidadPago, ComunidadReclamo)
from services.comunidades import ComunidadError, hoy_local
from services.comunidades_expensas import APERTURA, _m
from services.comunidades_libro import FONDO, _MES

CERO = Decimal(0)
ZONA = ZoneInfo("America/Argentina/Buenos_Aires")


def _anterior(mes: str) -> str:
    y, m = int(mes[:4]), int(mes[5:])
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def _limites(mes: str) -> tuple[date, date]:
    """First day of the month and first day of the next one."""
    primero = date(int(mes[:4]), int(mes[5:]), 1)
    return primero, (primero + timedelta(days=32)).replace(day=1)


def cierre(session, tenant_id: int, permitidas=None, mes=None) -> dict:
    actual = hoy_local().isoformat()[:7]
    mes = mes or _anterior(actual)
    if not isinstance(mes, str) or not _MES.fullmatch(mes) or mes > actual or mes < "2000-02":
        raise ComunidadError("cierre_mes_invalido")
    antes = _anterior(mes)
    desde, hasta = _limites(mes)
    donde = [Comunidad.tenant_id == tenant_id]
    if permitidas is not None:
        donde.append(Comunidad.id.in_(list(permitidas) or [0]))
    comunidades = session.scalars(select(Comunidad).where(*donde).order_by(Comunidad.nombre)).all()
    ids = [c.id for c in comunidades] or [0]
    d = lambda valor: Decimal(str(valor or 0))  # noqa: E731

    cobrado, pagos = defaultdict(Decimal), defaultdict(int)
    for clave, inicio, fin in ((mes, desde, hasta), (antes, *_limites(antes))):
        for cid, n, total in session.execute(select(ComunidadPago.comunidad_id, func.count(ComunidadPago.id), func.sum(ComunidadPago.importe))
                .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id.in_(ids), ComunidadPago.estado == "registrado",
                       ComunidadPago.fecha >= inicio, ComunidadPago.fecha < fin).group_by(ComunidadPago.comunidad_id)):
            cobrado[cid, clave], pagos[cid, clave] = d(total), int(n)

    gastado, rubros, emitidos = defaultdict(Decimal), defaultdict(dict), set()
    for cid, periodo in session.execute(select(ComunidadLiquidacion.comunidad_id, ComunidadLiquidacion.periodo).where(
            ComunidadLiquidacion.tenant_id == tenant_id, ComunidadLiquidacion.comunidad_id.in_(ids),
            ComunidadLiquidacion.estado == "emitida", ComunidadLiquidacion.periodo.in_([mes, antes]))):
        emitidos.add((cid, periodo))
    fondo = defaultdict(Decimal)
    for cid, periodo, rubro, total in session.execute(select(ComunidadGasto.comunidad_id, ComunidadLiquidacion.periodo, ComunidadGasto.rubro,
                func.sum(ComunidadGasto.importe))
            .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
            .where(ComunidadGasto.tenant_id == tenant_id, ComunidadGasto.comunidad_id.in_(ids), ComunidadLiquidacion.estado == "emitida",
                   ComunidadLiquidacion.periodo != APERTURA, ComunidadLiquidacion.periodo <= mes,
                   (ComunidadGasto.rubro == FONDO) | ComunidadLiquidacion.periodo.in_([mes, antes]))
            .group_by(ComunidadGasto.comunidad_id, ComunidadLiquidacion.periodo, ComunidadGasto.rubro)):
        if rubro == FONDO:
            fondo[cid] += d(total)
        if periodo in (mes, antes):
            gastado[cid, periodo] += d(total)
            if periodo == mes:
                rubros[cid][rubro] = d(total)
    con_fondo = {cid for cid in fondo}
    for cid, tipo, total in session.execute(select(ComunidadFondoMovimiento.comunidad_id, ComunidadFondoMovimiento.tipo,
                func.sum(ComunidadFondoMovimiento.importe))
            .where(ComunidadFondoMovimiento.tenant_id == tenant_id, ComunidadFondoMovimiento.comunidad_id.in_(ids),
                   ComunidadFondoMovimiento.estado == "registrado", ComunidadFondoMovimiento.fecha < hasta)
            .group_by(ComunidadFondoMovimiento.comunidad_id, ComunidadFondoMovimiento.tipo)):
        con_fondo.add(cid)
        fondo[cid] += d(total) if tipo == "saldo_inicial" else -d(total)

    # Unit by unit: what one paid ahead does not cover what another owes.
    saldos = defaultdict(Decimal)
    for cid, unidad, total in session.execute(select(ComunidadCargo.comunidad_id, ComunidadCargo.unidad_id,
                func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas))
            .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
            .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id.in_(ids), ComunidadLiquidacion.estado == "emitida",
                   ComunidadLiquidacion.periodo <= mes).group_by(ComunidadCargo.comunidad_id, ComunidadCargo.unidad_id)):
        saldos[cid, unidad] += d(total)
    for cid, unidad, total in session.execute(select(ComunidadPago.comunidad_id, ComunidadPago.unidad_id, func.sum(ComunidadPago.importe))
            .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id.in_(ids), ComunidadPago.estado == "registrado",
                   ComunidadPago.fecha < hasta).group_by(ComunidadPago.comunidad_id, ComunidadPago.unidad_id)):
        saldos[cid, unidad] -= d(total)
    deuda, deudores = defaultdict(Decimal), defaultdict(int)
    for (cid, _unidad), saldo in saldos.items():
        if saldo > 0:
            deuda[cid] += saldo
            deudores[cid] += 1

    from services.comunidades_operacion import _abierto
    nuevos, abiertos = defaultdict(int), defaultdict(int)
    inicio, fin = (datetime.combine(dia, time.min, ZONA).astimezone(timezone.utc) for dia in (desde, hasta))
    origen = (select(ComunidadReclamo.comunidad_id, MunicipioTicket.estado, func.count(MunicipioTicket.id))
              .join(MunicipioTicket, MunicipioTicket.id == ComunidadReclamo.ticket_id)
              .where(ComunidadReclamo.tenant_id == tenant_id, MunicipioTicket.tenant_id == tenant_id, ComunidadReclamo.comunidad_id.in_(ids),
                     ComunidadReclamo.created_at >= inicio, ComunidadReclamo.created_at < fin)
              .group_by(ComunidadReclamo.comunidad_id, MunicipioTicket.estado))
    for cid, estado, n in session.execute(origen):
        nuevos[cid] += int(n)
        abiertos[cid] += int(n) if _abierto(estado) else 0

    filas, totales = [], defaultdict(lambda: defaultdict(Decimal))
    for c in comunidades:
        emitido = (c.id, mes) in emitidos
        fila = {"id": c.id, "nombre": c.nombre, "tipo": c.tipo, "moneda": c.moneda,
                "cobrado": _m(cobrado[c.id, mes]), "pagos": pagos[c.id, mes], "cobrado_antes": _m(cobrado[c.id, antes]),
                "gastado": _m(gastado[c.id, mes]) if emitido else None,
                "gastado_antes": _m(gastado[c.id, antes]) if (c.id, antes) in emitidos else None,
                "rubros": [{"rubro": r, "importe": _m(v)} for r, v in sorted(rubros[c.id].items(), key=lambda kv: -kv[1])[:3]],
                "a_cobrar": _m(deuda[c.id]), "unidades_con_deuda": deudores[c.id],
                "reclamos": nuevos[c.id], "reclamos_sin_resolver": abiertos[c.id],
                "fondo": _m(fondo[c.id]) if c.id in con_fondo else None}
        fila["con_datos"] = bool(emitido or fila["pagos"] or fila["reclamos"])
        filas.append(fila)
        suma = totales[c.moneda]
        suma["cobrado"] += cobrado[c.id, mes]; suma["cobrado_antes"] += cobrado[c.id, antes]
        suma["gastado"] += gastado[c.id, mes] if emitido else CERO
        suma["a_cobrar"] += deuda[c.id]
    return {"mes": mes, "anterior": antes, "cerrado": mes < actual, "comunidades": filas,
            "reclamos": sum(nuevos.values()), "sin_emitir": sum(1 for f in filas if f["gastado"] is None),
            "totales": [{"moneda": moneda, **{k: _m(v) for k, v in sorted(suma.items())}} for moneda, suma in sorted(totales.items())]}
