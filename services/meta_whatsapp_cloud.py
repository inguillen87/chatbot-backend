"""Unwired Cloud API foundation. No registration, activation or default transport.

Local IDs/statuses never grant authority. A trusted future adapter must supply a
fresh Meta observation; actor/consent/window/template policy remains mandatory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import copy
import json
import re
from types import SimpleNamespace
from typing import Any, Callable, Mapping

from services.meta_whatsapp_credentials import MetaCredential, meta_id, open_token
from services.tenant_provider_credentials import ProviderCredentialError, _positive

_VERSION = re.compile(r"^v[1-9][0-9]{0,2}\.0$")
_RECIPIENT = re.compile(r"^[1-9][0-9]{6,14}$")
_WAMID = re.compile(r"^wamid\.[A-Za-z0-9_+=/-]{1,170}$")
_NAME = re.compile(r"^[a-z0-9_]{1,255}$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(?:_[A-Z]{2})?$")
MAX_RESPONSE_BYTES = 64 * 1024


class MetaContractError(RuntimeError):
    """Fixed reason codes only. Never include payloads, tokens or provider errors."""


@dataclass(frozen=True)
class MetaSenderSnapshot:
    tenant_id: int
    connection_id: int
    sender_id: int
    app_id: str
    waba_id: str
    phone_number_id: str
    environment: str


@dataclass(frozen=True)
class VerifiedMetaAuthority:
    """Adapter result, NOT a claim that this foundation observed a real account.

    There is no default adapter or persisted marker writer in this patch. The
    eventual adapter must verify token app/scopes, WABA membership, registered
    phone and webhook subscription against Meta, bound to credential revision.
    """
    sender: MetaSenderSnapshot
    credential_revision: int
    graph_version: str
    observed_at: int
    valid_until: int
    messaging_permitted: bool
    webhook_subscribed: bool


@dataclass(frozen=True)
class VerifiedMetaBinding:
    sender: MetaSenderSnapshot
    authority: VerifiedMetaAuthority
    credential: MetaCredential = field(repr=False)


def resolve_sender(*, phone_number_id: str, app_id: str, waba_id: str,
                   environment: str, now: int, app_config: Mapping,
                   authority_verifier: Callable | None = None,
                   expected_tenant_id: int | None = None, session=None) -> VerifiedMetaBinding:
    """Global exact sender uniqueness first, persisted column snapshots, no flush.

    expected_tenant_id is an additional constraint, never an authority source.
    Duplicate/dangling/foreign-provider rows fail closed rather than picking one.
    """
    from sqlalchemy import select
    from models import ProviderConnection as C, ProviderSender as S, TenantProfile as T, db
    from services.provider_platform import is_sender_ready_status

    phone_number_id, app_id, waba_id = map(meta_id, (phone_number_id, app_id, waba_id))
    if (environment not in {"production", "sandbox"} or type(now) is not int or now < 0
            or authority_verifier is None or not callable(authority_verifier)):
        raise MetaContractError("meta_verified_authority_required")
    if expected_tenant_id is not None:
        _positive(expected_tenant_id)
    session = session if session is not None else db.session
    rows = session.execute(select(
        S.id.label("sender_id"), S.tenant_id.label("sender_tenant_id"), S.waba_id,
        S.provider_connection_id, S.phone_number_id, S.status.label("sender_status"),
        C.id.label("id"), C.tenant_id, C.provider, C.channel, C.environment,
        C.external_app_id, C.external_account_id, C.credentials_ref, C.config,
        C.status.label("connection_status"),
        T.is_active,
    ).select_from(S).outerjoin(C, C.id == S.provider_connection_id)
        .outerjoin(T, T.id == S.tenant_id)
        .where(S.channel == "whatsapp", S.phone_number_id == phone_number_id)
        .limit(2).execution_options(autoflush=False)).all()
    if len(rows) != 1:
        raise MetaContractError("meta_sender_unknown_or_conflicting")
    row = rows[0]._mapping
    if (row["sender_tenant_id"] != row["tenant_id"] or row["is_active"] is not True
            or row["external_app_id"] != app_id or row["external_account_id"] != waba_id
            or row["waba_id"] != waba_id or row["environment"] != environment
            or (expected_tenant_id is not None and row["tenant_id"] != expected_tenant_id)):
        raise MetaContractError("meta_sender_binding_mismatch")
    # Persisted local suspension/disconnection vetoes even fresh remote authority.
    # Being locally ready remains only a prerequisite, never authorization.
    if (not is_sender_ready_status(row["sender_status"])
            or not is_sender_ready_status(row["connection_status"])):
        raise MetaContractError("meta_sender_locally_unavailable")
    connection = SimpleNamespace(**{key: row[key] for key in (
        "id", "tenant_id", "provider", "channel", "environment", "external_app_id",
        "external_account_id", "credentials_ref", "config")})
    credential = open_token(connection=connection, tenant_id=row["tenant_id"],
                            now=now, app_config=app_config)
    sender = MetaSenderSnapshot(_positive(row["tenant_id"]), _positive(row["id"]),
                                _positive(row["sender_id"]), app_id, waba_id,
                                phone_number_id, environment)
    # The callback is trusted server code, never supplied by an HTTP actor.
    try:
        authority = authority_verifier(sender, credential)
    except Exception:
        raise MetaContractError("meta_authority_verification_failed") from None
    if (not isinstance(authority, VerifiedMetaAuthority) or authority.sender != sender
            or type(authority.credential_revision) is not int
            or authority.credential_revision != credential.revision
            or not isinstance(authority.graph_version, str)
            or not _VERSION.fullmatch(authority.graph_version)
            or type(authority.observed_at) is not int or type(authority.valid_until) is not int
            or not 0 <= authority.observed_at <= now < authority.valid_until
            or authority.valid_until > credential.expires_at):
        raise MetaContractError("meta_authority_binding_invalid")
    return VerifiedMetaBinding(sender, authority, credential)


def text_payload(*, recipient: str, body: str) -> dict:
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(body, str) or not body.strip() or len(body) > 4096):
        raise MetaContractError("meta_message_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="text", text={"preview_url": False, "body": body})


def list_payload(*, recipient: str, body: str, rows: tuple[dict, ...],
                 button: str = "Elegir un tema", section: str = "Opciones") -> dict:
    """One section, at most ten detached rows. No URLs or operational dispatch."""
    def label(value, limit):
        return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
                and not any(ord(char) < 32 for char in value))
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(body, str) or not body.strip() or len(body) > 1024
            or not label(button, 20) or not label(section, 24)
            or not isinstance(rows, tuple) or not 1 <= len(rows) <= 10):
        raise MetaContractError("meta_list_payload_invalid")
    safe_rows, ids = [], set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) - {"id", "title", "description"}
                or not label(row.get("id"), 200) or not label(row.get("title"), 24)
                or ("description" in row and not label(row["description"], 72))
                or row["id"] in ids):
            raise MetaContractError("meta_list_payload_invalid")
        ids.add(row["id"])
        safe_rows.append({key: row[key] for key in ("id", "title", "description") if key in row})
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
        type="interactive", interactive={"type": "list", "body": {"text": body},
            "action": {"button": button, "sections": [{"title": section, "rows": safe_rows}]}})


_FLOW_ID = re.compile(r"[0-9]{6,32}")
_FLOW_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_FLOW_SCREEN = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


_FLOW_DATA_MAX_BYTES = 12 * 1024


def _flow_data_ok(data) -> bool:
    """Initial screen data: a small JSON object of strings and lists of strings or flat string objects."""
    if not isinstance(data, dict) or not data or len(data) > 20:
        return False

    def simple(value) -> bool:
        return isinstance(value, str) and len(value) <= 1024 and not any(ord(c) < 32 for c in value)

    for key, value in data.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key):
            return False
        if simple(value):
            continue
        if not isinstance(value, list) or len(value) > 100:
            return False
        for item in value:
            if simple(item):
                continue
            if (not isinstance(item, dict) or not item or len(item) > 6
                    or any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", k) or not simple(v) for k, v in item.items())):
                return False
    return len(json.dumps(data, ensure_ascii=False).encode()) <= _FLOW_DATA_MAX_BYTES


def flow_payload(*, recipient: str, body: str, flow_id: str, cta: str, token: str,
                 screen: str, draft: bool = False, data: dict | None = None) -> dict:
    """A static WhatsApp Flow opened on one of its screens, optionally with that screen's initial data
    (lists of options, date limits). No data endpoint, no URLs."""
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(body, str) or not body.strip() or len(body) > 1024
            or not isinstance(flow_id, str) or not _FLOW_ID.fullmatch(flow_id)
            or not isinstance(cta, str) or not cta.strip() or len(cta) > 20 or any(ord(c) < 32 for c in cta)
            or not isinstance(token, str) or not _FLOW_TOKEN.fullmatch(token)
            or not isinstance(screen, str) or not _FLOW_SCREEN.fullmatch(screen)
            or type(draft) is not bool):
        raise MetaContractError("meta_flow_payload_invalid")
    if data is not None and not _flow_data_ok(data):
        raise MetaContractError("meta_flow_payload_invalid")
    parameters = {"flow_message_version": "3", "flow_token": token, "flow_id": flow_id,
                  "flow_cta": cta, "flow_action": "navigate",
                  "flow_action_payload": {"screen": screen, **({"data": data} if data is not None else {})}}
    if draft:
        parameters["mode"] = "draft"
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
        type="interactive", interactive={"type": "flow", "body": {"text": body},
            "action": {"name": "flow", "parameters": parameters}})


# A button that opens a page goes only to Mercado Pago's checkout or to the
# platform's own receipt, voucher and payment pages.
_CTA_LINK = re.compile(
    r"https://(?:www\.mercadopago\.com\.ar/checkout/v1/redirect\?pref_id=[A-Za-z0-9_-]{1,120}"
    r"|sandbox\.mercadopago\.com\.ar/checkout/v1/redirect\?pref_id=[A-Za-z0-9_-]{1,120}"
    r"|www\.chatboc\.ar/(?:r|v)/[A-Za-z0-9]{10}"
    r"|www\.chatboc\.ar/pagar/[a-z0-9]{8})")


def cta_url_payload(*, recipient: str, body: str, label: str, url: str) -> dict:
    """One button that opens a page: paying an order, a receipt or a voucher."""
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(body, str) or not body.strip() or len(body) > 1024
            or not isinstance(label, str) or not label.strip() or len(label) > 20 or any(ord(c) < 32 for c in label)
            or not isinstance(url, str) or not _CTA_LINK.fullmatch(url)):
        raise MetaContractError("meta_cta_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
        type="interactive", interactive={"type": "cta_url", "body": {"text": body},
            "action": {"name": "cta_url", "parameters": {"display_text": label, "url": url}}})


# Same ids a list row carries (knowledge:<rev>:<node>, pref:helpful-yes): Meta allows 256 characters.
_REPLY_ID = re.compile(r"[a-z][a-z0-9_]{0,23}:[A-Za-z0-9_:.\-]{1,200}")


def reply_buttons_payload(*, recipient: str, body: str, buttons: tuple[tuple[str, str], ...]) -> dict:
    """Up to three quick-reply buttons: a small menu under the message."""
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(body, str) or not body.strip() or len(body) > 1024
            or not isinstance(buttons, tuple) or not 1 <= len(buttons) <= 3):
        raise MetaContractError("meta_buttons_payload_invalid")
    seen_ids, seen_titles, items = set(), set(), []
    for pair in buttons:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise MetaContractError("meta_buttons_payload_invalid")
        reply_id, title = pair
        if (not isinstance(reply_id, str) or not _REPLY_ID.fullmatch(reply_id) or reply_id in seen_ids
                or not isinstance(title, str) or not title.strip() or len(title) > 20
                or any(ord(c) < 32 for c in title) or title in seen_titles):
            raise MetaContractError("meta_buttons_payload_invalid")
        seen_ids.add(reply_id)
        seen_titles.add(title)
        items.append({"type": "reply", "reply": {"id": reply_id, "title": title}})
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
        type="interactive", interactive={"type": "button", "body": {"text": body},
            "action": {"buttons": items}})


def rebuild_interactive(item: dict, recipient: str) -> dict:
    """The allowlisted interactive message rebuilt from its parts: list, flow, link button, buttons.

    Every place that checks an interactive message before Meta (the outbox
    envelope and the send) uses this one function, so they accept the same set."""
    kind = item["type"]
    if kind == "flow":
        params = item["action"]["parameters"]
        return flow_payload(recipient=recipient, body=item["body"]["text"],
            flow_id=params["flow_id"], cta=params["flow_cta"], token=params["flow_token"],
            screen=params["flow_action_payload"]["screen"], draft=params.get("mode") == "draft",
            data=params["flow_action_payload"].get("data"))
    if kind == "cta_url":
        params = item["action"]["parameters"]
        return cta_url_payload(recipient=recipient, body=item["body"]["text"],
            label=params["display_text"], url=params["url"])
    if kind == "button":
        return reply_buttons_payload(recipient=recipient, body=item["body"]["text"],
            buttons=tuple((b["reply"]["id"], b["reply"]["title"]) for b in item["action"]["buttons"]))
    sections = item["action"]["sections"]
    if len(sections) != 1 or kind != "list":
        raise ValueError
    return list_payload(recipient=recipient, body=item["body"]["text"],
        rows=tuple(sections[0]["rows"]), button=item["action"]["button"], section=sections[0]["title"])


def media_payload(*, recipient: str, kind: str, media_id: str) -> dict:
    """Native media ID only; asset authority is a separate server/outbox fence.

    No URLs, caption truncation, ContentSid or template conversion. Schema is
    proposed from archived official examples; real Graph validation is pending.
    """
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(kind, str) or kind not in {"image", "sticker"}):
        raise MetaContractError("meta_media_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type=kind, **{kind: {"id": meta_id(media_id)}})


# The welcome sticker is delivered by link, only from the platform's own static
# welcome folder (a 512x512 WebP the repository ships). Never an arbitrary URL.
_STICKER_LINK = re.compile(r"https://api\.chatboc\.ar/static/welcome/[a-z0-9][a-z0-9-]{0,63}\.webp")


def sticker_link_payload(*, recipient: str, link: str) -> dict:
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(link, str) or not _STICKER_LINK.fullmatch(link)):
        raise MetaContractError("meta_sticker_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="sticker", sticker={"link": link})


# An accessible spoken version of a menu (a static welcome MP3 the repository ships)
# or of a published answer (Chatboc's signed audio route). Never an arbitrary URL.
_AUDIO_LINK = re.compile(
    r"https://api\.chatboc\.ar/static/welcome/[a-z0-9][a-z0-9-]{0,63}\.mp3"
    # Spoken version of published answers, signed by Chatboc (accessible mode with AUDIO).
    r"|https://api\.chatboc\.ar/api/public/tenants/[a-z0-9][a-z0-9-]{0,79}/institutional-assistant/audio/whatsapp/"
    r"[a-f0-9]{64}/[A-Za-z0-9][A-Za-z0-9_.,-]{0,380}\.mp3\?sig=[a-f0-9]{64}")


def audio_link_payload(*, recipient: str, link: str) -> dict:
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(link, str) or not _AUDIO_LINK.fullmatch(link)):
        raise MetaContractError("meta_audio_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="audio", audio={"link": link})


# Pictogram board of published options, signed by Chatboc (PICTOGRAMAS).
_IMAGE_LINK = re.compile(
    r"https://api\.chatboc\.ar/api/public/tenants/[a-z0-9][a-z0-9-]{0,79}/institutional-assistant/pictograms/whatsapp/"
    r"[a-f0-9]{64}/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\.png\?sig=[a-f0-9]{64}")


def image_link_payload(*, recipient: str, link: str, caption: str) -> dict:
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(link, str) or not _IMAGE_LINK.fullmatch(link)
            or not isinstance(caption, str) or not 1 <= len(caption) <= 1024):
        raise MetaContractError("meta_image_payload_invalid")
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="image", image={"link": link, "caption": caption})


# A document is delivered by link, and only from the platform's own public
# source route: tenant, published source and exact published revision.
_DOCUMENT_LINK = re.compile(
    r"https://api\.chatboc\.ar/api/public/tenants/[a-z0-9][a-z0-9-]{0,79}/institutional-assistant/"
    r"sources/[A-Za-z0-9][A-Za-z0-9._-]{0,119}\?revision=[a-f0-9]{64}")
_DOCUMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,116}\.pdf")


def document_payload(*, recipient: str, link: str, filename: str, caption: str | None = None) -> dict:
    """One PDF the organization published, fetched by Meta from its public route.

    No arbitrary URLs, no media upload and no other formats. Whether the source
    is public at that revision is the caller's fence, re-checked by the route."""
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(link, str) or not _DOCUMENT_LINK.fullmatch(link)
            or not isinstance(filename, str) or not _DOCUMENT_NAME.fullmatch(filename)
            or (caption is not None and (not isinstance(caption, str) or not caption.strip()
                                         or len(caption) > 1024 or any(ord(c) < 32 for c in caption)))):
        raise MetaContractError("meta_document_payload_invalid")
    document = {"link": link, "filename": filename}
    if caption is not None:
        document["caption"] = caption
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="document", document=document)


