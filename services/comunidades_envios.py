"""Avisos automáticos: when something happens in a community, the matching WhatsApp template
is queued for the people it concerns, and goes out from the community's own number.

Nothing is sent from here by surprise. Queuing never breaks the operation that caused it (a
payment is registered even if the notice cannot be queued) and never stores a phone number:
the row points at the person. Sending needs three things the panel shows plainly — the
community has its own number, Meta approved the template, and the notice is under a day old
(an old «llegó tu visita» helps nobody).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from models_comunidades import Comunidad, ComunidadEnvio, ComunidadPersona, ComunidadUnidad

VIGENCIA = timedelta(hours=24)
ESTADOS = ("pendiente", "enviado", "fallido", "vencido")
# What each event sends. «a» says who gets it: the people of one unit, or everybody.
REGLAS = {
    "pago_registrado": {"plantilla": "com_pago_registrado", "a": "unidad"},
    "encomienda_recibida": {"plantilla": "com_encomienda_recibida", "a": "unidad"},
    "visita_ingreso": {"plantilla": "com_visita_ingreso", "a": "unidad"},
    "aviso_publicado": {"plantilla": "com_aviso_administracion", "a": "comunidad"},
    "expensa_emitida": {"plantilla": "com_expensa_emitida", "a": "unidad"},
    # Loaded by the administration on someone's behalf: the person hears about it. What a neighbour
    # does in the chat is answered in the chat and queues nothing.
    "reclamo_recibido": {"plantilla": "com_reclamo_recibido", "a": "unidad"},
    "reclamo_actualizado": {"plantilla": "com_reclamo_actualizado", "a": "unidad"},
    "reclamo_resuelto": {"plantilla": "com_reclamo_resuelto", "a": "unidad"},
    "reserva_confirmada": {"plantilla": "com_reserva_confirmada", "a": "unidad"},
    "sancion_notificada": {"plantilla": "com_sancion_notificada", "a": "unidad"},
    # Only when the vote has a last day (the message says it), and only to who votes: owners.
    "votacion_abierta": {"plantilla": "com_votacion_abierta", "a": "comunidad"},
}
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _pesos(valor) -> str:
    entero, _, decimales = f"{float(valor or 0):,.2f}".partition(".")
    return "$ " + entero.replace(",", ".") + "," + decimales


def _dia(valor) -> str:
    texto = str(valor or "")[:10]
    return f"{texto[8:10]}/{texto[5:7]}" if len(texto) == 10 else texto


def _valores(evento: str, comunidad: Comunidad, datos: dict) -> tuple[list[str], int | None, str] | None:
    """Template values, the unit concerned (if any) and what makes this notice unique."""
    nombre = comunidad.nombre
    if evento == "pago_registrado":
        pago = datos["pago"]
        saldo = datos.get("saldo")
        return ([_pesos(pago["importe"]), pago["unidad"], nombre, _pesos(saldo) if saldo is not None else "al día en el portal"],
                pago.get("unidad_id"), f"pago:{pago['id']}")
    if evento == "encomienda_recibida":
        paquete = datos["encomienda"]
        return [paquete["unidad"], nombre, paquete["descripcion"], "portería"], paquete.get("unidad_id"), f"encomienda:{paquete['id']}"
    if evento == "visita_ingreso":
        visita = datos["visita"]
        return [visita["nombre"], nombre, visita["unidad"]], visita.get("unidad_id"), f"visita:{visita['id']}"
    if evento == "aviso_publicado":
        aviso = datos["aviso"]
        return [nombre, aviso["titulo"], aviso.get("texto") or aviso.get("cuerpo") or ""], None, f"aviso:{aviso['id']}"
    if evento == "votacion_abierta":
        votacion = datos["votacion"]
        if not votacion.get("cierra_el") or votacion.get("estado") != "abierta":
            return None
        return [nombre, votacion["pregunta"], _dia(votacion["cierra_el"])], None, f"votacion:{votacion['id']}"
    if evento == "reclamo_recibido":
        reclamo = datos["reclamo"]
        if not reclamo.get("unidad") or not reclamo.get("asunto") or not reclamo.get("nro_ticket"):
            return None
        return [reclamo["asunto"], str(reclamo["nro_ticket"])], None, f"reclamo:{reclamo['ticket_id']}"
    if evento in ("reclamo_actualizado", "reclamo_resuelto"):
        reclamo = datos["reclamo"]
        numero, clave = str(reclamo["nro_ticket"]), f"reclamo:{reclamo['ticket_id']}:{reclamo['paso']}"
        if evento == "reclamo_resuelto":
            return [numero, reclamo["asunto"]], reclamo["unidad_id"], clave
        return [numero, reclamo["estado"], reclamo["asunto"]], reclamo["unidad_id"], clave
    if evento == "reserva_confirmada":
        reserva = datos["reserva"]
        if not reserva.get("espacio") or not reserva.get("unidad") or reserva.get("estado") not in (None, "confirmada"):
            return None
        from datetime import date
        dia = date.fromisoformat(reserva["fecha"])
        return ([reserva["espacio"], f"{DIAS[dia.weekday()]} {_dia(reserva['fecha'])}", str(reserva.get("turno_texto") or reserva["turno"]).lower(),
                 reserva["unidad"]], None, f"reserva:{reserva['id']}")
    if evento == "sancion_notificada":
        sancion = datos["sancion"]
        if not sancion.get("unidad"):
            return None
        que = "cargo por multa" if sancion.get("tipo") == "multa" else "apercibimiento"
        return [nombre, que, sancion["unidad"], sancion.get("motivo") or "sin detalle"], None, f"sancion:{sancion['id']}"
    return None


MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")


def _por_expensa(session, tenant_id: int, comunidad: Comunidad, datos: dict) -> int:
    """One notice per person with a phone, with their own unit's amount. A period with no due
    date queues nothing: the template says «vence el…» and a date is never made up."""
    liquidacion = datos["liquidacion"]
    periodo, vence = str(liquidacion.get("periodo") or ""), str(liquidacion.get("vencimiento") or "")
    if liquidacion.get("estado") != "emitida" or len(vence) < 10 or len(periodo) != 7 or not periodo[5:].isdigit() \
            or not 1 <= int(periodo[5:]) <= 12:
        return 0
    mes = MESES[int(periodo[5:]) - 1]
    cargos = {cargo["unidad_id"]: cargo for cargo in liquidacion.get("cargos", ())}
    clave = f"expensa:{liquidacion['id']}"
    ya = set(session.scalars(select(ComunidadEnvio.clave).where(ComunidadEnvio.tenant_id == tenant_id,
        ComunidadEnvio.clave.like(clave + ":%"))).all())
    personas = session.scalars(select(ComunidadPersona).where(ComunidadPersona.tenant_id == tenant_id,
        ComunidadPersona.comunidad_id == comunidad.id, ComunidadPersona.estado == "activa",
        ComunidadPersona.telefono.isnot(None), ComunidadPersona.telefono != "",
        ComunidadPersona.unidad_id.in_(list(cargos) or [0])).order_by(ComunidadPersona.id).limit(5000)).all()
    nuevos = 0
    for persona in personas:
        cargo, propia = cargos[persona.unidad_id], f"{clave}:{persona.id}"
        if propia in ya:
            continue
        total = sum(float(cargo.get(parte) or 0) for parte in ("importe", "interes", "multas"))
        nombre = (" ".join(str(persona.nombre or "").split()).split(" ") or [""])[0][:40] or "vecino"
        session.add(ComunidadEnvio(tenant_id=tenant_id, comunidad_id=comunidad.id, persona_id=persona.id,
            plantilla="com_expensa_emitida", clave=propia,
            valores=[nombre, mes, str(cargo["unidad"]), comunidad.nombre, _pesos(total), _dia(vence)]))
        nuevos += 1
    session.flush()
    return nuevos


def por_evento(session, evento: str, tenant_id: int, comunidad_id: int, datos: dict) -> int:
    """Queues the notice an event calls for. Returns how many were queued; never raises."""
    regla = REGLAS.get(evento)
    if regla is None or not isinstance(datos, dict):
        return 0
    if evento == "expensa_emitida":
        try:
            with session.begin_nested():
                comunidad = session.get(Comunidad, comunidad_id)
                if comunidad is None or comunidad.tenant_id != tenant_id:
                    return 0
                return _por_expensa(session, tenant_id, comunidad, datos)
        except Exception:
            return 0
    try:
        with session.begin_nested():
            comunidad = session.get(Comunidad, comunidad_id)
            if comunidad is None or comunidad.tenant_id != tenant_id:
                return 0
            armado = _valores(evento, comunidad, datos)
            if armado is None:
                return 0
            valores, unidad_id, clave = armado
            valores = [" ".join(str(v).split())[:300] or "—" for v in valores]
            personas = select(ComunidadPersona).where(ComunidadPersona.tenant_id == tenant_id,
                ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.estado == "activa",
                ComunidadPersona.telefono.isnot(None), ComunidadPersona.telefono != "")
            if evento in ("aviso_publicado", "votacion_abierta"):
                from services.comunidades_operacion import ROLES_DE
                roles = ROLES_DE["propietarios"] if evento == "votacion_abierta" else ROLES_DE.get((datos.get("aviso") or {}).get("destinatarios"))
                if roles:
                    personas = personas.where(ComunidadPersona.rol.in_(roles))
            if regla["a"] == "unidad":
                if unidad_id is None:
                    unidad_id = session.scalar(select(ComunidadUnidad.id).where(ComunidadUnidad.tenant_id == tenant_id,
                        ComunidadUnidad.comunidad_id == comunidad_id, ComunidadUnidad.codigo == valores_unidad(evento, datos)))
                if unidad_id is None:
                    return 0
                personas = personas.where(ComunidadPersona.unidad_id == unidad_id)
            ya = set(session.scalars(select(ComunidadEnvio.clave).where(ComunidadEnvio.tenant_id == tenant_id,
                ComunidadEnvio.clave.like(clave + ":%"))).all())
            nuevos = 0
            for persona in session.scalars(personas.order_by(ComunidadPersona.id).limit(2000)).all():
                propia = f"{clave}:{persona.id}"
                if propia in ya:
                    continue
                session.add(ComunidadEnvio(tenant_id=tenant_id, comunidad_id=comunidad_id, persona_id=persona.id,
                                           plantilla=regla["plantilla"], valores=valores, clave=propia))
                nuevos += 1
            session.flush()
            return nuevos
    except Exception:
        return 0


def por_reclamo(session, ticket, paso) -> int:
    """The state of a community claim changed in the inbox: the person who made it hears about it.

    Only for claims that belong to a community and carry no phone or email of their own: those already
    get the platform's notice, and nobody should be told twice. ``paso`` makes each change unique."""
    from models_comunidades import ComunidadReclamo
    from services.comunidades_operacion import CERRADOS
    if str(getattr(ticket, "telefono", None) or "").strip() or str(getattr(ticket, "email", None) or "").strip():
        return 0
    fila = session.scalar(select(ComunidadReclamo).where(ComunidadReclamo.ticket_id == ticket.id,
                                                         ComunidadReclamo.tenant_id == ticket.tenant_id))
    if fila is None or fila.unidad_id is None or not ticket.nro_ticket:
        return 0
    estado = str(ticket.estado or "").strip().lower()
    datos = {"reclamo": {"ticket_id": ticket.id, "nro_ticket": ticket.nro_ticket, "asunto": ticket.asunto or "tu reclamo",
                         "estado": estado.replace("_", " ").capitalize(), "unidad_id": fila.unidad_id, "paso": paso}}
    return por_evento(session, "reclamo_resuelto" if estado in CERRADOS else "reclamo_actualizado",
                      fila.tenant_id, fila.comunidad_id, datos)


