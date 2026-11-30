"""Phone-keyed contact resolution for the production Meta callback.

Meta now adds business-scoped user IDs (BSUID) next to the phone. Production
admission is keyed by phone (canary allowlist, existing conversations), so the
phone stays the contact. The BSUID is only checked for consistency with the
signed `contacts` block; it is not stored, normalized or used as a recipient.
Messages without a phone are rejected instead of guessed.
"""
from __future__ import annotations

import re

from services.meta_whatsapp_cloud import MetaContractError
from services.meta_whatsapp_webhook import MAX_EVENTS

_PHONE = re.compile(r"^[1-9][0-9]{6,14}$")
_BSUID = re.compile(r"^[A-Z]{2}\.[A-Za-z0-9]{1,128}$")
_PARENT = re.compile(r"^[A-Z]{2}\.ENT\.[A-Za-z0-9]{1,128}$")


def phone_contact_resolver(item, kind, contacts, sender):
    if not isinstance(item, dict) or kind not in {"message", "status"} or "group_id" in item:
        raise MetaContractError("meta_webhook_contact_schema_invalid")
    phone_key, uid_key, parent_key = (("from", "from_user_id", "from_parent_user_id") if kind == "message"
                                      else ("recipient_id", "recipient_user_id", "recipient_parent_user_id"))
    phone = item.get(phone_key)
    if not isinstance(phone, str) or not _PHONE.fullmatch(phone):
        raise MetaContractError("meta_webhook_contact_identity_unavailable")
    uid, parent = item.get(uid_key), item.get(parent_key)
    if uid_key in item and (not isinstance(uid, str) or not _BSUID.fullmatch(uid)):
        raise MetaContractError("meta_webhook_contact_schema_invalid")
    if parent_key in item and (not isinstance(parent, str) or not _PARENT.fullmatch(parent)):
        raise MetaContractError("meta_webhook_contact_schema_invalid")
    rows = contacts if contacts is not None else []
    if not isinstance(rows, list) or len(rows) > MAX_EVENTS or any(not isinstance(row, dict) for row in rows):
        raise MetaContractError("meta_webhook_contact_schema_invalid")
    if kind == "message" and rows:
        matches = [row for row in rows if row.get("wa_id") == phone]
        if len(matches) != 1:
            raise MetaContractError("meta_webhook_contact_conflict")
        row_uid = matches[0].get("user_id")
        if uid is not None and row_uid is not None and row_uid != uid:
            raise MetaContractError("meta_webhook_contact_conflict")
    return phone