def template_payload(*, recipient: str, name: str, language: str,
                     body_parameters: tuple[str, ...] = ()) -> dict:
    """Text-body templates only; approval/consent are separately required to send."""
    if (not isinstance(recipient, str) or not _RECIPIENT.fullmatch(recipient)
            or not isinstance(name, str) or not _NAME.fullmatch(name)
            or not isinstance(language, str) or not _LANGUAGE.fullmatch(language)
            or not isinstance(body_parameters, tuple) or len(body_parameters) > 100
            or any(not isinstance(value, str) or not value or len(value) > 1024
                   for value in body_parameters)):
        raise MetaContractError("meta_template_payload_invalid")
    template = {"name": name, "language": {"code": language}}
    if body_parameters:
        template["components"] = [{"type": "body", "parameters": [
            {"type": "text", "text": value} for value in body_parameters]}]
    return dict(messaging_product="whatsapp", recipient_type="individual", to=recipient,
                type="template", template=template)


def reading_payload(*, message_id: str) -> dict:
    """«Visto» on the person's message and «escribiendo…» while the answer is prepared."""
    if not isinstance(message_id, str) or not _WAMID.fullmatch(message_id):
        raise MetaContractError("meta_message_payload_invalid")
    return {"messaging_product": "whatsapp", "status": "read", "message_id": message_id,
            "typing_indicator": {"type": "text"}}


