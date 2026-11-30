import pytest

from services.meta_contact_phone_resolver import phone_contact_resolver
from services.meta_whatsapp_cloud import MetaContractError

PHONE = "5491122334455"


def test_bsuid_message_resolves_to_the_phone():
    item = {"from": PHONE, "from_user_id": "AR.abc123", "id": "x", "type": "text"}
    contacts = [{"wa_id": PHONE, "user_id": "AR.abc123", "profile": {"name": "Vecino"}}]
    assert phone_contact_resolver(item, "message", contacts, None) == PHONE


def test_legacy_phone_only_message_still_resolves():
    assert phone_contact_resolver({"from": PHONE}, "message", [{"wa_id": PHONE}], None) == PHONE


def test_status_with_bsuid_resolves_to_the_recipient_phone():
    item = {"recipient_id": PHONE, "recipient_user_id": "AR.abc123"}
    assert phone_contact_resolver(item, "status", None, None) == PHONE


@pytest.mark.parametrize("item,contacts,code", [
    ({"from_user_id": "AR.abc123"}, [], "meta_webhook_contact_identity_unavailable"),
    ({"from": PHONE, "from_user_id": "AR.abc123"}, [{"wa_id": PHONE, "user_id": "AR.zzz"}],
     "meta_webhook_contact_conflict"),
    ({"from": PHONE}, [{"wa_id": "5491100000000"}], "meta_webhook_contact_conflict"),
    ({"from": PHONE, "from_user_id": "bad id"}, [], "meta_webhook_contact_schema_invalid"),
    ({"from": PHONE, "group_id": "g"}, [], "meta_webhook_contact_schema_invalid"),
])
def test_inconsistent_or_unknown_identities_are_rejected(item, contacts, code):
    with pytest.raises(MetaContractError) as exc:
        phone_contact_resolver(item, "message", contacts, None)
    assert str(exc.value) == code