def despachar_todo(session, app_config, *, post=None, limite: int = 60) -> dict:
    """The waiting notices of every organization that has a number. Each one commits on its own."""
    total = {"organizaciones": 0, "enviados": 0, "fallidos": 0, "en_espera": 0}
    tenants = session.scalars(select(ComunidadEnvio.tenant_id).where(ComunidadEnvio.estado == "pendiente").distinct()).all()
    for tenant_id in tenants[:50]:
        try:
            if not hay_linea(session, tenant_id):
                continue
            hecho = despachar(session, tenant_id, app_config, post=post, limite=limite, espera=5)
            session.commit()
        except Exception:
            session.rollback()
            continue
        total["organizaciones"] += 1
        for clave in ("enviados", "fallidos", "en_espera"):
            total[clave] += hecho[clave]
    return total


def valores_unidad(evento: str, datos: dict) -> str:
    clave = {"pago_registrado": "pago", "encomienda_recibida": "encomienda", "visita_ingreso": "visita",
             "reclamo_recibido": "reclamo", "reserva_confirmada": "reserva", "sancion_notificada": "sancion"}[evento]
    return str(datos[clave].get("unidad") or "")


def _vencer(session, tenant_id: int, ahora: datetime) -> None:
    viejos = session.scalars(select(ComunidadEnvio).where(ComunidadEnvio.tenant_id == tenant_id,
        ComunidadEnvio.estado == "pendiente", ComunidadEnvio.created_at < ahora - VIGENCIA)).all()
    for envio in viejos:
        envio.estado, envio.motivo = "vencido", "paso_un_dia"


