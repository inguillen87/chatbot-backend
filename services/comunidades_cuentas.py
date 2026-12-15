"""«Cuentas claras»: every expense of an issued month, with its receipt, for every owner.

The neighbour's answer to «¿en qué se gasta mi plata?». One link per community, signed
(not stored), opens a read-only page with each expense, who supplied it, the invoice it
came from and when that invoice was approved, plus the receipt itself. Only issued months
are shown, so nothing a neighbour sees can change afterwards. No person's data and no
unit's debt is ever part of it.

Receipts are kept in the private bucket and only leave it as a link that lives two
minutes, asked for each time someone taps «Ver comprobante».
"""
from __future__ import annotations

import io
from decimal import Decimal

from flask import current_app
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import select

from models import TenantProfile
from models_comunidades import Comunidad, ComunidadFactura, ComunidadGasto, ComunidadLiquidacion
from services.comunidades import ComunidadError, _comunidad

APERTURA = "0000-00"
MAX_BYTES = 8 * 1024 * 1024
PRIVADO = "r2-private://"
FORMATOS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}
_SAL = "comunidades-cuentas-v1"


def _firma() -> URLSafeSerializer:
    secreto = current_app.config.get("SECRET_KEY") or current_app.secret_key
    if not secreto:
        raise ComunidadError("cuentas_no_disponibles", 503)
    return URLSafeSerializer(secreto, salt=_SAL)


def token(tenant_id: int, comunidad_id: int) -> str:
    return _firma().dumps([int(tenant_id), int(comunidad_id)])


def enlace(tenant_id: int, comunidad_id: int) -> str:
    base = (current_app.config.get("PUBLIC_FRONTEND_URL") or current_app.config.get("FRONTEND_URL")
            or "https://www.chatboc.ar")
    base = str(base).split(",")[0].strip().rstrip("/")
    if not base.startswith("https://"):
        base = "https://www.chatboc.ar"
    return f"{base}/cuentas/{token(tenant_id, comunidad_id)}"


def _abrir(session, valor) -> Comunidad:
    if not isinstance(valor, str) or not 10 <= len(valor) <= 200:
        raise ComunidadError("enlace_no_valido", 404)
    try:
        datos = _firma().loads(valor)
    except BadSignature:
        raise ComunidadError("enlace_no_valido", 404) from None
    if not (isinstance(datos, list) and len(datos) == 2 and all(type(x) is int for x in datos)):
        raise ComunidadError("enlace_no_valido", 404)
    comunidad = session.scalar(select(Comunidad).where(Comunidad.id == datos[1], Comunidad.tenant_id == datos[0]))
    if comunidad is None or comunidad.estado != "activa":
        raise ComunidadError("enlace_no_valido", 404)
    return comunidad


def _m(valor) -> str:
    return str(Decimal(valor or 0).quantize(Decimal("0.01")))


def disponible(url) -> bool:
    return isinstance(url, str) and (url.startswith(PRIVADO) or url.startswith("https://"))


def vista(session, valor, periodo=None) -> dict:
    """The page behind the link: the chosen issued month (the latest by default) and the months before it."""
    from services.comunidades_expensas import cuenta_corriente, ver_liquidacion
    comunidad = _abrir(session, valor)
    t, c = comunidad.tenant_id, comunidad.id
    emitidas = session.scalars(select(ComunidadLiquidacion).where(ComunidadLiquidacion.tenant_id == t,
        ComunidadLiquidacion.comunidad_id == c, ComunidadLiquidacion.estado == "emitida",
        ComunidadLiquidacion.periodo != APERTURA).order_by(ComunidadLiquidacion.periodo.desc()).limit(12)).all()
    elegida = next((l for l in emitidas if l.periodo == periodo), None) if periodo else (emitidas[0] if emitidas else None)
    if periodo and elegida is None:
        raise ComunidadError("periodo_no_encontrado", 404)
    mes = None
    if elegida is not None:
        detalle = ver_liquidacion(session, t, c, elegida.id)["liquidacion"]
        facturas = {f.gasto_id: f for f in session.scalars(select(ComunidadFactura).where(
            ComunidadFactura.tenant_id == t, ComunidadFactura.gasto_id.in_([g["id"] for g in detalle["gastos"]] or [0])))}
        gastos = []
        for g in detalle["gastos"]:
            factura = facturas.get(g["id"])
            gastos.append({
                "id": g["id"], "concepto": g["concepto"], "rubro": g["rubro"], "tipo": g["tipo"],
                "proveedor": g["proveedor"], "comprobante": g["comprobante"] or (factura.numero if factura else None),
                "con_comprobante": disponible(g["comprobante_url"]), "importe": g["importe"],
                "factura": None if factura is None else {
                    "numero": factura.numero, "fecha": factura.fecha.isoformat(),
                    "aprobada_en": factura.revisada_en.date().isoformat() if factura.revisada_en else None}})
        gastos.sort(key=lambda g: -Decimal(g["importe"]))
        mes = {key: detalle[key] for key in ("periodo", "total", "vencimiento", "por_rubro", "comparacion")}
        mes["gastos"] = gastos
        mes["con_comprobante"] = sum(1 for g in gastos if g["con_comprobante"])
    totales = cuenta_corriente(session, t, c)["totales"]
    return {"cuentas": {
        "comunidad": comunidad.nombre, "tipo": comunidad.tipo, "moneda": comunidad.moneda,
        "periodos": [{"periodo": l.periodo, "total": _m(l.total)} for l in emitidas],
        "mes": mes,
        "cobranza": {key: totales[key] for key in ("emitido", "cobrado", "a_cobrar", "cobranza_pct")}}}


