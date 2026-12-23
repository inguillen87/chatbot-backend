"""A separate Meta test-number callback; never aliases the Twilio webhook."""
import json
from flask import Blueprint, current_app, jsonify, request
from models import db
from services import tdf_meta_sandbox as pilot
from services.meta_account_events import ACKNOWLEDGED_FIELDS, ACKNOWLEDGED_RESULT
from services.meta_whatsapp_cloud import MetaContractError
from services.meta_whatsapp_webhook import MAX_BODY_BYTES, verify_challenge
from services.tenant_provider_credentials import ProviderCredentialError

tdf_meta_sandbox_bp = Blueprint("tdf_meta_sandbox", __name__)
CHALLENGE_KEYS = frozenset({"hub.mode", "hub.verify_token", "hub.challenge"})
MAX_CHALLENGE_QUERY_BYTES = 4096
MAX_CHALLENGE_PARAMETERS = 16
MAX_CHALLENGE_KEY_BYTES = 128
POST_DENIAL_REASONS = frozenset({
    "tdf_sandbox_recipient_not_allowed", "tdf_sandbox_resource_mismatch",
    "meta_webhook_signature_invalid", "meta_webhook_payload_invalid",
    "meta_webhook_authority_unavailable", "meta_webhook_contact_adapter_required",
    "meta_webhook_contact_unavailable", "meta_webhook_binding_unavailable",
    "meta_webhook_contact_schema_invalid", "meta_webhook_contact_conflict",
    "meta_webhook_contact_phone_not_allowed", "meta_webhook_contact_identity_unavailable",
})


def _numbers(raw):
    try:
        document = json.loads(raw)
        numbers = {
            ((change.get("value") or {}).get("metadata") or {}).get("phone_number_id")
            for entry in document.get("entry") or [] for change in entry.get("changes") or []
        }
        numbers.discard(None)
        return numbers
    except (ValueError, TypeError, AttributeError):
        return set()


def _for_other_numbers(raw):
    """True when every message in the batch is for a number other than the TDF test number."""
    numbers = _numbers(raw)
    return bool(numbers) and pilot.TEST_PHONE not in numbers


def _for_live_number(raw):
    """True when the whole batch is for the organization's own real number, and it is switched on."""
    live = pilot.live_number(current_app.config)
    return live is not None and _numbers(raw) == {live[1]}


def _log_post_denial(reason):
    # Only fixed application codes may enter logs. No payload, signature,
    # arbitrary exception text, contact or credential is disclosed.
    if request.method == "POST":
        code = reason if reason in POST_DENIAL_REASONS else "authentication_or_binding_denied"
        current_app.logger.warning("Meta TDF incoming POST rejected reason=%s", code)


def _challenge_query():
    """Meta may add inert GET parameters; authentication fields stay unique.

    Diagnostics contain only fixed field names and counts. Extra names are also
    free-form input, so neither their names nor any values enter logs.
    """
    size = len(request.query_string)
    if size > MAX_CHALLENGE_QUERY_BYTES:
        current_app.logger.info("Meta TDF challenge GET rejected reason=query_size query_bytes=%d", size)
        raise pilot.PilotError("tdf_meta_challenge_invalid", 400)
    pairs = list(request.args.items(multi=True))
    present = sorted(CHALLENGE_KEYS.intersection(request.args))
    count = len(pairs)
    duplicate_required = sum(len(request.args.getlist(key)) > 1 for key in CHALLENGE_KEYS)
    current_app.logger.info(
        "Meta TDF challenge GET fields=%s parameter_count=%d extra_count=%d duplicate_required_count=%d query_bytes=%d",
        present, count, sum(key not in CHALLENGE_KEYS for key, _ in pairs), duplicate_required, size)
    if (count > MAX_CHALLENGE_PARAMETERS
            or any(not key or len(key.encode("utf-8")) > MAX_CHALLENGE_KEY_BYTES for key, _ in pairs)
            or not CHALLENGE_KEYS.issubset(request.args)
            or any(len(request.args.getlist(key)) != 1 for key in CHALLENGE_KEYS)):
        raise pilot.PilotError("tdf_meta_challenge_invalid", 400)
    return {key: request.args[key] for key in CHALLENGE_KEYS}


@tdf_meta_sandbox_bp.after_request
def no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@tdf_meta_sandbox_bp.route("/webhook/meta/tdf-sandbox", methods=["GET", "POST"])
def callback():
    try:
        if request.method == "GET":
            cfg = pilot.settings(current_app.config)
            query = _challenge_query()
            result = verify_challenge(mode=query["hub.mode"], token=query["hub.verify_token"],
                challenge=query["hub.challenge"], verify_token=cfg["VERIFY_TOKEN"])
            return result, 200, {"Content-Type": "text/plain; charset=utf-8"}
        if request.args or request.mimetype != "application/json":
            raise pilot.PilotError("tdf_meta_json_required", 400)
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            raise pilot.PilotError("tdf_meta_body_too_large", 413)
        raw = request.stream.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            raise pilot.PilotError("tdf_meta_body_too_large", 413)
        if _for_live_number(raw):
            return jsonify(pilot.process(raw, request.headers.get("X-Hub-Signature-256", ""), live=True)), 200
        if _for_other_numbers(raw):
            # Meta has one callback URL per app: messages to the app's other numbers (Junín,
            # Inmovar) arrive here too. They go to the production pipeline, never to the TDF pilot.
            from routes.meta_whatsapp_callback import process_signed_post
            return process_signed_post(pilot.TEST_APP, raw, request.headers.get("X-Hub-Signature-256", ""))
        pilot.settings(current_app.config)
        result = pilot.process(raw, request.headers.get("X-Hub-Signature-256", ""))
        if isinstance(result, dict) and result.get("result") == ACKNOWLEDGED_RESULT:
            # Fixed codes only: field names come from the closed list, never
            # from the payload; no WABA, template name or text is logged.
            fields = sorted(name for name in result.get("fields", {}) if name in ACKNOWLEDGED_FIELDS)
            current_app.logger.info(
                "Meta account/template webhook acknowledged unprocessed events=%d fields=%s",
                int(result.get("events", 0)), ",".join(fields))
            return jsonify(result=ACKNOWLEDGED_RESULT), 200
        # Acknowledges persisted receipts, never implies real delivery.
        return jsonify(result), 200
    except pilot.PilotError as exc:
        db.session.rollback()
        if exc.status == 403:
            _log_post_denial(exc.code)
        return jsonify(reason_code=exc.code), exc.status
    except (MetaContractError, ProviderCredentialError) as exc:
        db.session.rollback()
        _log_post_denial(str(exc))
        return jsonify(reason_code="tdf_meta_authentication_or_binding_denied"), 403
    except Exception:
        db.session.rollback()
        return jsonify(reason_code="tdf_meta_runtime_unavailable"), 503
