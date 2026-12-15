"""Opening balances: what each unit owed (or had in favour) when the administration
started using the system, so the first real period does not start everyone at zero.

Debts become the charges of an issued, immutable pseudo-period (APERTURA) whose due date
is the cut-off date, so they count as overdue like any old debt. Credits become a payment
dated at the cut-off. While no regular period has been issued yet the whole load can be
replaced (migrations are rarely right the first time); after that it is fixed.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models_comunidades import ComunidadCargo, ComunidadLiquidacion, ComunidadPago, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad, hoy_local
from services.comunidades_altas import clave_unidad
from services.comunidades_expensas import APERTURA, CENT, MAXIMO, _fecha

REFERENCIA_FAVOR = "Saldo a favor al inicio"
MAX_FILAS = 2000


def _saldo(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        raise ComunidadError("apertura_saldo_invalido")
    texto = str(value).strip().replace(" ", "").replace("$", "")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = Decimal(texto)
    except (InvalidOperation, ValueError):
        raise ComunidadError("apertura_saldo_invalido") from None
    if not numero.is_finite() or abs(numero) > MAXIMO or numero != numero.quantize(CENT):
        raise ComunidadError("apertura_saldo_invalido")
    return numero.quantize(CENT)


def _apertura(session, tenant_id, comunidad_id):
    return session.scalar(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad_id, ComunidadLiquidacion.periodo == APERTURA))


def ver(session, tenant_id: int, comunidad_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    fila = _apertura(session, tenant_id, comunidad.id)
    emitidas = session.scalar(select(ComunidadLiquidacion.id).where(ComunidadLiquidacion.tenant_id == tenant_id,
        ComunidadLiquidacion.comunidad_id == comunidad.id, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo != APERTURA).limit(1))
    saldos = []
    if fila is not None:
        codigos = dict(session.execute(select(ComunidadUnidad.id, ComunidadUnidad.codigo).where(
            ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad.id)).all())
        for cargo in session.scalars(select(ComunidadCargo).where(ComunidadCargo.liquidacion_id == fila.id)):
            saldos.append({"unidad": codigos.get(cargo.unidad_id), "saldo": str(Decimal(cargo.importe).quantize(CENT))})
        for pago in session.scalars(select(ComunidadPago).where(ComunidadPago.tenant_id == tenant_id,
                ComunidadPago.comunidad_id == comunidad.id, ComunidadPago.referencia == REFERENCIA_FAVOR,
                ComunidadPago.estado == "registrado")):
            saldos.append({"unidad": codigos.get(pago.unidad_id), "saldo": str(-Decimal(pago.importe).quantize(CENT))})
    saldos.sort(key=lambda item: item["unidad"] or "")
    return {"apertura": {"cargada": fila is not None, "fecha": fila.vencimiento.isoformat() if fila and fila.vencimiento else None,
                         "editable": emitidas is None, "saldos": saldos,
                         "deuda": str(sum((Decimal(s["saldo"]) for s in saldos if Decimal(s["saldo"]) > 0), Decimal(0)).quantize(CENT)),
                         "a_favor": str(-sum((Decimal(s["saldo"]) for s in saldos if Decimal(s["saldo"]) < 0), Decimal(0)).quantize(CENT))}}


def cargar(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"fecha", "saldos"}:
        raise ComunidadError("apertura_campo_invalido")
    fecha = _fecha(data.get("fecha"), "apertura_fecha_invalida")
    if fecha is None or fecha > hoy_local() or fecha.year < 2000:
        raise ComunidadError("apertura_fecha_invalida")
    filas = data.get("saldos")
    if not isinstance(filas, list) or not 1 <= len(filas) <= MAX_FILAS:
        raise ComunidadError("apertura_lista_invalida")
    if ver(session, tenant_id, comunidad.id)["apertura"]["editable"] is False:
        raise ComunidadError("apertura_cerrada", 409)
    unidades = {clave_unidad(u.codigo): u for u in session.scalars(select(ComunidadUnidad).where(
        ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad.id))}
    por_unidad: dict[int, Decimal] = {}
    desconocidas = []
    for fila in filas:
        if not isinstance(fila, dict) or set(fila) - {"unidad", "saldo"}:
            raise ComunidadError("apertura_campo_invalido")
        unidad = unidades.get(clave_unidad(fila.get("unidad")))
        if unidad is None:
            desconocidas.append(str(fila.get("unidad"))[:40])
            continue
        if unidad.id in por_unidad:
            raise ComunidadError("apertura_unidad_repetida")
        por_unidad[unidad.id] = _saldo(fila.get("saldo"))
    if desconocidas:
        raise ComunidadError("apertura_unidad_desconocida")

    # Replace the previous load (only possible before the first regular period is issued).
    previa = _apertura(session, tenant_id, comunidad.id)
    if previa is not None:
        for cargo in session.scalars(select(ComunidadCargo).where(ComunidadCargo.liquidacion_id == previa.id)):
            session.delete(cargo)
        session.flush()
    for pago in session.scalars(select(ComunidadPago).where(ComunidadPago.tenant_id == tenant_id,
            ComunidadPago.comunidad_id == comunidad.id, ComunidadPago.referencia == REFERENCIA_FAVOR,
            ComunidadPago.estado == "registrado")):
        pago.estado = "anulado"
    deuda = sum((v for v in por_unidad.values() if v > 0), Decimal(0))
    liquidacion = previa or ComunidadLiquidacion(tenant_id=tenant_id, comunidad_id=comunidad.id, periodo=APERTURA)
    liquidacion.estado, liquidacion.vencimiento, liquidacion.total = "emitida", fecha, deuda
    liquidacion.emitida_en, liquidacion.emitida_por = datetime.now(timezone.utc), autor_id if type(autor_id) is int else None
    session.add(liquidacion)
    session.flush()
    for unidad_id, saldo in por_unidad.items():
        if saldo > 0:
            session.add(ComunidadCargo(tenant_id=tenant_id, comunidad_id=comunidad.id, liquidacion_id=liquidacion.id,
                                       unidad_id=unidad_id, coeficiente=Decimal(0), importe=saldo))
        elif saldo < 0:
            session.add(ComunidadPago(tenant_id=tenant_id, comunidad_id=comunidad.id, unidad_id=unidad_id, importe=-saldo,
                                      fecha=fecha, medio="otro", referencia=REFERENCIA_FAVOR,
                                      registrado_por=autor_id if type(autor_id) is int else None))
    session.flush()
    return ver(session, tenant_id, comunidad.id)