def signal_reading(*, binding_loader: Callable[[], VerifiedMetaBinding], message_id: str,
                   now: int, policy_check: Callable | None, post: Callable | None) -> bool:
    """Tell the person their message was read and an answer is on its way. One short POST.

    A courtesy, never a dependency: it sends nothing to read, WhatsApp removes the sign by
    itself when the answer arrives (or after 25 seconds), and any refusal or failure only
    returns False. The answer never waits on it nor depends on it. Same authority and
    policy gates as a message."""
    if post is None or not callable(post) or policy_check is None or not callable(policy_check):
        return False
    try:
        payload = reading_payload(message_id=message_id)
        binding = binding_loader()
        if (not isinstance(binding, VerifiedMetaBinding) or type(now) is not int or now < 0
                or binding.authority.sender != binding.sender
                or binding.authority.credential_revision != binding.credential.revision
                or not binding.authority.observed_at <= now < binding.authority.valid_until
                or now >= binding.credential.expires_at
                or binding.authority.messaging_permitted is not True
                or binding.authority.webhook_subscribed is not True
                or not isinstance(binding.authority.graph_version, str)
                or not _VERSION.fullmatch(binding.authority.graph_version)):
            return False
        if policy_check(binding.sender, copy.deepcopy(payload)) is not True:
            return False
        response = post(f"https://graph.facebook.com/{binding.authority.graph_version}/"
                        f"{meta_id(binding.sender.phone_number_id)}/messages", json=payload, headers={
            "Authorization": "Bearer " + binding.credential.access_token,
            "Content-Type": "application/json"}, timeout=(1.5, 2.5), allow_redirects=False, verify=True)
        return getattr(response, "status_code", None) == 200
    except Exception:
        return False


