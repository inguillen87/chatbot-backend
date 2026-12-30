"""DB-backed WhatsApp inbound processing and ordered provider outbox dispatch.

The public webhook validates the provider request and persists an allowlisted
turn.  This module claims that durable row, re-resolves its tenant/provider
scope, invokes the existing response pipeline inside a local Flask request
context, and captures every Twilio send into the transactional outbox.

No HTTP request is made back into this application and no Twilio signature is
fabricated during replay.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import asdict, dataclass
import hashlib
import json
import logging
import os
import re
import signal
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Mapping, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import current_app, g, has_app_context
from sqlalchemy.orm import joinedload
from twilio.rest import Client
from werkzeug.exceptions import HTTPException

from celery_utils import celery_app
from cutover_writer_fence import (
    background_writer_fence_report,
    cutover_writer_fence_enabled,
    log_background_writer_fence,
)
from extensions import db
from models import ProviderSender, TenantProfile, WhatsAppOutboundAttempt
from services.llm_provider_network_policy import require_provider_network
from services.global_writer_authority import (
    background_global_writer_authority_report,
)
from services.outbox_execution_budget import (
    outbox_persistence_budget,
    outbox_twilio_http_client,
)
from services.provider_platform import is_sender_ready_status
from services.whatsapp_provider_policy import meta_provider_isolation_enabled
from services.twilio_tech_provider import (
    TwilioRuntimeCredentials,
    resolve_twilio_runtime_credentials,
)
from services.whatsapp_inbound_durability import (
    WhatsAppInboundDurabilityConfigurationError,
    resolve_whatsapp_inbound_durability_policy,
    resolve_whatsapp_inbound_queue_tenants,
)
from services.whatsapp_inbound_turns import (
    MAX_PAYLOAD_SCRUB_BATCH_SIZE,
    PAYLOAD_SCRUB_RUN_CONTRACT_VERSION,
    InboundTurnClaim,
    OutboundAttemptClaim,
    accept_whatsapp_outbound_attempt,
    arm_meta_whatsapp_inbound_execution,
    claim_next_whatsapp_inbound_turn,
    claim_next_whatsapp_outbound_attempt,
    complete_whatsapp_inbound_turn,
    dead_whatsapp_outbound_attempt,
    dead_whatsapp_inbound_turn,
    fail_meta_whatsapp_inbound_execution,
    normalize_whatsapp_outbound_payload,
    renew_whatsapp_inbound_turn_lease,
    retry_whatsapp_outbound_attempt,
    retry_whatsapp_inbound_turn,
    scrub_expired_whatsapp_inbound_payloads,
    summarize_whatsapp_turn_health,
    uncertain_whatsapp_outbound_attempt,
)


logger = logging.getLogger(__name__)

INBOUND_TASK_NAME = "whatsapp.process_inbound_stream"
INBOUND_SWEEP_TASK_NAME = "whatsapp.sweep_inbound_turns"
OUTBOUND_TASK_NAME = "whatsapp.dispatch_outbound_attempts"
PAYLOAD_SCRUB_TASK_NAME = "whatsapp.scrub_expired_inbound_payloads"
_DEFAULT_STATUS_CALLBACK_CONNECTION_OVERRIDES = "rc=2&rp=5xx,ct,rt"
_PAYLOAD_SCRUB_BATCH_CONTRACT_VERSION = "whatsapp.inbound_payload_scrub_batch.v1"
_STANDBY_CONTRACT_VERSION = "whatsapp.durable_worker_standby.v1"
_ROUND_ROBIN_EXTENSION_KEY = "chatboc.whatsapp_durable_worker.round_robin"
_ROUND_ROBIN_LOCK = threading.Lock()

INTERVIEW_CONSENT_PROVIDER_RECEIPT_CONTRACT_VERSION = (
    "interview.consent_provider_receipt.v3"
)
_INTERVIEW_CONSENT_ACTION = re.compile(
    r"interview_consent_v3:([A-Za-z0-9_-]{43}):([0-9a-f]{64}):grant_consent\Z"
)

_OUTBOUND_PAYLOAD_FIELDS = frozenset(
    {
        "_chatboc_policy_metadata",
        "body",
        "content_sid",
        "content_variables",
        "from_",
        "media_url",
        "messaging_service_sid",
        "persistent_action",
        "status_callback",
        "to",
    }
)


class WhatsAppWorkerScopeError(RuntimeError):
    """A durable row no longer matches its tenant/provider ownership scope."""


def _rotate_tenant_ids(tenant_ids: tuple[int, ...]) -> tuple[int, ...]:
    """Rotate canaries once per process call without cross-thread races."""

    if len(tenant_ids) < 2:
        return tenant_ids
    with _ROUND_ROBIN_LOCK:
        cursors = current_app.extensions.setdefault(_ROUND_ROBIN_EXTENSION_KEY, {})
        start = int(cursors.get(tenant_ids, 0)) % len(tenant_ids)
        cursors[tenant_ids] = (start + 1) % len(tenant_ids)
    return tenant_ids[start:] + tenant_ids[:start]


def _worker_tenant_ids(
    tenant_id: Optional[int], *, provider: Optional[str] = None,
) -> tuple[int, ...]:
    """Return only configured canaries; explicit non-canaries are rejected."""

    if not has_app_context():
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_app_context_required"
        )
    config = current_app.config
    if provider is not None:
        canaries = resolve_whatsapp_inbound_queue_tenants(config, provider=provider)
    else:
        canaries = resolve_whatsapp_inbound_queue_tenants(config)
        if (config.get("META_WHATSAPP_INBOUND_WORKER_ENABLED") is True
                or config.get("META_WHATSAPP_OUTBOUND_ENABLED") is True):
            canaries |= resolve_whatsapp_inbound_queue_tenants(config, provider="meta")
    if tenant_id is None:
        return _rotate_tenant_ids(tuple(sorted(canaries)))
    if isinstance(tenant_id, bool):
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_tenant_invalid"
        )
    try:
        requested_tenant = int(tenant_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_tenant_invalid"
        ) from exc
    if requested_tenant <= 0:
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_tenant_invalid"
        )
    if requested_tenant not in canaries:
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_tenant_not_canary"
        )
    return (requested_tenant,)


def _extract_interview_consent_provider_receipt(
    payload: Mapping[str, Any],
) -> Optional[dict[str, Any]]:
    """Return an interview consent receipt from an exact provider control.

    ``payload`` is the allowlisted payload already persisted after provider
    authentication.  Free-form ``Body`` and visible button labels are
    deliberately ignored: only the opaque action value delivered in
    ``ButtonPayload`` or ``ListId`` can grant consent.  Conflicting interactive
    values fail closed.
    """

    interactive_values: list[str] = []
    for field in ("ButtonPayload", "ListId"):
        value = payload.get(field)
        if value in (None, ""):
            continue
        if not isinstance(value, str):
            return None
        interactive_values.append(value)

    if not interactive_values or len(set(interactive_values)) != 1:
        return None

    match = _INTERVIEW_CONSENT_ACTION.fullmatch(interactive_values[0])
    if match is None:
        return None

    nonce = match.group(1)
    return {
        "contract_version": INTERVIEW_CONSENT_PROVIDER_RECEIPT_CONTRACT_VERSION,
        "challenge_nonce_sha256": hashlib.sha256(nonce.encode("ascii")).hexdigest(),
        "consent_text_sha256": match.group(2),
        "action": "grant_consent",
        "granted": True,
    }


@dataclass(frozen=True)
class InboundProcessingResult:
    status: str
    turn_id: Optional[str]
    tenant_id: Optional[int]
    outbound_count: int = 0
    response_status: Optional[int] = None
    error_code: Optional[str] = None


@dataclass(frozen=True)
class OutboundDispatchResult:
    status: str
    attempt_id: Optional[str]
    tenant_id: Optional[int]
    provider_message_sid: Optional[str] = None
    error_code: Optional[str] = None


class WhatsAppOutboundCollector:
    """Collect legacy Twilio calls as ordered durable outbox specifications."""

    def __init__(self, *, turn_id: str) -> None:
        self.turn_id = str(turn_id)
        self._delay_stack: list[int] = [0]
        self._outbound: list[dict[str, Any]] = []

    @property
    def outbound(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._outbound)

    @contextmanager
    def delay(self, seconds: Any) -> Iterator[None]:
        if isinstance(seconds, bool):
            normalized = 0
        else:
            try:
                normalized = max(0, int(seconds or 0))
            except (TypeError, ValueError, OverflowError):
                normalized = 0
        self._delay_stack.append(normalized)
        try:
            yield
        finally:
            self._delay_stack.pop()

    def capture(self, params: Mapping[str, Any]) -> SimpleNamespace:
        raw = dict(params or {})
        if "from" in raw and "from_" not in raw:
            raw["from_"] = raw.pop("from")
        payload = {
            key: value
            for key, value in raw.items()
            if key in _OUTBOUND_PAYLOAD_FIELDS and value is not None
        }
        normalized = normalize_whatsapp_outbound_payload(payload)
        sequence_no = len(self._outbound) + 1
        message_kind = _infer_outbound_kind(normalized)
        self._outbound.append(
            {
                "message_kind": message_kind,
                "payload": normalized,
                "delay_seconds": self._delay_stack[-1],
                "idempotency_key": (
                    f"whatsapp-turn:{self.turn_id}:captured:{sequence_no}"
                ),
            }
        )
        synthetic_sid = "SMQ" + hashlib.sha256(
            f"{self.turn_id}:{sequence_no}".encode("utf-8")
        ).hexdigest()[:29]
        return SimpleNamespace(sid=synthetic_sid, status="queued")


class _InboundLeaseHeartbeat:
    """Keep a long STT/vision/LLM turn fenced while it is executing."""

    def __init__(self, *, app: Any, claim: InboundTurnClaim, lease_seconds: int) -> None:
        self.app = app
        self.claim = claim
        self.lease_seconds = max(30, min(int(lease_seconds), 3600))
        self.interval = max(5.0, min(self.lease_seconds / 3.0, 60.0))
        self._stop = threading.Event()
        self._lost = threading.Event()
        execution_context = copy_context()
        self._thread = threading.Thread(
            target=lambda: execution_context.run(self._run),
            name=f"whatsapp-lease-{claim.turn_id[:8]}",
            daemon=True,
        )

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=min(self.interval + 1.0, 5.0))

    def renew_now(self) -> bool:
        if self.lost:
            return False
        renewed = renew_whatsapp_inbound_turn_lease(
            self.claim.turn_id,
            self.claim.lease_token,
            lease_seconds=self.lease_seconds,
        )
        if renewed is None:
            self._lost.set()
            return False
        return True

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                with self.app.app_context():
                    if not self.renew_now():
                        return
                    db.session.remove()
            except Exception as exc:
                # Do not claim ownership after a failed renewal. The main
                # worker verifies the fence once more before completion.
                self._lost.set()
                logger.error(
                    "[WHATSAPP_WORKER] Inbound lease heartbeat failed "
                    "turn_id=%s error_type=%s",
                    self.claim.turn_id,
                    type(exc).__name__,
                )
                return


def _infer_outbound_kind(payload: Mapping[str, Any]) -> str:
    if payload.get("content_sid"):
        return "template"
    if payload.get("persistent_action"):
        return "interactive"
    media_urls = payload.get("media_url") or []
    if isinstance(media_urls, str):
        media_urls = [media_urls]
    if media_urls:
        first = str(media_urls[0] or "").lower().split("?", 1)[0]
        if first.endswith((".aac", ".m4a", ".mp3", ".ogg", ".opus", ".wav")):
            return "audio"
        return "media"
    return "text"


def _normalize_address(value: Any) -> str:
    rendered = str(value or "").strip().lower()
    if rendered.startswith("whatsapp:"):
        rendered = rendered.removeprefix("whatsapp:").strip()
    return rendered


def _load_claim_scope(
    claim: InboundTurnClaim | OutboundAttemptClaim,
) -> tuple[TenantProfile, Optional[ProviderSender], TwilioRuntimeCredentials]:
    tenant = db.session.get(TenantProfile, int(claim.tenant_id))
    if tenant is None:
        raise WhatsAppWorkerScopeError("tenant_scope_missing")

    sender: Optional[ProviderSender] = None
    if claim.provider_sender_id is not None:
        sender = (
            ProviderSender.query.options(
                joinedload(ProviderSender.tenant),
                joinedload(ProviderSender.provider_connection),
            )
            .filter(ProviderSender.id == int(claim.provider_sender_id))
            .first()
        )
        if sender is None:
            raise WhatsAppWorkerScopeError("provider_sender_missing")
        if int(sender.tenant_id or 0) != int(claim.tenant_id):
            raise WhatsAppWorkerScopeError("provider_sender_tenant_mismatch")
        if str(sender.channel or "").strip().lower() != "whatsapp":
            raise WhatsAppWorkerScopeError("provider_sender_channel_mismatch")
        if not is_sender_ready_status(sender.status):
            raise WhatsAppWorkerScopeError("provider_sender_not_ready")
        if sender.provider_connection_id != claim.provider_connection_id:
            raise WhatsAppWorkerScopeError("provider_connection_scope_mismatch")
    elif claim.provider_connection_id is not None:
        raise WhatsAppWorkerScopeError("provider_connection_without_sender")

    credentials = resolve_twilio_runtime_credentials(
        tenant=tenant,
        provider_connection=(
            getattr(sender, "provider_connection", None) if sender else None
        ),
        app_config=current_app.config,
    )
    if not credentials.ready:
        raise WhatsAppWorkerScopeError("twilio_credentials_unavailable")
    return tenant, sender, credentials


def _validate_inbound_claim_scope(
    claim: InboundTurnClaim,
    *,
    sender: Optional[ProviderSender],
    credentials: TwilioRuntimeCredentials,
) -> None:
    payload = claim.payload
    request_account_sid = str(payload.get("AccountSid") or "").strip()
    if request_account_sid and request_account_sid != credentials.account_sid:
        raise WhatsAppWorkerScopeError("twilio_account_scope_mismatch")

    if sender is None:
        return
    expected_destination = _normalize_address(
        sender.phone_number or sender.sender_id
    )
    actual_destination = _normalize_address(payload.get("To"))
    if expected_destination and actual_destination != expected_destination:
        raise WhatsAppWorkerScopeError("twilio_destination_scope_mismatch")
    service_sid = str(
        payload.get("MessagingServiceSid") or payload.get("ServiceSid") or ""
    ).strip()
    if (
        service_sid
        and sender.messaging_service_sid
        and service_sid != sender.messaging_service_sid
    ):
        raise WhatsAppWorkerScopeError("twilio_service_scope_mismatch")


def _internal_base_url() -> str:
    for key in (
        "PUBLIC_API_BASE_URL",
        "BACKEND_URL",
        "API_BASE_URL",
        "APP_BASE_URL",
        "BASE_URL",
    ):
        candidate = str(current_app.config.get(key) or "").strip().rstrip("/")
        if candidate.startswith(("http://", "https://")):
            return candidate
    return "http://localhost"


def _response_status_code(response: Any) -> int:
    if isinstance(response, tuple) and len(response) >= 2:
        try:
            return int(response[1])
        except (TypeError, ValueError, OverflowError):
            return 500
    status_code = getattr(response, "status_code", None)
    if status_code is not None:
        try:
            return int(status_code)
        except (TypeError, ValueError, OverflowError):
            return 500
    return 200


_MEDIA_PAUSE_SECONDS = 2.0


def _pause_after_media(attempt_id, deadline_monotonic, clock) -> None:
    """Meta fetches a sticker/audio link before delivering it; a short pause keeps
    the next message (the menu) from overtaking it on the person's phone."""
    if current_app.config.get("TESTING") is True:
        return
    try:
        row = WhatsAppOutboundAttempt.query.filter_by(attempt_id=attempt_id).first()
        message = ((row.payload_json or {}).get("message") or {}) if row is not None else {}
        if message.get("type") not in {"sticker", "audio", "image"}:
            return
        remaining = (deadline_monotonic - clock()) if deadline_monotonic is not None else _MEDIA_PAUSE_SECONDS + 1
        if remaining > _MEDIA_PAUSE_SECONDS + 1:
            time.sleep(_MEDIA_PAUSE_SECONDS)
    except Exception:
        return


