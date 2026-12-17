"""Comunidades on the WhatsApp channel: the neighbour engine answering a real number.

The phone that writes is the neighbour's identity (no names, no IDs asked). Text, buttons, lists
and transcribed voice notes go to the same engine as the panel simulator; its answer is sent as
text, up to three buttons, or a list. The conversation state lives in the chat session's context.
"""
from __future__ import annotations

import json
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from models import db

CONTEXT_KEY = "comunidades"
PREFIJO = "com:"


FLOWS_KEY = "comunidades_flows"
_ABRIR_AGENDA = {"vecino_reservar": ("espacio", "Elegí el espacio, el día y el turno sin salir de WhatsApp. 👇"),
                 "vecino_visita": ("visita", "Decime quién viene y qué día, y te mando su código de ingreso. 👇"),
                 "vecino_agendar": ("agenda", "Reservá un espacio, anotate a una actividad o autorizá una visita. 👇")}
_PALABRAS_AGENDA = ("agendar", "agendame", "quiero agendar", "anotarme", "anotar a", "inscrib", "actividades", "turno para")


# Every form the organization can publish in its WhatsApp account: the catalogue entry, the name Meta
# shows for it and Meta's category.
PUBLICABLES = {
    "agenda": ("com_flow_agenda", "chatboc_comunidades_agenda_v1", "APPOINTMENT_BOOKING"),
    "pago": ("com_flow_pago", "chatboc_comunidades_pago_v1", "OTHER"),
    "idea": ("com_flow_idea", "chatboc_comunidades_idea_v1", "OTHER"),
    "voto": ("com_flow_votacion", "chatboc_comunidades_voto_v1", "SURVEY"),
}


def flow_agenda(tenant) -> dict | None:
    """The published agenda Flow of this organization, or None while it is not set up."""
    return flow_publicado(tenant, "agenda")


def flow_publicado(tenant, clave: str) -> dict | None:
    """One published form of this organization («agenda», «pago», «idea», «voto»), or None while it is not set up."""
    cfg = getattr(tenant, "configuracion", None)
    raw = (cfg.get(FLOWS_KEY) or {}).get(clave) if isinstance(cfg, dict) and isinstance(cfg.get(FLOWS_KEY), dict) else None
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None
    flow_id = str(raw.get("flow_id") or "")
    return {"flow_id": flow_id, "draft": raw.get("draft") is True} if flow_id.isdigit() and 6 <= len(flow_id) <= 32 else None


def guardar_flow_agenda(session, tenant, data) -> dict:
    """The administrator pastes the id Meta gave the published Flow; an empty id turns it off."""
    from services.comunidades import ComunidadError
    if not isinstance(data, dict) or set(data) - {"flow_id", "draft"}:
        raise ComunidadError("flow_campo_invalido")
    flow_id = "".join(str(data.get("flow_id") or "").split())
    if flow_id and not (flow_id.isdigit() and 6 <= len(flow_id) <= 32):
        raise ComunidadError("flow_campo_invalido")
    config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    flows = dict(config.get(FLOWS_KEY)) if isinstance(config.get(FLOWS_KEY), dict) else {}
    flows["agenda"] = {"enabled": bool(flow_id), "flow_id": flow_id, "draft": data.get("draft") is True}
    config[FLOWS_KEY] = flows
    tenant.configuracion = config
    flag_modified(tenant, "configuracion")
    session.flush()
    return {"agenda": flows["agenda"]}


NOMBRE_FLOW_AGENDA = "chatboc_comunidades_agenda_v1"
_BLOQUEOS = {"waba": "Esta organización todavía no tiene un número de WhatsApp conectado con su cuenta de Meta.",
             "token": "Falta el permiso del servidor para administrar formularios en esa cuenta de Meta."}


def _waba(tenant_id: int) -> str:
    from models import ProviderSender
    for sender in ProviderSender.query.filter_by(tenant_id=tenant_id, channel="whatsapp").order_by(ProviderSender.updated_at.desc()).all():
        if str(sender.waba_id or "").strip():
            return str(sender.waba_id).strip()
    return ""


