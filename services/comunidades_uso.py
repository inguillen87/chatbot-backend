"""Uso del portal: what the administration shows the assembly and the council, month by month.

Six indicators, all worked out from what already happened (nothing new is stored):

- Active units: units that voted, read a notice, reported a problem, proposed or backed an
  idea or recommended a tradesperson that month, from the portal or the chat.
- Paid on time: share of units with nothing left to pay on the due date of each period
  (payments settle the oldest charge first, the same rule as the current account).
- Participation: share of units that voted in the latest decision.
- Notices read: share of units that saw each of the latest notices.
- Claims: received and resolved per month, and how many days it took to resolve them.
- Neighbourhood life: marketplace posts, recommendations, proposals and backings per month.

Read-only, scoped to the tenant and, for an employee, to their communities. Never names a unit.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from models import MunicipioTicket
from services.comunidades_operacion import aviso_a_la_vista
from models_comunidades import (Comunidad, ComunidadAviso, ComunidadAvisoLectura, ComunidadCargo, ComunidadLiquidacion,
                                ComunidadPago, ComunidadPublicacion, ComunidadReclamo, ComunidadUnidad, ComunidadVotacion,
                                ComunidadVoto)
from services.comunidades import ComunidadError

MESES = 6
APERTURA = "0000-00"
_CENTAVO = Decimal("0.01")


def _zona():
    from zoneinfo import ZoneInfo
    from flask import current_app, has_app_context
    zona = "America/Argentina/Buenos_Aires"
    if has_app_context():
        zona = str(current_app.config.get("COMUNIDADES_TIMEZONE") or zona)
    return ZoneInfo(zona)


def _local(valor) -> date | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            valor = valor.replace(tzinfo=timezone.utc)
        return valor.astimezone(_zona()).date()
    return valor


def _periodo(valor) -> str | None:
    d = _local(valor)
    return f"{d.year:04d}-{d.month:02d}" if d else None


def _meses(hoy: date, n: int = MESES) -> list[str]:
    y, m, out = hoy.year, hoy.month, []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return list(reversed(out))


def _pct(parte: int, total: int) -> int | None:
    return round(parte * 100 / total) if total else None


def uso(session, tenant_id: int, permitidas=None, *, hoy: date, comunidad_id: int | None = None) -> dict:
    from services.comunidades_operacion import CERRADOS
    from services.comunidades_participacion import _actos

    q = select(Comunidad).where(Comunidad.tenant_id == tenant_id, Comunidad.estado == "activa").order_by(Comunidad.nombre)
    todas = [c for c in session.scalars(q).all() if permitidas is None or c.id in permitidas]
    if comunidad_id is not None and comunidad_id not in {c.id for c in todas}:
        raise ComunidadError("comunidad_no_encontrada", 404)
    elegidas = [c for c in todas if comunidad_id is None or c.id == comunidad_id]
    ids = [c.id for c in elegidas] or [0]
    meses = _meses(hoy)
    primero = meses[0]
    nombres = {c.id: c.nombre for c in elegidas}

    unidades_por = defaultdict(set)
    for uid, cid in session.execute(select(ComunidadUnidad.id, ComunidadUnidad.comunidad_id).where(
            ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id.in_(ids), ComunidadUnidad.estado == "activa")):
        unidades_por[cid].add(uid)
    unidades = set().union(*unidades_por.values()) if unidades_por else set()
    total_unidades = len(unidades)

    # 1. Active units per month, and neighbourhood life from the same acts.
    activos = defaultdict(set)
    vida = {m: {"periodo": m, "publicaciones": 0, "recomendaciones": 0, "propuestas": 0, "apoyos": 0} for m in meses}
    dias_ventana = (hoy - date(int(primero[:4]), int(primero[5:]), 1)).days + 1
    for c in elegidas:
        for u, tipo, fecha, _d in _actos(session, tenant_id, c.id, hoy, dias=dias_ventana):
            p = _periodo(fecha)
            if p not in vida or u not in unidades_por[c.id]:
                continue
            if tipo != "pago":
                activos[p].add(u)
            if tipo == "oficio":
                vida[p]["recomendaciones"] += 1
            elif tipo == "propuesta":
                vida[p]["propuestas"] += 1
            elif tipo == "apoyo":
                vida[p]["apoyos"] += 1
    for creado, in session.execute(select(ComunidadPublicacion.created_at).where(
            ComunidadPublicacion.tenant_id == tenant_id, ComunidadPublicacion.comunidad_id.in_(ids),
            ComunidadPublicacion.estado != "oculta")):
        p = _periodo(creado)
        if p in vida:
            vida[p]["publicaciones"] += 1
    serie_activos = [{"periodo": m, "unidades": len(activos[m]), "pct": _pct(len(activos[m]), total_unidades)} for m in meses]

    # 2. Paid on time: nothing left to pay on each period's due date.
    cargos = session.execute(select(ComunidadCargo.unidad_id, ComunidadLiquidacion.id, ComunidadLiquidacion.periodo,
            ComunidadLiquidacion.vencimiento, ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas)
        .join(ComunidadLiquidacion, ComunidadLiquidacion.id == ComunidadCargo.liquidacion_id)
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.comunidad_id.in_(ids))
        .order_by(ComunidadLiquidacion.periodo, ComunidadCargo.id)).all()
    pagos = defaultdict(list)
    for u, fecha, importe in session.execute(select(ComunidadPago.unidad_id, ComunidadPago.fecha, ComunidadPago.importe)
            .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id.in_(ids), ComunidadPago.estado == "registrado")):
        pagos[u].append((fecha, Decimal(importe)))
    acumulado = defaultdict(Decimal)
    termino = {m: [0, 0] for m in meses}  # periodo -> [al día, con cargo]
    for u, _lid, periodo, vence, importe in cargos:
        acumulado[u] += Decimal(importe)
        if periodo == APERTURA or periodo not in termino or vence is None or vence > hoy:
            continue
        pagado = sum((i for f, i in pagos[u] if f <= vence), Decimal(0))
        termino[periodo][1] += 1
        if pagado + _CENTAVO >= acumulado[u]:
            termino[periodo][0] += 1
    serie_termino = [{"periodo": m, "al_dia": a, "unidades": n, "pct": _pct(a, n)} for m, (a, n) in termino.items()]

    # 3. Participation in the latest decision.
    participacion = None
    ultima = session.scalars(select(ComunidadVotacion).where(ComunidadVotacion.tenant_id == tenant_id,
        ComunidadVotacion.comunidad_id.in_(ids)).order_by(ComunidadVotacion.created_at.desc(), ComunidadVotacion.id.desc()).limit(1)).first()
    if ultima is not None:
        base = unidades_por[ultima.comunidad_id]
        votaron = {u for u, in session.execute(select(ComunidadVoto.unidad_id).where(ComunidadVoto.votacion_id == ultima.id))} & base
        participacion = {"pregunta": ultima.pregunta, "comunidad": nombres.get(ultima.comunidad_id), "estado": ultima.estado,
                         "fecha": (_local(ultima.created_at) or hoy).isoformat(), "votaron": len(votaron), "unidades": len(base),
                         "pct": _pct(len(votaron), len(base))}

    # 4. Notices read: the latest six.
    avisos = []
    for a in session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id, ComunidadAviso.comunidad_id.in_(ids),
            ComunidadAviso.estado == "publicado", aviso_a_la_vista()).order_by(ComunidadAviso.publicado_en.desc(), ComunidadAviso.id.desc()).limit(6)):
        base = unidades_por[a.comunidad_id]
        leidas = {u for u, in session.execute(select(ComunidadAvisoLectura.unidad_id).where(
            ComunidadAvisoLectura.tenant_id == tenant_id, ComunidadAvisoLectura.aviso_id == a.id))} & base
        avisos.append({"id": a.id, "titulo": a.titulo, "comunidad": nombres.get(a.comunidad_id),
                       "fecha": (_local(a.publicado_en) or hoy).isoformat(), "leidas": len(leidas), "unidades": len(base),
                       "pct": _pct(len(leidas), len(base))})

    # 5. Claims received and resolved per month, and days to resolve.
    reclamos = {m: {"periodo": m, "recibidos": 0, "resueltos": 0, "dias": []} for m in meses}
    abiertos = 0
    for fecha, estado, ultima_act in session.execute(select(MunicipioTicket.fecha, MunicipioTicket.estado, MunicipioTicket.ultima_actividad)
            .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
            .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id.in_(ids), MunicipioTicket.tenant_id == tenant_id)):
        p = _periodo(fecha)
        if p in reclamos:
            reclamos[p]["recibidos"] += 1
        if str(estado or "").strip().lower() in CERRADOS:
            cierre = _periodo(ultima_act or fecha)
            if cierre in reclamos:
                reclamos[cierre]["resueltos"] += 1
                inicio, fin = _local(fecha), _local(ultima_act or fecha)
                if inicio and fin:
                    reclamos[cierre]["dias"].append(max((fin - inicio).days, 0))
        else:
            abiertos += 1
    serie_reclamos = [{"periodo": m, "recibidos": r["recibidos"], "resueltos": r["resueltos"],
                       "dias_promedio": round(sum(r["dias"]) / len(r["dias"]), 1) if r["dias"] else None} for m, r in reclamos.items()]
    todos_dias = [d for r in reclamos.values() for d in r["dias"]]

    def _delta(serie, clave="pct"):
        actual, anterior = serie[-1].get(clave), serie[-2].get(clave) if len(serie) > 1 else None
        return None if actual is None or anterior is None else actual - anterior

    con_termino = [s for s in serie_termino if s["pct"] is not None]
    lecturas = [a["pct"] for a in avisos if a["pct"] is not None]
    return {
        "meses": meses,
        "comunidades": [{"id": c.id, "nombre": c.nombre, "tipo": c.tipo} for c in todas],
        "comunidad_id": comunidad_id,
        "unidades": total_unidades,
        "activos": serie_activos,
        "pago_a_termino": serie_termino,
        "participacion": participacion,
        "avisos": avisos,
        "reclamos": serie_reclamos,
        "vida": list(vida.values()),
        "resumen": {
            "activos": serie_activos[-1]["unidades"], "activos_pct": serie_activos[-1]["pct"], "activos_delta": _delta(serie_activos),
            "pago_a_termino_pct": con_termino[-1]["pct"] if con_termino else None,
            "pago_a_termino_delta": (con_termino[-1]["pct"] - con_termino[-2]["pct"]) if len(con_termino) > 1 else None,
            "participacion_pct": participacion["pct"] if participacion else None,
            "avisos_pct": round(sum(lecturas) / len(lecturas)) if lecturas else None,
            "reclamos_resueltos": sum(r["resueltos"] for r in serie_reclamos), "reclamos_abiertos": abiertos,
            "dias_promedio": round(sum(todos_dias) / len(todos_dias), 1) if todos_dias else None,
            "vida": sum(v["publicaciones"] + v["recomendaciones"] + v["propuestas"] + v["apoyos"] for v in vida.values()),
        },
    }
