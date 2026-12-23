"""Life in common: booking shared spaces and votes weighted by coefficient. Scoped by ``tenant_id``."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from models_comunidades import (ComunidadEspacio, ComunidadReserva, ComunidadUnidad, ComunidadVotacion,
                                ComunidadVoto)
from services.comunidades import ComunidadError, _comunidad, _text, hoy_local

TURNOS = {"manana": "Mañana", "tarde": "Tarde", "noche": "Noche"}
MAX_ANTICIPACION = 90


def _unidad(session, tenant_id, comunidad_id, *, unidad_id=None, codigo=None):
    query = select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
                                          ComunidadUnidad.comunidad_id == comunidad_id)
    if type(unidad_id) is int:
        row = session.scalar(query.where(ComunidadUnidad.id == unidad_id))
    elif isinstance(codigo, str) and codigo.strip():
        row = session.scalar(query.where(func.lower(ComunidadUnidad.codigo) == " ".join(codigo.split()).lower()))
    else:
        row = None
    if row is None:
        raise ComunidadError("unidad_no_encontrada", 404)
    return row


def crear_espacio(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"nombre"}:
        raise ComunidadError("espacio_campo_invalido")
    try:
        nombre = _text(data.get("nombre"), 120, required=True)
    except ComunidadError:
        raise ComunidadError("espacio_campo_invalido") from None
    if session.scalar(select(ComunidadEspacio.id).where(ComunidadEspacio.tenant_id == tenant_id,
            ComunidadEspacio.comunidad_id == comunidad.id, ComunidadEspacio.estado == "activo",
            func.lower(ComunidadEspacio.nombre) == nombre.lower())) is not None:
        raise ComunidadError("espacio_repetido", 409)
    row = ComunidadEspacio(tenant_id=tenant_id, comunidad_id=comunidad.id, nombre=nombre)
    session.add(row)
    session.flush()
    return {"espacio": {"id": row.id, "nombre": row.nombre}}


def espacios(session, tenant_id: int, comunidad_id: int) -> list[dict]:
    rows = session.scalars(select(ComunidadEspacio).where(ComunidadEspacio.tenant_id == tenant_id,
        ComunidadEspacio.comunidad_id == comunidad_id, ComunidadEspacio.estado == "activo").order_by(ComunidadEspacio.nombre))
    return [{"id": row.id, "nombre": row.nombre} for row in rows]


def reservar(session, tenant_id: int, comunidad_id: int, data: dict, *, origen="panel", hoy: date | None = None) -> dict:
    """Book one slot. Two requests for the same slot: the first one gets it, the other is told it is taken."""
    _comunidad(session, tenant_id, comunidad_id)
    hoy = hoy or hoy_local()
    if not isinstance(data, dict) or set(data) - {"espacio_id", "unidad", "unidad_id", "fecha", "turno"}:
        raise ComunidadError("reserva_campo_invalido")
    espacio = session.scalar(select(ComunidadEspacio).where(ComunidadEspacio.id == data.get("espacio_id"),
        ComunidadEspacio.tenant_id == tenant_id, ComunidadEspacio.comunidad_id == comunidad_id,
        ComunidadEspacio.estado == "activo")) if type(data.get("espacio_id")) is int else None
    if espacio is None:
        raise ComunidadError("espacio_no_encontrado", 404)
    unidad = _unidad(session, tenant_id, comunidad_id, unidad_id=data.get("unidad_id"), codigo=data.get("unidad"))
    try:
        fecha = date.fromisoformat(data.get("fecha")) if isinstance(data.get("fecha"), str) else None
    except ValueError:
        fecha = None
    turno = data.get("turno")
    if fecha is None or turno not in TURNOS or fecha < hoy or fecha > hoy + timedelta(days=MAX_ANTICIPACION):
        raise ComunidadError("reserva_fecha_invalida")
    row = ComunidadReserva(tenant_id=tenant_id, comunidad_id=comunidad_id, espacio_id=espacio.id, unidad_id=unidad.id,
                           fecha=fecha, turno=turno, clave=f"{espacio.id}:{fecha.isoformat()}:{turno}", origen=origen)
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        raise ComunidadError("reserva_turno_ocupado", 409) from None
    return {"reserva": _reserva(row, espacio.nombre, unidad.codigo)}


def cancelar_reserva(session, tenant_id: int, comunidad_id: int, reserva_id: int, *, unidad_id=None) -> dict:
    query = select(ComunidadReserva).where(ComunidadReserva.id == reserva_id, ComunidadReserva.tenant_id == tenant_id,
                                           ComunidadReserva.comunidad_id == comunidad_id)
    if unidad_id is not None:  # a neighbour may only cancel their own
        query = query.where(ComunidadReserva.unidad_id == unidad_id)
    row = session.scalar(query.with_for_update())
    if row is None:
        raise ComunidadError("reserva_no_encontrada", 404)
    row.estado, row.clave = "cancelada", None
    session.flush()
    return {"reserva": _reserva(row, None, None)}


def reservas(session, tenant_id: int, comunidad_id: int, *, desde: date | None = None, unidad_id=None) -> list[dict]:
    query = (select(ComunidadReserva, ComunidadEspacio.nombre, ComunidadUnidad.codigo)
        .join(ComunidadEspacio, ComunidadEspacio.id == ComunidadReserva.espacio_id)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadReserva.unidad_id)
        .where(ComunidadReserva.tenant_id == tenant_id, ComunidadReserva.comunidad_id == comunidad_id,
               ComunidadReserva.estado == "confirmada", ComunidadReserva.fecha >= (desde or hoy_local())))
    if unidad_id is not None:
        query = query.where(ComunidadReserva.unidad_id == unidad_id)
    return [_reserva(r, espacio, codigo) for r, espacio, codigo in
            session.execute(query.order_by(ComunidadReserva.fecha, ComunidadReserva.turno).limit(100)).all()]


def _reserva(row, espacio, codigo) -> dict:
    return {"id": row.id, "espacio_id": row.espacio_id, "espacio": espacio, "unidad": codigo,
            "fecha": row.fecha.isoformat(), "turno": row.turno, "turno_texto": TURNOS[row.turno], "estado": row.estado}


MAYORIAS = {"simple": "Mayoría simple", "dos_tercios": "Dos tercios de quienes votaron"}


def abrir_votacion(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"pregunta", "opciones", "quorum_pct", "mayoria", "cierra_el"}:
        raise ComunidadError("votacion_campo_invalido")
    cierra_el = None
    if data.get("cierra_el") not in (None, ""):
        try:
            cierra_el = date.fromisoformat(data["cierra_el"])
        except (TypeError, ValueError):
            raise ComunidadError("votacion_campo_invalido") from None
        if not hoy_local() <= cierra_el <= hoy_local() + timedelta(days=90):
            raise ComunidadError("votacion_cierre_invalido")
    quorum = data.get("quorum_pct")
    if quorum in (None, ""):
        quorum = None
    else:
        try:
            quorum = Decimal(str(quorum).replace(",", ".").strip())
        except Exception:
            raise ComunidadError("votacion_campo_invalido") from None
        if isinstance(data.get("quorum_pct"), bool) or not quorum.is_finite() or not 0 < quorum <= 100:
            raise ComunidadError("votacion_campo_invalido")
        quorum = quorum.quantize(Decimal("0.01"))
    mayoria = data.get("mayoria") or "simple"
    if mayoria not in MAYORIAS:
        raise ComunidadError("votacion_campo_invalido")
    opciones = data.get("opciones", ["A favor", "En contra", "Me abstengo"])
    try:
        pregunta = _text(data.get("pregunta"), 300, required=True)
        # WhatsApp shows at most three reply buttons of 20 characters: a vote must fit in one message.
        if not isinstance(opciones, list) or not 2 <= len(opciones) <= 3:
            raise ComunidadError("votacion_campo_invalido")
        opciones = [_text(item, 20, required=True) for item in opciones]
    except ComunidadError:
        raise ComunidadError("votacion_campo_invalido") from None
    if len({item.lower() for item in opciones}) != len(opciones):
        raise ComunidadError("votacion_campo_invalido")
    row = ComunidadVotacion(tenant_id=tenant_id, comunidad_id=comunidad.id, pregunta=pregunta, opciones=opciones,
                            quorum_pct=quorum, mayoria=mayoria, cierra_el=cierra_el)
    session.add(row)
    session.flush()
    return {"votacion": _resultado(session, tenant_id, row)}


def _votacion(session, tenant_id, comunidad_id, votacion_id, *, bloquear=False):
    query = select(ComunidadVotacion).where(ComunidadVotacion.id == votacion_id, ComunidadVotacion.tenant_id == tenant_id,
                                            ComunidadVotacion.comunidad_id == comunidad_id)
    row = session.scalar(query.with_for_update() if bloquear else query)
    if row is None:
        raise ComunidadError("votacion_no_encontrada", 404)
    return row


def votar(session, tenant_id: int, comunidad_id: int, votacion_id: int, data: dict, *, origen="panel") -> dict:
    """One vote per unit; voting again while the vote is open replaces the unit's earlier choice."""
    votacion = _votacion(session, tenant_id, comunidad_id, votacion_id, bloquear=True)
    if votacion.estado != "abierta" or (votacion.cierra_el is not None and hoy_local() > votacion.cierra_el):
        raise ComunidadError("votacion_cerrada", 409)
    if not isinstance(data, dict) or set(data) - {"unidad", "unidad_id", "opcion"}:
        raise ComunidadError("votacion_campo_invalido")
    opcion = data.get("opcion")
    if type(opcion) is not int or not 0 <= opcion < len(votacion.opciones):
        raise ComunidadError("votacion_opcion_invalida")
    unidad = _unidad(session, tenant_id, comunidad_id, unidad_id=data.get("unidad_id"), codigo=data.get("unidad"))
    voto = session.scalar(select(ComunidadVoto).where(ComunidadVoto.votacion_id == votacion.id,
                                                      ComunidadVoto.unidad_id == unidad.id))
    if voto is None:
        voto = ComunidadVoto(tenant_id=tenant_id, votacion_id=votacion.id, unidad_id=unidad.id)
        session.add(voto)
    voto.opcion, voto.origen, voto.coeficiente = opcion, origen, unidad.coeficiente or Decimal(0)
    session.flush()
    return {"votacion": _resultado(session, tenant_id, votacion)}