def _inbound_worker_providers(tenant_id: int) -> tuple[str, ...]:
    providers = ("twilio",) if tenant_id in resolve_whatsapp_inbound_queue_tenants(
        current_app.config) else ()
    if current_app.config.get("META_WHATSAPP_INBOUND_WORKER_ENABLED") is not True:
        return providers
    if tenant_id not in resolve_whatsapp_inbound_queue_tenants(current_app.config, provider="meta"):
        return providers
    from services.domain_effect_gate import (
        DomainEffectOutboxConfigurationError, resolve_domain_effect_outbox_policy,
    )

    try:
        policy = resolve_domain_effect_outbox_policy(current_app.config, tenant_id=tenant_id)
    except DomainEffectOutboxConfigurationError:
        return providers
    return (*providers, "meta") if policy.enabled else providers


def _outbound_worker_providers(tenant_id: int) -> tuple[str, ...]:
    providers = ("twilio",) if tenant_id in resolve_whatsapp_inbound_queue_tenants(
        current_app.config) else ()
    if (current_app.config.get("META_WHATSAPP_OUTBOUND_ENABLED") is True
            and tenant_id in resolve_whatsapp_inbound_queue_tenants(
                current_app.config, provider="meta")):
        return (*providers, "meta")
    return providers


def _stage_meta_contact_interaction(turn):
    """Stage the supported Meta municipal inbound CRM entry in its owned unit."""
    from copy import deepcopy
    from services.crm_intelligence import (
        emit_crm_contact_update, record_contact_interaction, resolve_or_create_contact,
    )
    from services.whatsapp_conversation_uow import (
        ConversationUnitOfWork, ConversationUnitOfWorkError,
    )

    unit = turn.unit_of_work
    if not isinstance(unit, ConversationUnitOfWork):
        raise ConversationUnitOfWorkError("meta_inbound_crm_owner_required")
    try:
        unit.require_turn(turn)
        tenant = turn.tenant_profile
        kind = unit.claim.message_kind
        if (unit.claim.provider != "meta" or kind not in {"text", "location"}
                or tenant.tipo != "municipio" or tenant.municipio_id != turn.owner_user.id):
            unit.fail("meta_inbound_crm_scope_invalid")
        recipient = unit.contact_identity
        writer_scope = {
            "unit_of_work": unit,
            "conversation_turn_id": unit.claim.turn_id,
        }
        # Recheck after the response handlers and immediately before the writers.
        # No legacy profile or owner PII is adopted as the current recipient.
        unit.require_turn(turn)
        contact = resolve_or_create_contact(
            tenant, phone=recipient, whatsapp_id=recipient,
            name=None, legacy_user=None, contact_type="neighbor",
            source="whatsapp_inbound", **writer_scope,
        )
        payload = record_contact_interaction(
            tenant=tenant, contact=contact,
            message_body=turn.message_body if kind == "text" else "",
            channel="whatsapp", direction="inbound", source="whatsapp_webhook",
            metadata={
                "event_type": "whatsapp_inbound",
                "message_sid": unit.claim.provider_message_sid,
                "source_event_id": unit.claim.provider_message_sid,
                "provider": "meta",
            },
            content_type=kind, emit=False, **writer_scope,
        )
        unit.require_turn(turn)
        realtime_tenant = SimpleNamespace(id=tenant.id, slug=tenant.slug)
        realtime_payload = deepcopy(payload)
        unit.defer_after_commit("crm_contact_update",
            lambda tenant=realtime_tenant, payload=realtime_payload:
                emit_crm_contact_update(tenant, payload))
    except Exception as exc:
        unit.fail("meta_inbound_crm_write_failed", exc)


