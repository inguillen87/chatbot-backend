"""Presupuestos comparados: up to three providers' quotes per work, side by side, before deciding.

The administration loads the quotes while the work is still planned. Neighbours see the same
comparison in their portal (which is cheapest, fastest, longest guarantee). From there the
administration either opens a vote between the providers or marks the chosen one, which becomes
the work's provider and budget. A chosen quote is never edited or removed afterwards.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models_comunidades import ComunidadPresupuesto
from services.comunidades import ComunidadError

MAXIMO = 3  # a vote fits three options in one WhatsApp message


def _vista(row, grupo) -> dict:
    importes = [g.importe for g in grupo]
    plazos = [g.plazo_dias for g in grupo if g.plazo_dias]
    garantias = [g.garantia_meses for g in grupo if g.garantia_meses]
    varios = len(grupo) > 1
    return {"id": row.id, "proveedor": row.proveedor, "importe": str(row.importe), "plazo_dias": row.plazo_dias,
            "garantia_meses": row.garantia_meses, "detalle": row.detalle, "elegido": bool(row.elegido),
            "mas_barato": varios and row.importe == min(importes) and importes.count(row.importe) == 1,
            "mas_rapido": varios and bool(row.plazo_dias) and row.plazo_dias == min(plazos) and plazos.count(row.plazo_dias) == 1,
            "mas_garantia": varios and bool(row.garantia_meses) and row.garantia_meses == max(garantias)
                            and garantias.count(row.garantia_meses) == 1,
            "sobre_el_menor_pct": round(float((row.importe - min(importes)) * 100 / min(importes))) if varios and min(importes) > 0 else 0}


def de_obras(session, tenant_id: int, obra_ids: list[int]) -> dict[int, list[dict]]:
    if not obra_ids:
        return {}
    rows = session.scalars(select(ComunidadPresupuesto).where(ComunidadPresupuesto.tenant_id == tenant_id,
        ComunidadPresupuesto.obra_id.in_(obra_ids)).order_by(ComunidadPresupuesto.importe, ComunidadPresupuesto.id)).all()
    grupos: dict[int, list] = {}
    for r in rows:
        grupos.setdefault(r.obra_id, []).append(r)
    return {obra: [_vista(r, grupo) for r in grupo] for obra, grupo in grupos.items()}


def _entero(valor, maximo):
    if valor in (None, ""):
        return None
    if isinstance(valor, bool) or not isinstance(valor, int) or not 0 < valor <= maximo:
        raise ComunidadError("presupuesto_campo_invalido")
    return valor


def _obra_abierta(session, tenant_id, comunidad_id, obra_id):
    from services.comunidades_obras import _obra
    obra = _obra(session, tenant_id, comunidad_id, obra_id, bloquear=True)
    if obra.estado != "planificada":
        raise ComunidadError("presupuesto_obra_en_marcha", 409)
    return obra


def _de(session, tenant_id, obra_id):
    return session.scalars(select(ComunidadPresupuesto).where(ComunidadPresupuesto.tenant_id == tenant_id,
        ComunidadPresupuesto.obra_id == obra_id).order_by(ComunidadPresupuesto.importe, ComunidadPresupuesto.id)).all()


def _respuesta(session, tenant_id, obra) -> dict:
    from services.comunidades_obras import _preguntas, vista
    return {"obra": vista(obra, pregunta=_preguntas(session, tenant_id, [obra]).get(obra.votacion_id),
                          presupuestos=de_obras(session, tenant_id, [obra.id]).get(obra.id))}


def agregar(session, tenant_id: int, comunidad_id: int, obra_id: int, data) -> dict:
    if not isinstance(data, dict) or set(data) - {"proveedor", "importe", "plazo_dias", "garantia_meses", "detalle"}:
        raise ComunidadError("presupuesto_campo_invalido")
    obra = _obra_abierta(session, tenant_id, comunidad_id, obra_id)
    existentes = _de(session, tenant_id, obra.id)
    if any(p.elegido for p in existentes):
        raise ComunidadError("presupuesto_ya_elegido", 409)
    if len(existentes) >= MAXIMO:
        raise ComunidadError("presupuesto_demasiados", 409)
    proveedor = " ".join(str(data.get("proveedor") or "").split())
    detalle = " ".join(str(data.get("detalle") or "").split()) or None
    if not proveedor or len(proveedor) > 120 or (detalle and len(detalle) > 300):
        raise ComunidadError("presupuesto_campo_invalido")
    if any(p.proveedor.lower() == proveedor.lower() for p in existentes):
        raise ComunidadError("presupuesto_repetido", 409)
    try:
        importe = Decimal(str(data.get("importe")).replace(",", ".").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ComunidadError("presupuesto_campo_invalido") from None
    if isinstance(data.get("importe"), bool) or not importe.is_finite() or not 0 < importe < Decimal("1e12"):
        raise ComunidadError("presupuesto_campo_invalido")
    session.add(ComunidadPresupuesto(tenant_id=tenant_id, comunidad_id=comunidad_id, obra_id=obra.id, proveedor=proveedor,
                                     importe=importe, plazo_dias=_entero(data.get("plazo_dias"), 3650),
                                     garantia_meses=_entero(data.get("garantia_meses"), 600), detalle=detalle))
    session.flush()
    return _respuesta(session, tenant_id, obra)


def quitar(session, tenant_id: int, comunidad_id: int, obra_id: int, presupuesto_id: int) -> dict:
    obra = _obra_abierta(session, tenant_id, comunidad_id, obra_id)
    if obra.votacion_id:
        raise ComunidadError("presupuesto_en_votacion", 409)
    row = next((p for p in _de(session, tenant_id, obra.id) if p.id == presupuesto_id), None)
    if row is None:
        raise ComunidadError("presupuesto_no_encontrado", 404)
    if row.elegido:
        raise ComunidadError("presupuesto_ya_elegido", 409)
    session.delete(row)
    session.flush()
    return _respuesta(session, tenant_id, obra)


def elegir(session, tenant_id: int, comunidad_id: int, obra_id: int, presupuesto_id: int) -> dict:
    """The chosen quote becomes the work's provider and budget; the others stay as the record of what was compared."""
    obra = _obra_abierta(session, tenant_id, comunidad_id, obra_id)
    todos = _de(session, tenant_id, obra.id)
    row = next((p for p in todos if p.id == presupuesto_id), None)
    if row is None:
        raise ComunidadError("presupuesto_no_encontrado", 404)
    if any(p.elegido for p in todos):
        raise ComunidadError("presupuesto_ya_elegido", 409)
    row.elegido = True
    obra.proveedor, obra.presupuesto = row.proveedor, row.importe
    session.flush()
    return _respuesta(session, tenant_id, obra)


def votar(session, tenant_id: int, comunidad_id: int, obra_id: int) -> dict:
    """Opens a vote between the loaded providers and ties it to the work."""
    from services import comunidades_vida as vida
    obra = _obra_abierta(session, tenant_id, comunidad_id, obra_id)
    todos = _de(session, tenant_id, obra.id)
    if obra.votacion_id or any(p.elegido for p in todos):
        raise ComunidadError("presupuesto_ya_elegido", 409)
    if len(todos) < 2:
        raise ComunidadError("presupuesto_faltan", 409)
    opciones = []
    for p in todos:
        nombre = p.proveedor[:20].strip()
        while nombre.lower() in {o.lower() for o in opciones}:
            nombre = (nombre[:18] + f" {len(opciones) + 1}").strip()
        opciones.append(nombre)
    hecho = vida.abrir_votacion(session, tenant_id, comunidad_id,
                                {"pregunta": f"¿Qué presupuesto elegimos para «{obra.titulo[:200]}»?", "opciones": opciones})
    obra.votacion_id = hecho["votacion"]["id"]
    session.flush()
    return {**_respuesta(session, tenant_id, obra), "votacion": hecho["votacion"]}