def ver_comprobante(session, valor, gasto_id: int) -> dict:
    """A short-lived link to one receipt of an issued month."""
    comunidad = _abrir(session, valor)
    fila = session.execute(select(ComunidadGasto, ComunidadLiquidacion.estado)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
        .where(ComunidadGasto.id == gasto_id, ComunidadGasto.tenant_id == comunidad.tenant_id,
               ComunidadGasto.comunidad_id == comunidad.id)).first()
    if fila is None or fila[1] != "emitida" or not disponible(fila[0].comprobante_url):
        raise ComunidadError("comprobante_no_encontrado", 404)
    return {"url": abrir_archivo(fila[0].comprobante_url)}


def abrir_archivo(url: str) -> str:
    if url.startswith("https://"):
        return url
    from services.private_attachment_storage import private_attachment_storage
    try:
        storage = private_attachment_storage()
        key = storage.object_key_from_url(url)
        enlace_temporal = storage.generate_presigned_download_url(key) if key else None
    except Exception:
        enlace_temporal = None
    if not enlace_temporal:
        raise ComunidadError("comprobante_no_disponible", 503)
    return enlace_temporal


def formato(contenido: bytes) -> str | None:
    if contenido.startswith(b"%PDF-"):
        return "application/pdf"
    if contenido.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if contenido.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(contenido) >= 12 and contenido[:4] == b"RIFF" and contenido[8:12] == b"WEBP":
        return "image/webp"
    return None


def guardar_archivo(session, tenant_id: int, contenido, *, storage=None) -> str:
    """Keeps a receipt (photo or PDF) in the private bucket and returns its private reference."""
    if not isinstance(contenido, bytes) or not 0 < len(contenido) <= MAX_BYTES:
        raise ComunidadError("comprobante_archivo_invalido")
    mime = formato(contenido)
    if mime is None:
        raise ComunidadError("comprobante_archivo_invalido")
    slug = session.scalar(select(TenantProfile.slug).where(TenantProfile.id == tenant_id)) or f"tenant-{tenant_id}"
    try:
        if storage is None:
            from services.private_attachment_storage import private_attachment_storage
            storage = private_attachment_storage()
        referencia = storage.upload_file_with_key(io.BytesIO(contenido), storage.generate_key("comprobante" + FORMATOS[mime], slug), mime)
    except Exception:
        referencia = None
    if not isinstance(referencia, str) or not referencia.startswith(PRIVADO) or len(referencia) > 500:
        raise ComunidadError("comprobante_no_disponible", 503)
    return referencia


def adjuntar_a_gasto(session, tenant_id: int, comunidad_id: int, gasto_id: int, contenido, *, storage=None) -> dict:
    """A receipt for an expense. Once its month is issued, a receipt can be added but never swapped."""
    _comunidad(session, tenant_id, comunidad_id)
    fila = session.execute(select(ComunidadGasto, ComunidadLiquidacion.estado)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadGasto.liquidacion_id)
        .where(ComunidadGasto.id == gasto_id, ComunidadGasto.tenant_id == tenant_id,
               ComunidadGasto.comunidad_id == comunidad_id)).first()
    if fila is None:
        raise ComunidadError("gasto_no_encontrado", 404)
    gasto, estado = fila
    if estado == "emitida" and disponible(gasto.comprobante_url):
        raise ComunidadError("comprobante_ya_cargado", 409)
    gasto.comprobante_url = guardar_archivo(session, tenant_id, contenido, storage=storage)
    session.flush()
    return {"gasto": {"id": gasto.id, "con_comprobante": True}}


def adjuntar_a_factura(session, tenant_id: int, comunidad_id: int, factura_id: int, contenido, *, storage=None) -> dict:
    """The invoice's own copy. Its expense takes it too, when it has none yet."""
    _comunidad(session, tenant_id, comunidad_id)
    factura = session.scalar(select(ComunidadFactura).where(ComunidadFactura.id == factura_id,
        ComunidadFactura.tenant_id == tenant_id, ComunidadFactura.comunidad_id == comunidad_id))
    if factura is None:
        raise ComunidadError("factura_no_encontrada", 404)
    if factura.estado != "pendiente" and disponible(factura.comprobante_url):
        raise ComunidadError("comprobante_ya_cargado", 409)
    factura.comprobante_url = guardar_archivo(session, tenant_id, contenido, storage=storage)
    if factura.gasto_id is not None:
        gasto = session.get(ComunidadGasto, factura.gasto_id)
        if gasto is not None and gasto.tenant_id == tenant_id and not disponible(gasto.comprobante_url):
            gasto.comprobante_url = factura.comprobante_url
    session.flush()
    return {"factura": {"id": factura.id, "con_comprobante": True}}


def comprobante_panel(session, tenant_id: int, comunidad_id: int, *, gasto_id=None, factura_id=None) -> dict:
    """The same short-lived link, for the administration (drafts included)."""
    _comunidad(session, tenant_id, comunidad_id)
    modelo, ident = (ComunidadGasto, gasto_id) if gasto_id is not None else (ComunidadFactura, factura_id)
    row = session.scalar(select(modelo).where(modelo.id == ident, modelo.tenant_id == tenant_id, modelo.comunidad_id == comunidad_id))
    if row is None or not disponible(row.comprobante_url):
        raise ComunidadError("comprobante_no_encontrado", 404)
    return {"url": abrir_archivo(row.comprobante_url)}
