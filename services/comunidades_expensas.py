"""Common costs of a community: expenses of a period, each unit's share, payments and balances.

Rules that keep the money right:
- amounts are decimals with two places, never floats;
- a period is a draft until it is issued; issuing fixes each unit's share and nothing in it changes afterwards;
- the shares of a period add up to its total exactly (largest remainders get the leftover cents);
- a payment is never edited or deleted: it is voided and recorded again.
Every query is scoped by ``tenant_id``.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from sqlalchemy import func, select

from models_comunidades import (ComunidadCargo, ComunidadGasto, ComunidadLiquidacion, ComunidadPago,
                                ComunidadPersona, ComunidadUnidad)
from services.comunidades import ComunidadError, _comunidad, _text, hoy_local

RUBROS = ("sueldos_y_cargas", "servicios", "mantenimiento", "limpieza", "seguros", "administracion",
          "ascensores", "seguridad", "fondo_de_reserva", "otros")
TIPOS_GASTO = ("ordinario", "extraordinario")
MEDIOS = ("transferencia", "efectivo", "debito", "tarjeta", "cheque", "otro")
_PERIODO = re.compile(r"^(20\d{2})-(0[1-9]|1[0-2])$")
# Balances carried over from before the system: an issued, immutable pseudo-period that sorts first.
APERTURA = "0000-00"
CENT, CIEN, MAXIMO = Decimal("0.01"), Decimal("100"), Decimal("999999999999.99")


def importe(value, *, code="importe_invalido") -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, str)) and not isinstance(value, Decimal):
        raise ComunidadError(code)
    try:
        text = str(value).strip().replace(" ", "")
        if "," in text:  # 1.234,56 → 1234.56
            text = text.replace(".", "").replace(",", ".")
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ComunidadError(code) from None
    if not number.is_finite() or number <= 0 or number > MAXIMO or number != number.quantize(CENT):
        raise ComunidadError(code)
    return number.quantize(CENT)


def _fecha(value, code):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(value) if isinstance(value, str) else (_ for _ in ()).throw(ValueError())
    except ValueError:
        raise ComunidadError(code) from None


def prorratear(total: Decimal, coeficientes: dict) -> dict:
    """Split ``total`` by coefficient so the parts add up to it exactly.

    Each part is rounded down to the cent; the cents left over go, one each, to
    the largest remainders (ties: larger coefficient, then lower id), so the
    result does not depend on the order the units come in.
    """
    suma = sum(coeficientes.values(), Decimal(0))
    if not coeficientes or suma != CIEN:
        raise ComunidadError("liquidacion_coeficientes_incompletos", 409)
    exactos = {key: total * value / CIEN for key, value in coeficientes.items()}
    partes = {key: value.quantize(CENT, rounding=ROUND_DOWN) for key, value in exactos.items()}
    sobrante = int((total - sum(partes.values(), Decimal(0))) / CENT)
    orden = sorted(coeficientes, key=lambda key: (-(exactos[key] - partes[key]), -coeficientes[key], key))
    for key in orden[:sobrante]:
        partes[key] += CENT
    return partes


def _liquidacion(session, tenant_id, comunidad_id, liquidacion_id, *, bloquear=False):
    query = select(ComunidadLiquidacion).where(ComunidadLiquidacion.id == liquidacion_id,
        ComunidadLiquidacion.tenant_id == tenant_id, ComunidadLiquidacion.comunidad_id == comunidad_id)
    row = session.scalar(query.with_for_update() if bloquear else query)
    if row is None:
        raise ComunidadError("liquidacion_no_encontrada", 404)
    return row


def abrir_liquidacion(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    """The draft of a period; asking again for the same period returns the one that exists."""
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"periodo", "vencimiento"}:
        raise ComunidadError("liquidacion_campo_invalido")
    periodo = data.get("periodo")
    if not isinstance(periodo, str) or not _PERIODO.fullmatch(periodo):
        raise ComunidadError("liquidacion_periodo_invalido")
    vencimiento = _fecha(data.get("vencimiento"), "liquidacion_campo_invalido")
    row = session.scalar(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad.id, ComunidadLiquidacion.periodo == periodo))
    if row is None:
        row = ComunidadLiquidacion(tenant_id=tenant_id, comunidad_id=comunidad.id, periodo=periodo,
                                   vencimiento=vencimiento, total=Decimal(0))
        session.add(row)
    elif row.estado == "borrador" and "vencimiento" in data:
        row.vencimiento = vencimiento
    session.flush()
    return ver_liquidacion(session, tenant_id, comunidad.id, row.id)


def _borrador(session, tenant_id, comunidad_id, liquidacion_id):
    row = _liquidacion(session, tenant_id, comunidad_id, liquidacion_id, bloquear=True)
    if row.estado != "borrador":
        raise ComunidadError("liquidacion_ya_emitida", 409)
    return row


def _retotalizar(session, liquidacion):
    liquidacion.total = session.scalar(select(func.coalesce(func.sum(ComunidadGasto.importe), 0))
        .where(ComunidadGasto.liquidacion_id == liquidacion.id)) or Decimal(0)


def agregar_gasto(session, tenant_id: int, comunidad_id: int, liquidacion_id: int, data: dict) -> dict:
    liquidacion = _borrador(session, tenant_id, comunidad_id, liquidacion_id)
    if not isinstance(data, dict) or set(data) - {"concepto", "rubro", "tipo", "proveedor", "comprobante", "comprobante_url", "importe"}:
        raise ComunidadError("gasto_campo_invalido")
    rubro, tipo = data.get("rubro", "otros"), data.get("tipo", "ordinario")
    if rubro not in RUBROS or tipo not in TIPOS_GASTO:
        raise ComunidadError("gasto_campo_invalido")
    try:
        concepto = _text(data.get("concepto"), 200, required=True)
        proveedor, comprobante = _text(data.get("proveedor") or None, 200), _text(data.get("comprobante") or None, 80)
    except ComunidadError:
        raise ComunidadError("gasto_campo_invalido") from None
    enlace = data.get("comprobante_url") or None
    # Only a plain https link to the receipt: nothing else is stored or fetched.
    if enlace is not None and (not isinstance(enlace, str) or len(enlace) > 500
                               or not re.fullmatch(r"https://[^\s<>\"']{4,}", enlace.strip())):
        raise ComunidadError("gasto_campo_invalido")
    session.add(ComunidadGasto(tenant_id=tenant_id, comunidad_id=comunidad_id, liquidacion_id=liquidacion.id,
        concepto=concepto, rubro=rubro, tipo=tipo, proveedor=proveedor, comprobante=comprobante,
        comprobante_url=enlace.strip() if enlace else None,
        importe=importe(data.get("importe"))))
    session.flush()
    _retotalizar(session, liquidacion)
    session.flush()
    return ver_liquidacion(session, tenant_id, comunidad_id, liquidacion.id)


def quitar_gasto(session, tenant_id: int, comunidad_id: int, liquidacion_id: int, gasto_id: int) -> dict:
    liquidacion = _borrador(session, tenant_id, comunidad_id, liquidacion_id)
    from services.comunidades_proveedores import liberar_por_gasto
    liberar_por_gasto(session, tenant_id, gasto_id)
    gasto = session.scalar(select(ComunidadGasto).where(ComunidadGasto.id == gasto_id,
        ComunidadGasto.liquidacion_id == liquidacion.id, ComunidadGasto.tenant_id == tenant_id))
    if gasto is None:
        raise ComunidadError("gasto_no_encontrado", 404)
    session.delete(gasto)
    session.flush()
    _retotalizar(session, liquidacion)
    session.flush()
    return ver_liquidacion(session, tenant_id, comunidad_id, liquidacion.id)


def _unidades(session, tenant_id, comunidad_id):
    return session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id).order_by(ComunidadUnidad.codigo)).all()


def configurar_interes(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    """The monthly rate for late payment, as the community's rules set it. Empty turns interest off."""
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"interes_mensual"}:
        raise ComunidadError("interes_invalido")
    valor = data.get("interes_mensual")
    if valor in (None, ""):
        comunidad.interes_mensual = None
    else:
        try:
            tasa = Decimal(str(valor).replace(",", ".").strip())
        except (InvalidOperation, ValueError):
            raise ComunidadError("interes_invalido") from None
        if isinstance(valor, bool) or not tasa.is_finite() or tasa < 0 or tasa > 20 or tasa != tasa.quantize(Decimal("0.001")):
            raise ComunidadError("interes_invalido")
        comunidad.interes_mensual = tasa or None
    session.flush()
    return {"interes_mensual": None if comunidad.interes_mensual is None else format(Decimal(str(comunidad.interes_mensual)).normalize(), "f")}