def cerrar_votacion(session, tenant_id: int, comunidad_id: int, votacion_id: int) -> dict:
    votacion = _votacion(session, tenant_id, comunidad_id, votacion_id, bloquear=True)
    if votacion.estado == "abierta":
        votacion.estado, votacion.cerrada_en = "cerrada", datetime.now(timezone.utc)
        session.flush()
    return {"votacion": _resultado(session, tenant_id, votacion)}


def votaciones(session, tenant_id: int, comunidad_id: int, *, solo_abiertas=False) -> list[dict]:
    query = select(ComunidadVotacion).where(ComunidadVotacion.tenant_id == tenant_id,
                                            ComunidadVotacion.comunidad_id == comunidad_id)
    if solo_abiertas:
        query = query.where(ComunidadVotacion.estado == "abierta")
    return [_resultado(session, tenant_id, row) for row in session.scalars(query.order_by(ComunidadVotacion.id.desc()).limit(20))]


def _resultado(session, tenant_id, votacion) -> dict:
    filas = session.execute(select(ComunidadVoto.opcion, func.count(ComunidadVoto.id),
        func.coalesce(func.sum(ComunidadVoto.coeficiente), 0)).where(ComunidadVoto.votacion_id == votacion.id,
        ComunidadVoto.tenant_id == tenant_id).group_by(ComunidadVoto.opcion)).all()
    por_opcion = {opcion: (int(cantidad), Decimal(str(peso))) for opcion, cantidad, peso in filas}
    unidades = session.scalar(select(func.count(ComunidadUnidad.id)).where(ComunidadUnidad.tenant_id == tenant_id,
                                                                           ComunidadUnidad.comunidad_id == votacion.comunidad_id)) or 0
    votaron = sum(cantidad for cantidad, _ in por_opcion.values())
    peso_total = sum((peso for _, peso in por_opcion.values()), Decimal(0))
    quorum = None if votacion.quorum_pct is None else Decimal(str(votacion.quorum_pct))
    quorum_alcanzado = quorum is None or peso_total >= quorum
    mayoria = votacion.mayoria or "simple"
    ganadora, aprobada = None, None
    if por_opcion and peso_total > 0:
        ordenadas = sorted(por_opcion.items(), key=lambda item: -item[1][1])
        primera = ordenadas[0]
        empate = len(ordenadas) > 1 and ordenadas[1][1][1] == primera[1][1]
        necesaria = peso_total * 2 / 3 if mayoria == "dos_tercios" else Decimal(0)
        if not empate and primera[1][1] >= necesaria:
            ganadora = votacion.opciones[primera[0]] if 0 <= primera[0] < len(votacion.opciones) else None
        aprobada = bool(ganadora) and quorum_alcanzado
    return {"id": votacion.id, "pregunta": votacion.pregunta, "estado": votacion.estado,
            "cierra_el": votacion.cierra_el.isoformat() if votacion.cierra_el else None,
            "plazo_vencido": bool(votacion.estado == "abierta" and votacion.cierra_el and hoy_local() > votacion.cierra_el),
            "quorum_pct": None if quorum is None else str(quorum), "quorum_alcanzado": quorum_alcanzado,
            "mayoria": mayoria, "mayoria_texto": MAYORIAS.get(mayoria, mayoria),
            "ganadora": ganadora, "resultado_valido": aprobada,
            "opciones": [{"indice": i, "texto": texto, "unidades": por_opcion.get(i, (0, 0))[0],
                          "coeficiente": str(Decimal(por_opcion.get(i, (0, Decimal(0)))[1]).quantize(Decimal("0.01")))}
                         for i, texto in enumerate(votacion.opciones)],
            "unidades_que_votaron": votaron, "unidades_total": int(unidades),
            # Share of the building that took part, by coefficient: what a quorum is measured against.
            "participacion_pct": str(peso_total.quantize(Decimal("0.01")))}


