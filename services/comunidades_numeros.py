"""One WhatsApp number per community.

An administration that runs hundreds of buildings cannot share one number: each building, gated
community or club gets its own line, its neighbours register by writing to it, and the panel
shows which number belongs to which community. A number with no community assigned keeps
answering for the whole organization, as before.

The link lives in the number's own record (`ProviderSender.metadata_json`): no new table.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from models_comunidades import Comunidad, ComunidadPersona
from services.comunidades import ComunidadError

CLAVE = "comunidad_id"


def _senders(session, tenant_id: int):
    from models import ProviderSender
    return session.scalars(select(ProviderSender).where(ProviderSender.tenant_id == tenant_id,
        ProviderSender.channel == "whatsapp").order_by(ProviderSender.id)).all()


def _asignada(sender) -> int | None:
    value = sender.metadata_json.get(CLAVE) if isinstance(sender.metadata_json, dict) else None
    return value if type(value) is int else None


def comunidad_del_numero(session, tenant_id: int, sender_id) -> int | None:
    """The community this number answers for, or None when it answers for the whole organization."""
    from models import ProviderSender
    try:
        sender = session.get(ProviderSender, int(sender_id))
    except (TypeError, ValueError):
        return None
    if sender is None or sender.tenant_id != tenant_id or sender.channel != "whatsapp":
        return None
    comunidad_id = _asignada(sender)
    if comunidad_id is None:
        return None
    # A community that was archived or belongs elsewhere never narrows the conversation.
    comunidad = session.get(Comunidad, comunidad_id)
    return comunidad_id if comunidad is not None and comunidad.tenant_id == tenant_id and comunidad.estado == "activa" else None


def numeros(session, tenant_id: int, *, permitidas=None) -> dict:
    """What the panel shows: every number with its community and how many neighbours can write to it,
    and the communities that still have no number of their own."""
    comunidades = {c.id: c for c in session.scalars(select(Comunidad).where(Comunidad.tenant_id == tenant_id,
        Comunidad.estado == "activa").order_by(Comunidad.nombre))}
    if permitidas is not None:
        comunidades = {cid: c for cid, c in comunidades.items() if cid in permitidas}
    con_telefono = dict(session.execute(select(ComunidadPersona.comunidad_id, func.count(ComunidadPersona.id)).where(
        ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.estado == "activa",
        ComunidadPersona.telefono.isnot(None)).group_by(ComunidadPersona.comunidad_id)).all())
    filas, usadas = [], set()
    for sender in _senders(session, tenant_id):
        comunidad_id = _asignada(sender)
        comunidad = comunidades.get(comunidad_id) if comunidad_id is not None else None
        if comunidad_id is not None and comunidad is None and permitidas is not None:
            continue  # a number of a community this person does not manage
        if comunidad is not None:
            usadas.add(comunidad.id)
        filas.append({"id": sender.id, "telefono": sender.phone_number, "nombre": sender.display_name,
                      "estado": sender.status, "calidad": sender.quality_rating,
                      "conectado": bool(str(sender.phone_number_id or "").strip() and str(sender.waba_id or "").strip()),
                      "comunidad_id": comunidad.id if comunidad else None, "comunidad": comunidad.nombre if comunidad else None,
                      "tipo": comunidad.tipo if comunidad else None,
                      "vecinos": int(con_telefono.get(comunidad.id, 0)) if comunidad else None})
    sin_numero = [{"id": c.id, "nombre": c.nombre, "tipo": c.tipo, "vecinos": int(con_telefono.get(c.id, 0))}
                  for c in comunidades.values() if c.id not in usadas]
    return {"numeros": filas, "sin_numero": sin_numero,
            "resumen": {"numeros": len(filas), "con_comunidad": sum(1 for f in filas if f["comunidad_id"]),
                        "comunidades": len(comunidades), "sin_numero": len(sin_numero)}}


def asignar(session, tenant_id: int, sender_id: int, data) -> dict:
    """Ties a number to one community (or frees it with `comunidad_id: null`). One number, one community."""
    from models import ProviderSender
    if not isinstance(data, dict) or set(data) - {CLAVE} or CLAVE not in data:
        raise ComunidadError("numero_campo_invalido")
    comunidad_id = data[CLAVE]
    if comunidad_id is not None and type(comunidad_id) is not int:
        raise ComunidadError("numero_campo_invalido")
    sender = session.get(ProviderSender, sender_id)
    if sender is None or sender.tenant_id != tenant_id or sender.channel != "whatsapp":
        raise ComunidadError("numero_no_encontrado", 404)
    if comunidad_id is not None:
        comunidad = session.get(Comunidad, comunidad_id)
        if comunidad is None or comunidad.tenant_id != tenant_id or comunidad.estado != "activa":
            raise ComunidadError("comunidad_no_encontrada", 404)
        for otro in _senders(session, tenant_id):
            if otro.id != sender.id and _asignada(otro) == comunidad_id:
                raise ComunidadError("comunidad_ya_tiene_numero", 409)
    meta = dict(sender.metadata_json) if isinstance(sender.metadata_json, dict) else {}
    if comunidad_id is None:
        meta.pop(CLAVE, None)
    else:
        meta[CLAVE] = comunidad_id
    sender.metadata_json = meta
    flag_modified(sender, "metadata_json")
    session.flush()
    return {"numero": next(f for f in numeros(session, tenant_id)["numeros"] if f["id"] == sender.id)}


def numero_de_comunidad(session, tenant_id: int, comunidad_id: int) -> str | None:
    """The community's own WhatsApp line, as the neighbour dials it; None while it has none of its own."""
    for sender in _senders(session, tenant_id):
        if _asignada(sender) == comunidad_id and str(sender.phone_number or "").strip() and str(sender.phone_number_id or "").strip():
            return sender.phone_number
    return None