def intereses_por_mora(session, tenant_id: int, comunidad_id: int, tasa, *, hoy: date | None = None) -> dict:
    """Interest each unit owes today: the rate on overdue principal that payments have not covered yet.

    Earlier interest is never in the base, so interest does not earn interest.
    """
    if tasa is None or Decimal(str(tasa)) <= 0:
        return {}
    hoy = hoy or hoy_local()
    principal = dict(session.execute(select(ComunidadCargo.unidad_id, func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.multas), 0))
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id == comunidad_id,
               ComunidadLiquidacion.vencimiento.isnot(None), ComunidadLiquidacion.vencimiento < hoy)
        .group_by(ComunidadCargo.unidad_id)).all())
    _, pagado = _saldos(session, tenant_id, ComunidadCargo.comunidad_id == comunidad_id,
                        where_pago=(ComunidadPago.comunidad_id == comunidad_id,))
    out = {}
    for unidad_id, vencido in principal.items():
        # Payments settle overdue principal first, so interest already charged never enters the base.
        base = max(Decimal(0), Decimal(str(vencido)) - Decimal(str(pagado.get(unidad_id, 0))))
        interes = (base * Decimal(str(tasa)) / CIEN).quantize(CENT)
        if interes > 0:
            out[unidad_id] = interes
    return out