def acta(session, tenant_id: int, comunidad_id: int, votacion_id: int) -> dict:
    """The record of a vote, ready to print and sign: question, rules, result and each unit's vote."""
    from models import TenantProfile
    from models_comunidades import ComunidadVoto
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    votacion = _votacion(session, tenant_id, comunidad_id, votacion_id)
    votos = session.execute(select(ComunidadVoto, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadVoto.unidad_id)
        .where(ComunidadVoto.votacion_id == votacion.id, ComunidadVoto.tenant_id == tenant_id)
        .order_by(ComunidadUnidad.codigo)).all()
    tenant = session.get(TenantProfile, tenant_id)
    return {"acta": {
        "administracion": getattr(tenant, "nombre", None), "comunidad": comunidad.nombre,
        "direccion": ", ".join(part for part in (comunidad.direccion, comunidad.localidad) if part) or None,
        "abierta_en": votacion.created_at.isoformat() if votacion.created_at else None,
        "cerrada_en": votacion.cerrada_en.isoformat() if votacion.cerrada_en else None,
        **_resultado(session, tenant_id, votacion),
        "votos": [{"unidad": codigo, "opcion": votacion.opciones[voto.opcion] if 0 <= voto.opcion < len(votacion.opciones) else None,
                   "coeficiente": str(Decimal(voto.coeficiente or 0).quantize(Decimal("0.01"))),
                   "canal": "Chat" if voto.origen == "canal" else "Panel"} for voto, codigo in votos]}}


