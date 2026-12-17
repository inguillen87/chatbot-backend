"""Portal del vecino, phase 2: participation and points.

Points are never stored: they are worked out from what already happened in the community
(votes cast, notices read, claims made, payments informed), so every point can be traced
back to the act that earned it and nobody can edit a score by hand. Only the last twelve
months count, so a neighbour who comes back is never too far behind.

A unit sees its own points, its level, its badges and how it compares with the rest of its
community as a share ("estás entre el 25 % más participativo"), never anyone else's name.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select

from models_comunidades import (ComunidadAviso, ComunidadAvisoLectura, ComunidadPago, ComunidadReclamo,
                                ComunidadUnidad, ComunidadVotacion, ComunidadVoto)

VENTANA_DIAS = 365
REGLAS = {
    "voto": {"puntos": 20, "texto": "Votaste"},
    "aviso": {"puntos": 3, "texto": "Leíste un aviso"},
    "reclamo": {"puntos": 10, "texto": "Avisaste un problema"},
    "pago": {"puntos": 5, "texto": "Informaste un pago"},
    "oficio": {"puntos": 10, "texto": "Recomendaste un oficio"},
    "propuesta": {"puntos": 15, "texto": "Propusiste una idea"},
    "apoyo": {"puntos": 3, "texto": "Apoyaste una propuesta"},
}
NIVELES = [(0, "Vecino nuevo", "🌱"), (50, "Vecino presente", "🙌"), (150, "Vecino comprometido", "⭐"),
           (300, "Vecino ejemplar", "🏆")]
MEDALLAS = [
    ("primer_voto", "🗳️", "Primer voto", "Votá en una decisión de la comunidad"),
    ("bien_informado", "📣", "Bien informado", "Leé 5 avisos"),
    ("ojo_atento", "🔎", "Ojo atento", "Avisá un problema con el asistente"),
    ("al_dia", "✅", "Al día", "Tené la cuenta sin deuda"),
    ("constante", "🔥", "Constante", "Participá en 3 meses distintos"),
    ("voz_del_edificio", "🎤", "Voz de la comunidad", "Votá en 3 decisiones"),
    ("buen_dato", "🛠️", "Buen dato", "Recomendá un oficio de confianza"),
    ("con_ideas", "💡", "Con ideas", "Proponé una mejora para la comunidad"),
]
_ANULADOS = ("anulado", "anulada")


def _desde(hoy: date, dias: int = VENTANA_DIAS) -> tuple[date, datetime]:
    inicio = hoy - timedelta(days=dias)
    return inicio, datetime.combine(inicio, time.min, tzinfo=timezone.utc)


def _actos(session, tenant_id: int, comunidad_id: int, hoy: date, unidad_id: int | None = None, *, dias: int = VENTANA_DIAS) -> list[tuple]:
    """(unidad_id, tipo, fecha, detalle) for every act that earns points in the window."""
    inicio, desde = _desde(hoy, dias)
    filtro = (lambda col: col == unidad_id) if unidad_id is not None else (lambda col: col.isnot(None))
    actos = []
    for u, creado, pregunta in session.execute(select(ComunidadVoto.unidad_id, ComunidadVoto.created_at, ComunidadVotacion.pregunta)
            .join(ComunidadVotacion, ComunidadVotacion.id == ComunidadVoto.votacion_id)
            .where(ComunidadVoto.tenant_id == tenant_id, ComunidadVotacion.comunidad_id == comunidad_id,
                   filtro(ComunidadVoto.unidad_id), ComunidadVoto.created_at >= desde)):
        actos.append((u, "voto", creado, pregunta))
    for u, leido, titulo in session.execute(select(ComunidadAvisoLectura.unidad_id, ComunidadAvisoLectura.leido_en, ComunidadAviso.titulo)
            .join(ComunidadAviso, ComunidadAviso.id == ComunidadAvisoLectura.aviso_id)
            .where(ComunidadAvisoLectura.tenant_id == tenant_id, ComunidadAviso.comunidad_id == comunidad_id,
                   filtro(ComunidadAvisoLectura.unidad_id), ComunidadAvisoLectura.leido_en >= desde)):
        actos.append((u, "aviso", leido, titulo))
    for u, creado in session.execute(select(ComunidadReclamo.unidad_id, ComunidadReclamo.created_at)
            .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id == comunidad_id,
                   filtro(ComunidadReclamo.unidad_id), ComunidadReclamo.created_at >= desde)):
        actos.append((u, "reclamo", creado, None))
    for u, fecha in session.execute(select(ComunidadPago.unidad_id, ComunidadPago.fecha)
            .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.comunidad_id == comunidad_id,
                   filtro(ComunidadPago.unidad_id), ComunidadPago.fecha >= inicio, ComunidadPago.estado.notin_(_ANULADOS))):
        actos.append((u, "pago", fecha, None))
    from models_comunidades import ComunidadOficio
    for nombre, recs in session.execute(select(ComunidadOficio.nombre, ComunidadOficio.recomendaciones)
                                        .where(ComunidadOficio.tenant_id == tenant_id)):
        for r in recs or []:
            fecha = r.get("fecha") or ""
            if r.get("comunidad_id") == comunidad_id and fecha >= inicio.isoformat() and (unidad_id is None or r.get("unidad_id") == unidad_id):
                actos.append((r.get("unidad_id"), "oficio", date.fromisoformat(fecha), nombre))
    from models_comunidades import ComunidadApoyo, ComunidadPropuesta
    for u, creado, titulo in session.execute(select(ComunidadPropuesta.unidad_id, ComunidadPropuesta.created_at, ComunidadPropuesta.titulo)
            .where(ComunidadPropuesta.tenant_id == tenant_id, ComunidadPropuesta.comunidad_id == comunidad_id,
                   filtro(ComunidadPropuesta.unidad_id), ComunidadPropuesta.created_at >= desde, ComunidadPropuesta.estado != "oculta")):
        actos.append((u, "propuesta", creado, titulo))
    for u, creado, titulo in session.execute(select(ComunidadApoyo.unidad_id, ComunidadApoyo.created_at, ComunidadPropuesta.titulo)
            .join(ComunidadPropuesta, ComunidadPropuesta.id == ComunidadApoyo.propuesta_id)
            .where(ComunidadApoyo.tenant_id == tenant_id, ComunidadPropuesta.comunidad_id == comunidad_id,
                   filtro(ComunidadApoyo.unidad_id), ComunidadApoyo.created_at >= desde)):
        actos.append((u, "apoyo", creado, titulo))
    return actos


def _dia(valor) -> date:
    return valor.date() if isinstance(valor, datetime) else valor


def _nivel(total: int) -> dict:
    actual = [n for n in NIVELES if total >= n[0]][-1]
    siguiente = next((n for n in NIVELES if n[0] > total), None)
    base = {"nombre": actual[1], "emoji": actual[2], "desde": actual[0]}
    if siguiente is None:
        return {**base, "siguiente": None, "faltan": 0, "avance_pct": 100}
    tramo = siguiente[0] - actual[0]
    return {**base, "siguiente": siguiente[1], "faltan": siguiente[0] - total,
            "avance_pct": int(round((total - actual[0]) * 100 / tramo))}


def _medallas(actos: list[tuple], saldo) -> list[dict]:
    cuenta = {tipo: sum(1 for a in actos if a[1] == tipo) for tipo in REGLAS}
    meses = {(_dia(a[2]).year, _dia(a[2]).month) for a in actos if a[1] != "pago"}
    ganadas = {"primer_voto": cuenta["voto"] >= 1, "bien_informado": cuenta["aviso"] >= 5,
               "ojo_atento": cuenta["reclamo"] >= 1, "al_dia": saldo is not None and float(saldo) <= 0,
               "constante": len(meses) >= 3, "voz_del_edificio": cuenta["voto"] >= 3,
               "buen_dato": cuenta["oficio"] >= 1, "con_ideas": cuenta["propuesta"] >= 1}
    return [{"id": i, "emoji": e, "titulo": t, "como": c, "ganada": ganadas[i]} for i, e, t, c in MEDALLAS]


def _comparacion(session, tenant_id: int, comunidad_id: int, unidad_id: int, hoy: date, total: int) -> dict | None:
    unidades = session.scalars(select(ComunidadUnidad.id).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id, ComunidadUnidad.estado == "activa")).all()
    if len(unidades) < 5:
        return None  # too few to compare without pointing at someone
    totales = {u: 0 for u in unidades}
    for u, tipo, _, _ in _actos(session, tenant_id, comunidad_id, hoy):
        if u in totales:
            totales[u] += REGLAS[tipo]["puntos"]
    superados = sum(1 for u, valor in totales.items() if u != unidad_id and valor < total)
    pct_arriba = int(round(100 - superados * 100 / (len(totales) - 1)))
    promedio = round(sum(totales.values()) / len(totales))
    if total == 0:
        caso, texto = "sin_puntos", "Todavía no sumaste puntos: tu primer voto vale 20."
    elif pct_arriba <= 50:
        caso, texto = "arriba", f"Estás entre el {max(pct_arriba, 1)} % más participativo de tu comunidad."
    else:
        caso, texto = "sumando", "Vas sumando: votar y leer los avisos te acerca a los más participativos."
    # «caso» + «pct_arriba» let the portal say it in the neighbour's language.
    return {"texto": texto, "caso": caso, "pct_arriba": max(pct_arriba, 1), "promedio": promedio, "unidades": len(totales)}


def participacion(session, tenant_id: int, comunidad_id: int, unidad_id: int, *, hoy: date, saldo=None) -> dict:
    actos = _actos(session, tenant_id, comunidad_id, hoy, unidad_id)
    total = sum(REGLAS[tipo]["puntos"] for _, tipo, _, _ in actos)
    movimientos = sorted(actos, key=lambda a: _dia(a[2]), reverse=True)[:15]
    from services.comunidades_beneficios import gastados
    canjeados = gastados(session, tenant_id, unidad_id, hoy)
    return {
        "total": total,
        "canjeados": canjeados,
        "disponibles": max(0, total - canjeados),
        "nivel": _nivel(total),
        "medallas": _medallas(actos, saldo),
        "movimientos": [{"fecha": _dia(f).isoformat(), "tipo": tipo, "puntos": REGLAS[tipo]["puntos"],
                         "texto": REGLAS[tipo]["texto"] + (f": {detalle}" if detalle else "")} for _, tipo, f, detalle in movimientos],
        "comparacion": _comparacion(session, tenant_id, comunidad_id, unidad_id, hoy, total),
        "reglas": [{"tipo": k, **v} for k, v in REGLAS.items()],
    }


def tablero(session, tenant_id: int, permitidas, *, hoy: date, dias: int = 90) -> dict:
    """How alive each community is: share of units that took part lately, and what they did."""
    from models_comunidades import Comunidad, ComunidadObra, ComunidadOficio, ComunidadPublicacion
    query = select(Comunidad).where(Comunidad.tenant_id == tenant_id, Comunidad.estado == "activa")
    if permitidas is not None:
        query = query.where(Comunidad.id.in_(permitidas or {-1}))
    filas = []
    for c in session.scalars(query.order_by(Comunidad.nombre)):
        unidades = set(session.scalars(select(ComunidadUnidad.id).where(ComunidadUnidad.tenant_id == tenant_id,
            ComunidadUnidad.comunidad_id == c.id, ComunidadUnidad.estado == "activa")))
        actos = [a for a in _actos(session, tenant_id, c.id, hoy, dias=dias) if a[0] in unidades]
        cuenta = {tipo: sum(1 for a in actos if a[1] == tipo) for tipo in REGLAS}
        activas = {a[0] for a in actos if a[1] != "pago"}
        filas.append({"comunidad_id": c.id, "comunidad": c.nombre, "tipo": c.tipo, "unidades": len(unidades),
                      "participan": len(activas), "participacion_pct": round(len(activas) * 100 / len(unidades)) if unidades else 0,
                      "votos": cuenta["voto"], "avisos_leidos": cuenta["aviso"], "reclamos": cuenta["reclamo"],
                      "recomendaciones": cuenta["oficio"],
                      "obras_en_curso": session.scalar(select(func.count(ComunidadObra.id)).where(ComunidadObra.tenant_id == tenant_id,
                          ComunidadObra.comunidad_id == c.id, ComunidadObra.estado == "en_curso")) or 0,
                      "publicaciones": session.scalar(select(func.count(ComunidadPublicacion.id)).where(
                          ComunidadPublicacion.tenant_id == tenant_id, ComunidadPublicacion.comunidad_id == c.id,
                          ComunidadPublicacion.estado.in_(("publicada", "reservada")), ComunidadPublicacion.vence >= hoy)) or 0})
    total_u = sum(f["unidades"] for f in filas)
    total_p = sum(f["participan"] for f in filas)
    oficios = session.scalar(select(func.count(ComunidadOficio.id)).where(ComunidadOficio.tenant_id == tenant_id,
                                                                         ComunidadOficio.estado == "activo")) or 0
    return {"dias": dias, "comunidades": sorted(filas, key=lambda f: -f["participacion_pct"]),
            "total": {"unidades": total_u, "participan": total_p,
                      "participacion_pct": round(total_p * 100 / total_u) if total_u else 0, "oficios_en_red": oficios}}