def emitir(session, tenant_id: int, comunidad_id: int, liquidacion_id: int, *, autor_id=None, hoy: date | None = None) -> dict:
    """Fix each unit's share. Needs at least one expense and coefficients that add up to 100 %."""
    liquidacion = _borrador(session, tenant_id, comunidad_id, liquidacion_id)
    _retotalizar(session, liquidacion)
    total = Decimal(liquidacion.total or 0)
    if total <= 0:
        raise ComunidadError("liquidacion_sin_gastos", 409)
    unidades = _unidades(session, tenant_id, comunidad_id)
    coeficientes = {u.id: Decimal(u.coeficiente) for u in unidades if u.coeficiente is not None and u.coeficiente > 0}
    partes = prorratear(total, coeficientes)
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    mora = intereses_por_mora(session, tenant_id, comunidad_id, comunidad.interes_mensual, hoy=hoy)
    multas = _multas_pendientes(session, tenant_id, comunidad_id)
    for unidad_id, parte in partes.items():
        session.add(ComunidadCargo(tenant_id=tenant_id, comunidad_id=comunidad_id, liquidacion_id=liquidacion.id,
                                   unidad_id=unidad_id, coeficiente=coeficientes[unidad_id], importe=parte,
                                   interes=mora.get(unidad_id, Decimal(0)),
                                   multas=sum((m.importe for m in multas.get(unidad_id, [])), Decimal(0))))
        for multa in multas.get(unidad_id, []):
            multa.liquidacion_id = liquidacion.id
    liquidacion.estado, liquidacion.emitida_en = "emitida", datetime.now(timezone.utc)
    liquidacion.emitida_por = autor_id if type(autor_id) is int else None
    session.flush()
    return ver_liquidacion(session, tenant_id, comunidad_id, liquidacion.id)


def _multas_pendientes(session, tenant_id: int, comunidad_id: int) -> dict:
    """Fines in force that no statement has charged yet, by unit."""
    from models_comunidades import ComunidadSancion
    out: dict = {}
    for row in session.scalars(select(ComunidadSancion).where(ComunidadSancion.tenant_id == tenant_id,
            ComunidadSancion.comunidad_id == comunidad_id, ComunidadSancion.tipo == "multa",
            ComunidadSancion.estado == "vigente", ComunidadSancion.liquidacion_id.is_(None),
            ComunidadSancion.importe.isnot(None), ComunidadSancion.importe > 0)
            .order_by(ComunidadSancion.fecha, ComunidadSancion.id)).all():
        out.setdefault(row.unidad_id, []).append(row)
    return out