MAX_VISITA_DIAS = 30
ESTADOS_VISITA = {"autorizada": "Autorizada", "ingreso": "Ingresó", "cancelada": "Cancelada"}


def autorizar_visita(session, tenant_id: int, comunidad_id: int, data: dict, *, origen="panel", hoy: date | None = None) -> dict:
    """A unit lets someone in on a given day. The entrance sees it in the day's list."""
    from models_comunidades import ComunidadVisita
    hoy = hoy or hoy_local()
    if not isinstance(data, dict) or set(data) - {"unidad", "unidad_id", "nombre", "fecha", "nota"}:
        raise ComunidadError("visita_campo_invalido")
    try:
        nombre = _text(data.get("nombre"), 120, required=True)
        nota = _text(data.get("nota"), 200) if data.get("nota") not in (None, "") else None
        fecha = date.fromisoformat(str(data.get("fecha") or hoy.isoformat()))
    except (ComunidadError, ValueError):
        raise ComunidadError("visita_campo_invalido") from None
    if fecha < hoy or fecha > hoy + timedelta(days=MAX_VISITA_DIAS):
        raise ComunidadError("visita_fecha_invalida")
    unidad = _unidad(session, tenant_id, comunidad_id, unidad_id=data.get("unidad_id"), codigo=data.get("unidad"))
    row = ComunidadVisita(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id, nombre=nombre,
                          fecha=fecha, nota=nota, origen=origen if origen in ("canal", "portal") else "panel")
    session.add(row)
    session.flush()
    return {"visita": _visita(row, unidad.codigo)}


