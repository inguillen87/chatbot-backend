"""Opt-in TDF test-number pilot, isolated from Twilio and production senders.

Uses existing receipt tables. A committed intent precedes the single provider
POST; an interrupted/uncertain attempt is never sent again automatically.
Only published institutional knowledge is exposed. No case, appointment or
health-document mutation is performed by this pilot.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import http.client
import hmac
import json
import re
import ssl
import time
import unicodedata
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

from flask import current_app, g
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from models import db, ConsentLedger, MessagingEventLedger, TenantProfile, User, WebhookDelivery, WhatsAppContactState
from services import meta_account_events as account_events
from services import meta_whatsapp_cloud as cloud
from services import meta_whatsapp_webhook as webhook
from services.institutional_assistant import maybe_handle_institutional_question, read_state
from services.institutional_assistant_content import ContentError, is_source_navigation, nearest_locality
from services.institutional_assistant_whatsapp import (
    SOURCE_SCOPE,
    clear_source_scope, present_answer_parts, row_title, short_label, sources_answer, sources_page,
)
from services.tenant_provider_credentials import ProviderCredentialError
from cutover_writer_fence import cutover_writer_fence_enabled
from services.tdf_meta_audio import TdfAudioError, audio_error_message, transcribe_meta_voice_note
from services.tdf_meta_contact_identity import owner_contact_resolver
from services import tdf_meta_market as market_store

TENANT_ID, TENANT_SLUG = 46, "tierra-del-fuego"
# Exact Meta test resources observed on 2026-10-10; never the JUNI/shared WABA.
TEST_APP, TEST_WABA, TEST_PHONE = "1719510329487224", "2192778428137676", "1137550632773388"
CONTRACT = "chatboc.tdf_meta_sandbox.v1"
PROVIDER = "meta_tdf_sandbox_v1"
_CONTACT = re.compile(r"^[1-9][0-9]{6,14}$")
_VERSION = re.compile(r"^v[1-9][0-9]{0,2}\.0$")
MAX_GRAPH_BYTES = 64 * 1024


class PilotError(RuntimeError):
    def __init__(self, code, status=503):
        self.code, self.status = code, status
        super().__init__(code)


class AnyPerson:
    """Who may write to the organization's real number: any well-formed phone.

    Stands where the test number has its closed list of testers; it holds nobody."""
    def __contains__(self, contact):
        return isinstance(contact, str) and _CONTACT.fullmatch(contact) is not None

    def __eq__(self, other):
        return isinstance(other, AnyPerson)

    __hash__ = None

    def __iter__(self):
        return iter(())

    def __len__(self):
        return 0


def live_number(config):
    """(waba, phone) of the organization's real number, only when it is switched on and complete.

    Same Meta app and same app secret as the test number: only the account and the number change.
    It can never be the test number, nor a number of another organization: the stored sender must
    belong to this tenant, in the production environment (see binding_loader)."""
    if config.get("META_TDF_LIVE_ENABLED") is not True:
        return None
    waba, phone = config.get("META_TDF_LIVE_WABA_ID"), config.get("META_TDF_LIVE_PHONE_NUMBER_ID")
    if any(not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{5,24}", value) for value in (waba, phone)):
        return None
    return None if waba == TEST_WABA or phone == TEST_PHONE else (waba, phone)


def live_settings(config):
    live = live_number(config)
    if live is None:
        raise PilotError("tdf_live_number_disabled", 404)
    values = {name: config.get("META_TDF_SANDBOX_" + name) for name in ("APP_ID", "APP_SECRET", "GRAPH_VERSION")}
    if (values["APP_ID"] != TEST_APP or not isinstance(values["APP_SECRET"], str) or not 16 <= len(values["APP_SECRET"]) <= 4096
            or not isinstance(values["GRAPH_VERSION"], str) or not _VERSION.fullmatch(values["GRAPH_VERSION"])):
        raise PilotError("tdf_live_configuration_incomplete")
    return {**values, "WABA_ID": live[0], "PHONE_NUMBER_ID": live[1], "ENVIRONMENT": "production",
            "RECIPIENTS": AnyPerson(), "REPLY_RECIPIENTS": {}}


def current_settings(cfg):
    """The same number's settings as they are now: switching it off stops the next send."""
    return live_settings(current_app.config) if cfg.get("ENVIRONMENT") == "production" else settings(current_app.config)


def _on_live_number():
    return getattr(g, "tdf_live_number", False) is True


def settings(config):
    """Strict backend config, no global access-token/legacy transport fallback."""
    if config.get("META_TDF_SANDBOX_ENABLED") is not True:
        raise PilotError("tdf_sandbox_disabled", 404)
    values = {name: config.get("META_TDF_SANDBOX_" + name) for name in
              ("APP_ID", "WABA_ID", "PHONE_NUMBER_ID", "APP_SECRET", "VERIFY_TOKEN", "RECIPIENTS", "GRAPH_VERSION")}
    if (values["APP_ID"], values["WABA_ID"], values["PHONE_NUMBER_ID"]) != (TEST_APP, TEST_WABA, TEST_PHONE):
        raise PilotError("tdf_sandbox_resource_mismatch")
    if (not isinstance(values["APP_SECRET"], str) or not 16 <= len(values["APP_SECRET"]) <= 4096
            or not isinstance(values["VERIFY_TOKEN"], str) or not 16 <= len(values["VERIFY_TOKEN"]) <= 256
            or not isinstance(values["GRAPH_VERSION"], str) or not _VERSION.fullmatch(values["GRAPH_VERSION"])
            or not isinstance(values["RECIPIENTS"], (list, tuple)) or not 1 <= len(values["RECIPIENTS"]) <= 5
            or any(not isinstance(value, str) or not _CONTACT.fullmatch(value) for value in values["RECIPIENTS"])
            or len(set(values["RECIPIENTS"])) != len(values["RECIPIENTS"])):
        raise PilotError("tdf_sandbox_configuration_incomplete")
    raw_mapping = config.get("META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON")
    mapping = {}
    if raw_mapping is not None:
        try:
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("duplicate key")
                    result[key] = value
                return result
            if not isinstance(raw_mapping, str) or not 0 < len(raw_mapping.encode("utf-8")) <= 1024:
                raise ValueError("bounded JSON required")
            mapping = json.loads(raw_mapping, object_pairs_hook=unique)
            # One exact association per allowed tester (Meta's test list keeps the
            # number as it was registered, e.g. without Argentina's mobile 9).
            targets = list(mapping.values()) if isinstance(mapping, dict) else []
            if (not isinstance(mapping, dict) or not 1 <= len(mapping) <= len(values["RECIPIENTS"])
                    or not set(mapping) <= set(values["RECIPIENTS"])
                    or any(not isinstance(target, str) or not _CONTACT.fullmatch(target) for target in targets)
                    or len(set(targets)) != len(targets)):
                raise ValueError("exact tester associations required")
        except (ValueError, TypeError, UnicodeError):
            raise PilotError("tdf_sandbox_reply_mapping_invalid") from None
    values["REPLY_RECIPIENTS"] = mapping
    return values


def _reply_recipient(contact, cfg):
    """Inbound canonical identity stays strict; outbound uses only explicit config.

    Deployment prepares this private mapping from Meta's accepted contacts.input
    association. No prefix conversion or inference is performed by the pilot.
    """
    if contact not in cfg["RECIPIENTS"]:
        raise PilotError("tdf_sandbox_recipient_not_allowed", 403)
    configured = cfg["REPLY_RECIPIENTS"].get(contact, contact)
    learned = None if cfg.get("ENVIRONMENT") == "production" else _LEARNED_RECIPIENT.get(contact)
    # Only another spelling of the very same Argentine line can be learned.
    return learned if learned is not None and learned in argentine_spellings(configured) else configured


# Argentina's mobile numbers are written with or without the 9 after 54: both
# reach the same line, but Meta's test list accepts only the spelling it stored
# (error 131030 otherwise). Learned per server instance after one accepted retry.
_LEARNED_RECIPIENT = {}
NOT_IN_ALLOWED_LIST = "131030"


def argentine_spellings(number):
    """Other spellings Meta may have stored for the same Argentine mobile line:
    with or without the 9, or with 15 after the area code (2, 3 or 4 digits).
    Meta's test number only reaches its own allowed list, so a wrong split can
    never reach a stranger; the first accepted one is kept."""
    if not isinstance(number, str) or not number.isdigit() or not number.startswith("54"):
        return []
    national = number[3:] if number.startswith("549") and len(number) == 13 else number[2:]
    if len(national) != 10:
        return []
    found = []
    for candidate in ("54" + national, "549" + national,
                      *("54" + national[:size] + "15" + national[size:] for size in (4, 3, 2))):
        if candidate != number and candidate not in found:
            found.append(candidate)
    return found


def _spellings(number, cfg):
    """Only the test number has an allowed list to match; on the real one a person is answered as they wrote."""
    return [] if cfg.get("ENVIRONMENT") == "production" else argentine_spellings(number)


def argentine_twin(number):
    """54 9 AAAA NNNNNN <-> 54 AAAA NNNNNN for the same Argentine mobile line, or None."""
    if not isinstance(number, str) or not number.isdigit():
        return None
    if number.startswith("549") and len(number) == 13:
        return "54" + number[3:]
    if number.startswith("54") and not number.startswith("549") and len(number) == 12:
        return "549" + number[2:]
    return None


def _graph_request(method, url, **kwargs):
    """Fixed HTTPS, bounded body, no retries/proxies/redirects or URL logging.

    http.client keeps debug logging explicitly off. In particular, Meta's
    input_token query is never passed through urllib3's URL debug logger.
    """
    parsed = urlsplit(url)
    if (method not in {"GET", "POST"} or parsed.scheme != "https"
            or parsed.netloc != "graph.facebook.com" or parsed.query or parsed.fragment
            or not parsed.path.startswith("/") or kwargs.get("verify") is not True
            or kwargs.get("allow_redirects") is not False):
        raise PilotError("tdf_meta_transport_invalid")
    query = kwargs.get("params")
    path = parsed.path + ("?" + urlencode(query) if query else "")
    body = json.dumps(kwargs["json"], separators=(",", ":"), allow_nan=False).encode() if "json" in kwargs else None
    # A caller may ask for less time than the fixed bounds, never for more.
    limits = kwargs.get("timeout")
    short = (isinstance(limits, tuple) and len(limits) == 2
             and all(type(value) is float and 0 < value for value in limits))
    connect_limit, read_limit = (min(3.0, limits[0]), min(10.0, limits[1])) if short else (3.0, 10.0)
    connection = http.client.HTTPSConnection("graph.facebook.com", timeout=connect_limit,
                                             context=ssl.create_default_context())
    connection.set_debuglevel(0)
    deadline = time.monotonic() + connect_limit + read_limit
    try:
        connection.connect()
        connection.sock.settimeout(read_limit)
        connection.request(method, path, body=body, headers=kwargs.get("headers", {}))
        response = connection.getresponse()
        chunks, size = [], 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PilotError("tdf_meta_transport_timeout")
            if connection.sock is not None:
                connection.sock.settimeout(min(read_limit, remaining))
            chunk = response.read1(8192)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_GRAPH_BYTES:
                raise PilotError("tdf_meta_response_too_large")
            chunks.append(chunk)
        return SimpleNamespace(status_code=response.status, content=b"".join(chunks))
    finally:
        connection.close()


