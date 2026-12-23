"""Libro de movimientos: every income and expense of a community with its document, date and state.

Asked for by the pilot administration: «transparencia verificable». Nothing here is computed
that the records do not hold — the reserve fund shows what each issued period put in, not a
bank balance.
"""

from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import select

from models_comunidades import (ComunidadFactura, ComunidadGasto, ComunidadLiquidacion, ComunidadPago,
                                ComunidadProveedor, ComunidadUnidad)
from services.comunidades import ComunidadError, _comunidad
from services.comunidades_expensas import APERTURA, _m
from services.comunidades_fondo import fondo as _fondo

_MES = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
FONDO = "fondo_de_reserva"


def _mes(value, code):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _MES.fullmatch(value):
        raise ComunidadError(code)
    return value


def libro(session, tenant_id: int, comunidad_id: int, *, desde=None, hasta=None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    desde, hasta = _mes(desde, "libro_periodo_invalido"), _mes(hasta, "libro_periodo_invalido")
    if desde and hasta and desde > hasta:
        raise ComunidadError("libro_periodo_invalido")
    dentro = lambda mes: (not desde or mes >= desde) and (not hasta or mes <= hasta)  # noqa: E731

    filas, ingresos, egresos = [], Decimal(0), Decimal(0)
    pagos = session.execute(select(ComunidadPago, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadPago.unidad_id)
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad_id)).all()
    for pago, codigo in pagos:
        if not dentro(pago.fecha.isoformat()[:7]):
            continue
        cuenta = pago.estado == "registrado"
        ingresos += Decimal(str(pago.importe)) if cuenta else 0
        filas.append({"clave": f"p{pago.id}", "fecha": pago.fecha.isoformat(), "periodo": pago.fecha.isoformat()[:7], "tipo": "ingreso",
                      "concepto": f"Pago de expensas · {codigo}", "detalle": pago.medio, "rubro": None,
                      "comprobante": pago.referencia, "comprobante_url": None, "archivo": False,
                      "estado": "registrado" if cuenta else "anulado", "cuenta": cuenta, "importe": _m(pago.importe)})

    facturas = {f.gasto_id: (f, proveedor) for f, proveedor in session.execute(
        select(ComunidadFactura, ComunidadProveedor.nombre)
        .join(ComunidadProveedor, ComunidadProveedor.id == ComunidadFactura.proveedor_id)
        .where(ComunidadFactura.tenant_id == tenant_id, ComunidadFactura.comunidad_id == comunidad_id,
               ComunidadFactura.gasto_id.isnot(None))).all()}
    fondo = {}
    gastos = session.execute(select(ComunidadGasto, ComunidadLiquidacion)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
        .where(ComunidadGasto.tenant_id == tenant_id, ComunidadGasto.comunidad_id == comunidad_id,
               ComunidadLiquidacion.periodo != APERTURA)).all()
    for gasto, liquidacion in gastos:
        emitida = liquidacion.estado != "borrador"
        if emitida and gasto.rubro == FONDO:
            fondo[liquidacion.periodo] = fondo.get(liquidacion.periodo, Decimal(0)) + Decimal(str(gasto.importe))
        if not dentro(liquidacion.periodo):
            continue
        factura, proveedor = facturas.get(gasto.id, (None, None))
        # A private file is said to exist; its storage key never leaves the server.
        enlace = str(gasto.comprobante_url or (factura.comprobante_url if factura else None) or "")
        egresos += Decimal(str(gasto.importe)) if emitida else 0
        filas.append({"clave": f"g{gasto.id}", "fecha": (factura.fecha if factura else gasto.created_at.date()).isoformat(),
                      "periodo": liquidacion.periodo, "tipo": "egreso", "concepto": gasto.concepto,
                      "detalle": proveedor or gasto.proveedor, "rubro": gasto.rubro,
                      "comprobante": (factura.numero if factura else None) or gasto.comprobante,
                      "comprobante_url": enlace if enlace.startswith("https://") else None,
                      "archivo": enlace.startswith("r2-private://"),
                      "estado": "liquidado" if emitida else "en borrador", "cuenta": emitida, "importe": _m(gasto.importe)})
    filas.sort(key=lambda f: (f["fecha"], f["clave"]), reverse=True)

    acumulado, evolucion = Decimal(0), []
    for periodo in sorted(fondo):
        acumulado += fondo[periodo]
        evolucion.append({"periodo": periodo, "aporte": _m(fondo[periodo]), "acumulado": _m(acumulado)})
    egresos_filas = [f for f in filas if f["tipo"] == "egreso" and f["cuenta"]]
    return {"moneda": comunidad.moneda, "desde": desde, "hasta": hasta, "movimientos": filas,
            "totales": {"ingresos": _m(ingresos), "egresos": _m(egresos), "resultado": _m(ingresos - egresos),
                        "egresos_con_comprobante": sum(1 for f in egresos_filas if f["comprobante"] or f["comprobante_url"] or f["archivo"]),
                        "egresos_cantidad": len(egresos_filas)},
            "fondo_de_reserva": evolucion, "fondo": _fondo(session, tenant_id, comunidad_id)}