def ver_liquidacion(session, tenant_id: int, comunidad_id: int, liquidacion_id: int) -> dict:
    liquidacion = _liquidacion(session, tenant_id, comunidad_id, liquidacion_id)
    gastos = session.scalars(select(ComunidadGasto).where(ComunidadGasto.liquidacion_id == liquidacion.id,
        ComunidadGasto.tenant_id == tenant_id).order_by(ComunidadGasto.id)).all()
    unidades = _unidades(session, tenant_id, comunidad_id)
    total = sum((g.importe for g in gastos), Decimal(0))
    aviso = None
    if liquidacion.estado == "emitida":
        filas = session.execute(select(ComunidadCargo.unidad_id, ComunidadCargo.importe, ComunidadCargo.interes,
                                       ComunidadCargo.multas)
            .where(ComunidadCargo.liquidacion_id == liquidacion.id, ComunidadCargo.tenant_id == tenant_id)).all()
        cargos = {unidad_id: valor for unidad_id, valor, _, _ in filas}
        intereses = {unidad_id: interes for unidad_id, _, interes, _ in filas}
        multas = {unidad_id: multa for unidad_id, _, _, multa in filas}
    else:
        try:
            cargos = prorratear(total, {u.id: Decimal(u.coeficiente) for u in unidades
                                        if u.coeficiente is not None and u.coeficiente > 0}) if total > 0 else {}
        except ComunidadError:
            cargos, aviso = {}, "coeficientes_incompletos"
        # While preparing, show the interest each unit would get if the period were issued today.
        intereses = intereses_por_mora(session, tenant_id, comunidad_id,
                                       _comunidad(session, tenant_id, comunidad_id).interes_mensual)
        # Fines not charged yet would go into this period.
        multas = {unidad_id: sum((m.importe for m in filas), Decimal(0))
                  for unidad_id, filas in _multas_pendientes(session, tenant_id, comunidad_id).items()}
    por_rubro: dict = {}
    for g in gastos:
        por_rubro[g.rubro] = por_rubro.get(g.rubro, Decimal(0)) + g.importe
    return {"liquidacion": {
        **_cabecera(liquidacion), "total": str(total.quantize(CENT)), "aviso": aviso,
        "comparacion": _comparacion(session, tenant_id, liquidacion, total, por_rubro),
        "gastos": [{"id": g.id, "concepto": g.concepto, "rubro": g.rubro, "tipo": g.tipo, "proveedor": g.proveedor,
                    "comprobante": g.comprobante, "comprobante_url": g.comprobante_url,
                    "con_comprobante": str(g.comprobante_url or "").startswith(("https://", "r2-private://")),
                    "importe": _m(g.importe)} for g in gastos],
        "por_rubro": [{"rubro": key, "importe": _m(value)} for key, value in sorted(por_rubro.items(), key=lambda kv: -kv[1])],
        "cargos": [{"unidad_id": u.id, "unidad": u.codigo,
                    "coeficiente": None if u.coeficiente is None else str(u.coeficiente),
                    "importe": _m(cargos[u.id]), "interes": _m(intereses.get(u.id, 0)), "multas": _m(multas.get(u.id, 0))}
                   for u in unidades if u.id in cargos],
        "intereses_total": _m(sum((Decimal(str(intereses.get(u.id, 0))) for u in unidades if u.id in cargos), Decimal(0))),
        "multas_total": _m(sum((Decimal(str(multas.get(u.id, 0))) for u in unidades if u.id in cargos), Decimal(0)))}}


def _comparacion(session, tenant_id, liquidacion, total, por_rubro):
    """This period against the last issued one before it: the answer to «why am I paying more?»."""
    anterior = session.scalar(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == liquidacion.comunidad_id, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo < liquidacion.periodo, ComunidadLiquidacion.periodo != APERTURA)
        .order_by(ComunidadLiquidacion.periodo.desc()).limit(1))
    if anterior is None or not Decimal(anterior.total or 0):
        return None
    antes = {rubro: Decimal(str(valor)) for rubro, valor in session.execute(select(ComunidadGasto.rubro,
        func.sum(ComunidadGasto.importe)).where(ComunidadGasto.liquidacion_id == anterior.id,
        ComunidadGasto.tenant_id == tenant_id).group_by(ComunidadGasto.rubro)).all()}
    previo = Decimal(str(anterior.total))
    cambios = [{"rubro": rubro, "diferencia": _m(por_rubro.get(rubro, Decimal(0)) - antes.get(rubro, Decimal(0)))}
               for rubro in set(por_rubro) | set(antes)]
    cambios = sorted((c for c in cambios if Decimal(c["diferencia"])), key=lambda c: -abs(Decimal(c["diferencia"])))[:3]
    return {"periodo": anterior.periodo, "total": _m(previo), "diferencia": _m(total - previo),
            "variacion_pct": str(((total - previo) * 100 / previo).quantize(Decimal("0.1"))), "cambios": cambios}