def _json_response(response):
    if type(response.status_code) is not int or not 200 <= response.status_code < 300:
        raise PilotError("tdf_meta_authority_unavailable")
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result
        value = json.loads(response.content.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except Exception:
        raise PilotError("tdf_meta_authority_invalid") from None


class GraphAuthority:
    """Read token app/scopes, WABA membership and subscribed app for this request."""
    def __init__(self, cfg, now, request_adapter=_graph_request):
        self.cfg, self.now, self.request_adapter, self.cache = cfg, now, request_adapter, {}

    def __call__(self, sender, credential):
        cache_key = (sender, credential.revision, hashlib.sha256(credential.access_token.encode()).digest())
        if cache_key in self.cache:
            return self.cache[cache_key]
        base = "https://graph.facebook.com/" + self.cfg["GRAPH_VERSION"] + "/"
        def get(path, token, params=None):
            try:
                return _json_response(self.request_adapter("GET", base + path,
                    headers={"Authorization": "Bearer " + token}, params=params,
                    timeout=(3.0, 10.0), allow_redirects=False, verify=True))
            except PilotError:
                raise
            except Exception:
                raise PilotError("tdf_meta_authority_unavailable") from None
        # Meta's debug endpoint requires input_token; never log request URLs/errors.
        observed = get("debug_token", TEST_APP + "|" + self.cfg["APP_SECRET"],
                       {"input_token": credential.access_token}).get("data", {})
        if (not isinstance(observed, dict) or observed.get("is_valid") is not True
                or observed.get("app_id") != sender.app_id
                or not isinstance(observed.get("scopes"), list)
                or not {"whatsapp_business_messaging", "whatsapp_business_management"}.issubset(observed["scopes"])
                or type(observed.get("expires_at")) is not int
                or (observed["expires_at"] != 0 and observed["expires_at"] <= self.now)):
            raise PilotError("tdf_meta_token_authority_invalid")
        phones = get(sender.waba_id + "/phone_numbers", credential.access_token,
                     {"fields": "id", "limit": "100"}).get("data")
        if not isinstance(phones, list) or len([row for row in phones
                if isinstance(row, dict) and row.get("id") == sender.phone_number_id]) != 1:
            raise PilotError("tdf_meta_phone_membership_invalid")
        apps = get(sender.waba_id + "/subscribed_apps", credential.access_token).get("data")
        if not isinstance(apps, list) or len([row for row in apps if isinstance(row, dict)
                and isinstance(row.get("whatsapp_business_api_data"), dict)
                and row["whatsapp_business_api_data"].get("id") == sender.app_id]) != 1:
            raise PilotError("tdf_meta_subscription_missing")
        expiry = min(credential.expires_at, self.now + 60)
        if observed["expires_at"]:
            expiry = min(expiry, observed["expires_at"])
        authority = cloud.VerifiedMetaAuthority(sender, credential.revision,
            self.cfg["GRAPH_VERSION"], self.now, expiry, True, True)
        self.cache[cache_key] = authority
        return authority


def binding_loader(cfg, now, authority):
    def load():
        current_now = now() if callable(now) else now
        return cloud.resolve_sender(phone_number_id=cfg["PHONE_NUMBER_ID"],
            app_id=cfg["APP_ID"], waba_id=cfg["WABA_ID"], environment=cfg.get("ENVIRONMENT", "sandbox"), now=current_now,
            app_config=current_app.config, authority_verifier=authority,
            expected_tenant_id=TENANT_ID)
    return load


def _pseudonym(value, cfg):
    return hmac.new(cfg["APP_SECRET"].encode(), value.encode(), hashlib.sha256).hexdigest()


def _contact_key(event, cfg):
    if event.contact_identity is None:
        return _pseudonym(event.contact, cfg)
    # BSUID continuity is namespaced by the authenticated test sender. A phone
    # without its association cannot reconcile a different BSUID's receipt.
    material = [event.sender.tenant_id, event.sender.app_id, event.sender.waba_id,
                event.sender.phone_number_id, event.contact_identity.user_id]
    return _pseudonym(json.dumps(material, separators=(",", ":")), cfg)


def _semantic_digest(event, cfg):
    values = [event.message_id, event.contact, event.content_type,
        event.text, event.selection, event.location, event.status, event.error_codes]
    if event.contact_identity is not None:
        # Retain the authenticated association in the durable digest only; no
        # raw BSUID/phone/name is written to receipt payloads or metadata.
        values.extend([event.contact_identity.user_id, event.contact_identity.parent_user_id])
    if event.content_type == "audio":
        values.extend(["meta_audio_v1", event.media_id, event.media_mime_type, event.media_sha256])
    material = json.dumps(values,
        separators=(",", ":"), ensure_ascii=False)
    return _pseudonym(material, cfg)


def _claim(event, cfg):
    digest = _semantic_digest(event, cfg)
    existing = db.session.scalar(select(WebhookDelivery).where(
        WebhookDelivery.provider == PROVIDER, WebhookDelivery.event_id == event.event_key))
    if existing is not None:
        if not hmac.compare_digest(existing.payload_digest, digest):
            raise PilotError("tdf_meta_event_conflict", 409)
        return None
    row = WebhookDelivery(provider=PROVIDER, event_id=event.event_key,
        event_type="tdf_sandbox_" + event.kind, payload_digest=digest, status="processing")
    db.session.add(row)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        # Only a genuine unique-key race may replay. Other storage failures
        # must not recurse/retry indefinitely or claim the webhook was stored.
        existing = db.session.scalar(select(WebhookDelivery).where(
            WebhookDelivery.provider == PROVIDER, WebhookDelivery.event_id == event.event_key))
        if existing is None:
            raise PilotError("tdf_meta_receipt_unavailable") from None
        if not hmac.compare_digest(existing.payload_digest, digest):
            raise PilotError("tdf_meta_event_conflict", 409)
        return None
    return row


def _previous_context(contact_key, sender_id):
    row = db.session.scalar(select(MessagingEventLedger).where(
        MessagingEventLedger.tenant_id == TENANT_ID,
        MessagingEventLedger.provider == PROVIDER,
        MessagingEventLedger.provider_sender_id == sender_id,
        MessagingEventLedger.event_type == "tdf_sandbox_reply",
        MessagingEventLedger.request_id == contact_key,
        MessagingEventLedger.external_status.in_(["accepted", "sent", "delivered", "read"])
    ).order_by(MessagingEventLedger.id.desc()).limit(1))
    return (row.metadata_json or {}).get("knowledge_context", {}) if row else {}


CANNOT_OPEN = ("Por este medio no puedo abrir fotos, videos ni documentos, y no los guardo.\n"
               "Escribí tu consulta o mandá un audio. También podés escribir MENÚ para ver los temas.")
SOURCES_NOTICE = "Para consultar las referencias de esta orientación, escribí FUENTES."
BRIEF_FOOTER = "Escribí MENÚ para volver o FUENTES para ver las referencias."
BRIEF_FOOTER_NO_SOURCES = "Escribí MENÚ para volver."


def _compose_menu_answer(parts, buttons, brief=False):
    """Reserve complete choices/notices before shortening explanatory text.

    `brief`: the welcome already explained FUENTES and MENÚ in full, so every later
    message carries one short line instead of repeating both (UX review, 16/12:
    with a screen reader the same block was heard in every message)."""
    choices = []
    for button in buttons:
        code = button.get("reply_code")
        prefix = str(code) + ". " if code else "- "
        choices.append(prefix + str(button.get("texto") or "Opción"))
    instructions = ("Podés responder con el número o tus palabras. Escribí MENÚ para volver."
                    if any(button.get("reply_code") for button in buttons) else
                    "Podés escribir tu consulta con tus palabras. Escribí MENÚ para volver.")
    notices = parts["notices"]
    if brief:
        kept = [line for line in notices.split("\n\n") if line and line != SOURCES_NOTICE]
        instructions = BRIEF_FOOTER if SOURCES_NOTICE in notices else BRIEF_FOOTER_NO_SOURCES
        notices = "\n\n".join(kept)
    reserved = "\n\n".join(part for part in (notices, "\n".join(choices), instructions) if part)
    if len(reserved) > 4096:
        return None
    complete = "\n\n".join(part for part in (parts["text"], *parts["links"], reserved) if part)
    acronyms = parts.get("acronyms") or ""
    updated = parts.get("updated") or ""
    # «Siglas» and «Actualizado el…» help reading, but never cost the interactive list
    # (body up to 1024) nor a complete answer: they are the first parts to give way,
    # the date before the acronyms.
    limit = 1024 if len(complete) <= 1024 else 4096
    for with_acronyms, with_date in ((True, True), (True, False), (False, True)):
        if (with_acronyms and not acronyms) or (with_date and not updated):
            continue
        extended = "\n\n".join(part for part in (parts["text"], updated if with_date else "",
            acronyms if with_acronyms else "", *parts["links"], reserved) if part)
        if len(extended) <= limit:
            return extended
    if len(complete) <= 4096:
        return complete
    # Links are atomic: none can become a partial URL after abbreviation.
    more = "Información completa: https://www.chatboc.ar/t/tierra-del-fuego"
    suffix = more + "\n\n" + reserved
    budget = 4096 - len(suffix) - 2
    if budget < 0:
        return None
    text = parts["text"][:budget]
    if len(text) < len(parts["text"]) and text and not text[-1].isspace():
        text = re.sub(r"\S+$", "", text)
    return "\n\n".join(part for part in (text.rstrip(), suffix) if part)


NEWS_FLAG = "META_TDF_SANDBOX_NEWS_OPT_IN_ENABLED"
FLOW_MENU = {"tdf_flow": "CONSULTA"}
FLOW_SCREEN = "CONSULTA"
FLOW_CTA = "Elegir ciudad y tema"


def _slug(value):
    from services.institutional_assistant_content import _plain
    return re.sub(r"[^a-z0-9]+", "-", _plain(value)).strip("-")


def _flow_choice(tenant, selection, context):
    """City and topic chosen in the Flow, checked against the published knowledge."""
    try:
        chosen = json.loads(selection[len("flow:"):])
        state = read_state(tenant, public=True)
    except (ValueError, ContentError):
        return "menu", clear_source_scope(context)
    if not isinstance(chosen, dict) or not state:
        return "menu", clear_source_scope(context)
    next_context = dict(context) if isinstance(context, dict) else {}
    place = next((item["label"] for item in state["bundle"].get("localities") or []
                  if _slug(item["label"]) == chosen.get("ciudad")), None)
    if place is not None:
        knowledge = next_context.get("institutional_knowledge")
        next_context["institutional_knowledge"] = {**(knowledge if isinstance(knowledge, dict) else {}), "locality": place}
    topic = chosen.get("tema")
    if not isinstance(topic, str) or topic not in state["bundle"]["nodes"]:
        return "menu", next_context
    return "knowledge:" + state["revision"][:16] + ":" + topic, next_context


FEEDBACK_HINT = "¿Te sirvió esta respuesta? Respondé SÍ o NO."
FEEDBACK_PENDING = "institutional_feedback_pending"
# The same question as two options of the list: a tap instead of a typed word.
FEEDBACK_ROWS = {"pref:helpful-yes": True, "pref:helpful-no": False}
FEEDBACK_CHOICES = ({"action_id": "pref:helpful-yes", "texto": "Sí, me sirvió"},
                    {"action_id": "pref:helpful-no", "texto": "No me sirvió"})


# After a «no»: one more tap says what was wrong, and each reason gets its own next step.
# Only the reason is kept, as a fixed word: nothing the person writes.
FEEDBACK_WHY_PENDING = "institutional_feedback_why"
FEEDBACK_WHY_TEXT = ("Gracias por avisarnos. ¿Qué pasó con la respuesta?\n"
                     "1. No la entendí\n2. Faltaba información\n3. Buscaba otra cosa")
# Labels of twenty characters at most: they are buttons on screen, never cut short.
FEEDBACK_WHY = (("1", "pref:why-unclear", "unclear", "No la entendí"),
                ("2", "pref:why-incomplete", "incomplete", "Faltaba información"),
                ("3", "pref:why-other", "off_topic", "Buscaba otra cosa"))
FEEDBACK_WHY_ROWS = {row[1]: row[2] for row in FEEDBACK_WHY}
FEEDBACK_WHY_CHOICES = tuple({"action_id": row[1], "texto": row[3]} for row in FEEDBACK_WHY)
FEEDBACK_WHY_NEXT = {
    "unclear": "Anotado. Para que te la explique con palabras más fáciles, escribí MÁS SIMPLE. Para escucharla, escribí ESCUCHAR.",
    "incomplete": "Anotado: lo vamos a revisar. Para hablar con una oficina, escribí 0 y te muestro los contactos por ciudad.",
    "off_topic": "Anotado. Contame con otras palabras qué necesitás, o escribí MENÚ para ver todos los temas.",
}


def _feedback_reason(event, context, tenant):
    """The tap (or 1, 2, 3) after «No me sirvió». Any other message drops the question and goes on."""
    pending = context.get(FEEDBACK_WHY_PENDING) if isinstance(context, dict) else None
    tapped = FEEDBACK_WHY_ROWS.get(getattr(event, "selection", None)) if event.content_type == "interactive" else None
    if tapped is not None and not isinstance(pending, dict):
        return "Gracias por avisarnos. Escribí MENÚ para ver otros temas.", context, None, ()
    if not isinstance(pending, dict):
        return None
    word = " ".join(str(event.text or "").split()).strip(".") if event.content_type == "text" else ""
    reason = tapped or next((row[2] for row in FEEDBACK_WHY if word == row[0]), None)
    if reason is None:
        return None
    from services.institutional_assistant_metrics import record_feedback_reason
    record_feedback_reason(tenant.id, tenant.tipo, "whatsapp", pending.get("revision"), pending.get("node_id"), reason)
    following = dict(context)
    following.pop(FEEDBACK_WHY_PENDING, None)
    # The answer stays in scope, so MÁS SIMPLE and ESCUCHAR act on it.
    return FEEDBACK_WHY_NEXT[reason], following, None, ()


def _answer_feedback(event, context, tenant):
    """A SÍ or NO right after an answer that asked for it: counted once, anonymously.

    Only the topic, the knowledge revision and yes/no are kept (as on the web)."""
    pending = context.get(FEEDBACK_PENDING) if isinstance(context, dict) else None
    tapped = FEEDBACK_ROWS.get(getattr(event, "selection", None)) if event.content_type == "interactive" else None
    if tapped is not None and not isinstance(pending, dict):
        # A row of an older message: thanked, counted only when the question is still open.
        return "Gracias por avisarnos. Escribí MENÚ para ver otros temas.", clear_source_scope(context), None, ()
    if (event.content_type != "text" and tapped is None) or not isinstance(pending, dict):
        return None
    word = " ".join(str(event.text or "").split()).casefold().strip(".!¡")
    helpful = tapped if tapped is not None else {"si": True, "sí": True, "no": False}.get(word)
    if helpful is None:
        return None
    from services.institutional_assistant_metrics import record_answer_feedback
    record_answer_feedback(tenant.id, tenant.tipo, "whatsapp", pending.get("revision"), pending.get("node_id"), helpful)
    next_context = dict(context)
    next_context.pop(FEEDBACK_PENDING, None)
    if helpful:
        return "Gracias por avisarnos. Escribí MENÚ para ver otros temas.", next_context, None, ()
    next_context[FEEDBACK_WHY_PENDING] = {"revision": pending.get("revision"), "node_id": pending.get("node_id")}
    return FEEDBACK_WHY_TEXT, next_context, None, FEEDBACK_WHY_CHOICES


KEEP_NUMBER_FLAG = "META_TDF_SANDBOX_KEEP_NUMBER_ENABLED"
NUMBER_NOTICE = ("🔒 Guardamos tu número de WhatsApp para poder responderte y mejorar este servicio. "
                 "Si preferís que lo borremos, escribí BORRAR.")
_ERASE_COMMANDS = {"borrar", "borrar mi numero", "borrar mi número"}
_INTERACTIVE_BODY_MAX = 1024


def _erase_key(event, cfg):
    return "no_store:" + _pseudonym(str(event.contact), cfg)


def _number_kept_off(event, cfg):
    return db.session.scalar(select(ConsentLedger.id).where(
        ConsentLedger.tenant_id == TENANT_ID, ConsentLedger.contact_key == _erase_key(event, cfg),
        ConsentLedger.status == "no_store").limit(1)) is not None


def _erase_number_requested(event):
    return (current_app.config.get(KEEP_NUMBER_FLAG) is True
            and " ".join(str(event.text or "").split()).casefold().strip(".!¡") in _ERASE_COMMANDS)


def _erase_number(event, context, cfg):
    """BORRAR: forget the number now and never keep it again for this pilot.

    Removes the stored number and any news sign-up for it, and records the
    choice under a keyed pseudonym so the number itself is not kept to honour it."""
    if current_app.config.get(KEEP_NUMBER_FLAG) is not True or event.content_type != "text":
        return None
    if " ".join(str(event.text or "").split()).casefold().strip(".!¡") not in _ERASE_COMMANDS:
        return None
    WhatsAppContactState.query.filter_by(tenant_id=TENANT_ID, recipient=str(event.contact)).delete(
        synchronize_session=False)
    ConsentLedger.query.filter_by(tenant_id=TENANT_ID, contact_key=str(event.contact)).delete(
        synchronize_session=False)
    if not _number_kept_off(event, cfg):
        db.session.add(ConsentLedger(tenant_id=TENANT_ID, contact_key=_erase_key(event, cfg), channel="whatsapp",
            status="no_store", source="tdf_whatsapp_assistant",
            evidence_payload={"contract": CONTRACT, "command": "borrar"}))
    db.session.commit()
    return ("Listo. Borramos tu número y no lo vamos a guardar. Podés seguir consultando cuando quieras.",
            clear_source_scope(context), None, ())


def _keep_number(event, body, buttons, cfg, now):
    """Keep the number (for statistics and to reach the person back), with notice.

    The first time, the reply carries the notice and how to erase it; the number
    is stored only once that notice is actually sent with the reply."""
    if current_app.config.get(KEEP_NUMBER_FLAG) is not True or _number_kept_off(event, cfg):
        return body
    row = WhatsAppContactState.query.filter_by(tenant_id=TENANT_ID, provider_sender_id=None,
                                               recipient=str(event.contact)).first()
    if row is not None:
        row.last_inbound_at = now
        db.session.add(row)
        db.session.commit()
        return body
    noticed = f"{NUMBER_NOTICE}\n\n{body}"
    if buttons and len(noticed) > _INTERACTIVE_BODY_MAX:
        return body
    db.session.add(WhatsAppContactState(tenant_id=TENANT_ID, provider_sender_id=None,
                                        recipient=str(event.contact), last_inbound_at=now))
    db.session.commit()
    return noticed


NEWS_HINT = "📣 Para recibir avisos de eventos y trámites, escribí NOVEDADES."

# Accessible mode (screen-reader review, TDF, December 2026). With TalkBack or
# VoiceOver, emoji are read by name ("tarjeta de identificación") and lists or
# buttons open extra panels. On request the conversation gets plain text only:
# no emoji, no list or buttons, options numbered in the text. The preference
# travels in the conversation context (keyed by the pseudonym, never the number).
ACCESSIBLE_KEY = "accessible_mode"
ACCESSIBLE_ON = {"accesible", "modo accesible", "lector", "lector de pantalla", "solo texto", "sin emojis",
                 "sin botones", "soy ciego", "soy ciega", "no veo"}
ACCESSIBLE_OFF = {"modo normal", "con botones", "con emojis", "salir del modo accesible"}
VOICE_KEY = "voice_replies"
VOICE_ON = {"audio", "con audio", "en audio", "respondeme con audio", "respuestas en audio", "mandame audio",
            "mandame audios", "quiero audio", "leemelo", "leeme"}
VOICE_OFF = {"sin audio", "sin audios", "no audio", "no mandes audio"}
VOICE_ON_TEXT = ("Listo: después de cada respuesta te mando también un audio con la misma información. "
                 "Para dejar de recibirlos, escribí SIN AUDIO.\n\nEscribí MENÚ para ver los temas.")
VOICE_OFF_TEXT = "Listo, ya no te mando audios. Para volver a recibirlos, escribí AUDIO."
# Pictogram boards: WhatsApp lists cannot carry pictures, so the options also go
# as one image with numbers and pictograms (people who read with difficulty).
PICTO_KEY = "pictogram_boards"
PICTO_ON = {"pictogramas", "con pictogramas", "tablero", "tablero de pictogramas", "dibujos", "con dibujos",
            "imagenes", "con imagenes", "pictos"}
PICTO_OFF = {"sin pictogramas", "sin dibujos", "sin tablero", "sin imagenes", "sin pictos"}
PICTO_ON_TEXT = ("Listo: cuando haya opciones, te mando también un tablero con dibujos y números. "
                 "Respondé con el número de lo que quieras. Para dejar de recibirlo, escribí SIN PICTOGRAMAS.\n\n"
                 "Escribí MENÚ para ver los temas.")
PICTO_OFF_TEXT = "Listo, ya no te mando el tablero con dibujos. Para volver a recibirlo, escribí PICTOGRAMAS."
PICTO_CAPTION = "Tablero de opciones: respondé con el número."
# First «hola»: a short question about how to answer, before the big menu, so
# nobody has to guess words like AUDIO or PICTOGRAMAS (TDF, 9/12).
ASK_STYLE_ON_GREETING = True
STYLE_JUST_CHOSEN = "answer_style_just_chosen"
PROFILE_ASKED = "answer_style_asked"
PROFILE_PENDING = "answer_style_pending"
PROFILE_AGAIN = {"preferencias", "preferencia", "como responder", "como me respondes", "cambiar preferencias",
                 "elegir como responder", "modo de respuesta"}
PROFILE_CHOICES = (
    ("1", "pref:style-text", "📝 Leer en texto", None, "Listo: te respondo en texto."),
    ("2", "pref:style-audio", "🔊 Escuchar en audio", VOICE_KEY,
     "Listo: cada respuesta te llega también como nota de voz."),
    ("3", "pref:style-pictos", "🖼️ Ver con dibujos", PICTO_KEY,
     "Listo: cuando haya opciones, te mando también un tablero con números y dibujos."),
    ("4", "pref:style-reader", "🦯 Uso lector de pantalla", ACCESSIBLE_KEY,
     "Listo: te respondo solo con texto, sin emojis ni botones. Elegí escribiendo el número."),
)
PROFILE_TEXT = ("Hola, soy Conversa TDF 👋\n\n"
                "Antes de empezar: ¿cómo te resulta más cómodo que te responda?\n\n"
                "1. 📝 Leer en texto\n2. 🔊 Escuchar en audio\n3. 🖼️ Ver con dibujos (pictogramas)\n"
                "4. 🦯 Uso lector de pantalla\n\n"
                "Respondé con el número o tocá «Elegir». Lo podés cambiar cuando quieras escribiendo ACCESIBILIDAD.")
ACCESSIBLE_HINT = ("Si usás lector de pantalla, escribí ACCESIBLE: te respondo solo con texto, "
                   "sin emojis ni botones.")
# The options are shown, not hidden behind words nobody knows (TDF, 9/12):
# a block on the opening menu, two rows in its list, and ESCUCHAR under answers.
VOICE_ONCE_KEY = "voice_once"
LISTEN_ONCE = {"escuchar", "escuchala", "escucharla", "escuchar respuesta", "leer", "leela", "leerla"}
LISTEN_ONCE_TEXT = "🔊 Te mando en audio la última respuesta."
LISTEN_NOTHING_TEXT = ("Todavía no hay una respuesta para escuchar. Hacé tu consulta o escribí MENÚ, "
                       "y después escribí ESCUCHAR.")
LISTEN_HINT = "🔊 Para escuchar esta respuesta, escribí ESCUCHAR."
# Someone who asks with a voice note probably prefers to listen too: the answer goes in text
# and also as a voice note, unless they said SIN AUDIO or use the screen-reader mode.
VOICE_DECLINED = "voice_declined"
VOICE_AUTO_TOLD = "voice_auto_told"
VOICE_AUTO_HINT = "🔊 Como mandaste un audio, te respondo también con un audio. Si no los querés, escribí SIN AUDIO."
SIMPLE_HINT = "🧩 Para que te la explique con palabras más fáciles, escribí MÁS SIMPLE."
PREF_ROWS = {"pref:accessible": "accesible", "pref:audio": "audio", "pref:audio-off": "sin audio",
             "pref:listen": "escuchar"}
SIMPLE_ROW = "pref:simple"
PREF_ACTIONS = {*PREF_ROWS, SIMPLE_ROW, "pref:style-text", "pref:style-audio", "pref:style-pictos",
                "pref:style-reader", *FEEDBACK_ROWS, *FEEDBACK_WHY_ROWS}


_GREETING = re.compile(
    r"(?:hola+|holis|buenas|buen dia|buenos dias|buenas tardes|buenas noches|hey)"
    r"(?: (?:hola+|buenas|buen dia|buenos dias|buenas tardes|buenas noches|que tal|como estas|como va))*")


def is_greeting(question):
    """«Hola!», «Hola, buen día», «buenas tardes»: punctuation and accents do not
    matter (TDF, 9/12: «Hola!» got the unknown-question answer)."""
    from services.institutional_assistant_content import _command_text
    return isinstance(question, str) and len(question) <= 60 and \
        _GREETING.fullmatch(_command_text(question)) is not None


def accessibility_menu_hint(context):
    """What the opening menu says about reading and listening (short: the list must fit)."""
    context = context if isinstance(context, dict) else {}
    if context.get(PROFILE_ASKED):
        # The person already chose how to be answered: one short line, not the whole list.
        return ("♿ Para cambiar cómo te respondo (texto, audio, dibujos o lector de pantalla), escribí "
                "ACCESIBILIDAD. También podés escribir ESCUCHAR o MÁS SIMPLE, o mandarme un audio.")
    lines = ["♿ Accesibilidad:"]
    if not context.get(ACCESSIBLE_KEY):
        lines.append("• ACCESIBLE: solo texto, para lector de pantalla")
    lines.append("• SIN AUDIO: dejar de recibir audios" if context.get(VOICE_KEY)
                 else "• AUDIO: cada respuesta también en nota de voz")
    lines.append("• ESCUCHAR: la última respuesta en audio")
    lines.append("• MÁS SIMPLE: la respuesta con palabras fáciles")
    lines.append("• SIN PICTOGRAMAS: dejar de recibir el tablero con dibujos" if context.get(PICTO_KEY)
                 else "• PICTOGRAMAS: las opciones también con dibujos")
    lines.append("También podés mandarme un audio en vez de escribir.")
    return "\n".join(lines)


MENU_SEEN = "full_menu_seen"
TEXT_ONCE_KEY = "text_once"
ACCESSIBILITY_WORDS = {"accesibilidad", "opciones de accesibilidad", "ayuda de accesibilidad", "accesible opciones"}
TEXT_AGAIN = {"texto", "ver texto", "leer texto", "en texto", "escrito", "por escrito", "mostrame el texto"}
AFTER_VOICE_NO_OPTIONS = "Escribí TEXTO para leer esta respuesta. Escribí MENÚ para ver los temas."
AFTER_VOICE_OPTIONS = "Respondé con el número. Escribí TEXTO para leer esta respuesta."


def without_pictograms(text):
    """Screen readers say emoji aloud («tarjeta de crédito» for RUPE): Gonzalo, 9/12."""
    return re.sub(r"[ \t]{2,}", " ", _PICTOGRAMS.sub("", str(text))).replace(" \n", "\n").strip()


def numbered_options(buttons, plain=False):
    lines = []
    for choice in buttons or ():
        if not isinstance(choice, dict) or not choice.get("texto"):
            continue
        label = without_pictograms(choice["texto"]) if plain else " ".join(str(choice["texto"]).split())
        code = choice.get("reply_code")
        lines.append((str(code) + ". " if code else "• ") + label)
    return "\n".join(lines)


def short_menu(buttons, context):
    """MENÚ after the first time: only the topics (TalkBack review, 9/12)."""
    plain = isinstance(context, dict) and (context.get(VOICE_KEY) or context.get(ACCESSIBLE_KEY))
    options = numbered_options([b for b in buttons or () if isinstance(b, dict)
                                and str(b.get("action_id", "")).startswith("knowledge:")], plain=plain)
    return ("Temas:\n" + options + "\n\nRespondé con el número o escribí tu consulta. "
            "Escribí ACCESIBILIDAD para las opciones de lectura y audio.\n" + city_line(context))


def accessibility_options(context):
    """One place for how to be answered. PREFERENCIAS and ACCESIBILIDAD used to be two
    nearly equal lists (Gonzalo, 11/12): both words now open this one."""
    context = context if isinstance(context, dict) else {}
    active = (ACCESSIBLE_KEY if context.get(ACCESSIBLE_KEY) else VOICE_KEY if context.get(VOICE_KEY)
              else PICTO_KEY if context.get(PICTO_KEY) else None)
    plain = bool(context.get(ACCESSIBLE_KEY) or context.get(VOICE_KEY))
    lines = ["Accesibilidad: ¿cómo te respondo?"]
    for code, _action, label, key, _confirmation in PROFILE_CHOICES:
        label = without_pictograms(label) if plain else label
        lines.append(code + ". " + label + (" (activo)" if key == active else ""))
    lines += ["", "Respondé con el número.", "",
              "En cualquier momento: ESCUCHAR repite la última respuesta en audio, MÁS SIMPLE la explica "
              "con palabras fáciles y MENÚ muestra los temas. También podés mandarme un audio."]
    return "\n".join(lines)


def accessibility_rows(context):
    context = context if isinstance(context, dict) else {}
    rows = []
    if not context.get(ACCESSIBLE_KEY):
        rows.append({"action_id": "pref:accessible", "texto": "♿ Modo accesible"})
    rows.append({"action_id": "pref:audio-off", "texto": "🔇 Sin audio"} if context.get(VOICE_KEY)
                else {"action_id": "pref:audio", "texto": "🔊 Respuestas en audio"})
    return rows
ACCESSIBLE_ON_TEXT = ("Listo, activé el modo accesible. Te respondo solo con texto, sin emojis ni botones. "
                      "Cada opción tiene un número: respondé con el número o con tus palabras. "
                      "También podés mandarme audios, y si escribís AUDIO te respondo además con un audio.\n\n"
                      "Escribí MENÚ para ver los temas. Para volver a los botones, escribí MODO NORMAL.")
ACCESSIBLE_OFF_TEXT = ("Listo, volví a las listas y los botones. Si usás lector de pantalla, escribí ACCESIBLE.\n\n"
                       "Escribí MENÚ para ver los temas.")
_PICTOGRAMS = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3\u2190-\u21FF\u2302]+")


