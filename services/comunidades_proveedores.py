"""Suppliers and their invoices: loaded (by hand or read from a photo), approved, then charged as an expense.

An invoice is approved before it costs the neighbours anything, the same supplier invoice number
cannot be loaded twice, and an invoice charged to an issued period stays tied to that expense.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from models_comunidades import ComunidadFactura, ComunidadGasto, ComunidadProveedor
from services.comunidades import ComunidadError, _comunidad, _text, hoy_local
from services.comunidades_expensas import RUBROS, agregar_gasto, importe as _importe

ESTADOS = {"pendiente": "Para aprobar", "aprobada": "Aprobada", "rechazada": "Rechazada", "imputada": "En la liquidación"}


def cuit_valido(valor) -> str | None:
    """Eleven digits with a correct check digit, or None."""
    digitos = re.sub(r"\D", "", str(valor or ""))
    if len(digitos) != 11:
        return None
    pesos = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
    resto = 11 - sum(int(d) * p for d, p in zip(digitos[:10], pesos)) % 11
    verificador = 0 if resto == 11 else 9 if resto == 10 else resto
    return digitos if verificador == int(digitos[10]) else None


def _proveedor(row) -> dict:
    return {"id": row.id, "nombre": row.nombre, "cuit": row.cuit, "rubro": row.rubro, "telefono": row.telefono, "email": row.email}


def proveedores(session, tenant_id: int) -> list[dict]:
    return [_proveedor(row) for row in session.scalars(select(ComunidadProveedor)
            .where(ComunidadProveedor.tenant_id == tenant_id).order_by(ComunidadProveedor.nombre).limit(500))]


def guardar_proveedor(session, tenant_id: int, data: dict) -> dict:
    """Create the supplier, or return the existing one with the same CUIT."""
    if not isinstance(data, dict) or set(data) - {"nombre", "cuit", "rubro", "telefono", "email"}:
        raise ComunidadError("proveedor_campo_invalido")
    try:
        nombre = _text(data.get("nombre"), 200, required=True)
        telefono = _text(data.get("telefono") or None, 40)
        email = _text(data.get("email") or None, 200)
    except ComunidadError:
        raise ComunidadError("proveedor_campo_invalido") from None
    cuit = None
    if data.get("cuit") not in (None, ""):
        cuit = cuit_valido(data.get("cuit"))
        if cuit is None:
            raise ComunidadError("proveedor_cuit_invalido")
        existente = session.scalar(select(ComunidadProveedor).where(ComunidadProveedor.tenant_id == tenant_id,
                                                                    ComunidadProveedor.cuit == cuit))
        if existente is not None:
            return {"proveedor": _proveedor(existente), "existente": True}
    rubro = data.get("rubro") or None
    if rubro is not None and rubro not in RUBROS:
        raise ComunidadError("proveedor_campo_invalido")
    row = ComunidadProveedor(tenant_id=tenant_id, nombre=nombre, cuit=cuit, rubro=rubro, telefono=telefono, email=email)
    session.add(row)
    session.flush()
    return {"proveedor": _proveedor(row), "existente": False}


def _fecha(valor, code):
    if valor in (None, ""):
        return None
    try:
        return date.fromisoformat(str(valor))
    except ValueError:
        raise ComunidadError(code) from None


def cargar_factura(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    campos = {"proveedor_id", "proveedor", "numero", "fecha", "vencimiento", "concepto", "rubro", "importe", "comprobante_url"}
    if not isinstance(data, dict) or set(data) - campos:
        raise ComunidadError("factura_campo_invalido")
    proveedor_id = data.get("proveedor_id")
    if type(proveedor_id) is int:
        proveedor = session.scalar(select(ComunidadProveedor).where(ComunidadProveedor.id == proveedor_id,
                                                                    ComunidadProveedor.tenant_id == tenant_id))
        if proveedor is None:
            raise ComunidadError("proveedor_no_encontrado", 404)
    elif isinstance(data.get("proveedor"), dict):
        proveedor_id = guardar_proveedor(session, tenant_id, data["proveedor"])["proveedor"]["id"]
        proveedor = session.get(ComunidadProveedor, proveedor_id)
    else:
        raise ComunidadError("factura_campo_invalido")
    try:
        numero = _text(data.get("numero"), 40, required=True)
        concepto = _text(data.get("concepto"), 200, required=True)
    except ComunidadError:
        raise ComunidadError("factura_campo_invalido") from None
    fecha = _fecha(data.get("fecha"), "factura_campo_invalido") or hoy_local()
    vencimiento = _fecha(data.get("vencimiento"), "factura_campo_invalido")
    if fecha > hoy_local() or (vencimiento is not None and vencimiento < fecha):
        raise ComunidadError("factura_fecha_invalida")
    rubro = data.get("rubro") or proveedor.rubro or "otros"
    if rubro not in RUBROS:
        raise ComunidadError("factura_campo_invalido")
    enlace = data.get("comprobante_url") or None
    if enlace is not None and (not isinstance(enlace, str) or len(enlace) > 500
                               or not re.fullmatch(r"https://[^\s<>\"']{4,}", enlace.strip())):
        raise ComunidadError("factura_campo_invalido")
    numero_normal = re.sub(r"\s+", "", numero).upper()
    repetida = session.scalar(select(ComunidadFactura).where(ComunidadFactura.tenant_id == tenant_id,
        ComunidadFactura.proveedor_id == proveedor.id, ComunidadFactura.numero == numero_normal))
    if repetida is not None:
        # The same invoice twice is the most common way money leaks: refuse it, say where it is.
        raise ComunidadError("factura_repetida", 409)
    row = ComunidadFactura(tenant_id=tenant_id, comunidad_id=comunidad_id, proveedor_id=proveedor.id, numero=numero_normal,
                           fecha=fecha, vencimiento=vencimiento, concepto=concepto, rubro=rubro,
                           importe=_importe(data.get("importe"), code="factura_campo_invalido"),
                           comprobante_url=enlace.strip() if enlace else None)
    session.add(row)
    session.flush()
    return {"factura": _factura(row, proveedor)}


def _factura(row, proveedor) -> dict:
    return {"id": row.id, "proveedor_id": row.proveedor_id, "proveedor": proveedor.nombre if proveedor else None,
            "cuit": proveedor.cuit if proveedor else None, "numero": row.numero, "fecha": row.fecha.isoformat(),
            "vencimiento": row.vencimiento.isoformat() if row.vencimiento else None, "concepto": row.concepto,
            "rubro": row.rubro, "importe": str(Decimal(row.importe).quantize(Decimal("0.01"))),
            "comprobante_url": row.comprobante_url,
            "con_comprobante": str(row.comprobante_url or "").startswith(("https://", "r2-private://")), "estado": row.estado, "estado_texto": ESTADOS.get(row.estado, row.estado),
            "motivo": row.motivo, "gasto_id": row.gasto_id}


def facturas(session, tenant_id: int, comunidad_id: int) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    rows = session.execute(select(ComunidadFactura, ComunidadProveedor)
        .join(ComunidadProveedor, ComunidadProveedor.id == ComunidadFactura.proveedor_id)
        .where(ComunidadFactura.tenant_id == tenant_id, ComunidadFactura.comunidad_id == comunidad_id)
        .order_by((ComunidadFactura.estado == "pendiente").desc(), ComunidadFactura.fecha.desc(), ComunidadFactura.id.desc())
        .limit(200)).all()
    lista = [_factura(row, proveedor) for row, proveedor in rows]
    pendientes = [f for f in lista if f["estado"] == "pendiente"]
    return {"facturas": lista, "para_aprobar": len(pendientes),
            "para_aprobar_total": str(sum((Decimal(f["importe"]) for f in pendientes), Decimal(0)).quantize(Decimal("0.01")))}


def _bloquear(session, tenant_id, comunidad_id, factura_id):
    row = session.scalar(select(ComunidadFactura).where(ComunidadFactura.id == factura_id, ComunidadFactura.tenant_id == tenant_id,
                                                        ComunidadFactura.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("factura_no_encontrada", 404)
    return row


def revisar(session, tenant_id: int, comunidad_id: int, factura_id: int, decision: str, *, autor_id=None, motivo=None) -> dict:
    row = _bloquear(session, tenant_id, comunidad_id, factura_id)
    if row.estado != "pendiente":
        raise ComunidadError("factura_ya_revisada", 409)
    if decision == "rechazar":
        try:
            row.motivo = _text(motivo, 300, required=True)
        except ComunidadError:
            raise ComunidadError("factura_motivo_requerido") from None
    row.estado = "aprobada" if decision == "aprobar" else "rechazada"
    row.revisada_por = autor_id if type(autor_id) is int else None
    row.revisada_en = datetime.now(timezone.utc)
    session.flush()
    return {"factura": _factura(row, session.get(ComunidadProveedor, row.proveedor_id))}


def imputar(session, tenant_id: int, comunidad_id: int, factura_id: int, liquidacion_id: int) -> dict:
    """Charge an approved invoice to a period in preparation, as one of its expenses."""
    row = _bloquear(session, tenant_id, comunidad_id, factura_id)
    if row.estado != "aprobada":
        raise ComunidadError("factura_no_aprobada", 409)
    proveedor = session.get(ComunidadProveedor, row.proveedor_id)
    detalle = agregar_gasto(session, tenant_id, comunidad_id, liquidacion_id, {
        "concepto": row.concepto, "rubro": row.rubro, "proveedor": proveedor.nombre if proveedor else None,
        "comprobante": f"Factura {row.numero}"[:80], "importe": str(row.importe),
        **({"comprobante_url": row.comprobante_url} if str(row.comprobante_url or "").startswith("https://") else {})})
    gasto_id = session.scalar(select(ComunidadGasto.id).where(ComunidadGasto.liquidacion_id == liquidacion_id,
        ComunidadGasto.tenant_id == tenant_id).order_by(ComunidadGasto.id.desc()).limit(1))
    if str(row.comprobante_url or "").startswith("r2-private://"):
        # The invoice's own stored copy travels with it; it never goes through the link check above.
        session.get(ComunidadGasto, gasto_id).comprobante_url = row.comprobante_url
    row.estado, row.gasto_id = "imputada", gasto_id
    session.flush()
    return {"factura": _factura(row, proveedor), **detalle}


def liberar_por_gasto(session, tenant_id: int, gasto_id: int) -> None:
    """An expense removed from a period in preparation returns its invoice to «approved»."""
    for row in session.scalars(select(ComunidadFactura).where(ComunidadFactura.tenant_id == tenant_id,
                                                              ComunidadFactura.gasto_id == gasto_id)):
        row.estado, row.gasto_id = "aprobada", None


PROMPT_FACTURA = (
    "Es una factura o ticket de un proveedor de un consorcio en Argentina. Devolvé SOLO un JSON con estas claves: "
    "proveedor (razón social del emisor), cuit (11 dígitos del emisor, sin guiones), numero (punto de venta y número, "
    "por ejemplo 0003-00001234), fecha (AAAA-MM-DD), vencimiento (AAAA-MM-DD o null), concepto (qué se cobra, corto), "
    "total (número con punto decimal, sin símbolo). Si un dato no se ve, ponelo en null. No inventes datos."
)


def _numero(texto):
    if texto is None:
        return None
    limpio = str(texto).strip().replace("$", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?", limpio) or ("," in limpio and limpio.count(",") == 1 and "." not in limpio):
        limpio = limpio.replace(".", "").replace(",", ".")
    else:
        limpio = limpio.replace(",", "")
    try:
        valor = Decimal(limpio)
    except Exception:
        return None
    return str(valor.quantize(Decimal("0.01"))) if valor > 0 else None


def leer_texto(texto: str) -> dict:
    """What can be read for sure from an invoice's text, without a model: CUIT, number, date and total."""
    texto = str(texto or "")
    sugerido: dict = {}
    for candidato in re.findall(r"\b\d{2}-?\d{8}-?\d\b", texto):
        if cuit_valido(candidato):
            sugerido["cuit"] = cuit_valido(candidato)
            break
    numero = re.search(r"\b(\d{4,5})\s*-\s*(\d{8})\b", texto)
    if numero:
        sugerido["numero"] = f"{numero.group(1)}-{numero.group(2)}"
    fecha = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b", texto)
    if fecha:
        try:
            sugerido["fecha"] = date(int(fecha.group(3)), int(fecha.group(2)), int(fecha.group(1))).isoformat()
        except ValueError:
            pass
    total = re.search(r"total[^\d$]{0,20}\$?\s*([\d.,]+)", texto, re.I)
    if total and _numero(total.group(1)):
        sugerido["importe"] = _numero(total.group(1))
    return sugerido