def _cabecera(row) -> dict:
    return {"id": row.id, "periodo": row.periodo, "estado": row.estado, "total": str(Decimal(row.total or 0).quantize(CENT)),
            "vencimiento": row.vencimiento.isoformat() if row.vencimiento else None,
            "emitida_en": row.emitida_en.isoformat() if row.emitida_en else None}


def liquidaciones(session, tenant_id: int, comunidad_id: int) -> list[dict]:
    _comunidad(session, tenant_id, comunidad_id)
    rows = session.scalars(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad_id, ComunidadLiquidacion.periodo != APERTURA)
        .order_by(ComunidadLiquidacion.periodo.desc()).limit(36))
    return [_cabecera(row) for row in rows]


def registrar_pago(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"unidad", "importe", "fecha", "medio", "referencia"}:
        raise ComunidadError("pago_campo_invalido")
    codigo, medio = data.get("unidad"), data.get("medio", "transferencia")
    unidad = session.scalar(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id,
        func.lower(ComunidadUnidad.codigo) == " ".join(codigo.split()).lower())) if isinstance(codigo, str) and codigo.strip() else None
    if unidad is None:
        raise ComunidadError("pago_unidad_desconocida")
    fecha = _fecha(data.get("fecha"), "pago_campo_invalido") or hoy_local()
    if medio not in MEDIOS or fecha > hoy_local() or fecha.year < 2000:
        raise ComunidadError("pago_campo_invalido")
    try:
        referencia = _text(data.get("referencia") or None, 80)
    except ComunidadError:
        raise ComunidadError("pago_campo_invalido") from None
    row = ComunidadPago(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id,
                        importe=importe(data.get("importe")), fecha=fecha, medio=medio, referencia=referencia,
                        registrado_por=autor_id if type(autor_id) is int else None)
    session.add(row)
    session.flush()
    return {"pago": _pago(row, unidad.codigo)}