def estado_publicacion(tenant, app_config) -> dict:
    """Whether the server can publish the agenda Flow for this organization by itself, and if not, why (no secrets)."""
    from services.meta_flow_management import resolve_meta_graph_credentials
    waba = _waba(tenant.id)
    if not waba:
        return {"puede_publicar": False, "motivo": _BLOQUEOS["waba"]}
    credenciales = resolve_meta_graph_credentials(waba_id=waba, app_config=app_config)
    if not credenciales.ready or not credenciales.access_token:
        return {"puede_publicar": False, "motivo": _BLOQUEOS["token"]}
    return {"puede_publicar": True, "motivo": None}


def publicar_flow_agenda(session, tenant, app_config) -> dict:
    return publicar_flow(session, tenant, app_config, "agenda")


def publicar_flow(session, tenant, app_config, clave: str) -> dict:
    """Creates, uploads and publishes one form in the organization's WhatsApp account, checks what Meta kept
    is byte-for-byte ours, and turns it on. Running it again reuses the same Flow instead of creating another."""
    import hashlib
    from services.comunidades import ComunidadError
    from services.comunidades_whatsapp_catalogo import FLOWS
    if clave not in PUBLICABLES:
        raise ComunidadError("flow_no_encontrado", 404)
    catalogo, nombre_meta, categoria = PUBLICABLES[clave]
    FLOW_AGENDA = FLOWS[catalogo]["flow"]  # the document of the form being published
    from services.meta_flow_json import canonical_flow_json
    from services.meta_flow_management import MetaFlowGraphClient, MetaFlowManagementError, resolve_meta_graph_credentials
    waba = _waba(tenant.id)
    if not waba:
        raise ComunidadError("flow_sin_whatsapp", 409)
    credenciales = resolve_meta_graph_credentials(waba_id=waba, app_config=app_config)
    if not credenciales.ready or not credenciales.access_token:
        raise ComunidadError("flow_sin_permiso_meta", 409)
    config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    flows = dict(config.get(FLOWS_KEY)) if isinstance(config.get(FLOWS_KEY), dict) else {}
    previo = flows.get(clave) if isinstance(flows.get(clave), dict) else {}
    huella = hashlib.sha256(canonical_flow_json(FLOW_AGENDA).encode("utf-8")).hexdigest()
    # A Flow already created for this exact form (published, or left half-way by a failed attempt) is reused.
    conocido = str(previo.get("flow_id") or "") if previo.get("huella") == huella and previo.get("waba") == waba else ""

    def guardar(flow_id: str, publicado: bool, problema: str | None = None):
        flows[clave] = {"enabled": publicado, "flow_id": flow_id, "draft": False, "huella": huella, "waba": waba,
                           "publicado": publicado, **({"problema": problema[:300]} if problema else {})}
        config[FLOWS_KEY] = flows
        tenant.configuracion = config
        flag_modified(tenant, "configuracion")
        session.flush()

    try:
        hecho = MetaFlowGraphClient(credenciales).provision_and_publish(
            flow_name=nombre_meta, category=categoria, document=FLOW_AGENDA, expected_sha256=huella,
            endpoint_uri=None, meta_flow_id=conocido or None, publish=True)
    except MetaFlowManagementError as exc:
        creado = str(exc.details.get("meta_flow_id") or "") if isinstance(exc.details, dict) else ""
        errores = exc.details.get("validation_errors") if isinstance(exc.details, dict) else None
        detalle = "; ".join(str(e.get("message") or e.get("error") or e)[:160] for e in errores[:5] if isinstance(e, dict)) if isinstance(errores, list) else ""
        if creado:
            guardar(creado, False, detalle or exc.code)
            session.commit()  # so the next attempt reuses this draft instead of creating another
        raise ComunidadError("flow_meta_rechazo" if errores else "flow_meta_error", 502,
                             ) from exc
    flow_id = str(hecho["verification"].get("meta_flow_id") or conocido or "")
    if not flow_id.isdigit():
        raise ComunidadError("flow_meta_error", 502)
    guardar(flow_id, True)
    return {clave: {k: flows[clave][k] for k in ("enabled", "flow_id", "draft")}, "creado": bool(hecho.get("created")),
            "publicado_ahora": bool(hecho.get("published_now"))}


def _agenda_pedida(entrada: str, estado: dict) -> str | None:
    """Which agenda screen this message asks for, when it starts something new (never in the middle of a step)."""
    if estado.get("paso") or not entrada:
        return None
    from services.comunidades_conversacion import _intencion
    limpio = " ".join(entrada.casefold().split())
    if limpio in _ABRIR_AGENDA:
        return limpio
    if any(p in limpio for p in _PALABRAS_AGENDA):
        return "vecino_agendar"
    intencion = _intencion(entrada)
    return intencion if intencion in ("vecino_reservar", "vecino_visita") else None


