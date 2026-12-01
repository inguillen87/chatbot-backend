"""Native municipal survey turns within the existing conversation transaction."""
from copy import deepcopy
import hashlib
import re
from urllib.parse import quote

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import TenantProfile, db
from services.constants import CONTEXTO_MUNICIPIO
from services.encuestas_service import (
    EncuestaError, _acquire_encuesta_response_guard, _acquire_encuesta_write_guard,
    get_public_encuesta, list_public_encuestas_for_tenant,
)
from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages
from services.whatsapp_conversation_uow import ConversationUnitOfWork, ConversationUnitOfWorkError
from services.whatsapp_survey_conversation import (
    WHATSAPP_SURVEY_FLOW_STATE_KEY, _resolve_authoritative_scope, _tenant_scoped_public_url,
    clear_whatsapp_survey_flow, handle_whatsapp_survey_flow_turn,
    has_active_whatsapp_survey_flow, start_whatsapp_survey_flow,
)


STATE_KEY = "meta_survey_navigation_v1"
COMMANDS = {"encuestas", "encuesta", "votaciones", "votación", "votacion", "sondeos"}
EXIT_COMMANDS = {"cancelar", "menu", "menú", "menú principal", "menu principal"}
PAGE_SIZE = 5
# Taps on the list and buttons carry the same words a person could type: "encuesta:2" is "2".
SELECTION = re.compile(r"(encuesta|encq):([a-z0-9_]{1,12})")
SELECTION_WORDS = {"siguiente": "siguiente", "anterior": "anterior", "cancelar": "cancelar", "menu": "menu",
                   "encuestas": "encuestas"}


def selection_text(selection):
    """The typed equivalent of a survey tap, or None when the tap is not a survey one."""
    match = SELECTION.fullmatch(selection) if isinstance(selection, str) else None
    if match is None:
        return None
    value = match.group(2)
    return value if value.isdigit() else SELECTION_WORDS.get(value)


def _short(text, limit):
    text = " ".join(str(text or "").split()) or "Opción"
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _emit_list(sink, body, choices):
    """A survey list: always a list message, so titles keep their description line."""
    recipient = sink.unit.contact_identity[1:]
    rows = tuple({"id": reply_id, "title": _short(title, 24)} | (
        {"description": _short(title, 72)} if len(" ".join(str(title).split())) > 24 else {})
        for reply_id, title in choices[:10])
    item = MetaReplyContent("interactive_list", body, rows=rows) if len(body) <= 1024 else None
    if item is not None:
        try:
            _reply_messages(item, recipient)
        except Exception:
            item = None
    if item is None:
        _emit_text(sink, body)
    else:
        sink._extend((item,))


def _emit_choices(sink, body, choices, *, button="Ver opciones"):
    """Body plus tappable choices; the plain text (which already lists them) when they do not fit."""
    rows = [(reply_id, title) for reply_id, title in choices if reply_id and title]
    recipient = sink.unit.contact_identity[1:]
    item = None
    if 1 <= len(rows) <= 3 and len(body) <= 1024:
        item = MetaReplyContent("interactive_buttons", body, rows=tuple(
            {"id": reply_id, "title": _short(title, 20)} for reply_id, title in rows))
    elif 1 <= len(rows) <= 10 and len(body) <= 1024:
        item = MetaReplyContent("interactive_list", body, rows=tuple(
            {"id": reply_id, "title": _short(title, 24)} | (
                {"description": _short(title, 72)} if len(" ".join(str(title).split())) > 24 else {})
            for reply_id, title in rows))
    if item is not None:
        try:
            _reply_messages(item, recipient)
        except Exception:
            item = None
    if item is None:
        _emit_text(sink, body)
    else:
        sink._extend((item,))


def _scope(unit):
    claim = unit.claim
    return {"tenant_id": claim.tenant_id, "chat_session_id": claim.chat_session_id,
            "binding_id": claim.session_identity_binding_id,
            "binding_version": claim.session_identity_version}


def _emit_text(sink, text):
    # Each chunk is an ordered native text item. Slicing retains every Unicode
    # code point and the full disclosure before its acceptance prompt.
    if not isinstance(text, str) or not text.strip():
        raise ConversationUnitOfWorkError("meta_survey_reply_invalid")
    for start in range(0, len(text), 4000):
        sink.emit_text(text[start:start + 4000])


