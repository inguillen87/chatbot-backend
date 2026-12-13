"""Per-number admission for the direct Meta channel, kept in the database.

A WhatsApp number starts as a canary: it only talks to the few contacts listed
for it in configuration. Setting its admission to ``open`` lets it serve any
contact, number by number, without editing server configuration per contact.

The configured callback scope stays the authority that binds a number to its
tenant: ``open`` widens only WHO may write to a number that is already bound.
Nothing here reads or stores a contact.
"""
from __future__ import annotations

from sqlalchemy import select

ADMISSION_KEY = "meta_admission"
CANARY, OPEN = "canary", "open"
OPEN_CONTACTS = ("*",)


class SenderAdmissionError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _row(session, sender_id, *, lock=False):
    from models import ProviderSender as S
    query = select(S.id, S.tenant_id, S.channel, S.waba_id, S.phone_number_id, S.metadata_json).where(S.id == sender_id)
    if lock:
        query = query.with_for_update()
    return session.execute(query.execution_options(autoflush=False)).one_or_none()


def sender_admission_open(session, sender) -> bool:
    """True only for the exact persisted WhatsApp number marked ``open``.

    ``sender`` is a verified snapshot (tenant, sender row, WABA and phone ID).
    Any mismatch, missing row or malformed value means canary: fail closed.
    """
    try:
        row = _row(session, sender.sender_id)
    except Exception:
        return False
    if (row is None or row.channel != "whatsapp" or row.tenant_id != sender.tenant_id
            or row.waba_id != sender.waba_id or row.phone_number_id != sender.phone_number_id):
        return False
    metadata = row.metadata_json
    return isinstance(metadata, dict) and metadata.get(ADMISSION_KEY) == OPEN


def set_sender_admission(session, *, sender_id: int, tenant_id: int, mode: str) -> str:
    """Persist ``canary`` or ``open`` on one number of one tenant; returns the mode.

    The caller owns authorization (platform super admin) and the commit.
    """
    from models import ProviderSender as S
    if mode not in (CANARY, OPEN) or type(sender_id) is not int or type(tenant_id) is not int:
        raise SenderAdmissionError("meta_sender_admission_invalid")
    row = _row(session, sender_id, lock=True)
    if (row is None or row.tenant_id != tenant_id or row.channel != "whatsapp"
            or not row.phone_number_id or not row.waba_id):
        raise SenderAdmissionError("meta_sender_admission_sender_unknown")
    metadata = dict(row.metadata_json) if isinstance(row.metadata_json, dict) else {}
    if mode == OPEN:
        metadata[ADMISSION_KEY] = OPEN
    else:
        metadata.pop(ADMISSION_KEY, None)
    session.execute(S.__table__.update().where(S.id == sender_id).values(metadata_json=metadata or None))
    return mode
