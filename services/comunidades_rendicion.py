"""Rendición de cuentas: everything an administration must hand over for a period, in one place.

It serves the yearly account to the owners' meeting and the handover to a new administration:
what came in (payments by means), what went out (issued expenses by category and supplier),
what is still owed at the close (unit by unit), the periods issued, and the loose ends
(open claims, plans in force, expenses without a receipt). Read-only; computed from the ledger.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from models import MunicipioTicket
from models_comunidades import (ComunidadCargo, ComunidadGasto, ComunidadLiquidacion, ComunidadPago, ComunidadPersona,
                                ComunidadReclamo, ComunidadUnidad, ComunidadVotacion)
from services.comunidades import ComunidadError, _comunidad, hoy_local

APERTURA = "0000-00"
CERO = Decimal(0)


def _m(valor) -> str:
    return str(Decimal(valor or 0).quantize(Decimal("0.01")))


def _fechas(desde, hasta) -> tuple[date, date]:
    hoy = hoy_local()
    try:
        d = date.fromisoformat(desde) if desde else date(hoy.year, 1, 1)
        h = date.fromisoformat(hasta) if hasta else hoy
    except (TypeError, ValueError):
        raise ComunidadError("rendicion_fechas_invalidas") from None
    if d > h or h > hoy or (h - d).days > 731:
        raise ComunidadError("rendicion_fechas_invalidas")
    return d, h


def rendicion(session, tenant_id: int, comunidad_id: int, desde=None, hasta=None) -> dict:
    from services.comunidades_operacion import CERRADOS
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    d, h = _fechas(desde, hasta)
    p_desde, p_hasta = f"{d.year:04d}-{d.month:02d}", f"{h.year:04d}-{h.month:02d}"

    # Income: payments received in the period, by means.
    pagos = session.execute(select(ComunidadPago.medio, func.count(ComunidadPago.id), func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad_id, ComunidadPago.estado == "registrado",
               ComunidadPago.fecha >= d, ComunidadPago.fecha <= h).group_by(ComunidadPago.medio)).all()
    ingresos = sum((Decimal(str(t)) for _m_, _n, t in pagos), CERO)

    # Expenses: those of the periods issued within the range (opening balances aside).
    liquidaciones = session.scalars(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad_id, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo != APERTURA, ComunidadLiquidacion.periodo >= p_desde, ComunidadLiquidacion.periodo <= p_hasta)
        .order_by(ComunidadLiquidacion.periodo)).all()
    ids = [l.id for l in liquidaciones] or [0]
    gastos = session.scalars(select(ComunidadGasto).where(ComunidadGasto.tenant_id == tenant_id, ComunidadGasto.liquidacion_id.in_(ids))).all()
    por_rubro, por_proveedor = defaultdict(Decimal), defaultdict(Decimal)
    sin_comprobante = 0
    for g in gastos:
        por_rubro[g.rubro] += Decimal(g.importe)
        if g.proveedor:
            por_proveedor[g.proveedor] += Decimal(g.importe)
        if not g.comprobante_url:
            sin_comprobante += 1
    egresos = sum(por_rubro.values(), CERO)

    # What each unit owes at the close: charges of the periods up to the close minus payments up to the close.
    cargado = dict(session.execute(select(ComunidadCargo.unidad_id,
            func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id == comunidad_id,
               ComunidadLiquidacion.estado == "emitida", ComunidadLiquidacion.periodo <= p_hasta)
        .group_by(ComunidadCargo.unidad_id)).all())
    pagado = dict(session.execute(select(ComunidadPago.unidad_id, func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad_id,
               ComunidadPago.estado == "registrado", ComunidadPago.fecha <= h).group_by(ComunidadPago.unidad_id)).all())
    titulares = {}
    for unidad_id, nombre in session.execute(select(ComunidadPersona.unidad_id, ComunidadPersona.nombre).where(
            ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id,
            ComunidadPersona.estado == "activa", ComunidadPersona.rol == "propietario").order_by(ComunidadPersona.id)).all():
        titulares.setdefault(unidad_id, nombre)
    unidades = session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id).order_by(ComunidadUnidad.codigo)).all()
    saldos = []
    for u in unidades:
        saldo = Decimal(str(cargado.get(u.id, 0))) - Decimal(str(pagado.get(u.id, 0)))
        saldos.append({"unidad": u.codigo, "titular": titulares.get(u.id), "saldo": _m(saldo)})
    a_cobrar = sum((max(CERO, Decimal(s["saldo"])) for s in saldos), CERO)

    estados = [str(e or "").strip().lower() for (e,) in session.execute(select(MunicipioTicket.estado)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id == comunidad_id,
               MunicipioTicket.tenant_id == tenant_id)).all()]
    votaciones = session.scalars(select(ComunidadVotacion).where(ComunidadVotacion.tenant_id == tenant_id,
        ComunidadVotacion.comunidad_id == comunidad_id).order_by(ComunidadVotacion.id.desc()).limit(20)).all()
    try:
        from services.comunidades_planes import planes as planes_de
        planes_vigentes = sum(1 for p in planes_de(session, tenant_id, comunidad_id) if p["estado"] == "vigente")
    except Exception:
        planes_vigentes = 0  # the plans table may not exist yet in an old database

    return {"rendicion": {
        "comunidad": comunidad.nombre, "moneda": comunidad.moneda, "desde": d.isoformat(), "hasta": h.isoformat(),
        "resumen": {"ingresos": _m(ingresos), "egresos": _m(egresos), "resultado": _m(ingresos - egresos), "a_cobrar_al_cierre": _m(a_cobrar)},
        "ingresos": [{"medio": medio, "pagos": n, "importe": _m(t)} for medio, n, t in sorted(pagos, key=lambda x: -Decimal(str(x[2])))],
        "egresos_por_rubro": [{"rubro": r, "importe": _m(v)} for r, v in sorted(por_rubro.items(), key=lambda kv: -kv[1])],
        "proveedores": [{"proveedor": p, "importe": _m(v)} for p, v in sorted(por_proveedor.items(), key=lambda kv: -kv[1])[:15]],
        "liquidaciones": [{"periodo": l.periodo, "total": _m(l.total), "vencimiento": l.vencimiento.isoformat() if l.vencimiento else None}
                          for l in liquidaciones],
        "saldos": saldos,
        "pendientes": {"reclamos_abiertos": sum(1 for e in estados if e not in CERRADOS), "reclamos_resueltos": sum(1 for e in estados if e in CERRADOS),
                       "gastos_sin_comprobante": sin_comprobante, "planes_vigentes": planes_vigentes},
        "votaciones": [{"pregunta": v.pregunta, "estado": v.estado} for v in votaciones]}}