def _emit_payload(sink, payload):
    disclosure = payload.get("_whatsapp_required_disclosure")
    if disclosure is not None:
        body = disclosure.get("body") if isinstance(disclosure, dict) else None
        if (not isinstance(body, str) or not body.strip()
                or disclosure.get("contract_version") != "whatsapp.required_disclosure.v1"
                or disclosure.get("sha256") != hashlib.sha256(body.encode()).hexdigest()):
            raise ConversationUnitOfWorkError("meta_survey_disclosure_invalid")
        _emit_text(sink, body)
        _emit_choices(sink, "Respondé 1 para aceptar o 2 para rechazar. También podés escribir Cancelar.",
                      [("encq:1", "Acepto"), ("encq:2", "No acepto"), ("encq:cancelar", "Cancelar")])
        return
    body = payload.get("message_body")
    options = payload.get("options_list") if payload.get("survey_progress") else None
    if isinstance(options, list) and options:
        choices, number = [], 0
        for option in options:
            action = str(option.get("action_id") or "") if isinstance(option, dict) else ""
            label = re.sub(r"^\d+\.\s*", "", str(option.get("texto") or "")) if isinstance(option, dict) else ""
            if "::answer::" in action:
                number += 1
                choices.append((f"encq:{number}", label))
            elif "::cancel::" in action:
                choices.append(("encq:cancelar", "Cancelar"))
        # Only options get buttons: three answers would leave no room for Cancelar, which stays typed.
        answers = [c for c in choices if c[0] != "encq:cancelar"]
        if len(answers) <= 2 or len(answers) > 3:
            answers = choices
        _emit_choices(sink, body, answers[:10], button="Responder")
        return
    _emit_text(sink, body)
    if not payload.get("survey_progress") and not payload.get("response_persisted"):
        _emit_choices(sink, "Escribí Encuestas para volver al listado o Cancelar para salir.",
                      [("encq:encuestas", "Ver encuestas"), ("encq:cancelar", "Salir")])


