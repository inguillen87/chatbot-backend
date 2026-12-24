"""Novedades de la comunidad: one shareable page with the month at a glance.

The same signed link as «Cuentas claras» (no personal data in it): what was spent and on what,
how collection is going, works with their progress, what is coming, how votes ended, notices,
how many neighbours take part and what the marketplace and the trades network hold. Meant to be
posted in the building's WhatsApp group every month.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from services.comunidades_operacion import aviso_a_la_vista
from models_comunidades import ComunidadAviso, ComunidadOficio, ComunidadPublicacion, ComunidadVotacion
from services.comunidades import hoy_local


def novedades(session, valor) -> dict:
    from services import comunidades_cuentas as cuentas
    from services.comunidades_documentos import eventos
    from services.comunidades_obras import obras
    from services.comunidades_participacion import tablero
    from services.comunidades_vida import _resultado
    comunidad = cuentas._abrir(session, valor)
    t, c, hoy = comunidad.tenant_id, comunidad.id, hoy_local()
    datos = cuentas.vista(session, valor)["cuentas"]
    mes = datos["mes"]
    resumen = None
    if mes:
        rubros = sorted(mes.get("por_rubro") or [], key=lambda r: -float(r.get("importe") or 0))[:4]
        resumen = {"periodo": mes["periodo"], "total": mes["total"], "comparacion": mes.get("comparacion"), "rubros": rubros,
                   "gastos": len(mes["gastos"]), "con_comprobante": mes["con_comprobante"],
                   "mayor": mes["gastos"][0] if mes["gastos"] else None}
    hace = datetime.now(timezone.utc) - timedelta(days=60)
    cerradas = session.scalars(select(ComunidadVotacion).where(ComunidadVotacion.tenant_id == t, ComunidadVotacion.comunidad_id == c,
        ComunidadVotacion.estado == "cerrada", ComunidadVotacion.cerrada_en >= hace).order_by(ComunidadVotacion.cerrada_en.desc()).limit(3)).all()
    votos = [{"pregunta": r["pregunta"], "ganadora": r["ganadora"], "valida": r["resultado_valido"], "participacion_pct": r["participacion_pct"]}
             for r in (_resultado(session, t, v) for v in cerradas)]
    avisos = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == t, ComunidadAviso.comunidad_id == c,
        ComunidadAviso.estado == "publicado", aviso_a_la_vista(), ComunidadAviso.destinatarios == "todos", ComunidadAviso.publicado_en >= datetime.now(timezone.utc) - timedelta(days=31))
        .order_by(ComunidadAviso.publicado_en.desc()).limit(5)).all()
    fila = next((f for f in tablero(session, t, {c}, hoy=hoy)["comunidades"]), None)
    mercado = session.scalar(select(func.count(ComunidadPublicacion.id)).where(ComunidadPublicacion.tenant_id == t,
        ComunidadPublicacion.comunidad_id == c, ComunidadPublicacion.estado.in_(("publicada", "reservada")), ComunidadPublicacion.vence >= hoy)) or 0
    oficios = session.scalar(select(func.count(ComunidadOficio.id)).where(ComunidadOficio.tenant_id == t, ComunidadOficio.estado == "activo")) or 0
    return {"novedades": {
        "comunidad": comunidad.nombre, "tipo": comunidad.tipo, "moneda": comunidad.moneda, "hoy": hoy.isoformat(),
        "gastos": resumen, "cobranza": datos["cobranza"],
        "obras": [{k: o[k] for k in ("titulo", "estado", "estado_texto", "avance", "fin_estimado", "terminada_en")}
                  for o in obras(session, t, c, limite=6) if o["estado"] != "suspendida"][:4],
        "agenda": [{k: e[k] for k in ("titulo", "emoji", "fecha", "hora", "lugar", "tipo_texto")} for e in eventos(session, t, c, limite=5)],
        "votaciones": votos,
        "avisos": [{"titulo": a.titulo, "fecha": a.publicado_en.date().isoformat() if a.publicado_en else None} for a in avisos],
        "participacion_pct": fila["participacion_pct"] if fila else 0,
        "mercado": mercado, "oficios": oficios}}