def cola(session, tenant_id: int, *, permitidas=None, limite: int = 60, ahora: datetime | None = None) -> dict:
    """What is waiting, what went out and why something is held, for the panel."""
    from services import comunidades_numeros as numeros
    from services.comunidades_whatsapp_catalogo import plantilla_por_nombre
    ahora = ahora or datetime.now(timezone.utc)
    _vencer(session, tenant_id, ahora)
    session.flush()
    filtro = [ComunidadEnvio.tenant_id == tenant_id]
    if permitidas is not None:
        filtro.append(ComunidadEnvio.comunidad_id.in_(list(permitidas) or [0]))
    cuentas = dict(session.execute(select(ComunidadEnvio.estado, func.count()).where(*filtro).group_by(ComunidadEnvio.estado)).all())
    filas = session.execute(select(ComunidadEnvio, ComunidadPersona.nombre, Comunidad.nombre)
        .join(ComunidadPersona, ComunidadPersona.id == ComunidadEnvio.persona_id)
        .join(Comunidad, Comunidad.id == ComunidadEnvio.comunidad_id)
        .where(*filtro).order_by(ComunidadEnvio.id.desc()).limit(max(1, min(int(limite), 200)))).all()
    sin_numero = sorted({comunidad for envio, _, comunidad in filas
                         if envio.estado == "pendiente" and not numeros.numero_de_comunidad(session, tenant_id, envio.comunidad_id)})
    return {"resumen": {estado: int(cuentas.get(estado, 0)) for estado in ESTADOS},
            "sin_numero": sin_numero,
            "reglas": [{"evento": evento, "plantilla": regla["plantilla"], "titulo": plantilla_por_nombre(regla["plantilla"])["titulo"],
                        "a": regla["a"]} for evento, regla in REGLAS.items()],
            "envios": [{"id": envio.id, "plantilla": envio.plantilla, "titulo": plantilla_por_nombre(envio.plantilla)["titulo"],
                        "persona": persona, "comunidad": comunidad, "estado": envio.estado, "motivo": envio.motivo,
                        "creado": envio.created_at.isoformat() if envio.created_at else None,
                        "enviado": envio.enviado_en.isoformat() if envio.enviado_en else None}
                       for envio, persona, comunidad in filas]}