def _command_words(text):
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", plain).split())


def _answer_style(event, context):
    """The first greeting asks how to answer; the choice opens the menu that way."""
    context = context if isinstance(context, dict) else {}
    selection = getattr(event, "selection", None) if event.content_type == "interactive" else None
    words = _command_words(event.text) if event.content_type == "text" else ""
    chosen = next((choice for choice in PROFILE_CHOICES
                   if selection == choice[1] or (context.get(PROFILE_PENDING) and words == choice[0])), None)
    if chosen is not None:
        _code, _action, _label, key, confirmation = chosen
        following = {k: v for k, v in context.items()
                     if k not in {PROFILE_PENDING, VOICE_KEY, PICTO_KEY, ACCESSIBLE_KEY}}
        if key:
            following[key] = True
        from dataclasses import replace
        body, menu_context, revision, buttons = _answer(
            replace(event, content_type="text", text="menu", selection=None), following)
        menu_context = {**(menu_context if isinstance(menu_context, dict) else {}),
                        **{k: following[k] for k in (PROFILE_ASKED, VOICE_KEY, PICTO_KEY, ACCESSIBLE_KEY)
                           if k in following}}
        menu_context[STYLE_JUST_CHOSEN] = True  # this choice replaces the previous preferences
        # The welcome already said hello: the menu goes on without greeting again.
        body = re.sub(r"^\s*Hola[^.!\n]*[.!]\s*", "", body, count=1)
        body = body[:1].upper() + body[1:]
        return "✅ " + confirmation + "\n\n" + body, menu_context, revision, buttons
    greeting = (ASK_STYLE_ON_GREETING and event.content_type == "text" and is_greeting(event.text)
                and not context.get(PROFILE_ASKED))
    again = event.content_type == "text" and (words in PROFILE_AGAIN or words in ACCESSIBILITY_WORDS)
    if greeting or again:
        rows = [{"action_id": action, "texto": label} for _code, action, label, _key, _text in PROFILE_CHOICES]
        return (accessibility_options(context) if again else PROFILE_TEXT,
                {**clear_source_scope(context), PROFILE_ASKED: True, PROFILE_PENDING: True}, None, rows)
    return None


