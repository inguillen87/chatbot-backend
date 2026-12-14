"""Bank reconciliation: read a bank statement, recognise which unit paid each credit, register them once.

Recognition, strongest first: the unit written in the transfer's description ("3B", "3º B",
"UF 3B"), the surname of a person of the unit, and an amount equal to a single unit's balance.
Nothing is registered until the administrator confirms; every imported payment carries the
statement line's fingerprint as reference, so the same statement can be uploaded twice safely.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models_comunidades import ComunidadPago, ComunidadPersona, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad
from services.comunidades_expensas import cuenta_corriente, registrar_pago

MAX_FILAS = 2000
PREFIJO = "EXT-"


def _plano(texto) -> str:
    texto = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def _importe(valor) -> Decimal | None:
    texto = str(valor or "").strip().replace("$", "").replace("ARS", "").replace(" ", "")
    negativo = texto.startswith("-") or (texto.startswith("(") and texto.endswith(")"))
    texto = texto.strip("-()")
    if not texto or not re.fullmatch(r"[\d.,]+", texto):
        return None
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".") if texto.rfind(",") > texto.rfind(".") else texto.replace(",", "")
    elif "," in texto:
        texto = texto.replace(".", "").replace(",", ".") if re.search(r",\d{1,2}$", texto) else texto.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", texto):
        texto = texto.replace(".", "")
    try:
        numero = Decimal(texto).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return -numero if negativo else numero


def _fecha(valor) -> date | None:
    texto = str(valor or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", texto)
    if m:
        partes = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    else:
        m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", texto)
        if not m:
            return None
        anio = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        partes = (anio, int(m.group(2)), int(m.group(1)))
    try:
        return date(*partes)
    except ValueError:
        return None


def leer_extracto(texto: str) -> list[dict]:
    """The credits of a bank statement exported as CSV (comma, semicolon or tab) or pasted from the bank's site."""
    texto = str(texto or "").replace("﻿", "").strip()
    if not texto:
        raise ComunidadError("extracto_vacio")
    muestra = texto[:2000]
    separador = max((";", "\t", ","), key=lambda s: muestra.count(s))
    filas = [f for f in csv.reader(io.StringIO(texto), delimiter=separador) if any(c.strip() for c in f)][:MAX_FILAS + 1]
    if not filas:
        raise ComunidadError("extracto_vacio")
    cabecera = [_plano(c) for c in filas[0]]
    def columna(*claves):
        return next((i for i, c in enumerate(cabecera) for clave in claves if clave in c), None)
    col_fecha, col_desc = columna("fecha"), columna("descripcion", "concepto", "detalle", "movimiento", "referencia")
    col_credito, col_debito = columna("credito", "haber", "ingreso", "deposito"), columna("debito", "debe", "egreso")
    col_importe = columna("importe", "monto", "valor")
    datos = filas[1:] if col_fecha is not None and (col_credito is not None or col_importe is not None) else filas
    movimientos = []
    for fila in datos:
        if col_fecha is not None and (col_credito is not None or col_importe is not None):
            fecha = _fecha(fila[col_fecha]) if col_fecha < len(fila) else None
            descripcion = fila[col_desc].strip() if col_desc is not None and col_desc < len(fila) else ""
            if col_credito is not None:
                monto = _importe(fila[col_credito]) if col_credito < len(fila) else None
            else:
                monto = _importe(fila[col_importe]) if col_importe < len(fila) else None
        else:
            # No header: the first date-looking cell, the last amount-looking cell, the longest text.
            fecha = next((_fecha(c) for c in fila if _fecha(c)), None)
            montos = [_importe(c) for c in fila if _importe(c) is not None and not _fecha(c)]
            monto = montos[-1] if montos else None
            textos = [c.strip() for c in fila if c.strip() and _importe(c) is None and not _fecha(c)]
            descripcion = max(textos, key=len) if textos else ""
        if fecha is None or monto is None or monto <= 0:
            continue
        huella = hashlib.sha1(f"{fecha.isoformat()}|{monto}|{_plano(descripcion)}".encode()).hexdigest()[:12]
        movimientos.append({"huella": huella, "fecha": fecha.isoformat(), "descripcion": descripcion[:200], "importe": str(monto)})
    if len(movimientos) > MAX_FILAS:
        raise ComunidadError("extracto_muy_largo")
    return movimientos


def _clave_unidad(codigo: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _plano(codigo).replace("piso", "").replace("dto", "").replace("depto", ""))