def _sender(session, tenant_id: int, comunidad_id: int):
    from services.comunidades_numeros import _asignada, _senders
    for sender in _senders(session, tenant_id):
        if _asignada(sender) == comunidad_id and str(sender.phone_number_id or "").strip():
            return sender
    return None


def hay_linea(session, tenant_id: int) -> bool:
    """Cheap check before trying to send right after an event: does any community have a number?"""
    from services.comunidades_numeros import _asignada, _senders
    return any(_asignada(sender) is not None and str(sender.phone_number_id or "").strip() for sender in _senders(session, tenant_id))


def despachar(session, tenant_id: int, app_config, *, post=None, permitidas=None, limite: int = 40,
              ahora: datetime | None = None, espera: int = 10) -> dict:
    """Sends what is waiting, one POST per notice, from each community's own number.

    `post(url, json=, headers=, timeout=)` is the only I/O, injected in tests. A notice that Meta
    rejects is marked «fallido» with a short reason and is not retried by itself."""
    from services.comunidades_whatsapp_catalogo import mensaje_plantilla
    from services.meta_flow_management import resolve_meta_graph_credentials
    ahora = ahora or datetime.now(timezone.utc)
    _vencer(session, tenant_id, ahora)
    filtro = [ComunidadEnvio.tenant_id == tenant_id, ComunidadEnvio.estado == "pendiente"]
    if permitidas is not None:
        filtro.append(ComunidadEnvio.comunidad_id.in_(list(permitidas) or [0]))
    pendientes = session.scalars(select(ComunidadEnvio).where(*filtro).order_by(ComunidadEnvio.id)
                                 .limit(max(1, min(int(limite), 100))).with_for_update(skip_locked=True)).all()
    hecho = {"enviados": 0, "fallidos": 0, "en_espera": 0}
    if post is None:
        import requests
        post = requests.post
    credenciales = {}
    for envio in pendientes:
        sender = _sender(session, tenant_id, envio.comunidad_id)
        if sender is None:
            envio.motivo = "sin_numero"
            hecho["en_espera"] += 1
            continue
        waba = str(sender.waba_id or "").strip()
        if waba not in credenciales:
            credenciales[waba] = resolve_meta_graph_credentials(waba_id=waba, app_config=app_config) if waba else None
        credencial = credenciales[waba]
        if credencial is None or not credencial.ready or not credencial.access_token:
            envio.motivo = "sin_permiso_meta"
            hecho["en_espera"] += 1
            continue
        persona = session.get(ComunidadPersona, envio.persona_id)
        if persona is None or persona.estado != "activa" or not str(persona.telefono or "").strip():
            envio.estado, envio.motivo = "fallido", "sin_telefono"
            hecho["fallidos"] += 1
            continue
        # Marked before the POST: if the process dies mid-call the notice is not sent twice.
        envio.estado, envio.motivo, envio.enviado_en = "fallido", "sin_confirmar", ahora
        session.flush()
        try:
            respuesta = post(f"{credencial.graph_base_url}/{str(sender.phone_number_id).strip()}/messages",
                             json=mensaje_plantilla(envio.plantilla, persona.telefono, list(envio.valores)),
                             headers={"Authorization": f"Bearer {credencial.access_token}"}, timeout=espera, allow_redirects=False)
            cuerpo = respuesta.json() if respuesta.content else {}
        except Exception:
            hecho["fallidos"] += 1
            continue
        mensajes = cuerpo.get("messages") if isinstance(cuerpo, dict) else None
        if respuesta.status_code == 200 and isinstance(mensajes, list) and mensajes and isinstance(mensajes[0], dict):
            envio.estado, envio.motivo, envio.mensaje_id = "enviado", None, str(mensajes[0].get("id") or "")[:160]
            hecho["enviados"] += 1
        else:
            codigo = cuerpo.get("error", {}).get("code") if isinstance(cuerpo, dict) and isinstance(cuerpo.get("error"), dict) else None
            envio.motivo = "plantilla_no_aprobada" if codigo in (132000, 132001, 132005, 132007, 132012, 132015, 132016) \
                else f"meta_{codigo}" if type(codigo) is int else f"http_{respuesta.status_code}"
            hecho["fallidos"] += 1
    session.flush()
    return hecho