def _transcribe_meta_voice_note(claim, runtime):
    """(transcript, None) or (None, reason). Runs before the conversation transaction.

    Same validated download/hash/Opus checks and private transcriber as the TDF pilot;
    the recording and transcript stay in memory for this turn only.
    """
    from types import SimpleNamespace
    from sqlalchemy.orm import Session
    from services import tdf_meta_audio
    from services.meta_whatsapp_outbox import _identity
    from services.meta_whatsapp_runtime import GRAPH_VERSION_KEY, _object_response

    try:
        reference = claim.payload["reference"]
        identity = _identity(reference["identity"])
        source = reference["source"]
        with Session(bind=db.engine) as active:
            observed = runtime.load_binding(identity, session=active)

        def binding_loader():
            with Session(bind=db.engine) as active:
                return runtime.recheck_local_binding(observed, session=active)

        event = SimpleNamespace(content_type="audio", media_id=claim.payload["input"]["media_id"],
                                media_mime_type="audio/ogg", media_sha256=None, sender=identity,
                                timestamp=int(source["timestamp"]))
        text = tdf_meta_audio.transcribe_meta_voice_note(
            event, cfg={"GRAPH_VERSION": runtime.config.get(GRAPH_VERSION_KEY, "v25.0")},
            binding_loader=binding_loader, now=runtime.now,
            metadata_request=runtime.get, metadata_parser=_object_response,
            expected_sender=identity)
        return text, None
    except tdf_meta_audio.TdfAudioError as error:
        return None, str(error)
    except Exception:
        return None, "tdf_audio_unavailable"


def _store_meta_photo(claim, runtime):
    """Only for Comunidades organizations: fetch the photo from Meta and keep it privately.

    Runs before the turn's transaction (network I/O), like voice notes. Returns
    (private reference, None) or (None, problem code); never raises."""
    from sqlalchemy.orm import Session
    from services.comunidades_rubro import is_comunidades
    from services.meta_whatsapp_outbox import _identity
    from services.meta_whatsapp_photo import MetaPhotoError, fetch_meta_photo, store_private_photo
    from services.meta_whatsapp_runtime import GRAPH_VERSION_KEY, _object_response
    try:
        with Session(bind=db.engine) as active:
            tenant = active.get(TenantProfile, claim.tenant_id)
            if tenant is None or not is_comunidades(tenant):
                return None, "meta_photo_not_enabled"
            slug = tenant.slug
        reference = claim.payload["reference"]
        identity = _identity(reference["identity"])
        source = reference["source"]
        with Session(bind=db.engine) as active:
            observed = runtime.load_binding(identity, session=active)

        def binding_loader():
            with Session(bind=db.engine) as active:
                return runtime.recheck_local_binding(observed, session=active)

        data, mime = fetch_meta_photo(
            claim.payload["input"]["media_id"], sender=identity, timestamp=int(source["timestamp"]),
            cfg={"GRAPH_VERSION": runtime.config.get(GRAPH_VERSION_KEY, "v25.0")},
            binding_loader=binding_loader, now=runtime.now,
            metadata_request=runtime.get, metadata_parser=_object_response)
        return store_private_photo(slug, data, mime), None
    except MetaPhotoError as error:
        return None, str(error)
    except Exception:
        return None, "meta_photo_unavailable"


def _voice_note_problem_text(code):
    if code == "tdf_audio_format_unsupported":
        reason = "Puedo escuchar las notas de voz grabadas con el micrófono de WhatsApp."
    elif code == "tdf_audio_too_large":
        reason = "La nota de voz es muy larga. Probá con una más corta."
    elif code == "tdf_audio_question_too_long":
        reason = "Es mucho para una sola nota. Probá contarlo en notas más cortas."
    else:
        reason = "No pude entender la nota de voz. Probá de nuevo hablando cerca del teléfono."
    return "🎙️ " + reason + " También podés escribirme o tocar una opción. Escribí MENÚ para ver las opciones."


