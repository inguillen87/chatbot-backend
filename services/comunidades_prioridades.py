"""Prioridades de hoy: the administration's to-do list, worked out from what is in the system.

Nothing is typed by hand: overdue duties, debts, claims waiting, invoices to approve, sign-ups,
reported posts, works without news, events about to happen and communities that barely take
part. Each item says why it matters and opens the right place in one tap.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from sqlalchemy import func, select

from models_comunidades import Comunidad, ComunidadEvento, ComunidadObra, ComunidadOficio, ComunidadPublicacion
from services.comunidades import hoy_local


def prioridades(session, tenant_id: int, permitidas=None, *, limite: int = 8) -> dict:
    from services.comunidades_analitica import analitica
    from services.comunidades_vencimientos import tablero as vencimientos
    from services.comunidades_vecino import dinero
    hoy = hoy_local()
    comunidades = {c.id: c for c in session.scalars(select(Comunidad).where(Comunidad.tenant_id == tenant_id, Comunidad.estado == "activa"))
                   if permitidas is None or c.id in permitidas}
    ids = list(comunidades) or [-1]
    items: list[dict] = []

    def sumar(peso, emoji, titulo, detalle, comunidad_id=None, area="resumen", color="sky"):
        items.append({"peso": peso, "emoji": emoji, "titulo": titulo, "detalle": detalle, "comunidad_id": comunidad_id,
                      "comunidad": comunidades[comunidad_id].nombre if comunidad_id in comunidades else None, "area": area, "color": color})

    for v in vencimientos(session, tenant_id, permitidas, hoy=hoy)["vencimientos"]:
        if v["semaforo"] == "vencido":
            sumar(100 + min(-v["dias"], 60), v["emoji"], f"{v['titulo']}: vencido", f"Hace {-v['dias']} días. Marcalo hecho cuando esté.", v["comunidad_id"], "resumen", "rose")
        elif v["dias"] <= 7:
            sumar(70 - v["dias"], v["emoji"], f"{v['titulo']}: vence pronto", f"En {v['dias']} días. Coordiná con el proveedor.", v["comunidad_id"], "resumen", "amber")

    datos = analitica(session, tenant_id, permitidas, hoy=hoy)["analitica"]
    for d in datos.get("deudores", [])[:3]:
        if (d.get("dias") or 0) >= 60:
            sumar(60 + min(d["dias"] // 10, 30), "💸", f"{d.get('unidad')}: deuda de {d['dias']} días",
                  f"{d.get('titular') or 'Sin titular'} debe {dinero(d.get('vencido'), d.get('moneda') or 'ARS')}. Proponele un plan de pagos.", d.get("comunidad_id"), "cobranza", "rose")
    espera = {e["tramo"]: e["cantidad"] for e in datos.get("reclamos", {}).get("espera", [])}
    viejos = espera.get("4 a 7 días", 0) + espera.get("Más de 7 días", 0)
    if viejos:
        sumar(55 + min(viejos, 20), "🛠️", f"{viejos} reclamos esperando hace días", "Respondé o cerrá los más viejos.", None, "atencion", "amber")
    pend = datos.get("pendientes", {})
    if pend.get("facturas_para_aprobar"):
        sumar(50, "🧾", f"{pend['facturas_para_aprobar']} facturas para aprobar", "Revisalas para que entren en las expensas.", None, "facturas", "violet")
    if pend.get("altas"):
        sumar(48, "🙋", f"{pend['altas']} vecinos pidieron el alta", "Aprobalos para que usen el chat y el portal.", None, "vecinos", "emerald")
    if pend.get("gastos_sin_comprobante"):
        sumar(35, "📎", f"{pend['gastos_sin_comprobante']} gastos sin comprobante", "Adjuntalos: es lo que más confianza genera.", None, "expensas", "amber")

    revisar = session.scalar(select(func.count(ComunidadPublicacion.id)).where(ComunidadPublicacion.tenant_id == tenant_id,
        ComunidadPublicacion.comunidad_id.in_(ids), ComunidadPublicacion.estado == "en_revision")) or 0
    if permitidas is None:
        revisar += session.scalar(select(func.count(ComunidadOficio.id)).where(ComunidadOficio.tenant_id == tenant_id,
                                                                             ComunidadOficio.estado == "en_revision")) or 0
    if revisar:
        sumar(65, "🚩", f"{revisar} publicaciones denunciadas", "Los vecinos las reportaron: quitalas o restauralas.", None, "vida", "rose")

    hace_dos_semanas = datetime.now(timezone.utc) - timedelta(days=14)
    for obra in session.scalars(select(ComunidadObra).where(ComunidadObra.tenant_id == tenant_id, ComunidadObra.comunidad_id.in_(ids),
                                                            ComunidadObra.estado == "en_curso", ComunidadObra.updated_at < hace_dos_semanas).limit(3)):
        sumar(40, "🏗️", f"{obra.titulo}: sin novedades", "Hace más de dos semanas. Contá cómo va con una foto.", obra.comunidad_id, "vida", "amber")

    pronto = datetime.combine(hoy + timedelta(days=2), time.max, tzinfo=timezone.utc)
    for evento in session.scalars(select(ComunidadEvento).where(ComunidadEvento.tenant_id == tenant_id, ComunidadEvento.comunidad_id.in_(ids),
                                                                ComunidadEvento.estado == "vigente", ComunidadEvento.inicio >= datetime.now(timezone.utc),
                                                                ComunidadEvento.inicio <= pronto).limit(3)):
        sumar(45, "📅", f"{evento.titulo}: en menos de 48 h", "Recordáselo a los vecinos con un aviso.", evento.comunidad_id, "atencion", "sky")

    items.sort(key=lambda x: -x["peso"])
    return {"prioridades": items[:limite], "total": len(items), "hoy": hoy.isoformat()}
