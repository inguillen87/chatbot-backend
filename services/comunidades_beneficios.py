"""Beneficios: participation points exchanged for what neighbourhood shops offer.

The administration loads each benefit (shop, what it gives, how many points, optional quota and
expiry). A neighbour exchanges from the portal and gets a six-digit code to show at the shop; the
administration (or the shop through it) marks the code as used. Points are never bought or
transferred: they only come from taking part, and what a unit has left is what it earned in the
last year minus what it exchanged in the same period. No money moves through Chatboc.
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select

from models_comunidades import ComunidadBeneficio, ComunidadCanje, ComunidadUnidad
from services.comunidades import ComunidadError, _comunidad, hoy_local

VENTANA_DIAS = 365
PENDIENTES_POR_UNIDAD = 5


def codigo(canje_id: int) -> str:
    from flask import current_app, has_app_context
    secreto = str((current_app.config.get("SECRET_KEY") if has_app_context() else None) or "chatboc")
    digest = hmac.new(secreto.encode(), f"canje:{int(canje_id)}".encode(), hashlib.sha256).hexdigest()
    return f"{int(digest[:10], 16) % 1000000:06d}"


def gastados(session, tenant_id: int, unidad_id: int, hoy: date) -> int:
    desde = datetime.combine(hoy - timedelta(days=VENTANA_DIAS), time.min, tzinfo=timezone.utc)
    return int(session.scalar(select(func.coalesce(func.sum(ComunidadCanje.puntos), 0)).where(ComunidadCanje.tenant_id == tenant_id,
        ComunidadCanje.unidad_id == unidad_id, ComunidadCanje.estado != "anulado", ComunidadCanje.created_at >= desde)) or 0)


def _usados(session, tenant_id: int, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    return dict(session.execute(select(ComunidadCanje.beneficio_id, func.count(ComunidadCanje.id)).where(
        ComunidadCanje.tenant_id == tenant_id, ComunidadCanje.beneficio_id.in_(ids), ComunidadCanje.estado != "anulado")
        .group_by(ComunidadCanje.beneficio_id)).all())


def _vista(row, usados: int, hoy: date) -> dict:
    quedan = None if row.cupo is None else max(0, row.cupo - usados)
    vencido = bool(row.vence and row.vence < hoy)
    return {"id": row.id, "comercio": row.comercio, "titulo": row.titulo, "detalle": row.detalle, "puntos": row.puntos,
            "cupo": row.cupo, "quedan": quedan, "canjeados": usados, "vence": row.vence.isoformat() if row.vence else None,
            "estado": row.estado, "disponible": row.estado == "activo" and not vencido and quedan != 0}


def de_comunidad(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None, panel: bool = False) -> list[dict]:
    hoy = hoy or hoy_local()
    rows = session.scalars(select(ComunidadBeneficio).where(ComunidadBeneficio.tenant_id == tenant_id,
        ComunidadBeneficio.comunidad_id == comunidad_id).order_by(ComunidadBeneficio.puntos, ComunidadBeneficio.id).limit(60)).all()
    usados = _usados(session, tenant_id, [r.id for r in rows])
    vistas = [_vista(r, usados.get(r.id, 0), hoy) for r in rows]
    return vistas if panel else [v for v in vistas if v["disponible"]]


def crear(session, tenant_id: int, comunidad_id: int, data) -> dict:
    if not isinstance(data, dict) or set(data) - {"comercio", "titulo", "detalle", "puntos", "cupo", "vence"}:
        raise ComunidadError("beneficio_campo_invalido")
    _comunidad(session, tenant_id, comunidad_id)
    comercio, titulo = (" ".join(str(data.get(k) or "").split()) for k in ("comercio", "titulo"))
    detalle = " ".join(str(data.get("detalle") or "").split()) or None
    puntos, cupo = data.get("puntos"), data.get("cupo")
    if (not comercio or len(comercio) > 120 or not titulo or len(titulo) > 120 or (detalle and len(detalle) > 300)
            or isinstance(puntos, bool) or not isinstance(puntos, int) or not 1 <= puntos <= 100000
            or (cupo is not None and (isinstance(cupo, bool) or not isinstance(cupo, int) or not 1 <= cupo <= 100000))):
        raise ComunidadError("beneficio_campo_invalido")
    vence = None
    if data.get("vence"):
        try:
            vence = date.fromisoformat(str(data["vence"]))
        except ValueError:
            raise ComunidadError("beneficio_campo_invalido") from None
        if vence < hoy_local():
            raise ComunidadError("beneficio_campo_invalido")
    row = ComunidadBeneficio(tenant_id=tenant_id, comunidad_id=comunidad_id, comercio=comercio, titulo=titulo, detalle=detalle,
                             puntos=puntos, cupo=cupo, vence=vence)
    session.add(row)
    session.flush()
    return {"beneficio": _vista(row, 0, hoy_local())}


def cambiar(session, tenant_id: int, comunidad_id: int, beneficio_id: int, accion: str) -> dict:
    if accion not in ("pausar", "activar"):
        raise ComunidadError("beneficio_campo_invalido")
    row = session.scalar(select(ComunidadBeneficio).where(ComunidadBeneficio.id == beneficio_id,
        ComunidadBeneficio.tenant_id == tenant_id, ComunidadBeneficio.comunidad_id == comunidad_id))
    if row is None:
        raise ComunidadError("beneficio_no_encontrado", 404)
    row.estado = "pausado" if accion == "pausar" else "activo"
    session.flush()
    return {"beneficio": _vista(row, _usados(session, tenant_id, [row.id]).get(row.id, 0), hoy_local())}


def _canje(row, beneficio, *, unidad: str | None = None, con_codigo: bool = True) -> dict:
    vista = {"id": row.id, "comercio": beneficio.comercio, "titulo": beneficio.titulo, "puntos": row.puntos, "estado": row.estado,
             "fecha": row.created_at.date().isoformat() if row.created_at else None,
             "usado_en": row.usado_en.isoformat() if row.usado_en else None}
    if con_codigo:
        vista["codigo"] = codigo(row.id)
    if unidad is not None:
        vista["unidad"] = unidad
    return vista


def canjes_de_unidad(session, tenant_id: int, unidad_id: int) -> list[dict]:
    rows = session.execute(select(ComunidadCanje, ComunidadBeneficio).join(ComunidadBeneficio, ComunidadBeneficio.id == ComunidadCanje.beneficio_id)
        .where(ComunidadCanje.tenant_id == tenant_id, ComunidadCanje.unidad_id == unidad_id, ComunidadCanje.estado != "anulado")
        .order_by(ComunidadCanje.id.desc()).limit(10)).all()
    return [_canje(c, b) for c, b in rows]


def canjear(session, tenant_id: int, comunidad_id: int, unidad_id: int, beneficio_id: int, *, hoy: date | None = None) -> dict:
    from services.comunidades_participacion import participacion
    hoy = hoy or hoy_local()
    beneficio = session.scalar(select(ComunidadBeneficio).where(ComunidadBeneficio.id == beneficio_id,
        ComunidadBeneficio.tenant_id == tenant_id, ComunidadBeneficio.comunidad_id == comunidad_id).with_for_update())
    if beneficio is None:
        raise ComunidadError("beneficio_no_encontrado", 404)
    if not _vista(beneficio, _usados(session, tenant_id, [beneficio.id]).get(beneficio.id, 0), hoy)["disponible"]:
        raise ComunidadError("beneficio_agotado", 409)
    # The unit row is locked so two taps cannot spend the same points twice.
    session.scalar(select(ComunidadUnidad.id).where(ComunidadUnidad.id == unidad_id, ComunidadUnidad.tenant_id == tenant_id).with_for_update())
    pendientes = session.scalar(select(func.count(ComunidadCanje.id)).where(ComunidadCanje.tenant_id == tenant_id,
        ComunidadCanje.unidad_id == unidad_id, ComunidadCanje.estado == "pendiente")) or 0
    if pendientes >= PENDIENTES_POR_UNIDAD:
        raise ComunidadError("canje_demasiados", 409)
    total = participacion(session, tenant_id, comunidad_id, unidad_id, hoy=hoy)["total"]
    if total - gastados(session, tenant_id, unidad_id, hoy) < beneficio.puntos:
        raise ComunidadError("canje_puntos_insuficientes", 409)
    row = ComunidadCanje(tenant_id=tenant_id, comunidad_id=comunidad_id, beneficio_id=beneficio.id, unidad_id=unidad_id, puntos=beneficio.puntos)
    session.add(row)
    session.flush()
    return _canje(row, beneficio)


def canjes_panel(session, tenant_id: int, comunidad_id: int) -> list[dict]:
    """What was exchanged, for the administration: unit and state, never the code (the neighbour holds it)."""
    rows = session.execute(select(ComunidadCanje, ComunidadBeneficio, ComunidadUnidad.codigo)
        .join(ComunidadBeneficio, ComunidadBeneficio.id == ComunidadCanje.beneficio_id)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadCanje.unidad_id)
        .where(ComunidadCanje.tenant_id == tenant_id, ComunidadCanje.comunidad_id == comunidad_id)
        .order_by(ComunidadCanje.id.desc()).limit(40)).all()
    return [_canje(c, b, unidad=u, con_codigo=False) for c, b, u in rows]


def usar(session, tenant_id: int, comunidad_id: int, valor) -> dict:
    """The shop reads the neighbour's code: the pending exchange with that code is marked as used, once."""
    digitos = "".join(ch for ch in str(valor or "") if ch.isdigit())
    if len(digitos) != 6:
        raise ComunidadError("canje_codigo_invalido")
    rows = session.execute(select(ComunidadCanje, ComunidadBeneficio, ComunidadUnidad.codigo)
        .join(ComunidadBeneficio, ComunidadBeneficio.id == ComunidadCanje.beneficio_id)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadCanje.unidad_id)
        .where(ComunidadCanje.tenant_id == tenant_id, ComunidadCanje.comunidad_id == comunidad_id,
               ComunidadCanje.estado == "pendiente")).all()
    hallado = next(((c, b, u) for c, b, u in rows if codigo(c.id) == digitos), None)
    if hallado is None:
        raise ComunidadError("canje_codigo_no_encontrado", 404)
    canje, beneficio, unidad = hallado
    canje.estado, canje.usado_en = "usado", datetime.now(timezone.utc)
    session.flush()
    return {"canje": _canje(canje, beneficio, unidad=unidad, con_codigo=False)}
