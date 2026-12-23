"""Reserve fund: opening balance + what each issued period put in − what was spent.

The balance is what the records say, never the bank's. A use cannot take more than the fund
holds: if it really did, the opening balance is what is missing.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from models_comunidades import ComunidadFondoMovimiento, ComunidadGasto, ComunidadLiquidacion
from services.comunidades import ComunidadError, _comunidad, _text, hoy_local
from services.comunidades_expensas import APERTURA, _fecha, _m, importe

RUBRO = "fondo_de_reserva"
TIPOS = ("saldo_inicial", "uso")


def _aportes(session, tenant_id, comunidad_id) -> Decimal:
    filas = session.scalars(select(ComunidadGasto.importe)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
        .where(ComunidadGasto.tenant_id == tenant_id, ComunidadGasto.comunidad_id == comunidad_id, ComunidadGasto.rubro == RUBRO,
               ComunidadLiquidacion.estado != "borrador", ComunidadLiquidacion.periodo != APERTURA)).all()
    return sum((Decimal(str(v)) for v in filas), Decimal(0))


def _movimientos(session, tenant_id, comunidad_id):
    return session.scalars(select(ComunidadFondoMovimiento).where(ComunidadFondoMovimiento.tenant_id == tenant_id,
        ComunidadFondoMovimiento.comunidad_id == comunidad_id)
        .order_by(ComunidadFondoMovimiento.fecha.desc(), ComunidadFondoMovimiento.id.desc())).all()


def fondo(session, tenant_id: int, comunidad_id: int) -> dict:
    filas = _movimientos(session, tenant_id, comunidad_id)
    firme = lambda tipo: sum((Decimal(str(f.importe)) for f in filas if f.tipo == tipo and f.estado == "registrado"), Decimal(0))  # noqa: E731
    inicial, aportes, usos = firme("saldo_inicial"), _aportes(session, tenant_id, comunidad_id), firme("uso")
    return {"saldo": _m(inicial + aportes - usos), "inicial": _m(inicial), "aportes": _m(aportes), "usos": _m(usos),
            "tiene_inicial": any(f.tipo == "saldo_inicial" and f.estado == "registrado" for f in filas),
            "movimientos": [{"id": f.id, "tipo": f.tipo, "fecha": f.fecha.isoformat(), "concepto": f.concepto, "comprobante": f.comprobante,
                             "importe": _m(f.importe), "estado": f.estado} for f in filas]}


def registrar(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"tipo", "fecha", "concepto", "comprobante", "importe"} or data.get("tipo") not in TIPOS:
        raise ComunidadError("fondo_campo_invalido")
    tipo = data["tipo"]
    # One writer at a time per community, so two uses cannot spend the same money.
    session.refresh(comunidad, with_for_update=True)
    actual = fondo(session, tenant_id, comunidad_id)
    fecha = _fecha(data.get("fecha"), "fondo_campo_invalido") or hoy_local()
    if fecha > hoy_local() or fecha.year < 2000:
        raise ComunidadError("fondo_campo_invalido")
    try:
        concepto = _text(data.get("concepto") or ("Saldo al empezar" if tipo == "saldo_inicial" else None), 200, required=True)
        comprobante = _text(data.get("comprobante") or None, 80)
        monto = importe(data.get("importe"))
    except ComunidadError:
        raise ComunidadError("fondo_campo_invalido") from None
    if tipo == "saldo_inicial" and actual["tiene_inicial"]:
        raise ComunidadError("fondo_inicial_ya_cargado", 409)
    if tipo == "uso" and Decimal(str(monto)) > Decimal(actual["saldo"]):
        raise ComunidadError("fondo_insuficiente", 409)
    session.add(ComunidadFondoMovimiento(tenant_id=tenant_id, comunidad_id=comunidad_id, tipo=tipo, fecha=fecha, concepto=concepto,
                                         comprobante=comprobante, importe=monto, registrado_por=autor_id if type(autor_id) is int else None))
    session.flush()
    return {"fondo": fondo(session, tenant_id, comunidad_id)}


def anular(session, tenant_id: int, comunidad_id: int, movimiento_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    session.refresh(comunidad, with_for_update=True)
    fila = session.scalar(select(ComunidadFondoMovimiento).where(ComunidadFondoMovimiento.id == movimiento_id,
        ComunidadFondoMovimiento.tenant_id == tenant_id, ComunidadFondoMovimiento.comunidad_id == comunidad_id))
    if fila is None:
        raise ComunidadError("fondo_no_encontrado", 404)
    if fila.estado == "registrado":
        if fila.tipo == "saldo_inicial" and Decimal(fondo(session, tenant_id, comunidad_id)["saldo"]) < Decimal(str(fila.importe)):
            raise ComunidadError("fondo_insuficiente", 409)
        fila.estado = "anulado"
        session.flush()
    return {"fondo": fondo(session, tenant_id, comunidad_id)}