_PALABRAS_IDEA = ("tengo una idea", "una propuesta", "proponer", "propongo", "sugerencia", "sugiero", "vecino_idea")


def _formulario_pedido(tenant, entrada: str, estado: dict) -> str | None:
    """Which of the other published forms this message opens («pago», «idea», «voto»), never in the middle of a step."""
    if estado.get("paso") or not entrada:
        return None
    from services.comunidades_conversacion import _intencion
    limpio = " ".join(entrada.casefold().split())
    clave = ("idea" if any(p in limpio for p in _PALABRAS_IDEA)
             else {"vecino_ya_pague": "pago", "vecino_votar": "voto"}.get(_intencion(entrada) or ""))
    return clave if clave and flow_publicado(tenant, clave) else None


_TEXTO_FORMULARIO = {"pago": "Contame cómo pagaste y se lo paso a la administración. 👇",
                     "idea": "Contá tu idea: los vecinos la apoyan con un toque. 👇",
                     "voto": "Hay una votación abierta. Votá desde acá. 👇"}


def _enviar_formulario(tenant, clave: str, comunidad_id: int, telefono: str, sink) -> bool:
    """Sends one published form with its initial data. False (and the chat steps take over) if it cannot be sent."""
    from services.comunidades_whatsapp_catalogo import FLOWS, datos_iniciales_flow
    from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages
    publicado = flow_publicado(tenant, clave)
    catalogo = PUBLICABLES[clave][0]
    try:
        datos = datos_iniciales_flow(db.session, tenant.id, comunidad_id, catalogo)
        if clave == "voto" and not datos:
            return False  # no open vote: the chat says so
        contenido = MetaReplyContent("interactive_flow", _TEXTO_FORMULARIO[clave], params={
            "flow_id": publicado["flow_id"], "cta": FLOWS[catalogo]["boton"][:20], "token": "comunidades-" + clave,
            "screen": FLOWS[catalogo]["flow"]["screens"][0]["id"], "draft": publicado["draft"], **({"data": datos} if datos else {})})
        _reply_messages(contenido, telefono[1:] if telefono.startswith("+") else telefono)
        sink._extend((contenido,))
        return True
    except Exception:
        return False


def a_canal(accion: str) -> str:
    """Engine action id → channel reply id («com:vecino_saldo»); «-» travels as «__»."""
    return PREFIJO + accion.replace("-", "__")[:40]


def de_canal(seleccion: str) -> str:
    return seleccion[len(PREFIJO):].replace("__", "-") if seleccion.startswith(PREFIJO) else seleccion


def contenidos(mensajes: list[dict]):
    """Engine messages as channel replies, with plain text as the fallback for anything a channel refuses."""
    from services.meta_whatsapp_outbox import MetaReplyContent
    salida = []
    for mensaje in mensajes:
        texto = str(mensaje.get("texto") or "").strip() or "…"
        botones = [b for b in (mensaje.get("botones") or []) if b.get("id") and b.get("titulo")]
        if not botones or len(texto) > 1024:
            salida.append(MetaReplyContent("text", texto[:4096]))
            if botones:
                salida.append(MetaReplyContent("text", "Opciones: " + " · ".join(b["titulo"] for b in botones)))
        elif len(botones) <= 3:
            salida.append(MetaReplyContent("interactive_buttons", texto, rows=tuple(
                {"id": a_canal(b["id"]), "title": b["titulo"][:20]} for b in botones)))
        else:
            salida.append(MetaReplyContent("interactive_list", texto, rows=tuple(
                {"id": a_canal(b["id"]), "title": b["titulo"][:24]} for b in botones[:10])))
    return salida


def _entrada(kind: str, incoming: dict, voice_text):
    if kind == "text":
        return str(incoming.get("text") or ""), None
    if kind == "audio":
        return (voice_text or ""), None
    if kind == "image":
        return str(incoming.get("text") or ""), None  # the photo's caption, if any
    if kind == "interactive":
        seleccion = str(incoming.get("selection") or "")
        if seleccion.startswith("flow:"):
            try:
                datos = json.loads(seleccion[5:])
            except ValueError:
                datos = None
            return "", datos if isinstance(datos, dict) else None
        return de_canal(seleccion), None
    return "", None