def _process_meta_whatsapp_inbound_claim(claim: InboundTurnClaim) -> InboundProcessingResult:
    """Run the supported native slices and stage their replies in one unit."""
    from models import ChatSessionContext, User
    from services.meta_whatsapp_conversation_sink import MetaConversationSink
    from services.meta_whatsapp_outbox import _canonical, _runtime
    from services.meta_whatsapp_runtime import MetaRuntimeError
    from services.constants import CONTEXTO_MUNICIPIO
    from services.municipio_responder import try_execute_municipal_meta_claim_draft
    from services.meta_whatsapp_survey import (
        STATE_KEY as SURVEY_NAVIGATION_KEY, try_execute_meta_survey,
    )
    from services.meta_whatsapp_welcome import try_execute_meta_welcome
    from services.meta_whatsapp_knowledge import try_execute_meta_knowledge, try_execute_meta_transit_location
    from services.meta_whatsapp_my_claims import try_execute_meta_my_claims
    from services.meta_whatsapp_news import try_execute_meta_news
    from services.meta_whatsapp_points import try_execute_meta_points
    from services.meta_claim_status_notice import try_execute_meta_claim_rating
    from services.municipio_responder import try_execute_meta_contact_name, try_execute_meta_human_request
    from services.meta_whatsapp_pyme_text import execute_pyme_meta_text_turn
    from services.whatsapp_survey_conversation import WHATSAPP_SURVEY_FLOW_STATE_KEY
    from services.whatsapp_conversation_contract import ConversationMode, ConversationTurn
    from services.whatsapp_conversation_turn import execute_municipal_meta_text_followup
    from services.whatsapp_conversation_uow import (
        ConversationCommitUncertain,
        ConversationUnitOfWork,
        ConversationUnitOfWorkError,
    )

    def result(status, error_code=None, outbound_count=0):
        logger.info(
            "[WHATSAPP_WORKER] Meta inbound turn status=%s outbound=%s error_code=%s",
            status, outbound_count,
            error_code if isinstance(error_code, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}", error_code) else "-",
        )
        return InboundProcessingResult(status, claim.turn_id, claim.tenant_id,
                                       outbound_count=outbound_count, error_code=error_code)

    _worker_tenant_ids(claim.tenant_id, provider="meta")
    if "meta" not in _inbound_worker_providers(claim.tenant_id):
        raise WhatsAppWorkerScopeError("meta_inbound_worker_provider_not_enabled")
    try:
        if not arm_meta_whatsapp_inbound_execution(claim.turn_id, claim.lease_token):
            return result("lost_lease", "meta_execution_fence_not_owned")
    except Exception:
        # The arming transaction may have committed without an acknowledgement.
        return result("commit_uncertain", "meta_execution_fence_uncertain")

    # A new app context owns a clean Flask-SQLAlchemy Session. The parent
    # worker context may already hold its own read transaction.
    app = current_app._get_current_object()
    with app.app_context():
        session = db.session()
        rollback_confirmed = False
        permanent = False
        try:
            runtime = _runtime()
            voice_text, voice_problem = (None, None)
            if claim.message_kind == "audio":
                voice_text, voice_problem = _transcribe_meta_voice_note(claim, runtime)
            photo_ref, photo_problem = (None, None)
            if claim.message_kind == "image":
                photo_ref, photo_problem = _store_meta_photo(claim, runtime)
            transaction = session.begin()
            connection = session.connection()
            if (connection.dialect.name == "sqlite"
                    and not connection.connection.driver_connection.in_transaction):
                connection.exec_driver_sql("BEGIN")
            with ConversationUnitOfWork(session=session, transaction=transaction,
                                        claim=claim, clock=runtime.now) as unit:
                if _canonical(claim.payload) != claim.payload_digest:
                    unit.fail("meta_inbound_payload_digest_mismatch")
                source = claim.payload["reference"]["source"]
                kind = claim.message_kind
                if kind not in {"text", "location", "interactive", "audio", "image"} or source["content_type"] != kind:
                    unit.fail("meta_inbound_worker_kind_unsupported")
                unit.voice_transcript = voice_text
                tenant = session.get(TenantProfile, claim.tenant_id)
                context = session.get(ChatSessionContext, claim.chat_session_id)
                owner = session.get(User, context.user_id)
                if owner is None:
                    unit.fail("meta_inbound_owner_missing")
                incoming = claim.payload["input"]
                from services.comunidades_rubro import is_comunidades
                if is_comunidades(tenant):
                    # Buildings, gated communities and clubs: the phone is the neighbour's identity
                    # and the community engine answers every kind of message.
                    turn = ConversationTurn(
                        owner_user=owner, tenant_profile=tenant, tenant_id=claim.tenant_id,
                        end_user=None, session_context=context, chat_session_id=claim.chat_session_id,
                        contact_identity=unit.contact_identity,
                        message_body=(voice_text if kind == "audio" else incoming.get("text")) or "",
                        location=None, action_id=None,
                        source_event_id=claim.provider_message_sid, durable_claim=claim,
                        mode=ConversationMode(False, False), unit_of_work=unit,
                    )
                    unit.require_turn(turn)
                    sink = MetaConversationSink(unit)
                    from services.comunidades_meta import execute_comunidades_meta_turn
                    execute_comunidades_meta_turn(turn, sink, kind=kind, incoming=incoming,
                                                  voice_text=voice_text, voice_problem=voice_problem,
                                                  photo_ref=photo_ref, photo_problem=photo_problem)
                    committed = unit.commit_reply(sink.bundle(), runtime=runtime)
                    return result("completed", outbound_count=len(committed.receipt.outbound_attempt_ids))
                if kind == "image":
                    # Other organizations do not take photos on this channel yet: a clear way forward.
                    sink = MetaConversationSink(unit)
                    sink.emit_text("📷 Recibí la imagen, pero por ahora no puedo verlas por este chat. "
                                   "Escribime tu consulta, por favor. Escribí MENÚ para ver las opciones.")
                    committed = unit.commit_reply(sink.bundle(), runtime=runtime)
                    return result("completed", outbound_count=len(committed.receipt.outbound_attempt_ids))
                if kind == "interactive":
                    # Buttons and Flows belong to the store (when this organization
                    # turned it on). Anything else gets a plain way back.
                    from services.meta_whatsapp_store import try_execute_meta_store
                    tenant = session.get(TenantProfile, claim.tenant_id)
                    context = session.get(ChatSessionContext, claim.chat_session_id)
                    owner = session.get(User, context.user_id)
                    if owner is None:
                        unit.fail("meta_inbound_owner_missing")
                    turn = ConversationTurn(
                        owner_user=owner, tenant_profile=tenant, tenant_id=claim.tenant_id,
                        end_user=None, session_context=context, chat_session_id=claim.chat_session_id,
                        contact_identity=unit.contact_identity, message_body="",
                        location=None, action_id=None,
                        source_event_id=claim.provider_message_sid, durable_claim=claim,
                        mode=ConversationMode(False, False), unit_of_work=unit,
                    )
                    unit.require_turn(turn)
                    sink = MetaConversationSink(unit)
                    from services.meta_whatsapp_survey import selection_text
                    if (tenant.tipo == "municipio"
                            and selection_text(incoming.get("selection")) is not None
                            and try_execute_meta_survey(turn, sink)):
                        pass  # A tap on a survey list or answer button: same path as typing it.
                    elif (tenant.tipo == "municipio" and incoming.get("selection") == "menu:humano"
                          and try_execute_meta_human_request(turn, sink)):
                        pass  # «Hablar con una persona».
                    elif (tenant.tipo == "municipio"
                          and try_execute_meta_points(turn, sink, str(incoming.get("selection") or ""))):
                        pass  # «Mis puntos»: balance, benefits and redemption with confirmation.
                    elif (tenant.tipo == "municipio"
                          and try_execute_meta_news(turn, sink, str(incoming.get("selection") or ""))):
                        pass  # «Novedades y eventos» published by the organization.
                    elif (tenant.tipo == "municipio"
                          and incoming.get("selection") == "menu:mis_reclamos"
                          and try_execute_meta_my_claims(turn, sink, incoming["selection"])):
                        pass  # «Mis reclamos»: status of the claims from this number.
                    elif (tenant.tipo == "municipio"
                          and str(incoming.get("selection") or "").startswith("knowledge:")
                          and try_execute_meta_knowledge(turn, sink, incoming["selection"])):
                        pass  # A published topic: same as choosing it on the web menu.
                    elif (tenant.tipo == "municipio"
                          and (incoming.get("selection") == "menu:reclamo"
                               or str(incoming.get("selection") or "").startswith(("reclamo_cat:", "reclamo:")))
                          and try_execute_municipal_meta_claim_draft(turn, sink)):
                        pass  # The welcome "Iniciar reclamo" button: same draft as typing it.
                    elif not try_execute_meta_store(turn, sink):
                        sink.emit_text("No pude leer esa opción. Escribí MENÚ para ver las opciones.")
                    committed = unit.commit_reply(sink.bundle(), runtime=runtime)
                    return result("completed", outbound_count=len(committed.receipt.outbound_attempt_ids))
                if kind == "audio" and (voice_text is None or tenant.tipo != "municipio"):
                    # Unreadable note (or an organization without voice support yet):
                    # a clear way forward, nothing else is done.
                    sink = MetaConversationSink(unit)
                    sink.emit_text(_voice_note_problem_text(voice_problem) if tenant.tipo == "municipio" else
                                   "🎙️ Por ahora no puedo escuchar notas de voz. Escribime tu consulta, por favor.")
                    committed = unit.commit_reply(sink.bundle(), runtime=runtime)
                    return result("completed", outbound_count=len(committed.receipt.outbound_attempt_ids))
                location = None
                if kind == "location":
                    lat, lon = incoming["location"]
                    location = {"latitude": lat, "longitude": lon}
                turn = ConversationTurn(
                    owner_user=owner, tenant_profile=tenant, tenant_id=claim.tenant_id,
                    end_user=None, session_context=context, chat_session_id=claim.chat_session_id,
                    contact_identity=unit.contact_identity,
                    message_body=(voice_text if kind == "audio" else incoming["text"]) or "",
                    location=location, action_id=None,
                    source_event_id=claim.provider_message_sid, durable_claim=claim,
                    mode=ConversationMode(False, False), unit_of_work=unit,
                )
                unit.require_turn(turn)
                sink = MetaConversationSink(unit)
                from services.meta_whatsapp_store import try_execute_meta_store
                if kind == "text" and try_execute_meta_store(turn, sink):
                    pass  # TIENDA, LISTO, PEDIDO, VACIAR: this organization's own store.
                elif tenant.tipo == "pyme":
                    execute_pyme_meta_text_turn(turn, sink)
                else:
                    context_data = context.context_data
                    municipal = (context_data.get(CONTEXTO_MUNICIPIO)
                                 if isinstance(context_data, dict) else None)
                    survey_active_before = (isinstance(municipal, dict)
                        and (SURVEY_NAVIGATION_KEY in municipal
                             or WHATSAPP_SURVEY_FLOW_STATE_KEY in municipal))
                    handled_survey = False
                    if try_execute_meta_contact_name(turn, sink):
                        pass  # «Me llamo Ana»: remembered for greetings and cases.
                    elif try_execute_meta_welcome(turn, sink):
                        pass
                    elif try_execute_meta_human_request(turn, sink):
                        pass  # «Hablar con una persona» and the topic that follows it.
                    else:
                        handled_survey = try_execute_meta_survey(turn, sink)
                        if (not handled_survey
                                and not try_execute_municipal_meta_claim_draft(turn, sink)):
                            # A location shared outside a claim: the closest bus stops, only where
                            # the municipality connected its stops. Anywhere else it stays unsupported.
                            near_stops = kind == "location" and try_execute_meta_transit_location(turn, sink)
                            if not near_stops and kind not in {"text", "audio"}:
                                unit.fail("meta_inbound_worker_kind_unsupported")
                            if near_stops:
                                pass
                            elif try_execute_meta_claim_rating(turn, sink):
                                pass  # 1-5 answer to «¿Cómo te atendimos?».
                            elif try_execute_meta_my_claims(turn, sink, turn.message_body):
                                pass  # «Mis reclamos» / «estado de mi reclamo», typed or spoken.
                            elif try_execute_meta_points(turn, sink, turn.message_body):
                                pass  # «puntos», «canjear», «mercado», typed or spoken.
                            elif try_execute_meta_news(turn, sink, turn.message_body):
                                pass  # «novedades», «eventos», «agenda», typed or spoken.
                            elif isinstance((context.context_data or {}).get("active_ticket_followup"), dict):
                                execute_municipal_meta_text_followup(turn, sink)
                            elif not try_execute_meta_knowledge(turn, sink, turn.message_body):
                                # Never leave a person without an answer.
                                sink.emit_text("No llegué a entender tu mensaje. Escribí MENÚ para ver las "
                                               "opciones, o contame qué necesitás con otras palabras.")
                    unit.require_turn(turn)
                    # Survey answers/consent and greetings during a preserved survey
                    # stay out of the new phone-linked CRM history, even if the
                    # handler clears its final navigation/flow state on this turn.
                    # A voice note's transcript is never written to the CRM history.
                    if not handled_survey and not survey_active_before and kind != "audio":
                        _stage_meta_contact_interaction(turn)
                committed = unit.commit_reply(sink.bundle(), runtime=runtime)
            return result("completed", outbound_count=len(committed.receipt.outbound_attempt_ids))
        except ConversationCommitUncertain:
            error_code = "meta_commit_uncertain"
        except Exception as exc:
            error_code = type(exc).__name__
            permanent = isinstance(exc, ConversationUnitOfWorkError)
            if permanent:
                error_code = str(exc)
            elif isinstance(exc, MetaRuntimeError):
                permanent, error_code = not exc.transient, exc.code
            try:
                session.rollback()
                rollback_confirmed = not session.in_transaction()
            except Exception:
                error_code = "meta_rollback_uncertain"

    try:
        state = fail_meta_whatsapp_inbound_execution(
            claim.turn_id, claim.lease_token, error_code,
            rollback_confirmed=rollback_confirmed, permanent=permanent,
        )
    except Exception:
        return result("commit_uncertain", "meta_execution_disposition_uncertain")
    if not rollback_confirmed:
        return result("commit_uncertain", error_code)
    return result(state or "lost_lease", error_code)


