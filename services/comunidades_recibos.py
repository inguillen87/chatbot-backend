"""Payment receipts: what the administration hands the neighbour after a payment is recorded.

Numbered per community, with the amount in words (as Argentine receipts carry it)
and the unit's balance after the payment. A voided payment still prints, marked
as voided, so the paper trail never disagrees with the books.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from models import TenantProfile
from models_comunidades import ComunidadCargo, ComunidadPago, ComunidadPersona, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad

_UNIDADES = ("", "un", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
             "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte",
             "veintiún", "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete",
             "veintiocho", "veintinueve")
_DECENAS = ("", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa")
_CENTENAS = ("", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos", "setecientos",
             "ochocientos", "novecientos")
MONEDAS = {"ARS": ("peso", "pesos"), "UYU": ("peso uruguayo", "pesos uruguayos"), "CLP": ("peso chileno", "pesos chilenos"),
           "USD": ("dólar", "dólares"), "EUR": ("euro", "euros"), "MXN": ("peso mexicano", "pesos mexicanos")}


def _hasta_mil(n: int) -> str:
    if n == 100:
        return "cien"
    c, resto = divmod(n, 100)
    partes = [_CENTENAS[c]] if c else []
    if resto < 30:
        partes.append(_UNIDADES[resto])
    else:
        d, u = divmod(resto, 10)
        partes.append(_DECENAS[d] + (f" y {_UNIDADES[u]}" if u else ""))
    return " ".join(p for p in partes if p)


def en_letras(n: int) -> str:
    """Whole number in Spanish words, apocopated before a noun («un peso», «veintiún mil»)."""
    if n == 0:
        return "cero"
    if not 0 < n < 10 ** 12:
        raise ValueError("fuera de rango")
    millones, resto = divmod(n, 10 ** 6)
    miles, unidades = divmod(resto, 1000)
    partes = []
    if millones:
        partes.append("un millón" if millones == 1 else f"{en_letras(millones)} millones")
    if miles:
        partes.append("mil" if miles == 1 else f"{_hasta_mil(miles)} mil")
    if unidades:
        partes.append(_hasta_mil(unidades))
    return " ".join(partes)


def importe_en_letras(importe, moneda: str = "ARS") -> str:
    valor = Decimal(str(importe)).quantize(Decimal("0.01"))
    enteros, centavos = int(valor), int((valor - int(valor)) * 100)
    singular, plural = MONEDAS.get(moneda, ("", ""))
    texto = en_letras(enteros)
    if singular:
        de = " de" if enteros >= 10 ** 6 and enteros % 10 ** 6 == 0 else ""
        texto += f"{de} {singular if enteros == 1 else plural}"
    texto += f" con {centavos:02d}/100"
    return texto[0].upper() + texto[1:]


def numero_recibo(comunidad_id: int, pago_id: int) -> str:
    return f"R-{comunidad_id:04d}-{pago_id:07d}"


def recibo(session, tenant_id: int, comunidad_id: int, pago_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    fila = session.execute(select(ComunidadPago, ComunidadUnidad).join(ComunidadUnidad, ComunidadUnidad.id == ComunidadPago.unidad_id)
        .where(ComunidadPago.id == pago_id, ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad.id)).first()
    if fila is None:
        raise ComunidadError("pago_no_encontrado", 404)
    pago, unidad = fila
    cargado = session.scalar(select(func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.unidad_id == unidad.id)) or 0
    pagado = session.scalar(select(func.coalesce(func.sum(ComunidadPago.importe), 0)).where(
        ComunidadPago.tenant_id == tenant_id, ComunidadPago.unidad_id == unidad.id, ComunidadPago.estado == "registrado")) or 0
    titulares = [nombre for (nombre,) in session.execute(select(ComunidadPersona.nombre).where(
        ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.unidad_id == unidad.id, ComunidadPersona.estado == "activa",
        ComunidadPersona.rol == "propietario").order_by(ComunidadPersona.id)).all()]
    tenant = session.get(TenantProfile, tenant_id)
    datos = comunidad.datos if isinstance(getattr(comunidad, "datos", None), dict) else {}
    saldo = Decimal(str(cargado)) - Decimal(str(pagado))
    return {"recibo": {
        "numero": numero_recibo(comunidad.id, pago.id),
        "administracion": getattr(tenant, "nombre", None) or getattr(tenant, "slug", ""),
        "comunidad": comunidad.nombre,
        "domicilio": ", ".join(p for p in (comunidad.direccion, comunidad.localidad) if p) or None,
        "unidad": unidad.codigo, "titulares": titulares[:3],
        "importe": str(Decimal(str(pago.importe)).quantize(Decimal("0.01"))),
        "importe_letras": importe_en_letras(pago.importe, comunidad.moneda),
        "moneda": comunidad.moneda, "fecha": pago.fecha.isoformat(), "medio": pago.medio, "referencia": pago.referencia,
        "estado": pago.estado, "saldo_despues": str(saldo.quantize(Decimal("0.01"))),
        "titular_cuenta": (datos.get("pago") or {}).get("titular") if isinstance(datos.get("pago"), dict) else None,
    }}