def _accessibility_command(event, context):
    """ACCESIBLE / MODO NORMAL / AUDIO / ESCUCHAR: answered here, before any other flow."""
    style = _answer_style(event, context)
    if style is not None:
        return style
    if event.content_type == "interactive" and getattr(event, "selection", None) in PREF_ROWS:
        words = PREF_ROWS[event.selection]
    elif event.content_type != "text":
        return None
    else:
        words = _command_words(event.text)
    if words in TEXT_AGAIN:
        scope = context.get(SOURCE_SCOPE) if isinstance(context, dict) else None
        if not isinstance(scope, dict) or not scope.get("node_ids") or not scope.get("revision"):
            return LISTEN_NOTHING_TEXT.replace("ESCUCHAR", "TEXTO"), clear_source_scope(context), None, ()
        from dataclasses import replace
        node = scope["node_ids"][0]
        body, again, revision, buttons = _answer(
            replace(event, content_type="interactive", text=None,
                    selection="knowledge:" + scope["revision"][:16] + ":" + node),
            {**context, VOICE_KEY: False})
        again = {**(again if isinstance(again, dict) else {}), TEXT_ONCE_KEY: True}
        if context.get(VOICE_KEY):
            again[VOICE_KEY] = True
        return body, again, revision, buttons
    if words in LISTEN_ONCE:
        scope = context.get(SOURCE_SCOPE) if isinstance(context, dict) else None
        if not isinstance(scope, dict) or not scope.get("node_ids") or not scope.get("revision"):
            return LISTEN_NOTHING_TEXT, clear_source_scope(context), None, ()
        # The last answer stays in scope: the voice note reads exactly it.
        return LISTEN_ONCE_TEXT, {**context, VOICE_ONCE_KEY: True}, scope["revision"], ()
    if words in ACCESSIBLE_ON:
        return ACCESSIBLE_ON_TEXT, {**clear_source_scope(context), ACCESSIBLE_KEY: True}, None, ()
    if words in ACCESSIBLE_OFF:
        following = clear_source_scope(context)
        following.pop(ACCESSIBLE_KEY, None)
        return ACCESSIBLE_OFF_TEXT, following, None, ()
    if words in VOICE_ON:
        return VOICE_ON_TEXT, {**clear_source_scope(context), VOICE_KEY: True, VOICE_DECLINED: False}, None, ()
    if words in VOICE_OFF:
        following = clear_source_scope(context)
        following.pop(VOICE_KEY, None)
        following[VOICE_DECLINED] = True  # also for the answers to their own voice notes
        return VOICE_OFF_TEXT, following, None, ()
    if words in PICTO_ON:
        return PICTO_ON_TEXT, {**clear_source_scope(context), PICTO_KEY: True}, None, ()
    if words in PICTO_OFF:
        following = clear_source_scope(context)
        following.pop(PICTO_KEY, None)
        return PICTO_OFF_TEXT, following, None, ()
    return None


def _keep_preferences(event, previous, context):
    """Accessible mode and audio answers last for the conversation, unless this
    very message turned them off."""
    if not isinstance(context, dict):
        return context
    if context.get(STYLE_JUST_CHOSEN):
        return {key: value for key, value in context.items() if key != STYLE_JUST_CHOSEN}
    words = _command_words(event.text) if event.content_type == "text" else ""
    for key in (MENU_SEEN, PROFILE_ASKED, HINTS_SEEN, VOICE_DECLINED, VOICE_AUTO_TOLD):
        if previous.get(key) is True and key not in context:
            context = {**context, key: True}
    if isinstance(previous.get(ACRONYMS_SEEN), list) and ACRONYMS_SEEN not in context:
        context = {**context, ACRONYMS_SEEN: list(previous[ACRONYMS_SEEN])}
    for key, off in ((ACCESSIBLE_KEY, ACCESSIBLE_OFF), (VOICE_KEY, VOICE_OFF), (PICTO_KEY, PICTO_OFF)):
        if previous.get(key) is True and key not in context and words not in off:
            context = {**context, key: True}
    return context