def execute_comunidades_meta_turn(turn, sink, *, kind: str, incoming: dict, voice_text=None, voice_problem=None,
                                  photo_ref=None, photo_problem=None) -> None:
    from services.comunidades import personas_por_telefono
    from services.comunidades_conversacion import _msg, responder_flow, responder_por_telefono

    unit = turn.unit_of_work
    unit.require_turn(turn)
    tenant = turn.tenant_profile
    if kind == "audio" and not voice_text:
        sink.emit_text("🎙️ No pude escuchar bien el audio. ¿Me lo escribís?")
        return
    if kind == "location":
        sink.emit_text("Recibí la ubicación. Si es por un reclamo, contame en una frase qué pasa.")
        return
    if kind == "image" and not photo_ref:
        sink.emit_text("📷 No pude guardar la foto. Probá mandarla de nuevo, o contame por escrito qué pasa.")
        return
    entrada, flow = _entrada(kind, incoming if isinstance(incoming, dict) else {}, voice_text)
    foto = photo_ref if kind == "image" else None
    original = turn.session_context.context_data
    data = deepcopy(original) if isinstance(original, dict) else {}
    estado = data.get(CONTEXT_KEY) if isinstance(data.get(CONTEXT_KEY), dict) else {}
    telefono = str(unit.contact_identity or "")
    # One number per community: a message that arrives at a community's own line is answered by that
    # community only. A number with no community assigned answers for the whole organization.
    from services.comunidades_numeros import comunidad_del_numero
    solo = comunidad_del_numero(db.session, tenant.id, getattr(getattr(turn, "durable_claim", None), "provider_sender_id", None))
    derivado = estado.get("derivado")
    if type(derivado) is int and flow is None:
        resultado = _con_la_administracion(tenant.id, derivado, estado, entrada, kind, foto=foto)
        if resultado is not None:
            _guardar(turn, data, resultado)
            for contenido in contenidos(resultado.get("mensajes") or []):
                sink._extend((contenido,))
            return
        estado = {key: value for key, value in estado.items() if key not in ("derivado", "nro", "avisado")}
    if flow is not None and flow.get("accion") == "alta":
        from services.comunidades_altas import desde_flow
        resultado = desde_flow(db.session, tenant.id, telefono, flow)
    elif flow is not None:
        unidades = [p for p in personas_por_telefono(db.session, tenant.id, telefono, comunidad_id=solo) if p["unidad_id"] is not None]
        if len({(p["comunidad_id"], p["unidad_id"]) for p in unidades}) == 1:
            resultado = responder_flow(db.session, tenant.id, unidades[0]["comunidad_id"], unidades[0]["unidad_id"], flow)
        else:
            resultado = {"mensajes": [_msg("Para eso escribime qué necesitás y te pregunto la unidad.")], "estado": {}, "derivar": False}
    else:
        agenda = flow_agenda(tenant) if kind in ("text", "interactive", "audio") and foto is None else None
        pedido = _agenda_pedida(entrada, estado) if agenda else None
        if pedido:
            # With the Flow published, anything that goes on a calendar opens as a form inside WhatsApp.
            # Only for a number with exactly one unit; otherwise the chat asks which one first.
            unidades = {(p["comunidad_id"], p["unidad_id"]) for p in personas_por_telefono(db.session, tenant.id, telefono, comunidad_id=solo)
                        if p["unidad_id"] is not None}
            if len(unidades) == 1 and _enviar_agenda(tenant, agenda, next(iter(unidades))[0], telefono, pedido, sink):
                _guardar(turn, data, {"estado": {}})
                return
        formulario = (_formulario_pedido(tenant, entrada, estado)
                      if not pedido and kind in ("text", "interactive", "audio") and foto is None else None)
        if formulario:
            # Paying, proposing and voting open as a form too, once the organization published them.
            unidades = {(p["comunidad_id"], p["unidad_id"]) for p in personas_por_telefono(db.session, tenant.id, telefono, comunidad_id=solo)
                        if p["unidad_id"] is not None}
            if len(unidades) == 1 and _enviar_formulario(tenant, formulario, next(iter(unidades))[0], telefono, sink):
                _guardar(turn, data, {"estado": {}})
                return
        resultado = responder_por_telefono(db.session, tenant.id, telefono, entrada, estado, foto=foto, solo_comunidad=solo)
    _guardar(turn, data, resultado)
    from services.meta_whatsapp_outbox import _reply_messages
    destino = telefono[1:] if telefono.startswith("+") else telefono
    for contenido in contenidos(resultado.get("mensajes") or []):
        try:
            _reply_messages(contenido, destino)
            sink._extend((contenido,))
        except Exception:
            sink.emit_text(contenido.body[:4096])


