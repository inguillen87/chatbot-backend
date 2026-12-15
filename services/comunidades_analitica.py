"""The administration's numbers across all its communities: what a dashboard shows at a glance.

- Monthly collection: what was issued each period and what came in each month (last 12).
- Debt by age: overdue money split by how long it has been overdue. Payments settle the
  oldest charge first, the same rule the current account uses.
- Late-payment rate against the Argentine reference (about 17 % of units), per community.
- The biggest overdue balances, open claims by age, and what is waiting for someone.

Read-only; every query is scoped to the tenant and, for an employee, to their communities.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from models import MunicipioTicket
from models_comunidades import (Comunidad, ComunidadCargo, ComunidadFactura, ComunidadGasto, ComunidadLiquidacion,
                                ComunidadPago, ComunidadPersona, ComunidadReclamo, ComunidadUnidad)
from services.comunidades import hoy_local

APERTURA = "0000-00"
TRAMOS = (("0-30", 30), ("31-60", 60), ("61-90", 90), ("90+", None))
REFERENCIA_MOROSIDAD = "17"  # % of units with overdue debt, Argentine average reported by the sector
CERO = Decimal(0)


def _m(valor) -> str:
    return str(Decimal(valor or 0).quantize(Decimal("0.01")))


def _tramo(dias: int) -> str:
    for nombre, tope in TRAMOS:
        if tope is None or dias <= tope:
            return nombre
    return TRAMOS[-1][0]


def _meses(hoy: date, n=12) -> list[str]:
    y, m, out = hoy.year, hoy.month, []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return list(reversed(out))


def analitica(session, tenant_id: int, permitidas=None, *, hoy: date | None = None) -> dict:
    hoy = hoy or hoy_local()
    q = select(Comunidad).where(Comunidad.tenant_id == tenant_id, Comunidad.estado == "activa").order_by(Comunidad.nombre)
    comunidades = [c for c in session.scalars(q).all() if permitidas is None or c.id in permitidas]
    ids = [c.id for c in comunidades] or [0]
    monedas = defaultdict(int)
    for c in comunidades:
        monedas[c.moneda] += 1
    moneda = max(monedas, key=monedas.get) if monedas else "ARS"
    por_id = {c.id: c for c in comunidades}

    # Charges with their due date, oldest first, and what each unit has paid.
    cargos = session.execute(select(ComunidadCargo.unidad_id, ComunidadCargo.comunidad_id, ComunidadLiquidacion.periodo,
            ComunidadLiquidacion.vencimiento, ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id.in_(ids))
        .order_by(ComunidadLiquidacion.periodo, ComunidadCargo.id)).all()
    pagos = session.execute(select(ComunidadPago.unidad_id, ComunidadPago.comunidad_id, ComunidadPago.fecha, ComunidadPago.importe)
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id.in_(ids),
               ComunidadPago.estado == "registrado")).all()
    pagado = defaultdict(Decimal)
    for unidad_id, _c, _f, importe in pagos:
        pagado[unidad_id] += Decimal(importe)

    tramos = {nombre: {"tramo": nombre, "importe": CERO, "unidades": 0} for nombre, _ in TRAMOS}
    deuda_unidad: dict[int, dict] = {}
    restante = dict(pagado)
    for unidad_id, comunidad_id, _periodo, vence, importe in cargos:
        importe = Decimal(importe)
        cubre = min(importe, restante.get(unidad_id, CERO))
        restante[unidad_id] = restante.get(unidad_id, CERO) - cubre
        falta = importe - cubre
        if falta <= 0 or vence is None or vence >= hoy:
            continue
        dias = (hoy - vence).days
        fila = deuda_unidad.setdefault(unidad_id, {"comunidad_id": comunidad_id, "vencido": CERO, "dias": 0})
        fila["vencido"] += falta
        fila["dias"] = max(fila["dias"], dias)
        tramos[_tramo(dias)]["importe"] += falta
    for fila in deuda_unidad.values():
        tramos[_tramo(fila["dias"])]["unidades"] += 1

    unidades = dict(session.execute(select(ComunidadUnidad.comunidad_id, func.count(ComunidadUnidad.id))
        .where(ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id.in_(ids))
        .group_by(ComunidadUnidad.comunidad_id)).all())
    total_unidades = sum(unidades.values())
    morosas = len(deuda_unidad)

    # Per community: overdue money, late units and the share collected.
    emitido_c, cobrado_c = defaultdict(Decimal), defaultdict(Decimal)
    for _u, comunidad_id, _p, _v, importe in cargos:
        emitido_c[comunidad_id] += Decimal(importe)
    for _u, comunidad_id, _f, importe in pagos:
        cobrado_c[comunidad_id] += Decimal(importe)
    vencido_c, morosas_c = defaultdict(Decimal), defaultdict(int)
    for fila in deuda_unidad.values():
        vencido_c[fila["comunidad_id"]] += fila["vencido"]
        morosas_c[fila["comunidad_id"]] += 1
    por_comunidad = []
    for c in comunidades:
        e = emitido_c[c.id]
        por_comunidad.append({"id": c.id, "nombre": c.nombre, "tipo": c.tipo, "moneda": c.moneda,
            "vencido": _m(vencido_c[c.id]), "unidades": unidades.get(c.id, 0), "unidades_morosas": morosas_c[c.id],
            "morosidad_pct": str((Decimal(morosas_c[c.id]) * 100 / unidades[c.id]).quantize(Decimal("0.1"))) if unidades.get(c.id) else None,
            "cobranza_pct": str((cobrado_c[c.id] * 100 / e).quantize(Decimal("0.1"))) if e > 0 else None})
    por_comunidad.sort(key=lambda f: -Decimal(f["vencido"]))

    # Twelve months: issued per period (opening balances aside) and collected per month of payment.
    meses = _meses(hoy)
    emitido_mes, cobrado_mes = defaultdict(Decimal), defaultdict(Decimal)
    for _u, comunidad_id, periodo, _v, importe in cargos:
        if periodo != APERTURA and por_id[comunidad_id].moneda == moneda:
            emitido_mes[periodo] += Decimal(importe)
    for _u, comunidad_id, fecha, importe in pagos:
        if por_id[comunidad_id].moneda == moneda:
            cobrado_mes[f"{fecha.year:04d}-{fecha.month:02d}"] += Decimal(importe)
    primero = next((i for i, m in enumerate(meses) if emitido_mes[m] or cobrado_mes[m]), len(meses) - 1)
    serie = [{"periodo": m, "emitido": _m(emitido_mes[m]), "cobrado": _m(cobrado_mes[m])} for m in meses[primero:]]

    codigos = dict(session.execute(select(ComunidadUnidad.id, ComunidadUnidad.codigo)
        .where(ComunidadUnidad.id.in_(list(deuda_unidad) or [0]), ComunidadUnidad.tenant_id == tenant_id)).all())
    titulares = {}
    for unidad_id, nombre in session.execute(select(ComunidadPersona.unidad_id, ComunidadPersona.nombre)
            .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.unidad_id.in_(list(deuda_unidad) or [0]),
                   ComunidadPersona.estado == "activa", ComunidadPersona.rol == "propietario")
            .order_by(ComunidadPersona.id)).all():
        titulares.setdefault(unidad_id, nombre)
    deudores = sorted(({"unidad_id": u, "unidad": codigos.get(u), "titular": titulares.get(u),
                        "comunidad_id": f["comunidad_id"], "comunidad": por_id[f["comunidad_id"]].nombre,
                        "moneda": por_id[f["comunidad_id"]].moneda, "vencido": _m(f["vencido"]), "dias": f["dias"]}
                       for u, f in deuda_unidad.items()), key=lambda d: -Decimal(d["vencido"]))[:10]

    # Open claims by how long they have been waiting.
    ahora = datetime.now(timezone.utc)
    from services.comunidades_operacion import CERRADOS
    espera = {"Hoy": 0, "1 a 3 días": 0, "4 a 7 días": 0, "Más de 7 días": 0}
    abiertos = 0
    for fecha, estado in session.execute(select(MunicipioTicket.fecha, MunicipioTicket.estado)
            .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
            .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id.in_(ids),
                   MunicipioTicket.tenant_id == tenant_id)).all():
        if str(estado or "").strip().lower() in CERRADOS:
            continue
        abiertos += 1
        f = fecha if fecha is None or fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)
        dias = 0 if f is None else max(0, (ahora - f).days)
        espera["Hoy" if dias < 1 else "1 a 3 días" if dias <= 3 else "4 a 7 días" if dias <= 7 else "Más de 7 días"] += 1

    para_aprobar = session.scalar(select(func.count(ComunidadFactura.id)).where(ComunidadFactura.tenant_id == tenant_id,
        ComunidadFactura.comunidad_id.in_(ids), ComunidadFactura.estado == "pendiente")) or 0
    altas = session.scalar(select(func.count(ComunidadPersona.id)).where(ComunidadPersona.tenant_id == tenant_id,
        ComunidadPersona.comunidad_id.in_(ids), ComunidadPersona.estado == "pendiente")) or 0
    ultimas = select(ComunidadLiquidacion.comunidad_id, func.max(ComunidadLiquidacion.periodo).label("periodo")).where(
        ComunidadLiquidacion.tenant_id == tenant_id, ComunidadLiquidacion.comunidad_id.in_(ids),
        ComunidadLiquidacion.estado == "emitida", ComunidadLiquidacion.periodo != APERTURA
    ).group_by(ComunidadLiquidacion.comunidad_id).subquery()
    sin_comprobante = session.scalar(select(func.count(ComunidadGasto.id))
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
        .join(ultimas, (ultimas.c.comunidad_id == ComunidadLiquidacion.comunidad_id) & (ultimas.c.periodo == ComunidadLiquidacion.periodo))
        .where(ComunidadGasto.tenant_id == tenant_id, ComunidadGasto.comprobante_url.is_(None))) or 0

    vencido_total = sum((f["vencido"] for f in deuda_unidad.values() if por_id[f["comunidad_id"]].moneda == moneda), CERO)
    return {"analitica": {
        "moneda": moneda, "hoy": hoy.isoformat(),
        "morosidad": {"unidades_morosas": morosas, "unidades": total_unidades, "vencido": _m(vencido_total),
                      "pct": str((Decimal(morosas) * 100 / total_unidades).quantize(Decimal("0.1"))) if total_unidades else None,
                      "referencia_pct": REFERENCIA_MOROSIDAD},
        "antiguedad": [{**t, "importe": _m(t["importe"])} for t in tramos.values()],
        "cobranza_mensual": serie,
        "por_comunidad": por_comunidad,
        "deudores": deudores,
        "reclamos": {"abiertos": abiertos, "espera": [{"tramo": k, "cantidad": v} for k, v in espera.items()]},
        "pendientes": {"facturas_para_aprobar": para_aprobar, "altas": altas, "gastos_sin_comprobante": sin_comprobante}}}