def accessible_text(body):
    """The same message for a screen reader: no pictograms, plain dashes, tidy spacing."""
    lines = []
    for line in str(body).split("\n"):
        line = _PICTOGRAMS.sub("", line).replace("•", "-").replace("·", "-")
        lines.append(re.sub(r"[ \t]{2,}", " ", line).strip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
_NEWS_COMMANDS = {"novedades": "ask", "alta": "opt_in", "baja": "opt_out"}


def _news_consent(event, context):
    """Explicit sign-up and sign-off for news, off unless the organization enables it.

    Only the exact commands count. Signing up is the single point where this
    pilot keeps a phone number, and only because the person asked to be written
    to; signing off is honoured at once and recorded the same way."""
    if current_app.config.get(NEWS_FLAG) is not True or event.content_type != "text":
        return None
    command = _NEWS_COMMANDS.get(" ".join(str(event.text or "").split()).casefold().strip(".!¡"))
    if command is None:
        return None
    if command == "ask":
        return ("Podemos avisarte por WhatsApp sobre eventos y trámites de discapacidad.\n"
                "Para recibir esos avisos, escribí ALTA. Podés dejar de recibirlos cuando quieras con BAJA.",
                clear_source_scope(context), None, ())
    db.session.add(ConsentLedger(tenant_id=TENANT_ID, contact_key=event.contact, channel="whatsapp",
        status=command, source="tdf_whatsapp_assistant",
        evidence_payload={"contract": CONTRACT, "event": event.event_key, "command": command}))
    db.session.commit()
    if command == "opt_in":
        return ("Listo. Te vamos a avisar por este WhatsApp sobre eventos y trámites.\n"
                "Para dejar de recibir avisos, escribí BAJA.", clear_source_scope(context), None, ())
    return ("Listo. No vas a recibir más avisos. Podés seguir consultando cuando quieras.",
            clear_source_scope(context), None, ())


def news_opted_in(contact):
    """Whether the latest recorded choice of this number is to receive news."""
    row = db.session.scalar(select(ConsentLedger).where(
        ConsentLedger.tenant_id == TENANT_ID, ConsentLedger.channel == "whatsapp",
        ConsentLedger.source == "tdf_whatsapp_assistant", ConsentLedger.contact_key == contact,
    ).order_by(ConsentLedger.id.desc()).limit(1))
    return row is not None and row.status == "opt_in"


_CLAIM_STATUS = re.compile(r"\b(estado|seguimiento|seguir|c[oó]mo (va|sigue|viene)|novedad(es)? (de|del|sobre)|"
                           r"consultar|ver|respuesta (de|del|a))\b", re.IGNORECASE)
_CLAIM_NUMBER = re.compile(r"\b(?:[ms]-?)?(\d{5,12})\b", re.IGNORECASE)
# The portal's own form hands out «T-12»: the letter is part of the code.
_CLAIM_RECEIPT = re.compile(r"\bT[-\s]?(\d{1,10})\b", re.IGNORECASE)
CLAIM_TRACKING_URL = "https://tdf.chatboc.ar/tracking/claim"


def _claim_tracking(text):
    """Where to follow a complaint already filed.

    Only a message about «reclamo» that asks for its status or gives its
    number: how to file one stays a knowledge question. The status itself is
    never shown in the chat; the page asks for the PIN the person received."""
    if not isinstance(text, str) or len(text) > 160 or not re.search(r"\breclamos?\b", text, re.IGNORECASE):
        return None
    receipt, number = _CLAIM_RECEIPT.search(text), _CLAIM_NUMBER.search(text)
    code = "T-" + receipt.group(1) if receipt else number.group(1) if number else None
    if code is None and not _CLAIM_STATUS.search(text):
        return None
    if re.search(r"\b(hacer|iniciar|cargar|presentar|nuevo|d[oó]nde)\b", text, re.IGNORECASE) and code is None:
        return None
    link = CLAIM_TRACKING_URL + ("/" + code if code else "")
    opening = ("Para ver cómo va el reclamo " + code + ", abrí este enlace:" if code
               else "Para ver cómo va tu reclamo, abrí este enlace y escribí el número que recibiste al cargarlo:")
    return (opening + "\n" + link + "\n\n"
            "Te va a pedir el PIN que recibiste junto con el número. "
            "Por tu privacidad, el estado no se muestra en este chat.\n\n"
            "Escribí MENÚ para volver a los temas.")


def _published_choice(tenant, action):
    """A row tapped in an older message keeps working after the knowledge is
    updated: the same topic is answered from the published version, never from
    the old one. A topic that no longer exists opens the menu."""
    parts = action.split(":")
    try:
        state = read_state(tenant, public=True)
    except ContentError:
        return action
    current = state["revision"][:16]
    if len(parts) != 3 or parts[1] == current or parts[1] == "sources":
        return action
    return "knowledge:" + current + ":" + parts[2] if parts[2] in state["bundle"]["nodes"] else "menu"


ACRONYMS_SEEN = "acronyms_seen"
UI_ACRONYMS = "Siglas"
HINTS_SEEN = "reading_hints_seen"
FIXED_LABELS = {"0": ("contacto", "Contacto"), "9": ("menu", "Menú principal")}
_CONTACT_WORDS = {"contacto", "contactos", "contacto de mi ciudad", "contacto de mi oficina", "mi oficina"}


def option_label(text, code=None):
    """An option as it is listed: the words first, at most one pictogram after them.

    A screen reader says every emoji aloud, so «calendario Vigencia del CUD» was heard
    before the words that matter (UX review, 16/12). 0 and 9 read the same in every
    menu when they are the contact and the menu."""
    from services.institutional_assistant_content import _plain
    from services.institutional_assistant_whatsapp import _LEADING_PICTOGRAM
    text = " ".join(str(text).split())
    match = _LEADING_PICTOGRAM.match(text)
    words = text[match.end():] if match else text
    fixed = FIXED_LABELS.get(str(code)) if code is not None else None
    if fixed and fixed[0] in _plain(words):
        return fixed[1]
    picture = _PICTOGRAMS.search(match.group()) if match else None
    return words + " " + picture.group() if picture else words


def _spell_acronyms(text, nodes, context):
    """Each acronym is explained once per conversation, next to its first use.

    Returns the text, the lines for acronyms that only appear in the options, and
    the acronyms now known to this conversation."""
    seen = [a for a in (context.get(ACRONYMS_SEEN) or []) if isinstance(a, str)] if isinstance(context, dict) else []
    extra = []
    for node in nodes if isinstance(nodes, list) else []:
        for item in (node.get("acronyms") or []) if isinstance(node, dict) else []:
            acronym, expansion = item.get("acronym"), item.get("expansion")
            if (not isinstance(acronym, str) or not isinstance(expansion, str) or not acronym.strip()
                    or not expansion.strip() or acronym in seen):
                continue
            acronym, expansion = acronym.strip(), " ".join(expansion.split())
            seen.append(acronym)
            if expansion.casefold() in text.casefold():
                continue
            found = re.search(r"(?<!\w)" + re.escape(acronym) + r"(?!\w)", text)
            if found:
                text = text[:found.end()] + " (" + expansion + ")" + text[found.end():]
            else:
                extra.append("• " + acronym + ": " + expansion)
    return text, extra, seen[:40]


def _locality(context):
    knowledge = context.get("institutional_knowledge") if isinstance(context, dict) else None
    place = knowledge.get("locality") if isinstance(knowledge, dict) else None
    return place if isinstance(place, str) and place else None


def _locality_contact(tenant, context):
    """The published contact topic of the city this conversation is about, as a menu action."""
    place = _locality(context)
    if place is None:
        return None
    try:
        state = read_state(tenant, public=True)
    except ContentError:
        return None
    target = next((item["target"] for item in (state["bundle"].get("localities") or []) if item["label"] == place), None) if state else None
    if target is None or target not in state["bundle"]["nodes"]:
        return None
    return {"action_id": "knowledge:" + state["revision"][:16] + ":" + target, "texto": "Contacto de " + place, "node_id": target}


CITY_PENDING = "city_pending"
CITY_WORDS = {"ciudad", "cambiar ciudad", "cambiar de ciudad", "otra ciudad", "mi ciudad", "elegir ciudad", "elegir mi ciudad"}
CITY_HINT = "Para elegir o cambiar tu ciudad, escribí CIUDAD."


def bundle_has_places(tenant):
    try:
        state = read_state(tenant, public=True)
    except ContentError:
        return False
    return bool(state and state["bundle"].get("localities"))


def city_line(context):
    """What the menu says about the city of this conversation: which one it is and how to change it."""
    place = _locality(context)
    return ("Consultando desde: " + place + ". Para cambiarla, escribí CIUDAD.") if place else CITY_HINT


def _city_choice(event, context, tenant):
    """CIUDAD: the city is chosen with one tap (or its number or name) and can be changed at any time.

    UX review, 16/12: the city chosen was not used, and nothing said how to choose or change it."""
    try:
        state = read_state(tenant, public=True)
    except ContentError:
        return None
    places = [item["label"] for item in (state["bundle"].get("localities") or [])] if state else []
    if not places:
        return None
    context = context if isinstance(context, dict) else {}
    selection = getattr(event, "selection", None) if event.content_type == "interactive" else None
    words = _command_words(event.text) if event.content_type == "text" else ""
    chosen = None
    if isinstance(selection, str) and selection.startswith("city:"):
        index = selection[5:]
        chosen = places[int(index) - 1] if index.isdigit() and 1 <= int(index) <= len(places) else None
        if chosen is None:
            return "Esa ciudad ya no está en la lista. Escribí CIUDAD para elegirla de nuevo.", clear_source_scope(context), None, ()
    elif context.get(CITY_PENDING) and words:
        chosen = (places[int(words) - 1] if words.isdigit() and 1 <= int(words) <= len(places)
                  else next((place for place in places if _command_words(place) == words), None))
    if chosen is not None:
        following = {key: value for key, value in context.items() if key != CITY_PENDING}
        knowledge = following.get("institutional_knowledge")
        following["institutional_knowledge"] = {**(knowledge if isinstance(knowledge, dict) else {}), "locality": chosen}
        from dataclasses import replace
        body, menu_context, revision, buttons = _answer(replace(event, content_type="text", text="menu", selection=None), following)
        if isinstance(menu_context, dict):
            current = menu_context.get("institutional_knowledge")
            menu_context["institutional_knowledge"] = {**(current if isinstance(current, dict) else {}), "locality": chosen}
        return "Listo: te muestro primero lo de " + chosen + ".\n\n" + body, menu_context, revision, buttons
    if words in CITY_WORDS:
        lines = ["¿Desde qué ciudad consultás? Así te muestro primero lo de tu ciudad."]
        lines += [str(index) + ". " + place for index, place in enumerate(places, 1)]
        lines += ["", "Respondé con el número o el nombre."]
        rows = tuple({"action_id": "city:" + str(index), "texto": place} for index, place in enumerate(places, 1))
        return "\n".join(lines), {**clear_source_scope(context), CITY_PENDING: True}, None, rows
    return None


def _counted_answer(event, context, **audio):
    """The answer, remembering what the board counts. Only the real number counts: tests are not citizens."""
    g.tdf_outcomes = None
    if not _on_live_number():
        return _answer(event, context, **audio)
    from services.institutional_assistant_metrics import observe_question_outcomes
    with observe_question_outcomes() as outcomes:
        reply = _answer(event, context, **audio)
    # What transcribing the voice note consumed travels with the counts and is saved after the answer left.
    voice = g.pop("tdf_voice_usage", None)
    if voice:
        outcomes.model_uses.append(("voice_note", voice))
    visited = None
    if not outcomes and event.content_type == "interactive" and isinstance(event.selection, str):
        # A topic opened with a tap: «knowledge:<revision>:<topic>».
        parts = event.selection.split(":", 2)
        if len(parts) == 3 and parts[0] == "knowledge":
            visited = (reply[2] or parts[1], parts[2])
    g.tdf_outcomes = (outcomes, visited)
    return reply


def _record_counted(delivered):
    """After the answer left. Anonymous and best effort: it never changes a delivery."""
    counted, g.tdf_outcomes = getattr(g, "tdf_outcomes", None), None
    if not counted or not delivered:
        return
    from services.institutional_assistant_metrics import record_question_outcomes, record_topic_visit
    outcomes, visited = counted
    tenant = db.session.get(TenantProfile, TENANT_ID)
    tenant_type = getattr(tenant, "tipo", None)
    if outcomes or getattr(outcomes, "model_uses", None):
        # Also what a plain-language version consumed, when nothing else was counted.
        record_question_outcomes(TENANT_ID, tenant_type, "whatsapp", outcomes)
    if visited and not outcomes:
        record_topic_visit(TENANT_ID, tenant_type, "whatsapp", *visited)


def _answer(event, context, *, audio_text=None):
    tenant = db.session.get(TenantProfile, TENANT_ID)
    if tenant is None or tenant.slug != TENANT_SLUG or tenant.is_active is not True:
        raise PilotError("tdf_sandbox_tenant_unavailable")
    owner = db.session.get(User, tenant.municipio_id)
    if owner is None:
        raise PilotError("tdf_sandbox_owner_unavailable")
    session = SimpleNamespace(tenant_id=TENANT_ID, context_data=context)
    if event.content_type == "other_media":
        return (CANNOT_OPEN, clear_source_scope(context), None, ())
    reason = _feedback_reason(event, context, tenant)
    if reason is not None:
        return reason
    if isinstance(context, dict) and FEEDBACK_WHY_PENDING in context:
        # Anything else is a new message: the question about the last answer is not asked twice.
        context = {key: value for key, value in context.items() if key != FEEDBACK_WHY_PENDING}
        session.context_data = context
    feedback = _answer_feedback(event, context, tenant)
    if feedback is not None:
        return feedback
    news = _news_consent(event, context)
    if news is not None:
        return news
    city = _city_choice(event, context, tenant)
    if city is not None:
        return city
    if event.content_type == "location":
        next_context = clear_source_scope(context)
        # The pin only chooses the city of this conversation. Coordinates are
        # compared here and dropped; the context keeps the city's name.
        place = None
        position = getattr(event, "location", None)
        if position is not None:
            try:
                state = read_state(tenant, public=True)
                place = nearest_locality(state["bundle"], *position) if state else None
            except ContentError:
                place = None
        if place is None:
            return ("📍 Recibí tu ubicación. No la guardo.\n"
                    "¿En qué ciudad necesitás orientación: Ushuaia, Río Grande o Tolhuin?", next_context, None, ())
        knowledge = next_context.get("institutional_knowledge")
        next_context["institutional_knowledge"] = {**(knowledge if isinstance(knowledge, dict) else {}), "locality": place}
        return ("📍 Recibí tu ubicación: estás cerca de " + place + ". No la guardo.\n"
                "Te voy a mostrar primero lo de esa ciudad. Escribí tu consulta o MENÚ para ver los temas.",
                next_context, None, ())
    question = audio_text if event.content_type == "audio" else (
        event.selection if event.content_type == "interactive" else event.text)
    if event.content_type == "audio" and not isinstance(audio_text, str):
        raise PilotError("tdf_audio_unavailable")
    simple_row = event.content_type == "interactive" and question == SIMPLE_ROW
    if simple_row:
        # The «Más simple» row asks the same as typing it.
        question = "más simple"
    if event.content_type == "interactive" and not simple_row and question.startswith("flow:"):
        question, context = _flow_choice(tenant, question, context)
        session.context_data = context
    if event.content_type == "interactive" and not simple_row and not question.startswith("knowledge:") and question != "menu":
        # The pilot has no operational dispatch, ticket creation or flow submit.
        return ("Esa opción no está en este menú. Escribí MENÚ para volver a empezar.", clear_source_scope(context), None, ())
    if event.content_type == "interactive" and not simple_row:
        question = _published_choice(tenant, question)
    if event.content_type == "text":
        tracking = _claim_tracking(question)
        if tracking is not None:
            return tracking, clear_source_scope(context), None, ()
    if event.content_type == "text" and isinstance(question, str) and _command_words(question) in _CONTACT_WORDS | (
            {"contacto de " + _command_words(_locality(context))} if _locality(context) else set()):
        # The city chosen earlier is used: «contacto» opens that office, not the list of cities.
        mine = _locality_contact(tenant, context)
        if mine is not None:
            question = mine["action_id"]
    page = sources_page(question)
    if page is None and isinstance(question, str) and is_source_navigation(question):
        # Natural-language requests for the references use the pilot's own
        # public-only catalogue of the last orientation, like FUENTES.
        page = 1
    if page is not None:
        body, next_context, revision = sources_answer(tenant, context, page)
        return body + "\n\nEscribí MENÚ para volver a los temas.", next_context, revision, ()
    if is_greeting(question):
        question = "menu"
    help_lines = __import__("services.help_lines", fromlist=["asked"])  # no import line: this file is also read with them removed
    if help_lines.asked(question):
        phones = help_lines.read(tenant)
        if phones:
            # «Ayuda», «emergencia»: the phones the organization loaded. Without a list the message keeps its path.
            return help_lines.describe(phones), clear_source_scope(context), None, ()
    zone_calendar = __import__("services.zone_calendar", fromlist=["read"])  # same reason: no import line
    zone_text = zone_calendar.answer_text(zone_calendar.read(tenant), question)
    if zone_text:
        # «Recolección Centro»: only where the organization loaded its zones. Without them nothing changes.
        return zone_text, clear_source_scope(context), None, ()
    turnos_text = __import__("services.municipal_turnos", fromlist=["answer_text"]).answer_text(tenant, question, whatsapp=True)  # no import line either
    if turnos_text:
        # «Turno»: the link to book, only where the organization offers appointments.
        return turnos_text, clear_source_scope(context), None, ()
    result = maybe_handle_institutional_question(question, owner, session)
    if result is None:
        # An operational command (for example "iniciar un reclamo") belongs to
        # flows this pilot does not run; answer instead of failing the delivery.
        return ("Esa opción no está en este menú. Escribí MENÚ para volver a empezar.",
                clear_source_scope(context), None, ())
    if not isinstance(result, dict) or not result.get("message_body"):
        raise PilotError("tdf_sandbox_knowledge_unavailable")
    parts, session.context_data = present_answer_parts(result, session.context_data,
        tenant_id=TENANT_ID, tenant_slug=TENANT_SLUG)
    easy_text = result.get("knowledge_easy_read_text")
    if isinstance(easy_text, str) and easy_text.strip() and isinstance(parts, dict):
        # «Más simple»: the verified easy-read words take the place of the answer's
        # text before the message is laid out, so it always fits (WhatsApp, 9/12:
        # prepended to a long answer it was dropped and the original went out).
        disclosure = (result.get("knowledge_easy_read") or {}).get("disclosure") or ""
        parts = {**parts, "text": easy_text.strip() + ("\n\n" + disclosure if disclosure else "")}
    note = result.get("knowledge_locality_note")
    if isinstance(note, str) and note and isinstance(parts, dict):
        parts = {**parts, "text": note + "\n\n" + parts["text"]}
    place = _locality(session.context_data)
    shown_nodes = result.get("knowledge_nodes") if isinstance(result.get("knowledge_nodes"), list) else []
    if isinstance(parts, dict):
        text, extra, known = _spell_acronyms(parts["text"], shown_nodes, context)
        if place:
            # The city is known: name it instead of «tu ciudad» (UX review, 16/12).
            text = re.sub(r"\bde tu ciudad\b", "de " + place, text)
        parts = {**parts, "text": text, "acronyms": (UI_ACRONYMS + ":\n" + "\n".join(extra)) if extra else ""}
        if known:
            session.context_data[ACRONYMS_SEEN] = known
    buttons = [{**choice, "texto": option_label(choice["texto"], choice.get("reply_code"))}
               if isinstance(choice, dict) and isinstance(choice.get("texto"), str) else choice
               for choice in result.get("botones", [])]
    mine = _locality_contact(tenant, session.context_data) if place else None
    if (mine is not None and buttons and len(buttons) < 10
            and all(isinstance(choice, dict) and "action_id" in choice for choice in buttons)
            and mine["node_id"] not in {node.get("id") for node in shown_nodes}
            and all(choice["action_id"] != mine["action_id"] for choice in buttons)):
        # One tap to the office of the chosen city, before the fixed 0 and 9.
        fixed_at = next((i for i, choice in enumerate(buttons) if choice.get("reply_code") in FIXED_LABELS), len(buttons))
        buttons.insert(fixed_at, {"action_id": mine["action_id"], "texto": mine["texto"]})
    opening_turn = isinstance(question, str) and question.strip().casefold() in {"menu", "menú", "inicio"}
    body = _compose_menu_answer(parts, buttons, brief=bool(context.get(MENU_SEEN)) and not opening_turn)
    if body is not None and result.get("knowledge_easy_read_error"):
        # Say it could not be simplified, instead of repeating the answer silently.
        notice = str(result["knowledge_easy_read_error"])
        if len(body) + len(notice) + 2 <= (1024 if len(body) <= 1024 else 4096):
            body = notice + "\n\n" + body
    if body is None:
        session.context_data = clear_source_scope(session.context_data)
        session.context_data.pop("institutional_knowledge", None)
        return ("No pude mostrar todas las opciones de esta orientación en un solo mensaje. "
                "Escribí MENÚ para elegir un tema nuevamente.", session.context_data,
                result.get("context_revision"), ())
    opening = isinstance(question, str) and question.strip().casefold() in {"menu", "menú", "inicio"}
    if opening:
        hint = accessibility_menu_hint(context)
        if len(body) + len(hint) + 2 <= (1024 if len(body) <= 1024 else 4096):
            body += "\n\n" + hint
        elif not context.get(ACCESSIBLE_KEY) and len(body) + len(ACCESSIBLE_HINT) + 2 <= (1024 if len(body) <= 1024 else 4096):
            body += "\n\n" + ACCESSIBLE_HINT
        extra = accessibility_rows(context)
        if buttons and all(isinstance(choice, dict) and "action_id" in choice for choice in buttons) \
                and len(buttons) + len(extra) <= 10:
            buttons = [*buttons, *extra]
        if bundle_has_places(tenant) and len(body) + len(city_line(context)) + 2 <= (1024 if len(body) <= 1024 else 4096):
            body += "\n\n" + city_line(context)
    if (current_app.config.get(NEWS_FLAG) is True and isinstance(question, str)
            and question.strip().casefold() in {"menu", "menú", "inicio"}
            and len(body) + len(NEWS_HINT) + 2 <= (1024 if len(body) <= 1024 else 4096)):
        # Shown on the opening menu only, and never at the cost of the list.
        body += "\n\n" + NEWS_HINT
    if (isinstance(question, str) and question.strip().casefold() in {"menu", "menú", "inicio"}
            and market_store.enabled() and market_store.belongs_to(TENANT_SLUG)
            and len(body) + len(market_store.MENU_HINT) + 2 <= (1024 if len(body) <= 1024 else 4096)):
        body += "\n\n" + market_store.MENU_HINT
    knowledge = session.context_data.get("institutional_knowledge")
    flow_id = _menu_flow_id()
    if (flow_id and isinstance(question, str) and question.strip().casefold() in {"menu", "menú", "inicio"}
            and not (isinstance(knowledge, dict) and knowledge.get("locality")) and len(body) <= 1024):
        # First contact: city and topic in one screen. The numbered text keeps working.
        buttons = [FLOW_MENU]
    if opening and context.get(MENU_SEEN) and buttons and buttons != [FLOW_MENU]:
        body = short_menu(buttons, context)
    if opening:
        session.context_data[MENU_SEEN] = True
    session.context_data.pop(FEEDBACK_PENDING, None)
    scope = session.context_data.get(SOURCE_SCOPE)
    answered = (not opening and isinstance(scope, dict) and scope.get("node_ids")
                and result.get("context_revision") and scope.get("revision") == result.get("context_revision"))
    simpler = (answered and result.get("knowledge_easy_read") is not None
               and result.get("knowledge_easy_read_text") is None)
    hints = ([] if context.get(VOICE_KEY) else [LISTEN_HINT]) + ([SIMPLE_HINT] if simpler else [])
    spoken = (answered and event.content_type == "audio" and not context.get(VOICE_KEY) and not context.get(ACCESSIBLE_KEY)
              and context.get(VOICE_DECLINED) is not True)
    if spoken:
        session.context_data[VOICE_ONCE_KEY] = True
        hints = [hint for hint in hints if hint != LISTEN_HINT]
        if not context.get(VOICE_AUTO_TOLD) and len(body) + len(VOICE_AUTO_HINT) + 2 <= (1024 if len(body) <= 1024 else 4096):
            # Said once: afterwards the voice note simply arrives.
            body += "\n\n" + VOICE_AUTO_HINT
            session.context_data[VOICE_AUTO_TOLD] = True
    if answered and hints:
        hint = "\n".join(hints)
        # Explained once per conversation; afterwards they stay as options of the list
        # and as the words ESCUCHAR and MÁS SIMPLE (UX review, 16/12: repeated text).
        if not context.get(HINTS_SEEN) and len(body) + len(hint) + 2 <= (1024 if len(body) <= 1024 else 4096):
            body += "\n\n" + hint
            session.context_data[HINTS_SEEN] = True
        # Shown as options too, when the list has room (TDF, 9/12).
        extra = ([{"action_id": "pref:listen", "texto": "🔊 Escuchar"}] if not context.get(VOICE_KEY) else []) \
            + ([{"action_id": SIMPLE_ROW, "texto": "🧩 Más simple"}] if simpler else [])
        if buttons and all(isinstance(choice, dict) and "action_id" in choice for choice in buttons) \
                and len(buttons) + len(extra) <= 10:
            buttons = [*buttons, *extra]
    # Asked only after an answer with content: a topic that is a list of further
    # options answers nothing yet (UX review, 16/12: asked at every step, it tires
    # people and spoils the count).
    is_submenu = any(isinstance(choice, dict) and choice.get("reply_code") and choice["reply_code"] not in FIXED_LABELS
                     for choice in result.get("botones", []))
    if (isinstance(question, str) and question.strip().casefold() not in {"menu", "menú", "inicio"}
            and not is_submenu and result.get("fuente") == "institutional_knowledge"
            and isinstance(scope, dict) and scope.get("node_ids") and result.get("context_revision")
            and scope.get("revision") == result.get("context_revision")
            and len(body) + len(FEEDBACK_HINT) + 2 <= (1024 if len(body) <= 1024 else 4096)):
        # The question goes last, and never at the cost of the list or the answer.
        body += "\n\n" + FEEDBACK_HINT
        session.context_data[FEEDBACK_PENDING] = {"revision": scope["revision"], "node_id": scope["node_ids"][0]}
        if buttons and all(isinstance(choice, dict) and "action_id" in choice for choice in buttons) \
                and len(buttons) + len(FEEDBACK_CHOICES) <= 10:
            buttons = [*buttons, *FEEDBACK_CHOICES]
    if context.get(VOICE_KEY) or context.get(ACCESSIBLE_KEY):
        # Emoji are read aloud and confuse more than they help (TalkBack, 9/12).
        body = without_pictograms(body)
        buttons = [{**choice, "texto": without_pictograms(choice["texto"])}
                   if isinstance(choice, dict) and isinstance(choice.get("texto"), str) else choice
                   for choice in buttons]
    return body, session.context_data, result.get("context_revision"), tuple(buttons)


def _panel_flow_id():
    """The form published from the panel for the account this number belongs to, if there is one."""
    try:
        from services.institutional_flow_publish import published_flow_id
        waba = current_app.config.get("META_TDF_LIVE_WABA_ID" if _on_live_number() else "META_TDF_SANDBOX_WABA_ID")
        return published_flow_id(db.session.get(TenantProfile, TENANT_ID), waba)
    except Exception:
        return ""


def _menu_flow_id():
    """A Flow belongs to one WhatsApp account: each number uses its own, or the list menu.

    The form published from the panel comes first; without one, the configured form."""
    return _panel_flow_id() or current_app.config.get(
        "META_TDF_LIVE_FLOW_ID" if _on_live_number() else "META_TDF_SANDBOX_FLOW_ID") or ""


def _reply_payload(recipient, body, buttons, revision):
    """Canonical choices only, with the same numbered text alternative.

    Long/multi-page menus remain text rather than silently hiding options.
    """
    if tuple(buttons) == (market_store.FLOW_MARKER,):
        try:
            return cloud.flow_payload(recipient=recipient, body=body, flow_id=market_store.flow_id(),
                cta=market_store.FLOW_CTA, token="tdf-tienda", screen=market_store.market.SCREEN_ID,
                draft=current_app.config.get(market_store.DRAFT_KEY) is True)
        except cloud.MetaContractError:
            return cloud.text_payload(recipient=recipient, body=body)
    if len(buttons) == 1 and isinstance(buttons[0], dict) and market_store.MENU_KEY in buttons[0]:
        try:
            return cloud.reply_buttons_payload(recipient=recipient, body=buttons[0]["body"],
                                               buttons=buttons[0][market_store.MENU_KEY])
        except cloud.MetaContractError:
            return cloud.text_payload(recipient=recipient, body=body)  # the text names the same commands
    if len(buttons) == 1 and isinstance(buttons[0], dict) and market_store.LINK_KEY in buttons[0]:
        link = buttons[0]
        try:
            return cloud.cta_url_payload(recipient=recipient, body=link["body"], label=link["label"],
                                         url=link[market_store.LINK_KEY])
        except cloud.MetaContractError:
            return cloud.text_payload(recipient=recipient, body=body)  # every link written out
    if tuple(buttons) == (FLOW_MENU,):
        flow_id = _menu_flow_id()
        try:
            return cloud.flow_payload(recipient=recipient, body=body, flow_id=flow_id, cta=FLOW_CTA,
                token="tdf-consulta", screen=FLOW_SCREEN,
                draft=not _panel_flow_id() and not _on_live_number()
                      and current_app.config.get("META_TDF_SANDBOX_FLOW_DRAFT") is True)
        except cloud.MetaContractError:
            return cloud.text_payload(recipient=recipient, body=body)
    cities = bool(buttons) and all(isinstance(choice, dict) and str(choice.get("action_id", "")).startswith("city:")
                                   for choice in buttons)
    if cities and len(buttons) <= 3 and len(body) <= 1024:
        # Up to three cities: buttons that are on screen, one tap, nothing to open.
        try:
            return cloud.reply_buttons_payload(recipient=recipient, body=body, buttons=tuple(
                (choice["action_id"], short_label(choice["texto"], 20)) for choice in buttons))
        except cloud.MetaContractError:
            pass  # the list below, or the numbered text, offers the same cities
    rows, titles = [], set()
    only_preferences = bool(buttons) and all(isinstance(choice, dict) and (
        choice.get("action_id") in PREF_ACTIONS or str(choice.get("action_id", "")).startswith("city:")) for choice in buttons)
    if (revision or only_preferences) and 0 < len(buttons) <= 10 and len(body) <= 1024:
        for choice in buttons:
            action, label = choice.get("action_id"), choice.get("texto")
            if (not isinstance(action, str)
                    or not ((revision and action.startswith("knowledge:" + revision[:16] + ":"))
                            or action in PREF_ACTIONS or (cities and action.startswith("city:")))
                    or not isinstance(label, str) or not label.strip()):
                return cloud.text_payload(recipient=recipient, body=body)
            label = " ".join(label.split())
            code = choice.get("reply_code")
            prefix = str(code) + ". " if code else ""
            if len(prefix) >= 24:
                return cloud.text_payload(recipient=recipient, body=body)
            title = prefix + label
            row = {"id": action, "title": row_title(prefix, label)}
            if row["title"] in titles:
                # The complete numbered body remains unambiguous when two
                # unnumbered labels shorten to the same title.
                return cloud.text_payload(recipient=recipient, body=body)
            titles.add(row["title"])
            if len(title) > 24:
                row["description"] = short_label(label, 72)
            rows.append(row)
        if len(rows) <= 3:
            # Two or three choices (a leaf answer, the Sí/No survey): buttons on screen, one tap,
            # instead of a list that has to be opened first (UX review, 12/2026). The numbered
            # text stays in the body for voice and screen-reader users.
            try:
                return cloud.reply_buttons_payload(recipient=recipient, body=body, buttons=tuple(
                    (row["id"], short_label(row["title"], 20)) for row in rows))
            except cloud.MetaContractError:
                pass  # ids or shortened titles that buttons cannot carry: the list below
        try:
            if only_preferences:
                return cloud.list_payload(recipient=recipient, body=body, rows=tuple(rows), button="Elegir")
            return cloud.list_payload(recipient=recipient, body=body, rows=tuple(rows))
        except cloud.MetaContractError:
            pass  # The complete text keeps the published options available.
    return cloud.text_payload(recipient=recipient, body=body)


def _knowledge_revision_current(revision):
    if revision is None:
        return True  # Fixed audio/location/error text contains no canonical content.
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        return False
    # The intent is already committed. Discard cached ORM state before this
    # last public-read check, so retirement/replacement cannot reuse an answer.
    db.session.expire_all()
    with db.session.no_autoflush:
        tenant = db.session.get(TenantProfile, TENANT_ID)
        if tenant is None or tenant.slug != TENANT_SLUG:
            return False
        return read_state(tenant, public=True)["revision"] == revision


def _finish(delivery, status="processed", reason=None):
    delivery.status, delivery.last_error = status, reason
    delivery.processed_at = datetime.now(timezone.utc)
    db.session.commit()


def _handout(context, revision):
    """The one PDF the last answer hands out, or None.

    The answer may join up to three topics (a question in the person's own
    words often does); the first published PDF among them is the one sent.
    Only the current published revision, and only a source the organization
    marked public. Anything else sends no document."""
    scope = context.get(SOURCE_SCOPE) if isinstance(context, dict) else None
    if (not revision or not isinstance(scope, dict) or scope.get("revision") != revision
            or not isinstance(scope.get("node_ids"), list) or not 1 <= len(scope["node_ids"]) <= 3):
        return None
    tenant = db.session.get(TenantProfile, TENANT_ID)
    state = read_state(tenant, public=True)
    if state is None or state["revision"] != revision:
        return None
    sources = [source for node_id in scope["node_ids"]
               for source in (state["bundle"]["nodes"].get(node_id) or {}).get("sources", [])]
    for source in sources:
        if source.get("document_visibility") == "public" and source.get("format", "pdf") == "pdf":
            title = " ".join(str(source.get("title", "")).split())
            name = re.sub(r"[^A-Za-z0-9 ._()-]", "", unicodedata.normalize("NFKD", title)
                          .encode("ascii", "ignore").decode())[:100].strip(" .") or "documento"
            return {"link": "https://api.chatboc.ar/api/public/tenants/" + TENANT_SLUG
                            + "/institutional-assistant/sources/" + source["id"] + "?revision=" + revision,
                    "filename": name + ".pdf", "caption": title[:1024] or None}
    return None


def _send_handout(event, context, revision, recipient, cfg, contact_key, load, clock, post):
    """Second message after an accepted reply: the published document itself.

    It has its own ledger row and never changes the outcome of the reply."""
    item = _handout(context, revision)
    if item is None:
        return
    outbound = cloud.document_payload(recipient=recipient, **item)
    receipt = MessagingEventLedger(tenant_id=TENANT_ID, provider_connection_id=event.sender.connection_id,
        provider_sender_id=event.sender.sender_id, channel="whatsapp", direction="outbound",
        event_type="tdf_sandbox_document", provider=PROVIDER, provider_event_id=event.event_key + ":document",
        external_status="send_uncertain", request_id=contact_key, payload=None,
        metadata_json={"contract": CONTRACT})
    db.session.add(receipt)
    db.session.commit()

    def policy(sender, payload):
        live_cfg = current_settings(cfg)
        return (sender == event.sender and payload == outbound
                and live_cfg["REPLY_RECIPIENTS"] == cfg["REPLY_RECIPIENTS"]
                and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"]
                and event.contact in live_cfg["RECIPIENTS"]
                and payload.get("to") == recipient == _reply_recipient(event.contact, live_cfg)
                and 0 <= clock() - event.timestamp < 24 * 3600
                and not cutover_writer_fence_enabled(current_app.config)
                and _knowledge_revision_current(revision)
                and _handout(context, revision) == item)
    result = cloud.send_once(binding_loader=load, payload=outbound, now=clock(), policy_check=policy,
        post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
    receipt.external_status = result.state
    receipt.external_message_sid = result.message_id
    receipt.error_code = str(result.error_code) if result.error_code is not None else None
    _log_send(event, cfg, receipt, result)
    db.session.commit()


def _voice_link(context, revision):
    """Signed link to the spoken version of the last answer's published nodes, or None."""
    scope = context.get(SOURCE_SCOPE) if isinstance(context, dict) else None
    if (not revision or not isinstance(scope, dict) or scope.get("revision") != revision
            or not isinstance(scope.get("node_ids"), list) or not 1 <= len(scope["node_ids"]) <= 3):
        return None
    from services.institutional_assistant_audio import signed_whatsapp_audio_link
    try:
        return signed_whatsapp_audio_link(TENANT_SLUG, revision, scope["node_ids"])
    except ContentError:
        return None


# WhatsApp folds long messages behind «Leer más», which is hard to press with
# TalkBack and then re-reads everything (Gonzalo, 9/12). In accessible mode a long
# answer goes as several short messages, split between paragraphs.
ACCESSIBLE_PART_CHARS = 600
VOICE_HEAD_START_SECONDS = 3


def _fit_pieces(text, limit):
    """`text` as (joiner, piece) pairs no longer than `limit`: paragraphs first,
    then lines, then sentences, and only then a cut between words."""
    for pattern, joiner in ((r"\n\s*\n", "\n\n"), (r"\n", "\n"), (r"(?<=[.!?…:;])\s+", " ")):
        pieces = [piece.strip() for piece in re.split(pattern, text) if piece.strip()]
        if len(pieces) > 1:
            fitted = []
            for index, piece in enumerate(pieces):
                inner = [(joiner, piece)] if len(piece) <= limit else _fit_pieces(piece, limit)
                # The first piece of a split inherits the split's own joiner.
                fitted.append((joiner, inner[0][1]))
                fitted.extend(inner[1:])
            return fitted
    if len(text) <= limit:
        return [("\n\n", text.strip())]
    words, fitted = text, []
    while len(words) > limit:
        cut = words.rfind(" ", 0, limit)
        cut = cut if cut > limit // 2 else limit
        fitted.append((" ", words[:cut].strip()))
        words = words[cut:].strip()
    if words:
        fitted.append((" ", words))
    return fitted


def accessible_parts(text, limit=ACCESSIBLE_PART_CHARS):
    parts, current = [], ""
    for joiner, piece in _fit_pieces(str(text).strip(), limit):
        if current and len(current) + len(joiner) + len(piece) > limit:
            parts.append(current)
            current = piece
        else:
            current = (current + joiner + piece) if current else piece
    if current:
        parts.append(current)
    return parts or [str(text)]


def _send_more_parts(event, parts, recipient, cfg, contact_key, load, clock, post):
    """The rest of a long accessible answer, in order, each with its own ledger row."""
    for index, part in enumerate(parts, 2):
        outbound = cloud.text_payload(recipient=recipient, body=part)
        receipt = MessagingEventLedger(tenant_id=TENANT_ID, provider_connection_id=event.sender.connection_id,
            provider_sender_id=event.sender.sender_id, channel="whatsapp", direction="outbound",
            event_type="tdf_sandbox_part", provider=PROVIDER, provider_event_id=f"{event.event_key}:part{index}",
            external_status="send_uncertain", request_id=contact_key, payload=None,
            metadata_json={"contract": CONTRACT})
        db.session.add(receipt)
        db.session.commit()

        def policy(sender, payload, outbound=outbound):
            live_cfg = current_settings(cfg)
            configured = _reply_recipient(event.contact, live_cfg)
            return (sender == event.sender and payload == outbound
                    and event.contact in live_cfg["RECIPIENTS"]
                    and payload.get("to") == recipient
                    and (recipient == configured or recipient in argentine_spellings(configured))
                    and 0 <= clock() - event.timestamp < 24 * 3600
                    and not cutover_writer_fence_enabled(current_app.config))
        result = cloud.send_once(binding_loader=load, payload=outbound, now=clock(), policy_check=policy,
            post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
        receipt.external_status = result.state
        receipt.external_message_sid = result.message_id
        receipt.error_code = str(result.error_code) if result.error_code is not None else None
        _log_send(event, cfg, receipt, result)
        db.session.commit()
        if result.state != "accepted":
            return


def _board_link(context, revision, buttons):
    """Signed link to the pictogram board of the options just shown, or None."""
    scope = context.get(SOURCE_SCOPE) if isinstance(context, dict) else None
    if (not buttons or not revision or not isinstance(scope, dict) or scope.get("revision") != revision
            or not isinstance(scope.get("node_ids"), list) or not scope["node_ids"]):
        return None
    from services.whatsapp_pictogram_board import signed_board_link
    try:
        return signed_board_link(TENANT_SLUG, revision, scope["node_ids"][-1])
    except ContentError:
        return None


def _send_board(event, context, revision, buttons, recipient, cfg, contact_key, load, clock, post):
    """With PICTOGRAMAS on: the options as one image with numbers and pictograms.

    Its own ledger row; it never changes the outcome of the reply."""
    link = _board_link(context, revision, buttons)
    if link is None:
        return
    outbound = cloud.image_link_payload(recipient=recipient, link=link, caption=PICTO_CAPTION)
    receipt = MessagingEventLedger(tenant_id=TENANT_ID, provider_connection_id=event.sender.connection_id,
        provider_sender_id=event.sender.sender_id, channel="whatsapp", direction="outbound",
        event_type="tdf_sandbox_pictograms", provider=PROVIDER, provider_event_id=event.event_key + ":pictograms",
        external_status="send_uncertain", request_id=contact_key, payload=None,
        metadata_json={"contract": CONTRACT})
    db.session.add(receipt)
    db.session.commit()

    def policy(sender, payload):
        live_cfg = current_settings(cfg)
        return (sender == event.sender and payload == outbound
                and live_cfg["REPLY_RECIPIENTS"] == cfg["REPLY_RECIPIENTS"]
                and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"]
                and event.contact in live_cfg["RECIPIENTS"]
                and payload.get("to") == recipient == _reply_recipient(event.contact, live_cfg)
                and 0 <= clock() - event.timestamp < 24 * 3600
                and not cutover_writer_fence_enabled(current_app.config)
                and _knowledge_revision_current(revision))
    result = cloud.send_once(binding_loader=load, payload=outbound, now=clock(), policy_check=policy,
        post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
    receipt.external_status = result.state
    receipt.external_message_sid = result.message_id
    receipt.error_code = str(result.error_code) if result.error_code is not None else None
    _log_send(event, cfg, receipt, result)
    db.session.commit()


def _send_voice(event, context, revision, recipient, cfg, contact_key, load, clock, post):
    """With AUDIO on: a voice note with the same answer (first, then short options).

    Its own ledger row; it never changes the outcome of the reply. Returns
    (accepted, recipient used); tries the other spellings of the same Argentine
    line on 131030, like the reply."""
    link = _voice_link(context, revision)
    if link is None:
        return False, recipient
    receipt = MessagingEventLedger(tenant_id=TENANT_ID, provider_connection_id=event.sender.connection_id,
        provider_sender_id=event.sender.sender_id, channel="whatsapp", direction="outbound",
        event_type="tdf_sandbox_voice", provider=PROVIDER, provider_event_id=event.event_key + ":voice",
        external_status="send_uncertain", request_id=contact_key, payload=None,
        metadata_json={"contract": CONTRACT})
    db.session.add(receipt)
    db.session.commit()
    result = None
    for target in [recipient, *_spellings(recipient, cfg)]:
        if result is not None and not (result.state == "rejected" and str(result.error_code) == NOT_IN_ALLOWED_LIST):
            break
        outbound = cloud.audio_link_payload(recipient=target, link=link)

        def policy(sender, payload, outbound=outbound, target=target):
            live_cfg = current_settings(cfg)
            configured = _reply_recipient(event.contact, live_cfg)
            return (sender == event.sender and payload == outbound
                    and live_cfg["REPLY_RECIPIENTS"] == cfg["REPLY_RECIPIENTS"]
                    and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"]
                    and event.contact in live_cfg["RECIPIENTS"]
                    and payload.get("to") == target
                    and (target == configured or target in argentine_spellings(configured))
                    and 0 <= clock() - event.timestamp < 24 * 3600
                    and not cutover_writer_fence_enabled(current_app.config)
                    and _knowledge_revision_current(revision))
        result = cloud.send_once(binding_loader=load, payload=outbound, now=clock(), policy_check=policy,
            post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
        receipt.external_status = result.state
        receipt.external_message_sid = result.message_id
        receipt.error_code = str(result.error_code) if result.error_code is not None else None
        _log_send(event, cfg, receipt, result)
        if result.state == "accepted":
            if target != recipient:
                _LEARNED_RECIPIENT[event.contact] = target
            db.session.commit()
            return True, target
    db.session.commit()
    return False, recipient

def _log_send(event, cfg, receipt, result):
    """Codes only, never a number or text: which tester slot, whether its reply
    number is mapped, and what Meta answered (TDF, 9/12: some testers get no reply)."""
    try:
        recipients = list(cfg["RECIPIENTS"])
        slot = recipients.index(event.contact) + 1
        mapped = event.contact in cfg["REPLY_RECIPIENTS"]
    except (ValueError, KeyError, TypeError, AttributeError):
        slot, mapped = 0, None
    current_app.logger.info(
        "TDF sandbox send kind=%s tester=%d mapped=%s state=%s error_code=%s",
        getattr(receipt, "event_type", None), slot, mapped, getattr(result, "state", None),
        getattr(result, "error_code", None))


def _status(event, delivery, cfg):
    rows = db.session.scalars(select(MessagingEventLedger).where(
        MessagingEventLedger.tenant_id == TENANT_ID,
        MessagingEventLedger.provider == PROVIDER,
        MessagingEventLedger.provider_sender_id == event.sender.sender_id,
        MessagingEventLedger.external_message_sid == event.message_id,
        MessagingEventLedger.event_type == "tdf_sandbox_reply")).all()
    if len(rows) == 1 and rows[0].request_id == _contact_key(event, cfg):
        row = rows[0]
        if event.status == "failed":
            current_app.logger.info("TDF sandbox status failed tester=%d error_codes=%s",
                (list(cfg["RECIPIENTS"]).index(event.contact) + 1) if event.contact in list(cfg["RECIPIENTS"]) else 0,
                ",".join(str(code) for code in (event.error_codes or ())))
        ranks = {"accepted": 0, "sent": 1, "delivered": 2, "read": 3, "failed": -1}
        if row.external_status not in {"delivered", "read"} or event.status in {"delivered", "read"}:
            if event.status == "failed" or ranks.get(event.status, -2) >= ranks.get(row.external_status, -2):
                row.external_status = event.status
    _finish(delivery)


def _announce_answer(event, cfg, load, clock, transport):
    """«Visto» and «escribiendo…» as soon as a message that will be answered is taken.

    Reading the question, looking for the answer and, with a voice note, listening to it take
    a few seconds; without a sign, the person does not know whether the message arrived. It is
    shown only for messages that get an answer, as Meta asks, and it can never stop one."""
    if transport is None:
        return False

    def policy(sender, payload):
        live_cfg = current_settings(cfg)
        return (sender == event.sender and payload.get("message_id") == event.message_id
                and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"] and event.contact in live_cfg["RECIPIENTS"]
                and 0 <= clock() - event.timestamp < 24 * 3600
                and not cutover_writer_fence_enabled(current_app.config))
    try:
        return cloud.signal_reading(binding_loader=load, message_id=event.message_id, now=clock(),
                                    policy_check=policy, post=transport)
    except Exception:
        return False


def process(raw_body, signature, *, config=None, now=None, authority=None, post=None, live=False, signal=None):
    config = config if config is not None else current_app.config
    cfg = live_settings(config) if live else settings(config)
    g.tdf_live_number = live is True
    clock = (lambda: int(time.time())) if now is None else (lambda: now)
    operation_now = clock()
    if cutover_writer_fence_enabled(config):
        raise PilotError("tdf_sandbox_writer_fenced")
    if type(operation_now) is not int or operation_now < 0:
        raise PilotError("tdf_sandbox_clock_invalid")
    # Account and template notifications always reach the application callback
    # (Meta does not route them through per-number overrides) and carry no
    # chat. Once the signature is verified they are acknowledged and nothing
    # else happens: no tenant is resolved, nothing is stored, nobody is
    # answered. Any other delivery, mixed batches included, continues below
    # unchanged.
    acknowledged = account_events.acknowledged_account_events(
        raw_body=raw_body, signature=signature, app_secret=cfg["APP_SECRET"])
    if acknowledged is not None:
        return {"result": account_events.ACKNOWLEDGED_RESULT,
                "events": sum(acknowledged.values()),
                "fields": dict(sorted(acknowledged.items()))}
    verifier = authority or GraphAuthority(cfg, operation_now)
    load = binding_loader(cfg, clock, verifier)
    def resolve(phone, app, waba):
        if (phone, app, waba) != (cfg["PHONE_NUMBER_ID"], cfg["APP_ID"], cfg["WABA_ID"]):
            raise PilotError("tdf_sandbox_resource_mismatch", 403)
        return load()
    events = webhook.parse_webhook(raw_body=raw_body, signature=signature,
        app_secret=cfg["APP_SECRET"], app_id=cfg["APP_ID"], now=operation_now,
        binding_resolver=resolve, allow_sandbox_content=True, accept_other_types=True,
        contact_identity_resolver=lambda item, kind, contacts, sender:
            owner_contact_resolver(sender_scope=sender, recipients=cfg["RECIPIENTS"],
                                   live_scope=(cfg["WABA_ID"], cfg["PHONE_NUMBER_ID"]) if live else None)(
                item, kind, contacts, sender))
    # The real number gets many people's delivery receipts in one batch; a refusal only makes Meta resend it.
    if len(events) > (webhook.MAX_EVENTS if live else 10):
        raise PilotError("tdf_meta_batch_limit", 413)
    if any(event.contact not in cfg["RECIPIENTS"] for event in events):
        raise PilotError("tdf_sandbox_recipient_not_allowed", 403)
    replayed, accepted, statuses = 0, 0, 0
    for event in events:
        delivery = _claim(event, cfg)
        if delivery is None:
            replayed += 1
            continue
        if event.kind == "status":
            _status(event, delivery, cfg)
            statuses += 1
            continue
        if event.content_type == "no_reply":
            _finish(delivery)  # a reaction or a sticker is received, and nobody expects an answer
            continue
        if not 0 <= clock() - event.timestamp < 24 * 3600:
            _finish(delivery, "failed", "tdf_sandbox_service_window_expired")
            continue
        try:
            contact_key = _contact_key(event, cfg)
            previous = _previous_context(contact_key, event.sender.sender_id)
            # A caller that replaces the transport (a test, a rehearsal) replaces this sign too.
            _announce_answer(event, cfg, load, clock, signal if signal is not None else (
                None if post is not None else (lambda url, **kw: _graph_request("POST", url, **kw))))
            if event.content_type == "audio":
                audio_revision = read_state(db.session.get(TenantProfile, TENANT_ID), public=True)["revision"]
                def audio_binding():
                    live_cfg = current_settings(cfg)
                    if (event.contact not in live_cfg["RECIPIENTS"]
                            or cutover_writer_fence_enabled(current_app.config)):
                        raise TdfAudioError("tdf_audio_binding_invalid")
                    return load()
                from services.llm_usage_meter import measure_llm_usage, summarize
                g.tdf_voice_usage = None
                try:
                    with measure_llm_usage() as voice_calls:
                        transcript = transcribe_meta_voice_note(event, cfg=cfg, binding_loader=audio_binding, now=clock,
                            metadata_request=_graph_request, metadata_parser=_json_response,
                            expected_sender=load().sender if live else None)
                    g.tdf_voice_usage = summarize(voice_calls)
                except TdfAudioError as error:
                    body, context, revision, buttons = audio_error_message(str(error)), clear_source_scope(previous), None, ()
                else:
                    if not _knowledge_revision_current(audio_revision):
                        raise PilotError("tdf_audio_knowledge_changed")
                    body, context, revision, buttons = _counted_answer(event, previous, audio_text=transcript)
                    if revision != audio_revision:
                        raise PilotError("tdf_audio_knowledge_changed")
            else:
                erased = _erase_number(event, previous, cfg)
                toggled = None if erased else _accessibility_command(event, previous)
                store = None if erased or toggled else market_store.answer(event, previous, contact_key, clear_source_scope)
                body, context, revision, buttons = erased or toggled or store or _counted_answer(event, previous)
            if not (event.content_type == "text" and _erase_number_requested(event)):
                body = _keep_number(event, body, buttons, cfg,
                                    datetime.fromtimestamp(clock(), tz=timezone.utc))
            # The accessible preference lasts for the conversation unless the
            # person turned it off with this very message.
            context = _keep_preferences(event, previous, context)
            voice_once = isinstance(context, dict) and context.pop(VOICE_ONCE_KEY, None) is True
            text_once = isinstance(context, dict) and context.pop(TEXT_ONCE_KEY, None) is True
            outbound_recipient = _reply_recipient(event.contact, cfg)
            # AUDIO on: the voice note goes first and the text is only the options,
            # so nobody has to scroll past a long text to find the audio (TalkBack, 9/12).
            voice_first = (isinstance(context, dict) and context.get(VOICE_KEY) is True and not text_once
                           and _voice_link(context, revision) is not None)
            voice_sent = False
            if voice_first:
                try:
                    voice_sent, outbound_recipient = _send_voice(event, context, revision, outbound_recipient,
                                                                 cfg, contact_key, load, clock, post)
                except Exception:
                    db.session.rollback()
                    voice_sent = False
                if voice_sent:
                    # WhatsApp fetches and converts the audio after accepting it, so a text
                    # sent right behind overtakes it (Gonzalo, 11/12: text, then audio).
                    time.sleep(VOICE_HEAD_START_SECONDS)
                    # The question about the answer is not asked after a voice note.
                    buttons = tuple(b for b in buttons if not (isinstance(b, dict) and b.get("action_id") in FEEDBACK_ROWS))
                    options = [b for b in buttons if isinstance(b, dict) and b.get("texto")]
                    body = (numbered_options(options, plain=True) + "\n\n" + AFTER_VOICE_OPTIONS
                            if options else AFTER_VOICE_NO_OPTIONS)
                    context.pop(FEEDBACK_PENDING, None)

            accessible = isinstance(context, dict) and context.get(ACCESSIBLE_KEY) is True
            parts = accessible_parts(accessible_text(body)) if accessible else []

            def build(recipient):
                if accessible:
                    return cloud.text_payload(recipient=recipient, body=parts[0])
                return _reply_payload(recipient, body, buttons, revision)
            outbound = build(outbound_recipient)
            # This intent is durable before I/O, and remains uncertain on interruption.
            receipt = MessagingEventLedger(tenant_id=TENANT_ID,
                provider_connection_id=event.sender.connection_id,
                provider_sender_id=event.sender.sender_id, channel="whatsapp", direction="outbound",
                event_type="tdf_sandbox_reply", provider=PROVIDER,
                provider_event_id=event.event_key, external_status="send_uncertain",
                request_id=contact_key, payload=None,
                metadata_json={"contract": CONTRACT, "knowledge_context": context})
            db.session.add(receipt)
            db.session.commit()
            def policy(sender, payload):
                live_cfg = current_settings(cfg)
                return (sender == event.sender and payload == outbound
                        and live_cfg["REPLY_RECIPIENTS"] == cfg["REPLY_RECIPIENTS"]
                        and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"]
                        and event.contact in live_cfg["RECIPIENTS"]
                        and payload.get("to") == outbound_recipient == _reply_recipient(event.contact, live_cfg)
                        and 0 <= clock() - event.timestamp < 24 * 3600
                        and not cutover_writer_fence_enabled(current_app.config)
                        and _knowledge_revision_current(revision))
            result = cloud.send_once(binding_loader=load,
                payload=outbound, now=clock(),
                policy_check=policy, post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
            receipt.external_status = result.state
            receipt.external_message_sid = result.message_id
            receipt.error_code = str(result.error_code) if result.error_code is not None else None
            _log_send(event, cfg, receipt, result)
            for twin in _spellings(outbound_recipient, cfg):
                if not (result.state == "rejected" and str(result.error_code) == NOT_IN_ALLOWED_LIST):
                    break
                # Another spelling of the same line (TDF testers, 9/12).
                retry = build(twin)

                def retry_policy(sender, payload):
                    live_cfg = current_settings(cfg)
                    return (sender == event.sender and payload == retry
                            and live_cfg["REPLY_RECIPIENTS"] == cfg["REPLY_RECIPIENTS"]
                            and live_cfg["RECIPIENTS"] == cfg["RECIPIENTS"]
                            and event.contact in live_cfg["RECIPIENTS"]
                            and payload.get("to") == twin
                            and twin in argentine_spellings(_reply_recipient(event.contact, live_cfg))
                            and 0 <= clock() - event.timestamp < 24 * 3600
                            and not cutover_writer_fence_enabled(current_app.config)
                            and _knowledge_revision_current(revision))
                result = cloud.send_once(binding_loader=load, payload=retry, now=clock(),
                    policy_check=retry_policy, post=post or (lambda url, **kw: _graph_request("POST", url, **kw)))
                receipt.external_status = result.state
                receipt.external_message_sid = result.message_id
                receipt.error_code = str(result.error_code) if result.error_code is not None else None
                _log_send(event, cfg, receipt, result)
                if result.state == "accepted":
                    current_app.logger.info("TDF sandbox reply accepted with spelling=%d",
                                            argentine_spellings(outbound_recipient).index(twin) + 1)
                    _LEARNED_RECIPIENT[event.contact] = twin
                    outbound_recipient = twin
            _finish(delivery, "processed" if result.state == "accepted" else "failed",
                    None if result.state == "accepted" else "tdf_meta_send_" + result.state)
            _record_counted(result.state == "accepted")
            accepted += result.state == "accepted"
            if result.state == "accepted" and len(parts) > 1:
                try:
                    _send_more_parts(event, parts[1:], outbound_recipient, cfg, contact_key, load, clock, post)
                except Exception:
                    db.session.rollback()
            if result.state == "accepted":
                # The reply is already final. A document that cannot be sent
                # leaves the conversation exactly as the reply left it.
                try:
                    _send_handout(event, context, revision, outbound_recipient, cfg, contact_key, load, clock, post)
                except Exception:
                    db.session.rollback()
                # A screen reader gains nothing from an image of the options.
                if isinstance(context, dict) and context.get(PICTO_KEY) is True and not accessible:
                    try:
                        _send_board(event, context, revision, buttons, outbound_recipient, cfg, contact_key,
                                    load, clock, post)
                    except Exception:
                        db.session.rollback()
                if not voice_first and (voice_once or (isinstance(context, dict) and context.get(VOICE_KEY) is True
                                                       and not text_once)):
                    try:
                        _send_voice(event, context, revision, outbound_recipient, cfg, contact_key, load, clock, post)
                    except Exception:
                        db.session.rollback()
        except Exception:
            db.session.rollback()
            # Never retry the POST after an exception. Persist only a fixed code.
            persisted = db.session.get(WebhookDelivery, delivery.id)
            if persisted:
                _finish(persisted, "failed", "tdf_sandbox_processing_uncertain")
    return {"contract": CONTRACT, "accepted": accepted, "replayed": replayed, "statuses": statuses,
            "delivery_verified": False}