def leer_factura(contenido: bytes, *, analizar=None) -> dict:
    """Suggest the invoice's fields from a photo. Nothing is stored: the administrator reviews and confirms."""
    if not contenido or len(contenido) > 8 * 1024 * 1024:
        raise ComunidadError("factura_archivo_invalido")
    if analizar is None:
        from services.vision_fallback_service import analyze_image_text as analizar
    crudo = analizar(contenido, PROMPT_FACTURA) or ""
    sugerido: dict = {}
    bloque = re.search(r"\{.*\}", crudo, re.S)
    if bloque:
        try:
            datos = json.loads(bloque.group(0))
        except ValueError:
            datos = {}
        if isinstance(datos, dict):
            if isinstance(datos.get("proveedor"), str) and datos["proveedor"].strip():
                sugerido["proveedor"] = " ".join(datos["proveedor"].split())[:200]
            if cuit_valido(datos.get("cuit")):
                sugerido["cuit"] = cuit_valido(datos.get("cuit"))
            if isinstance(datos.get("numero"), str) and datos["numero"].strip():
                sugerido["numero"] = re.sub(r"\s+", "", datos["numero"])[:40]
            for clave in ("fecha", "vencimiento"):
                try:
                    if datos.get(clave):
                        sugerido[clave] = date.fromisoformat(str(datos[clave])).isoformat()
                except ValueError:
                    pass
            if isinstance(datos.get("concepto"), str) and datos["concepto"].strip():
                sugerido["concepto"] = " ".join(datos["concepto"].split())[:200]
            if _numero(datos.get("total")):
                sugerido["importe"] = _numero(datos.get("total"))
    # Whatever the model missed, the plain reading of the text may still find.
    for clave, valor in leer_texto(crudo).items():
        sugerido.setdefault(clave, valor)
    return {"sugerido": sugerido, "leido": bool(sugerido)}