def anular_pago(session, tenant_id: int, comunidad_id: int, pago_id: int) -> dict:
    row = session.scalar(select(ComunidadPago).where(ComunidadPago.id == pago_id, ComunidadPago.tenant_id == tenant_id,
        ComunidadPago.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("pago_no_encontrado", 404)
    row.estado = "anulado"
    session.flush()
    return {"pago": _pago(row, None)}


def _pago(row, codigo) -> dict:
    return {"id": row.id, "unidad": codigo, "unidad_id": row.unidad_id, "importe": _m(row.importe),
            "fecha": row.fecha.isoformat(), "medio": row.medio, "referencia": row.referencia, "estado": row.estado}


def _m(value) -> str:
    return str(Decimal(str(value or 0)).quantize(CENT))


def _saldos(session, tenant_id, *where_cargo, **kw):
    cargado = dict(session.execute(select(ComunidadCargo.unidad_id, func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .where(ComunidadCargo.tenant_id == tenant_id, *where_cargo).group_by(ComunidadCargo.unidad_id)).all())
    pagado = dict(session.execute(select(ComunidadPago.unidad_id, func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.estado == "registrado", *kw.get("where_pago", ()))
        .group_by(ComunidadPago.unidad_id)).all())
    return cargado, pagado


def cuenta_corriente(session, tenant_id: int, comunidad_id: int) -> dict:
    """Where each unit stands: issued, paid and balance (positive = owes, negative = in favour)."""
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    unidades = _unidades(session, tenant_id, comunidad_id)
    cargado, pagado = _saldos(session, tenant_id, ComunidadCargo.comunidad_id == comunidad_id,
                              where_pago=(ComunidadPago.comunidad_id == comunidad_id,))
    hoy = hoy_local()
    vencido = dict(session.execute(select(ComunidadCargo.unidad_id, func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id == comunidad_id,
               ComunidadLiquidacion.vencimiento.isnot(None), ComunidadLiquidacion.vencimiento < hoy)
        .group_by(ComunidadCargo.unidad_id)).all())
    titulares = {}
    for unidad_id, nombre in session.execute(select(ComunidadPersona.unidad_id, ComunidadPersona.nombre)
            .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id,
                   ComunidadPersona.estado == "activa", ComunidadPersona.rol == "propietario")
            .order_by(ComunidadPersona.id)).all():
        titulares.setdefault(unidad_id, nombre)
    filas, cero = [], Decimal(0)
    for u in unidades:
        c, p = Decimal(str(cargado.get(u.id, 0))), Decimal(str(pagado.get(u.id, 0)))
        # Payments settle the oldest debt first, so what is overdue is what payments have not reached yet.
        mora = max(cero, Decimal(str(vencido.get(u.id, 0))) - p)
        filas.append({"unidad_id": u.id, "unidad": u.codigo, "titular": titulares.get(u.id), "emitido": _m(c),
                      "pagado": _m(p), "saldo": _m(c - p), "vencido": _m(mora)})
    pagos = session.execute(select(ComunidadPago, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadPago.unidad_id)
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad_id)
        .order_by(ComunidadPago.id.desc()).limit(30)).all()
    emitido, cobrado = sum(Decimal(f["emitido"]) for f in filas), sum(Decimal(f["pagado"]) for f in filas)
    return {"moneda": comunidad.moneda, "unidades": filas,
            "interes_mensual": None if comunidad.interes_mensual is None else format(Decimal(str(comunidad.interes_mensual)).normalize(), "f"),
            "totales": {"emitido": _m(emitido), "cobrado": _m(cobrado),
                        "a_cobrar": _m(sum((max(cero, Decimal(f["saldo"])) for f in filas), cero)),
                        "vencido": _m(sum((Decimal(f["vencido"]) for f in filas), cero)),
                        "unidades_con_deuda_vencida": sum(1 for f in filas if Decimal(f["vencido"]) > 0),
                        "cobranza_pct": str((cobrado * 100 / emitido).quantize(Decimal("0.1"))) if emitido > 0 else None},
            "pagos": [_pago(pago, codigo) for pago, codigo in pagos],
            "rubros": list(RUBROS), "medios": list(MEDIOS)}


def expensa_de_unidad(session, tenant_id: int, comunidad_id: int, liquidacion_id: int, unidad_id: int) -> dict:
    """Everything one unit's statement for an issued period shows, ready to print or send."""
    from models import TenantProfile
    from services.comunidades_vecino import RUBROS as NOMBRES
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    liquidacion = _liquidacion(session, tenant_id, comunidad_id, liquidacion_id)
    fila = session.execute(select(ComunidadCargo, ComunidadUnidad).join(ComunidadUnidad, ComunidadUnidad.id == ComunidadCargo.unidad_id)
        .where(ComunidadCargo.liquidacion_id == liquidacion.id, ComunidadCargo.unidad_id == unidad_id,
               ComunidadCargo.tenant_id == tenant_id)).first()
    if liquidacion.estado != "emitida" or fila is None:
        raise ComunidadError("expensa_no_encontrada", 404)
    cargo, unidad = fila
    detalle = ver_liquidacion(session, tenant_id, comunidad_id, liquidacion.id)["liquidacion"]
    cargado, pagado = _saldos(session, tenant_id, ComunidadCargo.unidad_id == unidad.id,
                              where_pago=(ComunidadPago.unidad_id == unidad.id,))
    saldo = Decimal(str(cargado.get(unidad.id, 0))) - Decimal(str(pagado.get(unidad.id, 0)))
    este = Decimal(cargo.importe) + Decimal(cargo.interes or 0) + Decimal(cargo.multas or 0)
    from models_comunidades import ComunidadSancion
    multas = [{"fecha": row.fecha.isoformat(), "motivo": row.motivo, "importe": _m(row.importe)}
              for row in session.scalars(select(ComunidadSancion).where(ComunidadSancion.tenant_id == tenant_id,
                  ComunidadSancion.liquidacion_id == liquidacion.id, ComunidadSancion.unidad_id == unidad.id)
                  .order_by(ComunidadSancion.fecha, ComunidadSancion.id)).all()]
    titular = session.scalar(select(ComunidadPersona.nombre).where(ComunidadPersona.tenant_id == tenant_id,
        ComunidadPersona.unidad_id == unidad.id, ComunidadPersona.estado == "activa",
        ComunidadPersona.rol == "propietario").order_by(ComunidadPersona.id).limit(1))
    tenant = session.get(TenantProfile, tenant_id)
    return {"expensa": {
        "administracion": getattr(tenant, "nombre", None), "comunidad": comunidad.nombre,
        "direccion": ", ".join(part for part in (comunidad.direccion, comunidad.localidad) if part) or None,
        "moneda": comunidad.moneda, "periodo": liquidacion.periodo, "vencimiento": detalle["vencimiento"],
        "emitida_en": detalle["emitida_en"], "unidad": unidad.codigo, "titular": titular,
        "coeficiente": str(cargo.coeficiente), "total_comunidad": detalle["total"],
        "gastos": [{**g, "rubro_texto": NOMBRES.get(g["rubro"], g["rubro"]).capitalize()} for g in detalle["gastos"]],
        "por_rubro": detalle["por_rubro"], "comparacion": detalle["comparacion"],
        "expensa_del_mes": _m(cargo.importe), "interes": _m(cargo.interes or 0),
        "multas": _m(cargo.multas or 0), "multas_detalle": multas,
        # What was owed or in favour before this period: today's balance without this period's charge.
        "saldo_anterior": _m(saldo - este), "total_a_pagar": _m(max(Decimal(0), saldo)), "saldo": _m(saldo)}}


def recordatorios(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None) -> dict:
    """Who owes, ready to remind: one message per unit with a balance, overdue first.

    Phone numbers come from the unit's active people (owner first) so the administrator can
    send the reminder from WhatsApp; nothing is sent from here.
    """
    hoy = hoy or hoy_local()
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    cuenta = cuenta_corriente(session, tenant_id, comunidad_id)
    ultimo = session.scalar(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad_id, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo != APERTURA)
        .order_by(ComunidadLiquidacion.periodo.desc()).limit(1))
    contactos: dict = {}
    for unidad_id, nombre, telefono, rol in session.execute(select(ComunidadPersona.unidad_id, ComunidadPersona.nombre,
            ComunidadPersona.telefono, ComunidadPersona.rol).where(ComunidadPersona.tenant_id == tenant_id,
            ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.estado == "activa")
            .order_by(ComunidadPersona.id)).all():
        actual = contactos.get(unidad_id)
        mejor = rol == "propietario" and (actual is None or actual["rol"] != "propietario")
        if actual is None or mejor or (not actual["telefono"] and telefono and actual["rol"] == rol):
            contactos[unidad_id] = {"nombre": nombre, "telefono": telefono, "rol": rol}
    moneda = "US$" if comunidad.moneda == "USD" else "$"

    def plata(valor) -> str:
        entero, _, centavos = f"{Decimal(valor):,.2f}".partition(".")
        return f"{moneda} {entero.replace(',', '.')},{centavos}"

    vence = ultimo.vencimiento if ultimo is not None else None
    filas = []
    for fila in cuenta["unidades"]:
        saldo, vencido = Decimal(fila["saldo"]), Decimal(fila["vencido"])
        if saldo <= 0:
            continue
        contacto = contactos.get(fila["unidad_id"]) or {}
        nombre = (contacto.get("nombre") or "").split(" ")[0] or None
        if vencido > 0:
            detalle = f"tiene {plata(vencido)} vencidos"
        elif vence is not None:
            detalle = f"tiene {plata(saldo)} que vencen el {vence.day:02d}/{vence.month:02d}"
        else:
            detalle = f"tiene un saldo de {plata(saldo)}"
        texto = (f"Hola{' ' + nombre if nombre else ''}. Te escribimos de la administración de {comunidad.nombre}: "
                 f"la unidad {fila['unidad']} {detalle}. Si ya pagaste, ignorá este mensaje. "
                 f"Podés consultar el detalle respondiendo por este mismo chat.")
        filas.append({"unidad_id": fila["unidad_id"], "unidad": fila["unidad"], "titular": contacto.get("nombre"),
                      "telefono": contacto.get("telefono"), "saldo": fila["saldo"], "vencido": fila["vencido"],
                      "estado": "vencido" if vencido > 0 else "por_vencer", "mensaje": texto})
    filas.sort(key=lambda f: (f["estado"] != "vencido", -Decimal(f["vencido"]), -Decimal(f["saldo"])))
    return {"recordatorios": filas, "vencimiento": vence.isoformat() if vence else None,
            "sin_telefono": sum(1 for f in filas if not f["telefono"])}
