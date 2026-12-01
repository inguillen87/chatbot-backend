"""Native municipal text welcome inside the claimed conversation transaction.

This deliberately selects only text. It does not reinterpret legacy media or
templates, reset a flow, send to a provider, or grant any recipient authority.
"""
from copy import deepcopy

from services.common_utils import _get_main_menu_payload
from services.constants import CONTEXTO_MUNICIPIO
from services.meta_whatsapp_outbox import MetaReplyContent
from services.meta_whatsapp_survey import STATE_KEY as SURVEY_NAVIGATION_KEY
from services.whatsapp_conversation_uow import ConversationUnitOfWork, ConversationUnitOfWorkError
from services.whatsapp_survey_conversation import WHATSAPP_SURVEY_FLOW_STATE_KEY


# A tap answers exactly like typing the same option (see the inbound worker).
MENU_RECLAMO_ID = "menu:reclamo"
MENU_BUTTON_IDS = {"iniciar_reclamo": MENU_RECLAMO_ID, "mostrar_menu_encuestas": "encuesta:encuestas"}


MENU_ICONS = {MENU_RECLAMO_ID: "📝 ", "encuesta:encuestas": "🗳️ ", "menu:mis_reclamos": "📋 ", "menu:puntos": "⭐ ",
              "menu:humano": "🙋 "}


def _fold_title(text):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _menu_list(sink, buttons, topics):
    """Iniciar reclamo, Encuestas and the published topics as one tappable list."""
    from services.meta_whatsapp_outbox import _reply_messages

    def short(text, limit=24):
        text = " ".join(str(text).split())
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"

    rows = [{"id": reply_id, "title": short(MENU_ICONS.get(reply_id, "") + title)} for reply_id, title in buttons]
    rows += [{"id": row_id, "title": short(title)} for row_id, title in topics]
    body = ("¿Qué querés hacer? Tocá «Ver opciones» y elegí, o escribime lo que necesitás. "
            "También podés mandarme un audio.")
    item = MetaReplyContent("interactive_list", body, rows=tuple(rows[:10]))
    try:
        _reply_messages(item, sink.unit.contact_identity[1:])
    except Exception:
        return None
    return item


def _tappable_menu(sink, menu, buttons):
    """The menu as reply buttons, or None when the provider contract would not take them."""
    from services.meta_whatsapp_outbox import _reply_messages

    body = menu.replace("Podés usar estas opciones:", "¿Qué querés hacer? Tocá una opción o escribila:", 1)
    item = MetaReplyContent("interactive_buttons", body[:1024], rows=tuple(
        {"id": reply_id, "title": title[:20]} for reply_id, title in buttons))
    try:
        _reply_messages(item, sink.unit.contact_identity[1:])
    except Exception:
        return None
    return item


STICKER_ORIGIN = "https://api.chatboc.ar"


def _welcome_sticker(sink, tenant):
    """The organization's welcome sticker by link from our own static folder, or None."""
    from flask import current_app
    from services.meta_whatsapp_outbox import _reply_messages

    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    if config.get("meta_welcome_sticker_enabled") is False:
        return None
    path = config.get("WELCOME_MEDIA_URL") or current_app.config.get("WELCOME_MEDIA_URL")
    if not isinstance(path, str) or not path.startswith("/static/welcome/") or not path.endswith(".webp"):
        return None
    item = MetaReplyContent("sticker_link", "", params={"url": STICKER_ORIGIN + path})
    try:
        _reply_messages(item, sink.unit.contact_identity[1:])
    except Exception:
        return None
    return item


# Spoken menu for blind and low-vision neighbours (and anyone who prefers to listen).
DEFAULT_WELCOME_AUDIO = {"junin": "/static/welcome/juni-menu-audio.mp3"}


def _welcome_audio(sink, tenant):
    from services.meta_whatsapp_outbox import _reply_messages

    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    path = config.get("meta_welcome_audio_url", DEFAULT_WELCOME_AUDIO.get(getattr(tenant, "slug", None)))
    if not isinstance(path, str) or not path.startswith("/static/welcome/") or not path.endswith(".mp3"):
        return None
    item = MetaReplyContent("audio_link", "", params={"url": STICKER_ORIGIN + path})
    try:
        _reply_messages(item, sink.unit.contact_identity[1:])
    except Exception:
        return None
    return item


