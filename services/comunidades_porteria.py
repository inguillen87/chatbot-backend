"""The entrance desk and the community's own data: parcels, how to pay and useful phones."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import select

from models_comunidades import ComunidadEncomienda, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad, _text

MAX_TELEFONOS = 8


def datos(session, tenant_id: int, comunidad_id: int) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    guardado = comunidad.datos if isinstance(comunidad.datos, dict) else {}
    return {"pago": guardado.get("pago") or {}, "telefonos": guardado.get("telefonos") or []}


def guardar_datos(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    """How to pay and useful phones, as the neighbours will read them in the chat."""
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"pago", "telefonos"}:
        raise ComunidadError("datos_campo_invalido")
    pago_in = data.get("pago") or {}
    if not isinstance(pago_in, dict) or set(pago_in) - {"alias", "cbu", "titular", "banco", "otros"}:
        raise ComunidadError("datos_campo_invalido")
    pago = {}
    try:
        for clave, largo in (("alias", 40), ("titular", 120), ("banco", 80), ("otros", 300)):
            valor = _text(pago_in.get(clave) or None, largo)
            if valor:
                pago[clave] = valor
    except ComunidadError:
        raise ComunidadError("datos_campo_invalido") from None
    if pago_in.get("cbu"):
        cbu = re.sub(r"\D", "", str(pago_in["cbu"]))
        if len(cbu) != 22:
            raise ComunidadError("datos_cbu_invalido")
        pago["cbu"] = cbu
    telefonos_in = data.get("telefonos") or []
    if not isinstance(telefonos_in, list) or len(telefonos_in) > MAX_TELEFONOS:
        raise ComunidadError("datos_campo_invalido")
    telefonos = []
    for item in telefonos_in:
        if not isinstance(item, dict) or set(item) - {"nombre", "telefono"}:
            raise ComunidadError("datos_campo_invalido")
        try:
            nombre, telefono = _text(item.get("nombre"), 60, required=True), _text(item.get("telefono"), 40, required=True)
        except ComunidadError:
            raise ComunidadError("datos_campo_invalido") from None
        if not re.fullmatch(r"[\d +()\-]{3,40}", telefono):
            raise ComunidadError("datos_campo_invalido")
        telefonos.append({"nombre": nombre, "telefono": telefono})
    comunidad.datos = {"pago": pago, "telefonos": telefonos}
    session.flush()
    return datos(session, tenant_id, comunidad_id)


def texto_como_pagar(pago: dict) -> str | None:
    if not pago:
        return None
    lineas = ["Podés pagar por transferencia:"]
    for clave, etiqueta in (("alias", "Alias"), ("cbu", "CBU"), ("titular", "Titular"), ("banco", "Banco")):
        if pago.get(clave):
            lineas.append(f"• {etiqueta}: {pago[clave]}")
    if pago.get("otros"):
        lineas.append(pago["otros"])
    lineas.append("Después mandame el comprobante y se lo paso a la administración.")
    return "\n".join(lineas)


def recibir(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"unidad", "unidad_id", "descripcion"}:
        raise ComunidadError("encomienda_campo_invalido")
    try:
        descripcion = _text(data.get("descripcion"), 200, required=True)
    except ComunidadError:
        raise ComunidadError("encomienda_campo_invalido") from None
    query = select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad_id)
    query = query.where(ComunidadUnidad.id == data["unidad_id"]) if type(data.get("unidad_id")) is int \
        else query.where(ComunidadUnidad.codigo == str(data.get("unidad") or "").strip())
    unidad = session.scalar(query)
    if unidad is None:
        raise ComunidadError("unidad_no_encontrada", 404)
    row = ComunidadEncomienda(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id, descripcion=descripcion)
    session.add(row)
    session.flush()
    return {"encomienda": _encomienda(row, unidad.codigo)}


def pendientes(session, tenant_id: int, comunidad_id: int, *, unidad_id=None) -> list[dict]:
    _comunidad(session, tenant_id, comunidad_id)
    query = (select(ComunidadEncomienda, ComunidadUnidad.codigo).join(ComunidadUnidad, ComunidadUnidad.id == ComunidadEncomienda.unidad_id)
             .where(ComunidadEncomienda.tenant_id == tenant_id, ComunidadEncomienda.comunidad_id == comunidad_id,
                    ComunidadEncomienda.estado == "en_porteria"))
    if unidad_id is not None:
        query = query.where(ComunidadEncomienda.unidad_id == unidad_id)
    return [_encomienda(row, codigo) for row, codigo in
            session.execute(query.order_by(ComunidadEncomienda.recibida_en.desc()).limit(200)).all()]


def codigo_retiro(encomienda_id: int) -> str:
    """A four-digit pickup code only the neighbour sees in their portal; the gate asks for it."""
    import hashlib
    import hmac
    from flask import current_app, has_app_context
    secreto = str((current_app.config.get("SECRET_KEY") if has_app_context() else None) or "chatboc")
    digest = hmac.new(secreto.encode(), f"encomienda:{int(encomienda_id)}".encode(), hashlib.sha256).hexdigest()
    return f"{int(digest[:8], 16) % 10000:04d}"


def entregar(session, tenant_id: int, comunidad_id: int, encomienda_id: int, *, por="porteria", unidad_id=None, codigo=None) -> dict:
    query = select(ComunidadEncomienda).where(ComunidadEncomienda.id == encomienda_id, ComunidadEncomienda.tenant_id == tenant_id,
                                              ComunidadEncomienda.comunidad_id == comunidad_id)
    if unidad_id is not None:
        query = query.where(ComunidadEncomienda.unidad_id == unidad_id)
    row = session.scalar(query.with_for_update())
    if row is None:
        raise ComunidadError("encomienda_no_encontrada", 404)
    if row.estado != "en_porteria":
        raise ComunidadError("encomienda_ya_retirada", 409)
    if codigo not in (None, "") and str(codigo).strip() != codigo_retiro(row.id):
        raise ComunidadError("encomienda_codigo_incorrecto", 409)
    row.estado, row.retirada_en, row.retirada_por = "retirada", datetime.now(timezone.utc), "vecino" if por == "vecino" else "porteria"
    session.flush()
    codigo = session.scalar(select(ComunidadUnidad.codigo).where(ComunidadUnidad.id == row.unidad_id))
    return {"encomienda": _encomienda(row, codigo)}


def _encomienda(row, codigo) -> dict:
    return {"id": row.id, "unidad": codigo, "descripcion": row.descripcion, "estado": row.estado,
            "recibida_en": row.recibida_en.isoformat() if row.recibida_en else None,
            "retirada_en": row.retirada_en.isoformat() if row.retirada_en else None}