def process_whatsapp_inbound_claim(
    claim: InboundTurnClaim,
) -> InboundProcessingResult:
    """Replay one claimed turn locally and stage all outbound messages."""

    if claim.provider not in _inbound_worker_providers(claim.tenant_id):
        return InboundProcessingResult(
            status="fenced", turn_id=claim.turn_id, tenant_id=claim.tenant_id,
            error_code="inbound_provider_not_enabled",
        )
    lease_seconds = int(
        current_app.config.get("WHATSAPP_INBOUND_LEASE_SECONDS", 180) or 180
    )
    renewed = renew_whatsapp_inbound_turn_lease(
        claim.turn_id,
        claim.lease_token,
        lease_seconds=lease_seconds,
    )
    if renewed is None:
        return InboundProcessingResult(
            status="lost_lease",
            turn_id=claim.turn_id,
            tenant_id=claim.tenant_id,
            error_code="inbound_lease_not_owned",
        )

    if claim.provider == "meta":
        return _process_meta_whatsapp_inbound_claim(claim)

    collector = WhatsAppOutboundCollector(turn_id=claim.turn_id)
    app = current_app._get_current_object()
    heartbeat = _InboundLeaseHeartbeat(
        app=app,
        claim=claim,
        lease_seconds=lease_seconds,
    )
    heartbeat.start()
    try:
        _, sender, credentials = _load_claim_scope(claim)
        _validate_inbound_claim_scope(
            claim,
            sender=sender,
            credentials=credentials,
        )
        interview_consent_receipt = (
            _extract_interview_consent_provider_receipt(claim.payload)
            if claim.message_kind == "interactive"
            else None
        )

        # Local function invocation only. The route reads claim.payload from g,
        # skips signature/ingress/legacy JSON dedupe, and rechecks DB scope.
        from routes import whatsapp_webhook as webhook_module

        with app.test_request_context(
            "/webhook/whatsapp",
            method="POST",
            base_url=_internal_base_url(),
        ):
            g.whatsapp_inbound_turn_claim = claim
            g.whatsapp_outbound_collector = collector
            response = webhook_module.whatsapp_webhook()

        heartbeat.stop()
        with outbox_persistence_budget():
            if not heartbeat.renew_now():
                return InboundProcessingResult(
                    status="lost_lease",
                    turn_id=claim.turn_id,
                    tenant_id=claim.tenant_id,
                    outbound_count=len(collector.outbound),
                    error_code="inbound_lease_heartbeat_lost",
                )

            status_code = _response_status_code(response)
            if status_code >= 500:
                raise RuntimeError(f"webhook_replay_http_{status_code}")
            if status_code >= 400:
                raise WhatsAppWorkerScopeError(
                    f"webhook_replay_rejected_{status_code}"
                )

            worker_result: dict[str, Any] = {
                "contract_version": "whatsapp.worker_result.v1",
                "response_status": status_code,
                "outbound_count": len(collector.outbound),
            }
            if interview_consent_receipt is not None:
                worker_result["interview_consent_receipt"] = (
                    interview_consent_receipt
                )

            completion = complete_whatsapp_inbound_turn(
                claim.turn_id,
                claim.lease_token,
                result=worker_result,
                outbound=collector.outbound,
            )
            if not completion.completed:
                return InboundProcessingResult(
                    status="lost_lease",
                    turn_id=claim.turn_id,
                    tenant_id=claim.tenant_id,
                    outbound_count=len(collector.outbound),
                    response_status=status_code,
                    error_code="completion_fence_rejected",
                )
            return InboundProcessingResult(
                status="completed",
                turn_id=claim.turn_id,
                tenant_id=claim.tenant_id,
                outbound_count=len(completion.outbound_attempt_ids),
                response_status=status_code,
            )
    except WhatsAppWorkerScopeError as exc:
        heartbeat.stop()
        error_code = str(exc)
        state = dead_whatsapp_inbound_turn(
            claim.turn_id,
            claim.lease_token,
            error_code,
        )
        return InboundProcessingResult(
            status=state or "lost_lease",
            turn_id=claim.turn_id,
            tenant_id=claim.tenant_id,
            outbound_count=len(collector.outbound),
            error_code=error_code,
        )
    except HTTPException as exc:
        heartbeat.stop()
        status_code = int(getattr(exc, "code", 500) or 500)
        error_code = f"webhook_replay_http_{status_code}"
        if status_code >= 500:
            db.session.rollback()
            state = retry_whatsapp_inbound_turn(
                claim.turn_id,
                claim.lease_token,
                error_code,
            )
        else:
            state = dead_whatsapp_inbound_turn(
                claim.turn_id,
                claim.lease_token,
                error_code,
            )
        return InboundProcessingResult(
            status=state or "lost_lease",
            turn_id=claim.turn_id,
            tenant_id=claim.tenant_id,
            outbound_count=len(collector.outbound),
            response_status=status_code,
            error_code=error_code,
        )
    except Exception as exc:
        heartbeat.stop()
        db.session.rollback()
        state = retry_whatsapp_inbound_turn(
            claim.turn_id,
            claim.lease_token,
            exc,
        )
        logger.warning(
            "[WHATSAPP_WORKER] Inbound replay failed turn_id=%s "
            "tenant_id=%s error_type=%s state=%s",
            claim.turn_id,
            claim.tenant_id,
            type(exc).__name__,
            state,
        )
        return InboundProcessingResult(
            status=state or "lost_lease",
            turn_id=claim.turn_id,
            tenant_id=claim.tenant_id,
            outbound_count=len(collector.outbound),
            error_code=type(exc).__name__,
        )