@dataclass(frozen=True)
class MetaSendResult:
    state: str
    http_status: int | None = None
    message_id: str | None = field(default=None, repr=False)
    error_code: int | None = None
    retry_allowed: bool = False


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def send_once(*, binding_loader: Callable[[], VerifiedMetaBinding], payload: dict,
              now: int, policy_check: Callable | None, post: Callable | None) -> MetaSendResult:
    """One injected HTTPS POST. No redirects/retries; uncertainty needs reconcile.

    The adapter MUST have TLS validation enabled and automatic retries disabled.
    No requests Session/SDK/environment transport is created by this module.
    A fresh loader and policy check are required for every call, including replay.
    """
    if post is None or not callable(post) or policy_check is None or not callable(policy_check):
        raise MetaContractError("meta_send_adapters_required")
    if not isinstance(payload, dict):
        raise MetaContractError("meta_message_payload_invalid")
    # Reconstruct an allowlisted detached body; reject hidden/extra keys.
    try:
        if payload.get("type") == "text":
            safe = text_payload(recipient=payload["to"], body=payload["text"]["body"])
        elif payload.get("type") == "interactive":
            safe = rebuild_interactive(payload["interactive"], payload["to"])
        elif payload.get("type") == "audio" and isinstance(payload.get("audio"), dict) and set(payload["audio"]) == {"link"}:
            safe = audio_link_payload(recipient=payload["to"], link=payload["audio"]["link"])
        elif payload.get("type") == "image" and isinstance(payload.get("image"), dict) and set(payload["image"]) == {"link", "caption"}:
            safe = image_link_payload(recipient=payload["to"], link=payload["image"]["link"],
                                      caption=payload["image"]["caption"])
        elif payload.get("type") == "sticker" and isinstance(payload.get("sticker"), dict) and set(payload["sticker"]) == {"link"}:
            safe = sticker_link_payload(recipient=payload["to"], link=payload["sticker"]["link"])
        elif payload.get("type") in {"image", "sticker"}:
            kind = payload["type"]
            safe = media_payload(recipient=payload["to"], kind=kind, media_id=payload[kind]["id"])
        elif payload.get("type") == "document":
            item = payload["document"]
            safe = document_payload(recipient=payload["to"], link=item["link"],
                                    filename=item["filename"], caption=item.get("caption"))
        elif payload.get("type") == "template":
            tpl = payload["template"]
            parts = tpl.get("components", [])
            params = tuple(p["text"] for p in parts[0]["parameters"]) if parts else ()
            safe = template_payload(recipient=payload["to"], name=tpl["name"],
                                    language=tpl["language"]["code"], body_parameters=params)
        else:
            raise ValueError
        if payload != safe:
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise MetaContractError("meta_message_payload_invalid") from None
    try:
        binding = binding_loader()
    except (MetaContractError, ProviderCredentialError):
        raise
    except Exception:
        raise MetaContractError("meta_send_binding_unavailable") from None
    if (not isinstance(binding, VerifiedMetaBinding) or type(now) is not int or now < 0
            or binding.authority.sender != binding.sender
            or binding.authority.credential_revision != binding.credential.revision
            or not binding.authority.observed_at <= now < binding.authority.valid_until
            or now >= binding.credential.expires_at
            or binding.authority.messaging_permitted is not True
            or binding.authority.webhook_subscribed is not True
            or not isinstance(binding.authority.graph_version, str)
            or not _VERSION.fullmatch(binding.authority.graph_version)):
        raise MetaContractError("meta_send_authority_unavailable")
    # Actor authorization + consent + service window or approved tenant template.
    try:
        permitted = policy_check(binding.sender, copy.deepcopy(safe))
    except Exception:
        raise MetaContractError("meta_outbound_policy_unavailable") from None
    if permitted is not True:
        raise MetaContractError("meta_outbound_policy_denied")
    url = (f"https://graph.facebook.com/{binding.authority.graph_version}/"
           f"{meta_id(binding.sender.phone_number_id)}/messages")
    try:
        response = post(url, json=safe, headers={
            "Authorization": "Bearer " + binding.credential.access_token,
            "Content-Type": "application/json"}, timeout=(3.0, 10.0),
            allow_redirects=False, verify=True)
    except Exception:
        return MetaSendResult("uncertain")
    status = getattr(response, "status_code", None)
    if type(status) is not int or not 100 <= status <= 599:
        return MetaSendResult("uncertain")
    # A redirected, server-failed or malformed success may have accepted the POST.
    if status < 200 or 300 <= status < 400 or status >= 500:
        return MetaSendResult("uncertain", status)
    try:
        raw = response.content
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_RESPONSE_BYTES:
            raise ValueError
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except Exception:
        return MetaSendResult("uncertain", status)
    if 200 <= status < 300:
        messages = data.get("messages") if isinstance(data, dict) else None
        if (not isinstance(messages, list) or len(messages) != 1
                or not isinstance(messages[0], dict)
                or not isinstance(messages[0].get("id"), str)
                or not _WAMID.fullmatch(messages[0]["id"])
                or data.get("messaging_product") != "whatsapp"):
            return MetaSendResult("uncertain", status)
        return MetaSendResult("accepted", status, messages[0]["id"])
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return MetaSendResult("rejected", status, error_code=code if type(code) is int and 0 <= code <= 9999999 else None)