def conciliar(session, tenant_id: int, comunidad_id: int, texto: str) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    movimientos = leer_extracto(texto)
    unidades = session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
                                                             ComunidadUnidad.comunidad_id == comunidad_id)).all()
    por_clave = {}
    for unidad in unidades:
        por_clave.setdefault(_clave_unidad(unidad.codigo), []).append(unidad)
    apellidos: dict = {}
    for unidad_id, nombre in session.execute(select(ComunidadPersona.unidad_id, ComunidadPersona.nombre).where(
            ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id,
            ComunidadPersona.estado == "activa", ComunidadPersona.unidad_id.isnot(None))).all():
        palabras = [p for p in re.findall(r"[a-z]+", _plano(nombre)) if len(p) >= 4 and p != "demo"]
        if palabras:
            apellidos.setdefault(palabras[-1], set()).add(unidad_id)
    saldos: dict = {}
    for fila in cuenta_corriente(session, tenant_id, comunidad_id)["unidades"]:
        if Decimal(fila["saldo"]) > 0:
            saldos.setdefault(Decimal(fila["saldo"]), []).append(fila["unidad_id"])
    codigo_de = {u.id: u.codigo for u in unidades}
    ya = set(session.scalars(select(ComunidadPago.referencia).where(ComunidadPago.tenant_id == tenant_id,
        ComunidadPago.comunidad_id == comunidad_id, ComunidadPago.estado == "registrado",
        ComunidadPago.referencia.in_([PREFIJO + m["huella"] for m in movimientos] or [""]))).all())

    for mov in movimientos:
        plano = _plano(mov["descripcion"])
        compacto = re.sub(r"[^a-z0-9 ]", " ", plano)
        candidato, motivo, confianza = None, None, None
        # 1. The unit written in the description, as a whole token ("3b", "uf 3b", "dto 3 b").
        tokens = re.sub(r"\b(uf|unidad|dto|depto|piso|departamento)\b", " ", compacto)
        juntos = re.findall(r"\b\d{1,3}\s?[a-z]?\b|\b[a-z]{1,8}\s?\d{1,3}\b", tokens)
        for token in juntos:
            encontrados = por_clave.get(token.replace(" ", ""), [])
            if len(encontrados) == 1:
                candidato, motivo, confianza = encontrados[0].id, f"dice «{token.strip()}» en el concepto", "alta"
                break
        # 2. The surname of a person of exactly one unit.
        if candidato is None:
            for apellido, ids in apellidos.items():
                if re.search(rf"\b{apellido}\b", compacto) and len(ids) == 1:
                    candidato, motivo, confianza = next(iter(ids)), f"lo paga {apellido.capitalize()}", "alta"
                    break
        # 3. The exact balance of a single unit.
        if candidato is None:
            ids = saldos.get(Decimal(mov["importe"]), [])
            if len(ids) == 1:
                candidato, motivo, confianza = ids[0], "el importe es justo su saldo", "media"
        mov.update({"unidad_id": candidato, "unidad": codigo_de.get(candidato), "motivo": motivo, "confianza": confianza,
                    "ya_registrado": PREFIJO + mov["huella"] in ya})
    reconocidos = [m for m in movimientos if m["unidad_id"] and not m["ya_registrado"]]
    return {"movimientos": movimientos, "resumen": {
        "creditos": len(movimientos), "reconocidos": len(reconocidos),
        "sin_reconocer": sum(1 for m in movimientos if not m["unidad_id"] and not m["ya_registrado"]),
        "ya_registrados": sum(1 for m in movimientos if m["ya_registrado"]),
        "total_reconocido": str(sum((Decimal(m["importe"]) for m in reconocidos), Decimal(0)).quantize(Decimal("0.01")))}}


def confirmar(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    """Register the payments the administrator confirmed. A statement line already imported is skipped."""
    _comunidad(session, tenant_id, comunidad_id)
    items = data.get("pagos") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or len(items) > MAX_FILAS:
        raise ComunidadError("conciliacion_campo_invalido")
    registrados, omitidos = [], 0
    for item in items:
        if not isinstance(item, dict) or set(item) - {"huella", "unidad", "importe", "fecha"} \
                or not re.fullmatch(r"[0-9a-f]{12}", str(item.get("huella") or "")):
            raise ComunidadError("conciliacion_campo_invalido")
        referencia = PREFIJO + item["huella"]
        existe = session.scalar(select(ComunidadPago.id).where(ComunidadPago.tenant_id == tenant_id,
            ComunidadPago.comunidad_id == comunidad_id, ComunidadPago.referencia == referencia,
            ComunidadPago.estado == "registrado"))
        if existe is not None:
            omitidos += 1
            continue
        registrados.append(registrar_pago(session, tenant_id, comunidad_id, {"unidad": item.get("unidad"), "importe": item.get("importe"),
            "fecha": item.get("fecha"), "medio": "transferencia", "referencia": referencia}, autor_id=autor_id)["pago"])
    return {"registrados": len(registrados), "omitidos": omitidos, "pagos": registrados}