def visitas(session, tenant_id: int, comunidad_id: int, *, fecha: date | None = None) -> list[dict]:
    from models_comunidades import ComunidadVisita
    _comunidad(session, tenant_id, comunidad_id)
    fecha = fecha or hoy_local()
    rows = session.execute(select(ComunidadVisita, ComunidadUnidad.codigo)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadVisita.unidad_id)
        .where(ComunidadVisita.tenant_id == tenant_id, ComunidadVisita.comunidad_id == comunidad_id,
               ComunidadVisita.fecha == fecha)
        .order_by(ComunidadVisita.estado != "autorizada", ComunidadUnidad.codigo, ComunidadVisita.id)).all()
    return [_visita(row, codigo) for row, codigo in rows]


def _cambiar_visita(session, tenant_id, comunidad_id, visita_id, estado):
    from models_comunidades import ComunidadVisita
    row = session.scalar(select(ComunidadVisita).where(ComunidadVisita.id == visita_id,
        ComunidadVisita.tenant_id == tenant_id, ComunidadVisita.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("visita_no_encontrada", 404)
    if row.estado != "autorizada":
        raise ComunidadError("visita_ya_cerrada", 409)
    row.estado = estado
    if estado == "ingreso":
        row.ingreso_en = datetime.now(timezone.utc)
    session.flush()
    codigo = session.scalar(select(ComunidadUnidad.codigo).where(ComunidadUnidad.id == row.unidad_id))
    return {"visita": _visita(row, codigo)}


def marcar_ingreso(session, tenant_id: int, comunidad_id: int, visita_id: int) -> dict:
    return _cambiar_visita(session, tenant_id, comunidad_id, visita_id, "ingreso")


def cancelar_visita(session, tenant_id: int, comunidad_id: int, visita_id: int) -> dict:
    return _cambiar_visita(session, tenant_id, comunidad_id, visita_id, "cancelada")


def codigo_visita(visita_id: int) -> str:
    """The six-digit pass the neighbour shares with their visitor; the entrance types it to let them in."""
    import hashlib
    import hmac
    from flask import current_app, has_app_context
    secreto = str((current_app.config.get("SECRET_KEY") if has_app_context() else None) or "chatboc")
    digest = hmac.new(secreto.encode(), f"visita:{int(visita_id)}".encode(), hashlib.sha256).hexdigest()
    return f"{int(digest[:10], 16) % 1000000:06d}"


def ingreso_por_codigo(session, tenant_id: int, comunidad_id: int, codigo, *, hoy: date | None = None) -> dict:
    """The entrance types the visitor's pass: today's authorised visit with that code comes in."""
    from models_comunidades import ComunidadVisita
    hoy = hoy or hoy_local()
    codigo = "".join(ch for ch in str(codigo or "") if ch.isdigit())
    if len(codigo) != 6:
        raise ComunidadError("visita_codigo_invalido")
    _comunidad(session, tenant_id, comunidad_id)
    ids = session.scalars(select(ComunidadVisita.id).where(ComunidadVisita.tenant_id == tenant_id,
        ComunidadVisita.comunidad_id == comunidad_id, ComunidadVisita.fecha == hoy,
        ComunidadVisita.estado == "autorizada")).all()
    visita_id = next((i for i in ids if codigo_visita(i) == codigo), None)
    if visita_id is None:
        raise ComunidadError("visita_codigo_no_encontrado", 404)
    return marcar_ingreso(session, tenant_id, comunidad_id, visita_id)


def visitas_de_unidad(session, tenant_id: int, unidad_id: int, *, hoy: date | None = None) -> list[dict]:
    """A unit's coming visits (and today's, even once they came in), each with its pass."""
    from models_comunidades import ComunidadVisita
    hoy = hoy or hoy_local()
    rows = session.scalars(select(ComunidadVisita).where(ComunidadVisita.tenant_id == tenant_id,
        ComunidadVisita.unidad_id == unidad_id, ComunidadVisita.fecha >= hoy,
        ComunidadVisita.estado.in_(("autorizada", "ingreso")))
        .order_by(ComunidadVisita.fecha, ComunidadVisita.id).limit(20)).all()
    return [dict(_visita(row, None), codigo=codigo_visita(row.id)) for row in rows]


def _visita(row, codigo) -> dict:
    return {"id": row.id, "unidad": codigo, "nombre": row.nombre, "fecha": row.fecha.isoformat(), "nota": row.nota,
            "estado": row.estado, "estado_texto": ESTADOS_VISITA.get(row.estado, row.estado),
            "origen": row.origen, "ingreso_en": row.ingreso_en.isoformat() if row.ingreso_en else None}