def try_execute_meta_welcome(turn, sink):
    """Handle existing greeting/menu commands without consuming active answers."""
    from services.municipio_responder import (
        RETURN_TO_MAIN_MENU_NORMALIZED, SIMPLE_GREETINGS,
        _resolve_encuestas_toggle, normalizar_texto,
    )

    unit = turn.unit_of_work
    if not isinstance(unit, ConversationUnitOfWork):
        raise ConversationUnitOfWorkError("meta_welcome_owner_required")
    unit.require_turn(turn)
    from services.whatsapp_conversation_uow import claim_text
    spoken = claim_text(unit)
    if spoken is None:
        return False
    body = turn.message_body
    if not isinstance(body, str) or body != spoken:
        unit.fail("meta_welcome_input_mismatch")
    normalized = normalizar_texto(body).strip()
    if normalized not in SIMPLE_GREETINGS | RETURN_TO_MAIN_MENU_NORMALIZED:
        return False

    tenant = turn.tenant_profile
    if (tenant.tipo != "municipio" or tenant.municipio_id != turn.owner_user.id
            or turn.owner_user.tipo_chat != "municipio"):
        unit.fail("meta_welcome_scope_invalid")
    data = turn.session_context.context_data
    if not isinstance(data, dict):
        unit.fail("meta_welcome_context_invalid")
    municipal = data.get(CONTEXTO_MUNICIPIO) or {}
    if not isinstance(municipal, dict):
        unit.fail("meta_welcome_context_invalid")
    flow = municipal.get("reclamo_flow_v2") or {}
    if not isinstance(flow, dict):
        unit.fail("meta_welcome_context_invalid")
    survey_active = (SURVEY_NAVIGATION_KEY in municipal
                     or WHATSAPP_SURVEY_FLOW_STATE_KEY in municipal)
    native_draft = bool(flow.get("state")) and flow.get("meta_text_draft_v1") is True
    if normalized in RETURN_TO_MAIN_MENU_NORMALIZED and (survey_active or (flow.get("state") and not native_draft)):
        # Keep the existing survey/draft exit commands with their own handlers.
        return False
    # The common producer receives a detached copy: a greeting must never clear
    # an active draft, survey, follow-up or identity-bearing session state.
    context = {
        "tenant_profile": tenant,
        "tenant_id": turn.tenant_id,
        "user_obj": turn.owner_user,
        "viewer_user_obj": None,
        "channel": "whatsapp",
        "chat_db_context_data": deepcopy(data),
        "municipio_config_actual": deepcopy(tenant.configuracion)
        if isinstance(tenant.configuracion, dict) else {},
    }
    actions = ("iniciar_reclamo",)
    if _resolve_encuestas_toggle(context) is not False:
        actions += ("mostrar_menu_encuestas",)
    payload = _get_main_menu_payload(context, native_text_actions=actions)
    options = payload["options_list"]
    if survey_active:
        menu = ("Tu participación sigue en curso. Respondé la opción o pregunta anterior "
                "para continuar, o escribí Cancelar para salir.")
    elif native_draft:
        menu = ("Tenés un reclamo a medio cargar. ¿Seguimos con ese reclamo o lo cancelás "
                "para ver el menú?")
    elif flow.get("state") or data.get("pending_sensitive_action"):
        # An unported state cannot be reset or advertised as a native flow.
        menu = "Conservo tu gestión pendiente. Este saludo no cambió los datos que ya cargaste."
    else:
        menu = "Podés usar estas opciones:\n\n" + "\n".join(
            f"• Escribí {option['texto']}." for option in options
        ) + "\n• Escribí Mis reclamos."
    # Do not read/clear WELCOME_MEDIA_URL: native callers selecting media still
    # require verified MediaRefs. The menu itself becomes tappable buttons when
    # nothing is pending; typing the same words keeps working.
    content = MetaReplyContent("text", menu)
    buttons = tuple((MENU_BUTTON_IDS[option["action_id"]], option["texto"]) for option in options
                    if option["action_id"] in MENU_BUTTON_IDS)
    if MENU_RECLAMO_ID in {reply_id for reply_id, _ in buttons}:
        buttons += (("menu:mis_reclamos", "Mis reclamos"),)
    if native_draft and not survey_active:
        # Two clear ways forward instead of a dead end (typing still works).
        content = _tappable_menu(sink, menu, (("reclamo:seguir", "▶️ Seguir reclamo"),
                                              ("reclamo:cancelar", "❌ Cancelar reclamo"))) or content
    if menu.startswith("Podés usar estas opciones"):
        from services.meta_whatsapp_knowledge import start_topics
        topics = start_topics(turn.owner_user)
        if topics:
            # The full menu: own actions plus the municipality's published topics.
            # «Reclamos» as a published topic repeats «Iniciar reclamo»; keep room for people.
            topics = [t for t in topics if _fold_title(t[1]) not in {"reclamos", "reclamo"}]
            content = _menu_list(sink, buttons + (("menu:puntos", "Mis puntos"),
                                                  ("menu:humano", "Hablar con una persona")), topics) or content
        elif 1 <= len(buttons) <= 3:
            content = _tappable_menu(sink, menu, buttons) or content
    fresh = menu.startswith("Podés usar estas opciones")
    sticker = _welcome_sticker(sink, tenant) if fresh else None
    audio = _welcome_audio(sink, tenant) if fresh else None
    greeting = payload["message_body"]
    if fresh and "¡Hola," not in greeting:
        # Invite the person to tell us their name once (greetings and cases use it).
        greeting += "\n\nSi querés, decime tu nombre (por ejemplo: «Me llamo Ana») y te saludo así."
    sink.emit_welcome(greeting=greeting, menu=content, sticker=sticker, audio=audio)
    if fresh:
        from services.meta_whatsapp_points import grant_welcome_points
        grant_welcome_points(turn, sink)
    unit.require_turn(turn)
    return True