def _enviar_agenda(tenant, agenda: dict, comunidad_id: int, telefono: str, pedido: str, sink) -> bool:
    """Sends the agenda Flow on the screen asked for. False (and the chat steps take over) if it cannot be sent."""
    from services.comunidades_whatsapp_catalogo import FLOWS, PANTALLAS_AGENDA, datos_agenda
    from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages
    clave, texto = _ABRIR_AGENDA[pedido]
    try:
        todo = datos_agenda(db.session, tenant.id, comunidad_id)
        necesita = {"agenda": tuple(todo), "espacio": ("espacios", "hoy", "hasta", "dias_completos"),
                    "actividad": ("actividades",), "visita": ("hoy", "hasta_visita")}[clave]
        # An empty list as initial data can be refused, so a day list with nothing in it carries a date that can never be picked.
        datos = {k: (todo[k] or ["1970-01-01"]) if k == "dias_completos" else todo[k] for k in necesita}
        contenido = MetaReplyContent("interactive_flow", texto, params={
            "flow_id": agenda["flow_id"], "cta": FLOWS["com_flow_agenda"]["boton"][:20], "token": "comunidades-agenda",
            "screen": PANTALLAS_AGENDA[clave], "draft": agenda["draft"], "data": datos})
        _reply_messages(contenido, telefono[1:] if telefono.startswith("+") else telefono)
        sink._extend((contenido,))
        return True
    except Exception:
        return False


VOLVER = ("menu", "menú", "volver", "asistente", "salir", "inicio")
_CERRADO = {"resuelto", "cerrado", "closed", "resolved", "completado", "finalizado", "cancelado", "archivado", "rechazado"}


def _guardar(turn, data: dict, resultado: dict) -> None:
    data[CONTEXT_KEY] = resultado.get("estado") or {}
    turn.session_context.context_data = data
    flag_modified(turn.session_context, "context_data")


def _con_la_administracion(tenant_id: int, ticket_id: int, estado: dict, entrada: str, kind: str, *, foto=None):
    """While a person of the administration has the conversation, what the neighbour writes is added to that
    consultation and the assistant stays quiet. «menú» or a closed consultation gives the chat back.
    None means: back to the assistant for this message."""
    from datetime import datetime, timezone
    from models import MunicipioTicket, TicketComentario
    from services.comunidades_conversacion import MENU, _msg
    if " ".join(str(entrada or "").casefold().split()) in VOLVER:
        return {"mensajes": [_msg("Volví 👋 ¿Qué necesitás?", MENU)], "estado": {}}
    if str(entrada or "").startswith("vecino_"):
        return None  # a menu button: the neighbour went back to the assistant
    ticket = db.session.get(MunicipioTicket, ticket_id)
    if ticket is None or ticket.tenant_id != tenant_id or str(ticket.estado or "").strip().lower() in _CERRADO:
        return None
    texto = str(entrada or "").strip() or ("(Audio que no se pudo transcribir)" if kind == "audio"
                                           else "(Foto adjunta)" if foto else "")
    if foto:
        from services.comunidades_operacion import adjuntar_foto
        adjuntar_foto(db.session, ticket.id, foto)
    if texto:
        ahora = datetime.now(timezone.utc)
        db.session.add(TicketComentario(municipio_ticket_id=ticket.id, comentario=texto[:4000], es_admin=False,
                                        origen="whatsapp", fecha=ahora))
        ticket.ultima_actividad = ahora
    if estado.get("avisado"):
        return {"mensajes": [], "estado": estado}
    return {"mensajes": [_msg(f"Recibido ✅ Lo sumé a tu consulta {estado.get('nro') or ''}. Te responden por acá. "
                              "Para volver al asistente, escribí «menú».".replace("  ", " "))],
            "estado": {**estado, "avisado": True}}