def process_whatsapp_inbound_stream(
    *,
    tenant_id: Optional[int] = None,
    stream_key: Optional[str] = None,
    limit: Optional[int] = None,
    deadline_monotonic: Optional[float] = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Drain FIFO turns only for tenants in the explicit queue allowlist."""

    if cutover_writer_fence_enabled(
        current_app.config if has_app_context() else None
    ):
        return {
            "contract_version": "whatsapp.inbound_worker.v1",
            "status": "fenced",
            "processed": 0,
            "completed": 0,
            "results": [],
        }
    if has_app_context():
        authority_report = background_global_writer_authority_report(
            "whatsapp_inbound_worker",
            current_app.config,
        )
        if authority_report is not None:
            return {
                **authority_report,
                "processed": 0,
                "completed": 0,
                "results": [],
            }

    tenant_ids = _worker_tenant_ids(tenant_id)
    if stream_key is not None and tenant_id is None:
        raise WhatsAppInboundDurabilityConfigurationError(
            "whatsapp_inbound_worker_stream_requires_tenant"
        )
    configured_limit = int(
        current_app.config.get("WHATSAPP_INBOUND_WORKER_BATCH_SIZE", 8) or 8
    )
    bounded_limit = max(1, min(int(limit or configured_limit), 100))
    lease_seconds = int(
        current_app.config.get("WHATSAPP_INBOUND_LEASE_SECONDS", 180) or 180
    )
    results: list[dict[str, Any]] = []
    remaining = bounded_limit
    for tenant_index, current_tenant_id in enumerate(tenant_ids):
        if remaining <= 0:
            break
        if deadline_monotonic is not None and clock() >= deadline_monotonic:
            break
        providers = _inbound_worker_providers(current_tenant_id)
        if not providers:
            continue
        tenants_remaining = len(tenant_ids) - tenant_index
        tenant_limit = max(
            1,
            (remaining + tenants_remaining - 1) // tenants_remaining,
        )
        for _ in range(tenant_limit):
            if deadline_monotonic is not None and clock() >= deadline_monotonic:
                break
            claim = claim_next_whatsapp_inbound_turn(
                tenant_id=current_tenant_id,
                stream_key=stream_key,
                providers=providers,
                lease_seconds=lease_seconds,
            )
            if claim is None:
                break
            result = process_whatsapp_inbound_claim(claim)
            results.append(asdict(result))
            remaining -= 1
            if result.status != "completed":
                break
    return {
        "contract_version": "whatsapp.inbound_worker.v1",
        "processed": len(results),
        "completed": sum(item["status"] == "completed" for item in results),
        "results": results,
    }


def _clean_callback_url(value: Any) -> Optional[str]:
    cleaned = str(value or "").strip().rstrip("/")
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        parsed = parsed._replace(scheme="https")
    return urlunsplit(parsed)


def _status_callback_for_attempt(
    claim: OutboundAttemptClaim,
    *,
    sender: Optional[ProviderSender],
) -> str:
    callback = _clean_callback_url(claim.payload.get("status_callback"))
    callback = callback or _clean_callback_url(
        getattr(sender, "status_callback_url", None) if sender else None
    )
    if callback is None:
        configured = (
            current_app.config.get("TWILIO_WHATSAPP_STATUS_CALLBACK_URL")
            or current_app.config.get("WHATSAPP_STATUS_CALLBACK_URL")
        )
        callback = _clean_callback_url(configured)
    if callback is None:
        for key in (
            "PUBLIC_API_BASE_URL",
            "BACKEND_URL",
            "API_BASE_URL",
            "APP_BASE_URL",
            "BASE_URL",
            "RENDER_EXTERNAL_URL",
        ):
            base = _clean_callback_url(current_app.config.get(key))
            if base:
                callback = f"{base}/twilio/whatsapp/status"
                break
    if callback is None:
        raise WhatsAppWorkerScopeError("status_callback_unavailable")

    parsed = urlsplit(callback)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "outbound_attempt_id"
    ]
    query.append(("outbound_attempt_id", claim.attempt_id))
    # Twilio's default retry policy covers connection failures only.  Opt the
    # durable reconciliation callback into bounded 5xx/read-timeout retries.
    # URL fragments are connection overrides and are not sent to our server or
    # included in signature computation.
    fragment = parsed.fragment or _DEFAULT_STATUS_CALLBACK_CONNECTION_OVERRIDES
    return urlunsplit(
        parsed._replace(
            query=urlencode(query),
            fragment=fragment,
        )
    )


def _validate_outbound_sender(
    claim: OutboundAttemptClaim,
    sender: Optional[ProviderSender],
) -> None:
    if sender is None:
        return
    configured_from = _normalize_address(
        sender.phone_number or sender.sender_id
    )
    payload_from = _normalize_address(claim.payload.get("from_"))
    if configured_from and payload_from != configured_from:
        raise WhatsAppWorkerScopeError("outbound_sender_scope_mismatch")


def dispatch_next_whatsapp_outbound_attempt(
    *,
    tenant_id: Optional[int] = None,
) -> OutboundDispatchResult:
    """Send one claimed outbox row; ambiguous provider calls never auto-retry."""

    tenant_ids = _worker_tenant_ids(tenant_id)
    claim = None
    for current_tenant_id in tenant_ids:
        providers = _outbound_worker_providers(current_tenant_id)
        if not providers:
            continue
        claim = claim_next_whatsapp_outbound_attempt(
            tenant_id=current_tenant_id,
            # Retain the previous quarantine/unsupported-provider cleanup
            # contract until the explicit isolated rollout is enabled.
            providers=(providers if meta_provider_isolation_enabled(current_app.config) else None),
            lease_seconds=int(
                current_app.config.get("WHATSAPP_INBOUND_LEASE_SECONDS", 180) or 180
            ),
        )
        if claim is not None:
            break
    if claim is None:
        return OutboundDispatchResult(
            status="idle",
            attempt_id=None,
            tenant_id=tenant_id,
        )

    provider_call_started = False

    def mark_provider_call_started() -> None:
        nonlocal provider_call_started
        provider_call_started = True

    try:
        # The claim's provider is read from the persisted outbox, not a user DTO.
        # Meta must never enter Twilio credential resolution or its send path.
        provider = getattr(claim, "provider", None)
        if provider == "meta":
            from services.meta_whatsapp_outbox import dispatch_meta_outbound_claim

            meta_result = dispatch_meta_outbound_claim(
                claim, on_post_started=mark_provider_call_started,
            )
            return OutboundDispatchResult(
                status=meta_result.status,
                attempt_id=meta_result.attempt_id,
                tenant_id=meta_result.tenant_id,
                provider_message_sid=meta_result.provider_message_sid,
                error_code=meta_result.error_code,
            )
        if provider != "twilio":
            unsupported = WhatsAppWorkerScopeError("outbound_provider_unsupported")
            unsupported.whatsapp_outbound_permanent = True
            raise unsupported
        _, sender, credentials = _load_claim_scope(claim)
        _validate_outbound_sender(claim, sender)
        params = dict(claim.payload)
        params["status_callback"] = _status_callback_for_attempt(
            claim,
            sender=sender,
        )
        params["_chatboc_provider_call_hook"] = mark_provider_call_started

        # Use a nested app context so an inbound collector from an unrelated
        # caller can never intercept the real provider dispatch.
        app = current_app._get_current_object()
        with app.app_context():
            from routes.whatsapp_webhook import _send_twilio_message

            require_provider_network("twilio", app)
            bounded_http_client = outbox_twilio_http_client()
            client_kwargs = (
                {"http_client": bounded_http_client}
                if bounded_http_client is not None
                else {}
            )
            client = Client(
                credentials.account_sid,
                credentials.auth_token,
                **client_kwargs,
            )
            provider_message = _send_twilio_message(client, **params)
        provider_sid = str(getattr(provider_message, "sid", None) or "").strip()
        if not provider_sid:
            raise RuntimeError("twilio_provider_sid_missing")
        accepted = accept_whatsapp_outbound_attempt(
            claim.attempt_id,
            claim.lease_token,
            provider_sid,
            provider_status=getattr(provider_message, "status", None) or "queued",
        )
        if not accepted:
            return OutboundDispatchResult(
                status="lost_lease",
                attempt_id=claim.attempt_id,
                tenant_id=claim.tenant_id,
                provider_message_sid=provider_sid,
                error_code="outbound_accept_fence_rejected",
            )
        return OutboundDispatchResult(
            status="accepted",
            attempt_id=claim.attempt_id,
            tenant_id=claim.tenant_id,
            provider_message_sid=provider_sid,
        )
    except Exception as exc:
        db.session.rollback()
        if provider_call_started:
            uncertain_whatsapp_outbound_attempt(
                claim.attempt_id,
                claim.lease_token,
                exc,
            )
            state = WhatsAppOutboundAttempt.STATUS_SEND_UNCERTAIN
        elif bool(getattr(exc, "whatsapp_outbound_permanent", False)):
            state = dead_whatsapp_outbound_attempt(
                claim.attempt_id,
                claim.lease_token,
                exc,
            )
        else:
            state = retry_whatsapp_outbound_attempt(
                claim.attempt_id,
                claim.lease_token,
                exc,
            )
        logger.warning(
            "[WHATSAPP_WORKER] Outbound dispatch failed attempt_id=%s "
            "tenant_id=%s provider_call_started=%s state=%s error_type=%s",
            claim.attempt_id,
            claim.tenant_id,
            provider_call_started,
            state,
            type(exc).__name__,
        )
        return OutboundDispatchResult(
            status=state or "lost_lease",
            attempt_id=claim.attempt_id,
            tenant_id=claim.tenant_id,
            error_code=type(exc).__name__,
        )


def dispatch_whatsapp_outbound_attempts(
    *,
    tenant_id: Optional[int] = None,
    limit: int = 20,
    deadline_monotonic: Optional[float] = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    if cutover_writer_fence_enabled(
        current_app.config if has_app_context() else None
    ):
        return {
            "contract_version": "whatsapp.outbound_worker.v1",
            "status": "fenced",
            "processed": 0,
            "accepted": 0,
            "results": [],
        }
    if has_app_context():
        authority_report = background_global_writer_authority_report(
            "whatsapp_outbound_worker",
            current_app.config,
        )
        if authority_report is not None:
            return {
                **authority_report,
                "processed": 0,
                "accepted": 0,
                "results": [],
            }
    results: list[dict[str, Any]] = []
    for _ in range(max(1, min(int(limit or 1), 100))):
        if deadline_monotonic is not None and clock() >= deadline_monotonic:
            break
        result = dispatch_next_whatsapp_outbound_attempt(tenant_id=tenant_id)
        if result.status == "idle":
            break
        results.append(asdict(result))
        if result.status == "accepted":
            _pause_after_media(result.attempt_id, deadline_monotonic, clock)
        if result.status != "accepted":
            code = result.error_code if isinstance(result.error_code, str) else None
            logger.warning(
                "[WHATSAPP_WORKER] Outbound not accepted status=%s error_code=%s",
                result.status,
                code if code and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}", code) else "-",
            )
            break
    return {
        "contract_version": "whatsapp.outbound_worker.v1",
        "processed": len(results),
        "accepted": sum(item["status"] == "accepted" for item in results),
        "results": results,
    }


def enqueue_whatsapp_inbound_stream(
    *, tenant_id: int, stream_key: str, provider: str = "twilio",
) -> bool:
    """Best-effort broker wakeup; the committed DB queue remains authoritative."""

    if not has_app_context():
        return False
    if cutover_writer_fence_enabled(current_app.config):
        return False
    policy = resolve_whatsapp_inbound_durability_policy(
        current_app.config,
        tenant_id=tenant_id,
        provider=provider,
    )
    if not policy.queue_enabled:
        return False
    if (
        current_app.testing
        or not bool(
            current_app.config.get(
                "WHATSAPP_INBOUND_CELERY_WAKEUP_ENABLED",
                False,
            )
        )
    ):
        return False
    process_whatsapp_inbound_stream_task.apply_async(
        args=[int(tenant_id), str(stream_key)],
        retry=False,
        ignore_result=True,
    )
    return True


@celery_app.task(name=INBOUND_TASK_NAME, acks_late=True, ignore_result=True)
def process_whatsapp_inbound_stream_task(tenant_id: int, stream_key: str) -> dict[str, Any]:
    return process_whatsapp_inbound_stream(
        tenant_id=int(tenant_id),
        stream_key=str(stream_key),
    )


@celery_app.task(name=INBOUND_SWEEP_TASK_NAME, acks_late=True, ignore_result=True)
def sweep_whatsapp_inbound_turns_task(limit: int = 20) -> dict[str, Any]:
    return process_whatsapp_inbound_stream(limit=limit)


@celery_app.task(name=OUTBOUND_TASK_NAME, acks_late=True, ignore_result=True)
def dispatch_whatsapp_outbound_attempts_task(limit: int = 20) -> dict[str, Any]:
    return dispatch_whatsapp_outbound_attempts(limit=limit)


def _strict_positive_tenant_ids(raw_value: Any) -> tuple[int, ...]:
    tokens = [token.strip() for token in str(raw_value or "").split(",")]
    tenant_ids: set[int] = set()
    for token in tokens:
        if not token:
            continue
        try:
            tenant_id = int(token)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError("whatsapp_inbound_tenant_ids_invalid") from exc
        if tenant_id <= 0:
            raise RuntimeError("whatsapp_inbound_tenant_ids_invalid")
        tenant_ids.add(tenant_id)
    return tuple(sorted(tenant_ids))


def _blocked_payload_scrub_report(status: str) -> dict[str, Any]:
    return {
        "contract_version": _PAYLOAD_SCRUB_BATCH_CONTRACT_VERSION,
        "status": status,
        "tenant_count": 0,
        "selected": 0,
        "scrubbed": 0,
        "completed_scrubbed": 0,
        "dead_scrubbed": 0,
    }


def run_whatsapp_inbound_payload_scrub(*, limit: Optional[int] = None) -> dict[str, Any]:
    """Run one bounded, tenant-scoped retention batch after every safety gate."""

    if cutover_writer_fence_enabled(current_app.config):
        return {
            **_blocked_payload_scrub_report("fenced"),
            "executed": False,
            "reason_code": "cutover_writer_fence_enabled",
        }
    authority_report = background_global_writer_authority_report(
        "whatsapp_payload_retention",
        current_app.config,
    )
    if authority_report is not None:
        return {
            **_blocked_payload_scrub_report("fenced"),
            **authority_report,
        }

    scrub_enabled = current_app.config.get(
        "WHATSAPP_INBOUND_PAYLOAD_SCRUB_ENABLED",
        False,
    )
    if not isinstance(scrub_enabled, bool):
        raise RuntimeError("whatsapp_inbound_payload_scrub_enabled_invalid")
    configured_hold = current_app.config.get(
        "WHATSAPP_INBOUND_PAYLOAD_LEGAL_HOLD",
        True,
    )
    if not isinstance(configured_hold, bool):
        raise RuntimeError("whatsapp_inbound_payload_legal_hold_invalid")

    # These exits deliberately happen before any query. A scheduled process can
    # therefore exist in the Blueprint without reading or deleting payloads.
    if not scrub_enabled:
        return _blocked_payload_scrub_report("disabled")
    if configured_hold:
        return _blocked_payload_scrub_report("legal_hold")

    tenant_ids = _strict_positive_tenant_ids(
        current_app.config.get("WHATSAPP_INBOUND_PAYLOAD_SCRUB_TENANT_IDS", "")
    )
    if not tenant_ids:
        return _blocked_payload_scrub_report("no_retention_tenants")

    raw_limit = (
        limit
        if limit is not None
        else current_app.config.get(
            "WHATSAPP_INBOUND_PAYLOAD_SCRUB_BATCH_SIZE",
            200,
        )
    )
    try:
        batch_limit = int(raw_limit)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("whatsapp_inbound_payload_scrub_batch_size_invalid") from exc
    if batch_limit < 1 or batch_limit > MAX_PAYLOAD_SCRUB_BATCH_SIZE:
        raise RuntimeError("whatsapp_inbound_payload_scrub_batch_size_invalid")

    retention_hours = current_app.config.get(
        "WHATSAPP_INBOUND_DEAD_PAYLOAD_RETENTION_HOURS",
        72,
    )
    remaining = batch_limit
    tenant_reports: list[dict[str, Any]] = []
    for tenant_index, tenant_id in enumerate(tenant_ids):
        if remaining <= 0:
            break
        tenants_remaining = len(tenant_ids) - tenant_index
        tenant_limit = max(1, (remaining + tenants_remaining - 1) // tenants_remaining)
        tenant_report = scrub_expired_whatsapp_inbound_payloads(
            dead_retention_hours=retention_hours,
            legal_hold=False,
            limit=tenant_limit,
            tenant_id=tenant_id,
        )
        tenant_reports.append(tenant_report)
        remaining -= int(tenant_report.get("selected") or 0)

    report = {
        "contract_version": _PAYLOAD_SCRUB_BATCH_CONTRACT_VERSION,
        "status": "completed",
        "source_contract_version": PAYLOAD_SCRUB_RUN_CONTRACT_VERSION,
        "tenant_count": len(tenant_reports),
        "selected": sum(int(item.get("selected") or 0) for item in tenant_reports),
        "scrubbed": sum(int(item.get("scrubbed") or 0) for item in tenant_reports),
        "completed_scrubbed": sum(
            int(item.get("completed_scrubbed") or 0) for item in tenant_reports
        ),
        "dead_scrubbed": sum(
            int(item.get("dead_scrubbed") or 0) for item in tenant_reports
        ),
        "batch_limit": batch_limit,
        "batch_remaining": remaining,
    }
    logger.info(
        "[WHATSAPP_RETENTION] status=%s tenants=%s selected=%s scrubbed=%s",
        report["status"],
        report["tenant_count"],
        report["selected"],
        report["scrubbed"],
    )
    return report


@celery_app.task(name=PAYLOAD_SCRUB_TASK_NAME, acks_late=True)
def scrub_expired_whatsapp_inbound_payloads_task(
    limit: Optional[int] = None,
) -> dict[str, Any]:
    return run_whatsapp_inbound_payload_scrub(limit=limit)


def run_whatsapp_durable_worker(
    app: Any,
    *,
    once: bool = False,
    stop_event: Optional[threading.Event] = None,
    standby_when_legacy: bool = False,
    inbound_limit: Optional[int] = None,
    outbound_limit: Optional[int] = None,
    deadline_monotonic: Optional[float] = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run the authoritative DB poller for inbound turns and outbound sends."""

    shutdown = stop_event or threading.Event()
    totals = {
        "cycles": 0,
        "processed": 0,
        "inbound_processed": 0,
        "inbound_completed": 0,
        "outbound_processed": 0,
        "outbound_accepted": 0,
        "retry_wait": 0,
        "unknown": 0,
        "dead": 0,
        "cycle_failures": 0,
    }
    if cutover_writer_fence_enabled(app.config):
        report = {
            **background_writer_fence_report("whatsapp_durable_worker"),
            "mode": "fenced",
            **totals,
        }
        log_background_writer_fence(logger, report)
        if not once and not shutdown.is_set():
            shutdown.wait()
        return report
    with app.app_context():
        authority_report = background_global_writer_authority_report(
            "whatsapp_durable_worker",
            current_app.config,
        )
        if authority_report is not None:
            return {**authority_report, "mode": "fenced", **totals}
        mode = str(
            current_app.config.get("WHATSAPP_INBOUND_DURABILITY_MODE", "legacy")
            or "legacy"
        ).strip().lower()
        tenant_ids = _worker_tenant_ids(None)
        if mode == "legacy" and not tenant_ids and standby_when_legacy:
            logger.warning(
                "[WHATSAPP_WORKER] Standby: durable queue remains disabled."
            )
            if not once and not shutdown.is_set():
                # One blocking wait: no polling, DB access, queue access or
                # provider construction while the web service remains legacy.
                shutdown.wait()
            return {
                "contract_version": _STANDBY_CONTRACT_VERSION,
                "status": "standby",
                "mode": "legacy",
                **totals,
            }
        if mode not in {"legacy", "queue"} or not tenant_ids:
            raise RuntimeError("whatsapp_durable_worker_requires_queue_mode")
        # Validate the full queue contract and explicit worker scope before the
        # first database query. An empty or malformed allowlist must not turn a
        # global poller into a cross-tenant claimant.
        # _worker_tenant_ids validates each provider independently. A Meta-only
        # poller must not promote the global/Twilio mode to queue.

        # Fail at startup when the migration/table contract is missing instead
        # of running a process that silently acknowledges no work.
        summarize_whatsapp_turn_health()
        poll_seconds = max(
            0.05,
            min(
                float(
                    current_app.config.get(
                        "WHATSAPP_INBOUND_WORKER_POLL_SECONDS",
                        0.5,
                    )
                    or 0.5
                ),
                60.0,
            ),
        )

        while not shutdown.is_set():
            authority_report = background_global_writer_authority_report(
                "whatsapp_durable_worker",
                current_app.config,
            )
            if authority_report is not None:
                return {**authority_report, "mode": "fenced", **totals}
            totals["cycles"] += 1
            try:
                inbound_kwargs: dict[str, Any] = {}
                outbound_kwargs: dict[str, Any] = {}
                if inbound_limit is not None:
                    inbound_kwargs["limit"] = inbound_limit
                if outbound_limit is not None:
                    outbound_kwargs["limit"] = outbound_limit
                if deadline_monotonic is not None:
                    deadline_kwargs = {
                        "deadline_monotonic": deadline_monotonic,
                        "clock": clock,
                    }
                    inbound_kwargs.update(deadline_kwargs)
                    outbound_kwargs.update(deadline_kwargs)
                inbound = process_whatsapp_inbound_stream(**inbound_kwargs)
                outbound = dispatch_whatsapp_outbound_attempts(**outbound_kwargs)
                inbound_processed = int(inbound.get("processed") or 0)
                outbound_processed = int(outbound.get("processed") or 0)
                totals["processed"] += inbound_processed + outbound_processed
                totals["inbound_processed"] += inbound_processed
                totals["inbound_completed"] += int(inbound.get("completed") or 0)
                totals["outbound_processed"] += outbound_processed
                totals["outbound_accepted"] += int(outbound.get("accepted") or 0)
                statuses = [
                    str(item.get("status") or "")
                    for item in (
                        list(inbound.get("results") or [])
                        + list(outbound.get("results") or [])
                    )
                    if isinstance(item, dict)
                ]
                totals["retry_wait"] += sum(
                    status == "retry_wait" for status in statuses
                )
                totals["dead"] += sum(status == "dead" for status in statuses)
                totals["unknown"] += sum(
                    status in {"send_uncertain", "lost_lease"}
                    for status in statuses
                )
                did_work = bool(
                    inbound_processed or outbound_processed
                )
                db.session.remove()
            except Exception as exc:
                db.session.rollback()
                db.session.remove()
                totals["cycle_failures"] += 1
                logger.error(
                    "[WHATSAPP_WORKER] Durable poll cycle failed error_type=%s",
                    type(exc).__name__,
                )
                did_work = False

            if once:
                break
            if not did_work:
                shutdown.wait(poll_seconds)

    return {
        "contract_version": "whatsapp.durable_worker_run.v1",
        "status": "completed" if once else "stopped",
        "mode": "queue",
        **totals,
    }


def _strict_env_switch(name: str, *, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise RuntimeError(f"{name.lower()}_invalid")


def _install_shutdown_handlers(shutdown: threading.Event) -> None:
    def _stop(*_args: Any) -> None:
        shutdown.set()

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(signal_name, _stop)
        except (AttributeError, ValueError):
            pass


def main() -> int:
    """Entrypoint for a dedicated Render/background worker process."""

    parser = argparse.ArgumentParser(description="Chatboc durable WhatsApp worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="process one bounded inbound/outbound cycle and exit",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="print payload-free queue health and exit",
    )
    parser.add_argument(
        "--scrub-expired-payloads",
        action="store_true",
        help="run one auditable inbound payload-retention batch and exit",
    )
    parser.add_argument(
        "--standby-when-legacy",
        action="store_true",
        help="stay idle without application/DB/provider I/O while mode is legacy",
    )
    args = parser.parse_args()

    default_role = (
        "whatsapp-payload-retention-cron"
        if args.scrub_expired_payloads
        else "whatsapp-durable-worker"
    )
    os.environ.setdefault("CHATBOC_PROCESS_ROLE", default_role)
    os.environ.setdefault("FLASK_SKIP_GLOBAL_APP", "1")

    shutdown = threading.Event()
    _install_shutdown_handlers(shutdown)

    if cutover_writer_fence_enabled():
        report = {
            **background_writer_fence_report(
                "whatsapp_payload_retention"
                if args.scrub_expired_payloads
                else "whatsapp_durable_worker"
            ),
            "mode": "fenced",
            "cycles": 0,
            "processed": 0,
            "inbound_processed": 0,
            "inbound_completed": 0,
            "outbound_processed": 0,
            "outbound_accepted": 0,
            "retry_wait": 0,
            "unknown": 0,
            "dead": 0,
            "cycle_failures": 0,
        }
        if args.scrub_expired_payloads:
            report.update(
                tenant_count=0,
                selected=0,
                scrubbed=0,
                completed_scrubbed=0,
                dead_scrubbed=0,
            )
        log_background_writer_fence(logger, report)
        if args.once or args.health or args.scrub_expired_payloads:
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        elif not shutdown.is_set():
            shutdown.wait()
        return 0

    durability_mode = str(
        os.getenv("WHATSAPP_INBOUND_DURABILITY_MODE", "legacy") or "legacy"
    ).strip().lower()
    isolated_meta_worker = _strict_env_switch("META_WHATSAPP_PROVIDER_ISOLATION_ENABLED", default=False) and (
        _strict_env_switch("META_WHATSAPP_INBOUND_WORKER_ENABLED", default=False)
        or _strict_env_switch("META_WHATSAPP_OUTBOUND_ENABLED", default=False)
    )
    if args.standby_when_legacy and durability_mode == "legacy" and not isolated_meta_worker:
        if not _strict_env_switch(
            "WHATSAPP_DURABLE_WORKER_STANDBY_ENABLED",
            default=False,
        ):
            raise RuntimeError("whatsapp_durable_worker_standby_not_enabled")
        if not args.once and not shutdown.is_set():
            shutdown.wait()
        return 0

    if args.scrub_expired_payloads:
        scrub_enabled = _strict_env_switch(
            "WHATSAPP_INBOUND_PAYLOAD_SCRUB_ENABLED",
            default=False,
        )
        legal_hold = _strict_env_switch(
            "WHATSAPP_INBOUND_PAYLOAD_LEGAL_HOLD",
            default=True,
        )
        scrub_tenant_ids = _strict_positive_tenant_ids(
            os.getenv("WHATSAPP_INBOUND_PAYLOAD_SCRUB_TENANT_IDS", "")
        )
        if (
            not scrub_enabled
            or legal_hold
            or not scrub_tenant_ids
        ):
            status = (
                "disabled"
                if not scrub_enabled
                else "legal_hold"
                if legal_hold
                else "no_retention_tenants"
            )
            print(json.dumps(_blocked_payload_scrub_report(status), sort_keys=True))
            return 0

    from app import create_app
    from config import Config

    app = create_app(Config)
    if args.health:
        with app.app_context():
            print(
                json.dumps(
                    summarize_whatsapp_turn_health(),
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
        return 0
    if args.scrub_expired_payloads:
        with app.app_context():
            authority_report = background_global_writer_authority_report(
                "whatsapp_payload_retention",
                current_app.config,
            )
            if authority_report is not None:
                print(
                    json.dumps(
                        {
                            **authority_report,
                            "tenant_count": 0,
                            "selected": 0,
                            "scrubbed": 0,
                            "completed_scrubbed": 0,
                            "dead_scrubbed": 0,
                        },
                        ensure_ascii=True,
                        sort_keys=True,
                    )
                )
                return 0
            print(
                json.dumps(
                    run_whatsapp_inbound_payload_scrub(),
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
        return 0

    run_whatsapp_durable_worker(
        app,
        once=args.once,
        stop_event=shutdown,
        standby_when_legacy=args.standby_when_legacy,
    )
    return 0


__all__ = [
    "InboundProcessingResult",
    "OutboundDispatchResult",
    "WhatsAppOutboundCollector",
    "WhatsAppWorkerScopeError",
    "dispatch_next_whatsapp_outbound_attempt",
    "dispatch_whatsapp_outbound_attempts",
    "dispatch_whatsapp_outbound_attempts_task",
    "enqueue_whatsapp_inbound_stream",
    "process_whatsapp_inbound_claim",
    "process_whatsapp_inbound_stream",
    "process_whatsapp_inbound_stream_task",
    "run_whatsapp_durable_worker",
    "run_whatsapp_inbound_payload_scrub",
    "scrub_expired_whatsapp_inbound_payloads_task",
    "sweep_whatsapp_inbound_turns_task",
]


if __name__ == "__main__":
    raise SystemExit(main())