def _list(context, navigation, sink, page, unit):
    _, tenant_id = _resolve_authoritative_scope(context)

    navigation.clear()
    navigation.update(scope=_scope(unit), page=page)
    rows = list_public_encuestas_for_tenant(tenant_id, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
    shown = rows[:PAGE_SIZE]
    navigation["choices"] = [{"id": survey.id, "slug": slug} for survey, slug in shown]
    navigation["more"] = len(rows) > PAGE_SIZE
    if not shown:
        _emit_text(sink, "Por el momento no hay encuestas activas en este municipio.")
        return
    lines = ["Encuestas de participación ciudadana", ""]
    choices = []
    for index, (survey, _) in enumerate(shown, start=1):
        title = " ".join(survey.titulo.split())
        lines.append(f"{index}. {title}")
        choices.append((f"encuesta:{index}", title))
    lines.extend(("", "Respondé con el número de la encuesta. Escribí Cancelar para salir."))
    if navigation["more"]:
        lines.append("Escribí Siguiente para ver más encuestas.")
        choices.append(("encuesta:siguiente", "Ver más encuestas"))
    if page > 1:
        lines.append("Escribí Anterior para volver a la página previa.")
        choices.append(("encuesta:anterior", "Encuestas anteriores"))
    body = "\n".join(lines)
    if len(choices) <= 3:
        # Up to three surveys as buttons would hide their full titles: a list shows them whole.
        choices = choices + [("encuesta:cancelar", "Salir")] if len(choices) < 3 else choices
    _emit_list(sink, body, choices)


def _public_survey(slug, tenant_id):
    try:
        return get_public_encuesta(slug, preferred_tenant_id=tenant_id, require_tenant_match=True)
    except EncuestaError as exc:
        if exc.status_code in {403, 404, 410}:
            return None
        raise


def try_execute_meta_survey(turn, sink):
    unit = turn.unit_of_work
    if not isinstance(unit, ConversationUnitOfWork):
        raise ConversationUnitOfWorkError("meta_survey_owner_required")
    unit.require_turn(turn)
    voice = unit.claim.message_kind == "audio" and isinstance(getattr(unit, "voice_transcript", None), str)
    if (unit.claim.message_kind not in {"text", "interactive"} and not voice) or turn.tenant_profile.tipo != "municipio":
        return False
    if unit.claim.message_kind == "interactive":
        text = selection_text((unit.claim.payload.get("input") or {}).get("selection"))
        if text is None:
            return False
    else:
        text = turn.message_body.strip()
    session = turn.session_context
    original = session.context_data
    if not isinstance(original, dict):
        unit.fail("meta_survey_context_invalid")
    municipal = original.get(CONTEXTO_MUNICIPIO) or {}
    command = text.casefold().strip(".!? ")
    if (command not in COMMANDS and STATE_KEY not in municipal
            and WHATSAPP_SURVEY_FLOW_STATE_KEY not in municipal):
        return False

    db.session.refresh(session, with_for_update=True)
    unit.require_turn(turn)
    if not isinstance(session.context_data, dict):
        unit.fail("meta_survey_context_invalid")
    data = deepcopy(session.context_data)
    municipal = data.setdefault(CONTEXTO_MUNICIPIO, {})
    navigation = municipal.setdefault(STATE_KEY, {})
    if not isinstance(navigation, dict):
        unit.fail("meta_survey_navigation_invalid")

    state = None
    choice = None
    if command not in COMMANDS and command not in EXIT_COMMANDS and navigation.get("scope") == _scope(unit):
        persisted_state = municipal.get(WHATSAPP_SURVEY_FLOW_STATE_KEY)
        if isinstance(persisted_state, dict):
            state = persisted_state
        elif re.fullmatch(r"[1-5]", text) and int(text) <= len(navigation.get("choices") or []):
            choice = navigation["choices"][int(text) - 1]

    # Territorial review locks the instrument first and the tenant second.
    # Resolve only the pinned target before locking, then reread eligibility
    # with both locks held. Terminal turns take the write lock from the start.
    locked_survey_id = None
    if state is not None or choice is not None:
        slug = state["public_slug"] if state is not None else choice["slug"]
        expected_survey_id = state["survey_id"] if state is not None else choice["id"]
        target = _public_survey(slug, turn.tenant_id)
        if target is not None and target.id == expected_survey_id:
            for_submission = state is not None and (state.get("step") == "retry" or (
                state.get("step") == "question"
                and state.get("question_index") == len(state.get("question_ids") or ()) - 1))
            acquire_guard = _acquire_encuesta_write_guard if for_submission else _acquire_encuesta_response_guard
            try:
                locked_survey_id = acquire_guard(target.id).id
            except EncuestaError as exc:
                if exc.status_code != 404:
                    raise

    db.session.execute(select(TenantProfile).where(TenantProfile.id == turn.tenant_id)
                       .with_for_update(read=True, of=TenantProfile)
                       .execution_options(populate_existing=True)).scalar_one()
    unit.require_turn(turn)
    if turn.tenant_profile.tipo != "municipio":
        unit.fail("meta_survey_tenant_type_changed")
    participant = unit.contact_identity
    context = {"tenant_profile": turn.tenant_profile, "tenant_id": turn.tenant_id,
               "viewer_user_obj": None, "anon_id": participant, "phone": participant, "channel": "whatsapp",
               "chat_db_context_data": data, "chat_db_context_obj": session,
               "chat_session_uuid": turn.chat_session_id,
               "municipio_config_actual": turn.tenant_profile.configuracion or {}}
    survey_available = False
    if locked_survey_id is not None:
        current = _public_survey(slug, turn.tenant_id)
        survey_available = current is not None and current.id == locked_survey_id

    from services.municipio_responder import _resolve_encuestas_toggle

    if _resolve_encuestas_toggle(context) is False:
        clear_whatsapp_survey_flow(context)
        municipal.pop(STATE_KEY, None)
        _emit_text(sink, "Las encuestas todavía no están habilitadas en este municipio.")
    elif command in EXIT_COMMANDS:
        clear_whatsapp_survey_flow(context)
        municipal.pop(STATE_KEY, None)
        _emit_text(sink, "Saliste de la participación. Escribí Encuestas para volver al listado.")
    elif command in COMMANDS:
        claim_flow = municipal.get("reclamo_flow_v2") or {}
        if claim_flow.get("meta_text_draft_v1") is True and claim_flow.get("state"):
            municipal.pop(STATE_KEY, None)
            _emit_text(sink, "Tenés un reclamo en curso. Terminalo o cancelalo antes de elegir una encuesta.")
        else:
            clear_whatsapp_survey_flow(context)
            _list(context, navigation, sink, 1, unit)
            if not navigation.get("choices"):
                municipal.pop(STATE_KEY, None)
    elif navigation.get("scope") != _scope(unit):
        clear_whatsapp_survey_flow(context)
        municipal.pop(STATE_KEY, None)
        _emit_text(sink, "Esta participación ya no está activa. Escribí Encuestas para comenzar de nuevo.")
    elif (state is not None or choice is not None) and not survey_available:
        clear_whatsapp_survey_flow(context)
        municipal.pop(STATE_KEY, None)
        _emit_text(sink, "Esta encuesta ya no está disponible. Escribí Encuestas para ver las vigentes.")
    elif state is not None:
        payload = handle_whatsapp_survey_flow_turn(
            context, text=text, unit_of_work=unit, conversation_turn_id=unit.claim.turn_id)
        if not isinstance(payload, dict):
            unit.fail("meta_survey_turn_unhandled")
        _emit_payload(sink, payload)
        if (payload.get("fuente") == "encuesta_whatsapp_confirmada_v1"
                and payload.get("response_persisted") is True):
            from services.meta_whatsapp_points import grant_survey_points
            grant_survey_points(turn, sink, state.get("survey_id"))
        if not has_active_whatsapp_survey_flow(context):
            municipal.pop(STATE_KEY, None)
    elif command == "siguiente" and navigation.get("more") is True:
        _list(context, navigation, sink, int(navigation["page"]) + 1, unit)
    elif command == "anterior" and int(navigation.get("page") or 1) > 1:
        _list(context, navigation, sink, int(navigation["page"]) - 1, unit)
    elif choice is not None:
        base = str(current_app.config.get("PUBLIC_ENCUESTAS_CANONICAL_BASE_URL")
                   or "https://www.chatboc.ar").rstrip("/")
        public_url = _tenant_scoped_public_url(f"{base}/e/{quote(choice['slug'], safe='')}", turn.tenant_profile)
        _emit_payload(sink, start_whatsapp_survey_flow(context, choice["slug"], public_url=public_url))
        if not has_active_whatsapp_survey_flow(context):
            municipal.pop(STATE_KEY, None)
    else:
        _emit_text(sink, "Elegí el número de una encuesta del listado o escribí Encuestas para actualizarlo.")

    unit.require_turn(turn)
    session.context_data = data
    flag_modified(session, "context_data")
    return True
