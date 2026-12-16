"""Payment plans: a unit's debt split into monthly instalments.

Nothing about payments changes: they keep going to the unit's account and settle the oldest
debt first. A plan records what was agreed (how much, how many instalments, from when) and
measures progress with the payments made since it was agreed. One plan in force per unit.
"""
from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import func, select

from models_comunidades import ComunidadCargo, ComunidadPago, ComunidadPlanPago, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad, hoy_local

CUOTAS = range(2, 25)
CENT = Decimal("0.01")


def _m(valor) -> str:
    return str(Decimal(valor or 0).quantize(CENT))


def _mes(base: date, n: int) -> date:
    y, m = divmod(base.month - 1 + n, 12)
    y, m = base.year + y, m + 1
    return date(y, m, min(base.day, calendar.monthrange(y, m)[1]))


def _saldo(session, tenant_id: int, unidad_id: int) -> Decimal:
    cargado = session.scalar(select(func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.unidad_id == unidad_id)) or 0
    pagado = session.scalar(select(func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.unidad_id == unidad_id, ComunidadPago.estado == "registrado")) or 0
    return Decimal(str(cargado)) - Decimal(str(pagado))


def cuotas_de(deuda: Decimal, cuotas: int) -> list[Decimal]:
    """Equal instalments to the cent; the last one takes what the rounding left over."""
    base = (deuda / cuotas).quantize(CENT, rounding=ROUND_DOWN)
    return [base] * (cuotas - 1) + [deuda - base * (cuotas - 1)]


def ver(session, plan: ComunidadPlanPago, codigo: str | None = None, *, hoy: date | None = None) -> dict:
    hoy = hoy or hoy_local()
    pagado = Decimal(str(session.scalar(select(func.coalesce(func.sum(ComunidadPago.importe), 0)).where(
        ComunidadPago.tenant_id == plan.tenant_id, ComunidadPago.unidad_id == plan.unidad_id,
        ComunidadPago.estado == "registrado", ComunidadPago.fecha >= plan.desde)) or 0))
    montos = cuotas_de(Decimal(plan.deuda), plan.cuotas)
    calendario, acumulado, pagadas = [], Decimal(0), 0
    for n, monto in enumerate(montos):
        acumulado += monto
        cubierta = pagado >= acumulado
        pagadas += 1 if cubierta else 0
        vence = _mes(plan.primera, n)
        calendario.append({"numero": n + 1, "vence": vence.isoformat(), "importe": _m(monto),
                           "estado": "pagada" if cubierta else ("vencida" if vence < hoy else "pendiente")})
    estado = plan.estado
    if estado == "vigente" and pagado >= Decimal(plan.deuda):
        estado = "cumplido"
    proxima = next((c for c in calendario if c["estado"] != "pagada"), None)
    return {"id": plan.id, "unidad_id": plan.unidad_id, "unidad": codigo, "deuda": _m(plan.deuda), "cuotas": plan.cuotas,
            "importe_cuota": _m(plan.importe_cuota), "desde": plan.desde.isoformat(), "estado": estado,
            "pagado": _m(min(pagado, Decimal(plan.deuda))), "cuotas_pagadas": pagadas,
            "atrasado": estado == "vigente" and any(c["estado"] == "vencida" for c in calendario),
            "proxima": proxima, "calendario": calendario}


def crear(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"unidad", "cuotas", "primera"}:
        raise ComunidadError("plan_campo_invalido")
    codigo, cuotas = data.get("unidad"), data.get("cuotas")
    unidad = session.scalar(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id,
        func.lower(ComunidadUnidad.codigo) == " ".join(codigo.split()).lower())) if isinstance(codigo, str) and codigo.strip() else None
    if unidad is None:
        raise ComunidadError("plan_unidad_desconocida")
    if type(cuotas) is not int or cuotas not in CUOTAS:
        raise ComunidadError("plan_cuotas_invalidas")
    hoy = hoy_local()
    try:
        primera = date.fromisoformat(data["primera"]) if data.get("primera") else _mes(hoy, 1)
    except (TypeError, ValueError):
        raise ComunidadError("plan_campo_invalido") from None
    if primera < hoy or primera > _mes(hoy, 3):
        raise ComunidadError("plan_fecha_invalida")
    vigente = session.scalar(select(ComunidadPlanPago).where(ComunidadPlanPago.tenant_id == tenant_id,
        ComunidadPlanPago.unidad_id == unidad.id, ComunidadPlanPago.estado == "vigente").with_for_update())
    if vigente is not None and ver(session, vigente)["estado"] == "vigente":
        raise ComunidadError("plan_ya_vigente", 409)
    if vigente is not None:
        vigente.estado = "cumplido"
    deuda = _saldo(session, tenant_id, unidad.id)
    if deuda <= 0:
        raise ComunidadError("plan_sin_deuda", 409)
    plan = ComunidadPlanPago(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id, deuda=deuda, cuotas=cuotas,
        importe_cuota=cuotas_de(deuda, cuotas)[0], desde=hoy, primera=primera,
        creado_por=autor_id if type(autor_id) is int else None)
    session.add(plan)
    session.flush()
    return {"plan": ver(session, plan, unidad.codigo)}


def planes(session, tenant_id: int, comunidad_id: int) -> list[dict]:
    _comunidad(session, tenant_id, comunidad_id)
    filas = session.execute(select(ComunidadPlanPago, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadPlanPago.unidad_id)
        .where(ComunidadPlanPago.tenant_id == tenant_id, ComunidadPlanPago.comunidad_id == comunidad_id,
               ComunidadPlanPago.estado != "anulado")
        .order_by(ComunidadPlanPago.creado_en.desc()).limit(200)).all()
    return [ver(session, plan, codigo) for plan, codigo in filas]


def anular(session, tenant_id: int, comunidad_id: int, plan_id: int) -> dict:
    plan = session.scalar(select(ComunidadPlanPago).where(ComunidadPlanPago.id == plan_id,
        ComunidadPlanPago.tenant_id == tenant_id, ComunidadPlanPago.comunidad_id == comunidad_id).with_for_update())
    if plan is None:
        raise ComunidadError("plan_no_encontrado", 404)
    plan.estado = "anulado"
    session.flush()
    return {"plan": {"id": plan.id, "estado": plan.estado}}


def del_vecino(session, tenant_id: int, unidad_id: int) -> dict | None:
    plan = session.scalar(select(ComunidadPlanPago).where(ComunidadPlanPago.tenant_id == tenant_id,
        ComunidadPlanPago.unidad_id == unidad_id, ComunidadPlanPago.estado == "vigente")
        .order_by(ComunidadPlanPago.id.desc()).limit(1))
    return None if plan is None else ver(session, plan)
