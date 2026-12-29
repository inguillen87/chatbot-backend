"""Offline HTTP + persisted pilot receipts; not Meta/phone delivery evidence."""
import base64
from copy import deepcopy
import hashlib
import hmac
import json
import re
import secrets
from types import SimpleNamespace

from flask import Flask
import pytest

from models import (db, MessagingEventLedger, ProviderConnection, ProviderSender,
                    TenantConfig, TenantProfile, User, WebhookDelivery)
from services import meta_whatsapp_cloud as cloud
from services import meta_whatsapp_credentials as vault
from services import tdf_meta_sandbox as pilot
from services.institutional_assistant_content import digest, normalize_bundle
from routes.tdf_meta_sandbox import tdf_meta_sandbox_bp
from tests.test_institutional_assistant_content import sample

NOW = 1791637200
SECRET, TOKEN = secrets.token_hex(32), secrets.token_urlsafe(64)
CONTACT = "5491112345678"
URL = "/webhook/meta/tdf-sandbox"


@pytest.fixture(autouse=True)
def no_voice_head_start(monkeypatch):
    monkeypatch.setattr(pilot, "VOICE_HEAD_START_SECONDS", 0)


@pytest.fixture(autouse=True)
def greeting_opens_menu(monkeypatch):
    """Older tests greet and expect the menu; the answer-style question has its own tests."""
    monkeypatch.setattr(pilot, "ASK_STYLE_ON_GREETING", False)


@pytest.fixture
def environment():
    app = Flask("tdf-meta-pilot-test")
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        SQLALCHEMY_TRACK_MODIFICATIONS=False, CUTOVER_WRITER_FENCE_ENABLED=False,
        TENANT_PROVIDER_CREDENTIAL_KEYRING=json.dumps({"test": base64.b64encode(secrets.token_bytes(32)).decode()}),
        TENANT_PROVIDER_CREDENTIAL_ACTIVE_KEY_ID="test", META_TDF_SANDBOX_ENABLED=True,
        META_TDF_SANDBOX_APP_ID=pilot.TEST_APP, META_TDF_SANDBOX_WABA_ID=pilot.TEST_WABA,
        META_TDF_SANDBOX_PHONE_NUMBER_ID=pilot.TEST_PHONE, META_TDF_SANDBOX_APP_SECRET=SECRET,
        META_TDF_SANDBOX_VERIFY_TOKEN=secrets.token_hex(16), META_TDF_SANDBOX_GRAPH_VERSION="v25.0",
        META_TDF_SANDBOX_RECIPIENTS=[CONTACT])
    db.init_app(app)
    app.register_blueprint(tdf_meta_sandbox_bp)
    with app.app_context():
        assert db.engine.dialect.name == "sqlite" and db.engine.url.database == ":memory:"
        db.create_all()
        owner = User(name="Synthetic TDF", email="tdf@example.invalid", rol="admin",
                     password_hash="synthetic-not-a-login", tipo_chat="municipio")
        db.session.add(owner); db.session.flush()
        tenant = TenantProfile(id=46, slug=pilot.TENANT_SLUG, nombre="Conversa TDF", tipo="municipio",
                               municipio_id=owner.id, is_active=True)
        db.session.add(tenant); db.session.flush()
        owner.tenant_id = tenant.id
        connection = ProviderConnection(tenant_id=46, provider="meta", channel="whatsapp", environment="sandbox",
            status="connected", external_app_id=pilot.TEST_APP, external_account_id=pilot.TEST_WABA,
            credentials_ref=vault.VAULT_REF, config={})
        db.session.add(connection); db.session.flush()
        connection.config = {vault.PRIVATE_CONFIG_KEY: vault.seal_token(connection=connection, tenant_id=46,
            access_token=TOKEN, revision=1, expires_at=NOW + 3600, now=NOW, app_config=app.config)}
        sender = ProviderSender(tenant_id=46, provider_connection_id=connection.id, channel="whatsapp",
            phone_number_id=pilot.TEST_PHONE, waba_id=pilot.TEST_WABA, status="ONLINE")
        db.session.add(sender)
        bundle = normalize_bundle(sample(46, pilot.TENANT_SLUG), tenant_id=46, tenant_slug=pilot.TENANT_SLUG)
        state = {"bundle": bundle, "bundle_hash": digest(bundle), "generation": 1, "visibility": "public"}
        state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
        db.session.add(TenantConfig(tenant_id=46, key="institutional_assistant", channel="knowledge", json_value=state))
        db.session.commit()
        yield SimpleNamespace(app=app, client=app.test_client(), tenant=tenant, owner=owner,
                              connection=connection, sender=sender, state=state)
        db.session.rollback(); db.session.remove(); db.drop_all(); db.engine.dispose()


def document(*, mid="wamid.inbound1", contact=CONTACT, content=None, timestamp=NOW):
    message = {"from": contact, "id": mid, "timestamp": str(timestamp), "type": "text", "text": {"body": "Hola"}}
    if content:
        message.pop("text"); message.update(content)
    return {"object": "whatsapp_business_account", "entry": [{"id": pilot.TEST_WABA,
        "changes": [{"field": "messages", "value": {"messaging_product": "whatsapp",
            "metadata": {"phone_number_id": pilot.TEST_PHONE}, "messages": [message]}}]}]}


def encoded(doc):
    raw = json.dumps(doc, separators=(",", ":")).encode()
    return raw, "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


BSUID, PARENT_BSUID = "AR.SyntheticOwner123", "AR.ENT.SyntheticParent123"
APPROVED_REPLY_INPUT = "11122233344"  # Synthetic provider input, no prefix rule.


def bsuid_document(*, uid=BSUID, parent=None, **kwargs):
    doc = document(**kwargs)
    value = doc["entry"][0]["changes"][0]["value"]
    message = value["messages"][0]
    message["from_user_id"] = uid
    contact = {"wa_id": message.get("from"), "user_id": uid,
               "profile": {"name": "Synthetic private display name", "username": "synthetic-private"}}
    if parent is not None:
        message["from_parent_user_id"] = parent
        contact["parent_user_id"] = parent
    value["contacts"] = [contact]
    return doc


def bsuid_status(state, *, uid=BSUID, parent=None, phone=CONTACT):
    doc = bsuid_document(uid=uid, parent=parent)
    value = doc["entry"][0]["changes"][0]["value"]
    value.pop("messages")
    value["statuses"] = [{"id": "wamid.reply1", "timestamp": str(NOW),
                          "recipient_id": phone, "recipient_user_id": uid, "status": state}]
    if parent is not None:
        value["statuses"][0]["recipient_parent_user_id"] = parent
    value["contacts"][0]["wa_id"] = phone
    return doc


def test_explicit_proven_owner_mapping_changes_only_outbound_to(environment):
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({CONTACT: APPROVED_REPLY_INPUT})
    raw, signature = encoded(bsuid_document(parent=PARENT_BSUID))
    cfg = pilot.settings(environment.app.config)
    loader = pilot.binding_loader(cfg, NOW, authority)
    event, = pilot.webhook.parse_webhook(raw_body=raw, signature=signature, app_secret=SECRET,
        app_id=pilot.TEST_APP, now=NOW, binding_resolver=lambda *_: loader(),
        contact_identity_resolver=lambda item, kind, contacts, sender:
            pilot.owner_contact_resolver(sender_scope=sender, recipients=cfg["RECIPIENTS"])(item, kind, contacts, sender))
    key = pilot._contact_key(event, cfg)
    calls = []
    def post(url, **kwargs):
        calls.append(kwargs["json"])
        return accepted_post(url, **kwargs)
    assert process(bsuid_document(parent=PARENT_BSUID), post=post)["accepted"] == 1
    assert calls[0]["to"] == APPROVED_REPLY_INPUT
    assert event.contact == CONTACT and event.contact_identity.user_id == BSUID
    ledger = db.session.query(MessagingEventLedger).one()
    assert ledger.request_id == key and ledger.payload is None
    stored = str(ledger.metadata_json) + ledger.request_id + str(ledger.payload)
    for private in (CONTACT, APPROVED_REPLY_INPUT, BSUID, PARENT_BSUID):
        assert private not in stored
    assert process(bsuid_document(parent=PARENT_BSUID), post=post)["replayed"] == 1
    assert len(calls) == 1
    assert process(bsuid_status("delivered", parent=PARENT_BSUID))["statuses"] == 1
    assert ledger.external_status == "delivered"


@pytest.mark.parametrize("raw", [
    "", "{}", "[]", "null", "false", "broken", "x" * 513,
    json.dumps({CONTACT: "+11122233344"}), json.dumps({CONTACT: 11122233344}),
    json.dumps({CONTACT: None}), json.dumps({"11122233344": APPROVED_REPLY_INPUT}),
    json.dumps({CONTACT: APPROVED_REPLY_INPUT, "11122233344": APPROVED_REPLY_INPUT}),
    '{"'+CONTACT+'":"11122233344","'+CONTACT+'":"22233344455"}',
])
def test_invalid_reply_mapping_has_no_claim_or_provider_post(environment, raw):
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = raw
    calls = []
    with pytest.raises(pilot.PilotError, match="tdf_sandbox_reply_mapping_invalid"):
        process(bsuid_document(), post=lambda *a, **kw: calls.append(1))
    assert calls == [] and db.session.query(WebhookDelivery).count() == 0
    assert db.session.query(MessagingEventLedger).count() == 0


def test_reply_mapping_has_one_exact_association_per_allowed_tester(environment):
    environment.app.config["META_TDF_SANDBOX_RECIPIENTS"] = [CONTACT, "22233344455"]
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps(
        {CONTACT: APPROVED_REPLY_INPUT, "22233344455": "2233344455"})
    cfg = pilot.settings(environment.app.config)
    assert pilot._reply_recipient("22233344455", cfg) == "2233344455"
    assert pilot._reply_recipient(CONTACT, cfg) == APPROVED_REPLY_INPUT
    for bad in ({"99988877766": "2233344455"},  # not an allowed tester
                {CONTACT: "2233344455", "22233344455": "2233344455"}):  # two testers, one target
        environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps(bad)
        with pytest.raises(pilot.PilotError, match="tdf_sandbox_reply_mapping_invalid"):
            pilot.settings(environment.app.config)


@pytest.mark.parametrize("change", ["target", "removed", "allowlist"])
def test_mapping_changed_after_durable_intent_cannot_send(environment, monkeypatch, change):
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({CONTACT: APPROVED_REPLY_INPUT})
    original = cloud.send_once
    calls = []
    def send_once(**kwargs):
        assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
        if change == "target":
            environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({CONTACT: "22233344455"})
        elif change == "removed":
            environment.app.config.pop("META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON")
        else:
            environment.app.config["META_TDF_SANDBOX_RECIPIENTS"] = ["22233344455"]
            environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({"22233344455": APPROVED_REPLY_INPUT})
        return original(**kwargs)
    monkeypatch.setattr(cloud, "send_once", send_once)
    result = process(bsuid_document(), post=lambda *a, **kw: calls.append(1))
    assert result["accepted"] == 0 and calls == []
    assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
    assert db.session.query(WebhookDelivery).one().status == "failed"


def test_reply_mapping_never_authorizes_original_input_as_inbound(environment):
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({CONTACT: APPROVED_REPLY_INPUT})
    calls = []
    with pytest.raises(cloud.MetaContractError, match="phone_not_allowed"):
        process(bsuid_document(contact=APPROVED_REPLY_INPUT), post=lambda *a, **kw: calls.append(1))
    assert calls == [] and db.session.query(WebhookDelivery).count() == 0


def test_adding_reply_mapping_does_not_retry_historical_rejected_message(environment):
    calls = []
    def rejected(url, **kwargs):
        calls.append(kwargs["json"])
        return SimpleNamespace(status_code=400,content=b'{"error":{"code":131030}}')
    old = bsuid_document(mid="wamid.synthetic-rejected-history")
    assert process(old, post=rejected)["accepted"] == 0
    ledger = db.session.query(MessagingEventLedger).one()
    assert ledger.external_status == "rejected" and ledger.error_code == "131030"
    environment.app.config["META_TDF_SANDBOX_REPLY_RECIPIENTS_JSON"] = json.dumps({CONTACT: APPROVED_REPLY_INPUT})
    accepted_calls = []
    def counted_accepted(url, **kwargs):
        accepted_calls.append(kwargs["json"])
        return accepted_post(url, **kwargs)
    assert process(old, post=counted_accepted)["replayed"] == 1
    assert accepted_calls == []
    # The rejected reply and its one retry to the other spelling of the same line.
    assert [call["to"] for call in calls] == [CONTACT, "541112345678", "54111215345678",
                                              "54111152345678", "54111512345678"]
    assert db.session.query(MessagingEventLedger).count() == 1
    assert process(bsuid_document(mid="wamid.synthetic-new-after-mapping"), post=counted_accepted)["accepted"] == 1
    assert len(accepted_calls) == 1 and accepted_calls[0]["to"] == APPROVED_REPLY_INPUT
    assert db.session.query(MessagingEventLedger).count() == 2


@pytest.mark.parametrize("parent", [None, PARENT_BSUID])
def test_signed_bsuid_owner_association_is_preserved_and_durable_without_pii(environment, parent):
    from services.tdf_meta_contact_identity import owner_contact_resolver
    doc = bsuid_document(parent=parent)
    raw, signature = encoded(doc)
    cfg = pilot.settings(environment.app.config)
    loader = pilot.binding_loader(cfg, NOW, authority)
    event, = pilot.webhook.parse_webhook(raw_body=raw, signature=signature, app_secret=SECRET,
        app_id=pilot.TEST_APP, now=NOW, binding_resolver=lambda *_: loader(),
        contact_identity_resolver=lambda item, kind, contacts, sender:
            owner_contact_resolver(sender_scope=sender, recipients=cfg["RECIPIENTS"])(item, kind, contacts, sender))
    assert event.contact_identity.user_id == BSUID and event.contact_identity.parent_user_id == parent
    assert event.contact == CONTACT and BSUID not in repr(event) and CONTACT not in repr(event)
    posts = []
    def post(url, **kwargs):
        posts.append(kwargs["json"])
        return accepted_post(url, **kwargs)
    assert process(doc, post=post)["accepted"] == 1
    assert posts[0]["to"] == CONTACT and "recipient" not in posts[0]
    assert process(doc, post=post)["replayed"] == 1 and len(posts) == 1
    ledger = db.session.query(MessagingEventLedger).one()
    assert ledger.request_id == pilot._contact_key(event, cfg)
    assert ledger.request_id != pilot._pseudonym(CONTACT, cfg)
    serialized = json.dumps(ledger.metadata_json) + str(ledger.payload) + ledger.request_id
    delivery = db.session.query(WebhookDelivery).one()
    serialized += delivery.payload_digest + delivery.event_id + str(delivery.last_error)
    for private in (BSUID, CONTACT, PARENT_BSUID, "Synthetic private display name", "synthetic-private"):
        assert private not in serialized
    assert process(bsuid_status("delivered", parent=parent))["statuses"] == 1
    assert ledger.external_status == "delivered"


@pytest.mark.parametrize("case,reason", [
    ("bsuid_only", "identity_unavailable"), ("empty_phone", "identity_unavailable"),
    ("foreign_phone", "phone_not_allowed"), ("argentine_prefix_change", "phone_not_allowed"),
    ("missing_contacts", "contact_conflict"), ("duplicate_contacts", "contact_conflict"),
    ("conflicting_wa_id", "contact_conflict"), ("conflicting_user_id", "contact_conflict"),
    ("missing_message_bsuid", "schema_invalid"), ("invalid_bsuid", "schema_invalid"),
    ("parent_only", "schema_invalid"), ("parent_mismatch", "contact_conflict"),
    ("parent_missing_contact", "contact_conflict"), ("parent_country_conflict", "schema_invalid"),
    ("unknown_item_identity", "schema_invalid"), ("group", "schema_invalid"),
])
def test_bsuid_unknown_or_conflicting_owner_identity_has_no_receipt_or_post(environment, case, reason):
    doc = bsuid_document(parent=PARENT_BSUID)
    value = doc["entry"][0]["changes"][0]["value"]
    item, contact = value["messages"][0], value["contacts"][0]
    if case == "bsuid_only": item.pop("from"); contact.pop("wa_id")
    elif case == "empty_phone": item["from"] = contact["wa_id"] = ""
    elif case == "foreign_phone": item["from"] = contact["wa_id"] = "5491112345699"
    elif case == "argentine_prefix_change": item["from"] = contact["wa_id"] = CONTACT.replace("549", "54", 1)
    elif case == "missing_contacts": value.pop("contacts")
    elif case == "duplicate_contacts": value["contacts"].append(deepcopy(contact))
    elif case == "conflicting_wa_id": contact["wa_id"] = "5491112345699"
    elif case == "conflicting_user_id": contact["user_id"] = "AR.OtherOwner123"
    elif case == "missing_message_bsuid": item.pop("from_user_id")
    elif case == "invalid_bsuid": item["from_user_id"] = contact["user_id"] = "ar.not-country-format"
    elif case == "parent_only": item.pop("from_user_id"); contact.pop("user_id")
    elif case == "parent_mismatch": contact["parent_user_id"] = "AR.ENT.OtherParent123"
    elif case == "parent_missing_contact": contact.pop("parent_user_id")
    elif case == "parent_country_conflict": item["from_parent_user_id"] = contact["parent_user_id"] = "US.ENT.OtherParent123"
    elif case == "unknown_item_identity": item["user_id"] = BSUID
    elif case == "group": item["group_id"] = "SyntheticGroup"
    calls = []
    with pytest.raises(cloud.MetaContractError, match=reason):
        process(doc, post=lambda *a, **k: calls.append(1))
    assert calls == [] and db.session.query(WebhookDelivery).count() == 0
    assert db.session.query(MessagingEventLedger).count() == 0


def test_bsuid_change_cannot_replay_or_reconcile_another_identity(environment):
    posts = []
    def post(url, **kwargs):
        posts.append(1)
        return accepted_post(url, **kwargs)
    assert process(bsuid_document(), post=post)["accepted"] == 1
    with pytest.raises(pilot.PilotError, match="event_conflict"):
        process(bsuid_document(uid="AR.ChangedOwner123"), post=post)
    assert posts == [1]
    assert process(bsuid_status("delivered", uid="AR.ChangedOwner123"))["statuses"] == 1
    assert db.session.query(MessagingEventLedger).one().external_status == "accepted"
    assert process(bsuid_status("read"))["statuses"] == 1
    assert db.session.query(MessagingEventLedger).one().external_status == "read"


def test_bsuid_adapter_is_never_called_before_signature_and_exact_test_binding(environment, monkeypatch):
    calls = []
    original = pilot.owner_contact_resolver
    monkeypatch.setattr(pilot, "owner_contact_resolver", lambda **kwargs: (calls.append(1), original(**kwargs))[1])
    doc = bsuid_document()
    raw, signature = encoded(doc)
    with pytest.raises(cloud.MetaContractError, match="signature_invalid"):
        pilot.process(raw, "sha256=" + "0" * 64, now=NOW, authority=authority)
    doc["entry"][0]["id"] = "10068207913300410"  # Existing customer WABA must never bind to the pilot.
    with pytest.raises(cloud.MetaContractError, match="binding_unavailable"):
        process(doc)
    assert calls == [] and db.session.query(WebhookDelivery).count() == 0


@pytest.mark.parametrize("kind", ["message", "status"])
def test_bsuid_denial_http_logs_only_fixed_code(environment, monkeypatch, caplog, kind):
    doc = bsuid_document(contact="5491112345699") if kind == "message" else bsuid_status("delivered", phone="5491112345699")
    monkeypatch.setattr(pilot, "GraphAuthority", lambda *_: authority)
    monkeypatch.setattr(pilot.time, "time", lambda: NOW)
    raw, signature = encoded(doc)
    response = environment.client.post(URL, data=raw, content_type="application/json",
        headers={"X-Hub-Signature-256": signature})
    assert response.status_code == 403
    assert "reason=meta_webhook_contact_phone_not_allowed" in caplog.text
    for private in (BSUID, CONTACT, "5491112345699", SECRET, TOKEN, signature):
        assert private not in caplog.text
    assert db.session.query(WebhookDelivery).count() == 0


@pytest.mark.parametrize("changed,value", [
    ("tenant_id", 1), ("app_id", "1255104043465364"), ("waba_id", "10068207913300410"),
    ("phone_number_id", "660753250460901"), ("environment", "production"),
])
def test_owner_identity_adapter_rejects_other_sender_namespaces(changed, value):
    from dataclasses import replace
    from services.tdf_meta_contact_identity import owner_contact_resolver
    sender = cloud.MetaSenderSnapshot(46, 1, 1, pilot.TEST_APP, pilot.TEST_WABA, pilot.TEST_PHONE, "sandbox")
    with pytest.raises(cloud.MetaContractError, match="schema_invalid"):
        owner_contact_resolver(sender_scope=replace(sender, **{changed: value}), recipients=[CONTACT])


def test_legacy_contacts_cannot_conflict_and_failed_without_bsuid_stays_explicit(environment):
    legacy = document()
    value = legacy["entry"][0]["changes"][0]["value"]
    value["contacts"] = [{"wa_id": "5491112345699"}]
    with pytest.raises(cloud.MetaContractError, match="contact_conflict"):
        process(legacy)
    assert db.session.query(WebhookDelivery).count() == 0
    assert process(bsuid_document())["accepted"] == 1
    failed = bsuid_status("failed")
    value = failed["entry"][0]["changes"][0]["value"]
    value.pop("contacts")
    value["statuses"][0].pop("recipient_user_id")
    assert process(failed)["statuses"] == 1
    assert db.session.query(MessagingEventLedger).one().external_status == "accepted"


def test_signed_bsuid_identity_survives_accessible_audio_and_selection(environment, monkeypatch):
    posts = []
    def post(url, **kwargs):
        posts.append(kwargs["json"])
        return accepted_post(url, **kwargs)
    assert process(bsuid_document(), post=post)["accepted"] == 1
    # Up to three choices arrive as buttons on screen (UX review, 12/2026), not as a list to open.
    action = posts[0]["interactive"]["action"]["buttons"][0]["reply"]["id"]
    assert process(bsuid_document(mid="wamid.bsuidselection", content={"type": "interactive", "interactive": {
        "type": "button_reply", "button_reply": {"id": action}}}), post=post)["accepted"] == 1
    seen = []
    def transcribe(event, **kwargs):
        seen.append(event.contact_identity.user_id)
        return "menu"
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", transcribe)
    assert process(bsuid_document(mid="wamid.bsuidvoice", content={"type": "audio", "audio": {
        "id": "555555", "mime_type": "audio/ogg"}}), post=post)["accepted"] == 1
    assert seen == [BSUID] and len(posts) == 3
    assert all(payload["to"] == CONTACT for payload in posts)
    assert len({row.request_id for row in db.session.query(MessagingEventLedger)}) == 1


@pytest.mark.parametrize("error,expected", [
    (pilot.PilotError("tdf_sandbox_recipient_not_allowed", 403), "tdf_sandbox_recipient_not_allowed"),
    (cloud.MetaContractError("meta_webhook_signature_invalid"), "meta_webhook_signature_invalid"),
    (cloud.MetaContractError("meta_webhook_payload_invalid"), "meta_webhook_payload_invalid"),
    (cloud.MetaContractError("private exception " + CONTACT + " " + TOKEN), "authentication_or_binding_denied"),
])
def test_post_denial_log_has_only_fixed_reason(environment, monkeypatch, caplog, error, expected):
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(pilot, "process", fail)
    raw, signature = encoded(document())
    response = environment.client.post(URL, data=raw, content_type="application/json",
        headers={"X-Hub-Signature-256": signature})
    assert response.status_code == 403
    assert "Meta TDF incoming POST rejected reason=" + expected in caplog.text
    assert CONTACT not in caplog.text and SECRET not in caplog.text and TOKEN not in caplog.text
    assert signature not in caplog.text and "private exception" not in caplog.text


def authority(sender, credential):
    return cloud.VerifiedMetaAuthority(sender, credential.revision, "v25.0", NOW, NOW + 60, True, True)


def process(doc, *, post=None):
    raw, signature = encoded(doc)
    return pilot.process(raw, signature, now=NOW, authority=authority, post=post or accepted_post)


def accepted_post(*args, **kwargs):
    return SimpleNamespace(status_code=200,
        content=b'{"messaging_product":"whatsapp","messages":[{"id":"wamid.reply1"}]}')


def sent_body(payload):
    return payload["interactive"]["body"]["text"] if payload["type"] == "interactive" else payload["text"]["body"]


def publish_presentation_fixture(environment, raw):
    """Synthetic in-memory published content, never a provider/production write."""
    bundle = normalize_bundle(raw, 46, pilot.TENANT_SLUG)
    state = {"bundle": bundle, "bundle_hash": digest(bundle), "generation": 2, "visibility": "public"}
    state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
    row = TenantConfig.query.filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
    row.json_value = state
    db.session.commit()
    environment.state = state
    return state


def public_presentation_fixture():
    raw = sample(46, pilot.TENANT_SLUG)
    raw["sources"]["a"].update(document_visibility="public", review_status="needs_review",
        official_url="https://example.org/public-document.pdf", provenance="INTERNAL PROVENANCE",
        native_revision="INTERNAL REVISION", origin_url="https://drive.google.com/file/d/private/view")
    raw["reference_links"] = {"tenant": raw["tenant"], "entries": [
        {"id": "official", "label": "Contacto oficial", "status": "verified_reference",
         "url": "https://example.org/contact", "review_after": "2099-01-01T00:00:00Z", "node_ids": ["requirements"]}]}
    return raw


def test_progressive_greeting_preserves_six_choices_and_shared_web_body(environment, monkeypatch):
    raw = public_presentation_fixture()
    original = deepcopy(raw["nodes"]["requirements"])
    for index in range(2, 7):
        node_id = "topic" + str(index)
        node = deepcopy(original); node["id"] = node_id
        raw["nodes"][node_id] = node
        raw["node_evidence"][node_id] = deepcopy(raw["node_evidence"]["requirements"])
        raw["nodes"]["start"]["actions"].append({"code": str(index), "label": "Tema " + str(index), "target": node_id})
    state = publish_presentation_fixture(environment, raw)
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("Explicit menus need no selector"))
    sent = []
    process(document(), post=lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post())
    body = sent_body(sent[0])
    assert "Elegí una consulta." in body and "FUENTES" in body and "revisión pendiente" in body
    assert "Documento de prueba" not in body and "Documentos y fuentes" not in body
    assert sent[0]["type"] == "interactive" and len(body) <= 1024
    rows = sent[0]["interactive"]["action"]["sections"][0]["rows"]
    # Six published choices, then reading and listening, visible in the list.
    assert len(rows) == 8
    assert [row["id"] for row in rows[6:]] == ["pref:accessible", "pref:audio"]
    assert "AUDIO" in body and "ESCUCHAR" in body
    rows = rows[:6]
    for index, row in enumerate(rows, 1):
        assert row["title"].startswith(str(index) + ". ") and str(index) + ". " in body
        expected_target = "requirements" if index == 1 else "topic" + str(index)
        assert row["id"] == "knowledge:" + state["revision"][:16] + ":" + expected_target
    from services.institutional_assistant import maybe_handle_institutional_question
    shared = maybe_handle_institutional_question("menu", environment.owner,
        SimpleNamespace(tenant_id=46, context_data={}))
    assert "Documentos y fuentes" in shared["message_body"] and "Documento de prueba" in shared["message_body"]


def test_explicit_sources_keep_current_scope_links_and_numeric_navigation(environment, monkeypatch):
    publish_presentation_fixture(environment, public_presentation_fixture())
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("No selector for FUENTES"))
    sent = []
    def post(url, **kw):
        # Published documents travel as a second message with their own test.
        if kw["json"]["type"] != "document":
            sent.append(deepcopy(kw["json"]))
        return accepted_post()
    process(document(), post=post)
    process(document(mid="wamid.choose", content={"type": "text", "text": {"body": "1"}}), post=post)
    assert "Respuesta institucional de prueba" in sent_body(sent[-1])
    assert "https://example.org/contact" in sent_body(sent[-1])
    assert "Documento de prueba" not in sent_body(sent[-1])
    source_doc = document(mid="wamid.sources", content={"type": "text", "text": {"body": " FUENTES "}})
    assert process(source_doc, post=post)["accepted"] == 1
    body = sent_body(sent[-1])
    assert "Documento de prueba" in body and "páginas 2" in body and "revisión pendiente" in body
    assert "https://example.org/public-document.pdf" in body and "https://example.org/contact" in body
    for private in ("INTERNAL PROVENANCE", "INTERNAL REVISION", "drive.google.com", "a" * 64):
        assert private not in body
    assert sent[-1]["type"] == "text"
    assert process(source_doc, post=lambda *a, **k: pytest.fail("Sources replay must not POST"))["replayed"] == 1
    process(document(mid="wamid.return", content={"type": "text", "text": {"body": "9"}}), post=post)
    assert "Elegí una consulta." in sent_body(sent[-1]) and "1. Requisitos" in sent_body(sent[-1])
    context = db.session.query(MessagingEventLedger).filter_by(event_type="tdf_sandbox_reply").order_by(MessagingEventLedger.id.desc()).first().metadata_json["knowledge_context"]
    from services.institutional_assistant_whatsapp import SOURCE_SCOPE
    assert context[SOURCE_SCOPE] == {"tenant": {"id": 46, "slug": pilot.TENANT_SLUG},
                                    "revision": environment.state["revision"], "node_ids": ["start"]}
    assert CONTACT not in json.dumps(context) and "Documento de prueba" not in json.dumps(context)


def test_acronyms_are_explained_without_costing_the_interactive_list(environment, monkeypatch):
    raw = public_presentation_fixture()
    raw["nodes"]["start"]["text"] = "Elegí una consulta sobre el Certificado Único de Discapacidad (CUD)."
    raw["nodes"]["requirements"]["text"] = "Respuesta institucional de prueba: llevá el CUD vigente."
    publish_presentation_fixture(environment, raw)
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("Explicit menus need no selector"))
    sent = []
    def post(url, **kw):
        # Published documents travel as a second message with their own test.
        if kw["json"]["type"] != "document":
            sent.append(deepcopy(kw["json"]))
        return accepted_post()
    process(document(), post=post)
    assert "Siglas:" not in sent_body(sent[-1])  # the menu already spells it out
    process(document(mid="wamid.acronym", content={"type": "text", "text": {"body": "1"}}), post=post)
    body = sent_body(sent[-1])
    # Spelled out next to its first use, once per conversation (UX review, 16/12).
    assert "llevá el CUD (Certificado Único de Discapacidad) vigente." in body and "Siglas:" not in body
    process(document(mid="wamid.acronym2", content={"type": "text", "text": {"body": "9"}}), post=post)
    process(document(mid="wamid.acronym3", content={"type": "text", "text": {"body": "1"}}), post=post)
    again = sent_body(sent[-1])
    assert "llevá el CUD vigente." in again and "Certificado Único" not in again


def test_acronyms_give_way_before_the_interactive_list_or_the_answer():
    parts = {"text": "Texto.", "links": [], "notices": "", "acronyms": "Siglas:\n• CUD: Certificado Único de Discapacidad"}
    buttons = [{"reply_code": "1", "texto": "Opción"}]
    assert "Siglas:" in pilot._compose_menu_answer(parts, buttons)
    long_parts = {**parts, "text": "x" * (1024 - 120)}
    without = pilot._compose_menu_answer({**long_parts, "acronyms": ""}, buttons)
    assert len(without) <= 1024
    assert pilot._compose_menu_answer(long_parts, buttons) == without
    text_only = {**parts, "text": "y" * 2000}
    assert "Siglas:" in pilot._compose_menu_answer(text_only, buttons)
    assert pilot._compose_menu_answer({**parts, "text": "z " * 2100}, buttons).count("Siglas:") == 0


@pytest.mark.parametrize("visibility", ["private", None])
def test_sources_never_expose_private_or_unclassified_original_metadata(environment, visibility):
    raw = public_presentation_fixture()
    raw["sources"]["a"].update(title="PRIVATE ORIGINAL TITLE", review_status="conflict")
    if visibility is None:
        raw["sources"]["a"].pop("document_visibility")
    else:
        raw["sources"]["a"]["document_visibility"] = visibility
    publish_presentation_fixture(environment, raw)
    event = SimpleNamespace(content_type="text", text="menu")
    body, context, _, _ = pilot._answer(event, {})
    assert "PRIVATE ORIGINAL TITLE" not in body and "diferencias" not in body
    event.text = "FUENTES"
    body, _, revision, _ = pilot._answer(event, context)
    assert "No hay referencias públicas" in body and revision == environment.state["revision"]
    for private in ("PRIVATE ORIGINAL TITLE", "conflict", "provenance", "drive.google.com", "public-document.pdf"):
        assert private not in body


@pytest.mark.parametrize("change", ["no_context", "foreign_tenant", "foreign_slug", "unknown_node", "wrong_last_node", "extra_node", "revision", "retired", "replaced"])
def test_sources_fail_closed_for_stale_foreign_or_missing_current_scope(environment, change):
    publish_presentation_fixture(environment, public_presentation_fixture())
    event = SimpleNamespace(content_type="text", text="menu")
    _, context, _, _ = pilot._answer(event, {})
    from services.institutional_assistant_whatsapp import SOURCE_SCOPE
    if change == "no_context": context = {}
    if change == "foreign_tenant": context[SOURCE_SCOPE]["tenant"]["id"] = 47
    if change == "foreign_slug": context[SOURCE_SCOPE]["tenant"]["slug"] = "foreign"
    if change == "unknown_node": context[SOURCE_SCOPE]["node_ids"] = ["foreign"]
    if change == "wrong_last_node": context[SOURCE_SCOPE]["node_ids"] = ["requirements"]
    if change == "extra_node": context[SOURCE_SCOPE]["node_ids"] = ["requirements", "start", "requirements", "start"]
    if change == "revision": context[SOURCE_SCOPE]["revision"] = "0" * 64
    if change in ("retired", "replaced"):
        row = TenantConfig.query.filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
        state = deepcopy(row.json_value); state["generation"] += 1
        if change == "retired": state["visibility"] = "private"
        state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
        row.json_value = state; db.session.commit()
    event.text = "FUENTES"
    body, next_context, revision, choices = pilot._answer(event, context)
    assert "Escribí MENÚ para elegir" in body and revision is None and choices == ()
    assert SOURCE_SCOPE not in next_context
    assert "Documento de prueba" not in body and "public-document.pdf" not in body


@pytest.mark.parametrize("change", ["retired", "replaced"])
def test_sources_revision_change_before_post_never_sends_or_retries(environment, monkeypatch, change):
    publish_presentation_fixture(environment, public_presentation_fixture())
    process(document())
    original = pilot._answer
    def withdraw(event, context, **kwargs):
        result = original(event, context, **kwargs)
        row = TenantConfig.query.filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
        state = deepcopy(row.json_value); state["generation"] += 1
        if change == "retired": state["visibility"] = "private"
        state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
        row.json_value = state; db.session.commit()
        return result
    monkeypatch.setattr(pilot, "_answer", withdraw)
    source_doc = document(mid="wamid.latesources", content={"type": "text", "text": {"body": "FUENTES"}})
    assert process(source_doc, post=lambda *a, **k: pytest.fail("Withdrawn sources must never send"))["accepted"] == 0
    last = db.session.query(MessagingEventLedger).order_by(MessagingEventLedger.id.desc()).first()
    assert last.external_status == "send_uncertain"
    assert process(source_doc, post=lambda *a, **k: pytest.fail("No replay of withdrawn sources"))["replayed"] == 1


def test_location_and_noncanonical_actions_clear_source_scope(environment):
    event = SimpleNamespace(content_type="text", text="menu")
    _, context, _, _ = pilot._answer(event, {})
    from services.institutional_assistant_whatsapp import SOURCE_SCOPE
    assert SOURCE_SCOPE in context
    for event in (SimpleNamespace(content_type="location"),
                  SimpleNamespace(content_type="interactive", selection="create_ticket")):
        _, next_context, revision, _ = pilot._answer(event, context)
        assert SOURCE_SCOPE not in next_context and revision is None


@pytest.mark.parametrize("question", ["FUENTES requisitos", "FUENTES 0", "FUENTES 1000", "FUENTES 1 extra", "knowledge:sources:start"])
def test_source_command_is_explicit_without_node_ids_or_intent_inference(question):
    from services.institutional_assistant_whatsapp import sources_page
    assert sources_page(question) is None


def test_sources_cover_only_all_nodes_of_last_multi_node_answer(environment, monkeypatch):
    raw = public_presentation_fixture()
    raw["sources"]["b"] = {"id": "b", "title": "Segunda referencia pública", "sha256": "b" * 64,
        "page_count": 1, "document_visibility": "public"}
    raw["node_evidence"]["requirements"] = [{"source_id": "b", "page": 1}]
    publish_presentation_fixture(environment, raw)
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda bundle, *a:
        [deepcopy(bundle["nodes"]["start"]), deepcopy(bundle["nodes"]["requirements"])])
    event = SimpleNamespace(content_type="text", text="Consulta sintética de dos temas")
    _, context, _, _ = pilot._answer(event, {})
    from services.institutional_assistant_whatsapp import SOURCE_SCOPE
    assert context[SOURCE_SCOPE]["node_ids"] == ["start", "requirements"]
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("FUENTES must reread IDs"))
    event.text = "FUENTES"
    body, _, revision, _ = pilot._answer(event, context)
    assert "Documento de prueba" in body and "Segunda referencia pública" in body
    assert revision == environment.state["revision"]


def test_sources_merge_every_page_when_last_nodes_cite_the_same_public_document(environment, monkeypatch):
    publish_presentation_fixture(environment, public_presentation_fixture())
    persisted_before = deepcopy(environment.state)
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda bundle, *a:
        [deepcopy(bundle["nodes"]["start"]), deepcopy(bundle["nodes"]["requirements"])])
    event = SimpleNamespace(content_type="text", text="Dos temas documentados")
    _, context, _, _ = pilot._answer(event, {})
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("No new selection"))
    event.text = "FUENTES"
    body, _, revision, _ = pilot._answer(event, context)
    assert body.count("Documento de prueba") == 1 and "páginas 1, 2" in body
    assert revision == environment.state["revision"]
    row = TenantConfig.query.filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
    assert row.json_value == persisted_before  # Presentation cannot mutate stored evidence.


def test_sources_paginate_without_truncating_public_references(environment):
    raw = public_presentation_fixture()
    raw["node_evidence"]["start"] = []
    raw["node_evidence"]["requirements"] = [{"source_id": "a", "page": 1}]
    for index, key in enumerate(("a", "b", "c"), 1):
        raw["sources"][key] = {"id": key, "title": "Referencia pública " + str(index), "sha256": key * 64,
            "page_count": 1, "document_visibility": "public", "official_url": "https://example.org/" + key * 1600}
        raw["node_evidence"]["start"].append({"source_id": key, "page": 1})
    publish_presentation_fixture(environment, raw)
    event = SimpleNamespace(content_type="text", text="menu")
    _, context, _, _ = pilot._answer(event, {})
    for index, key in enumerate(("a", "b", "c"), 1):
        event.text = "FUENTES" if index == 1 else "FUENTES " + str(index)
        body, context, revision, _ = pilot._answer(event, context)
        assert len(body) <= 3500 and "Referencia pública " + str(index) in body
        assert "https://example.org/" + key * 1600 in body and revision == environment.state["revision"]
        if index < 3: assert "FUENTES " + str(index + 1) in body
    event.text = "FUENTES 4"
    body, _, _, _ = pilot._answer(event, context)
    assert "Ese grupo de referencias no está disponible" in body


def test_sources_split_large_multi_node_page_union_without_cutting_public_evidence(environment, monkeypatch):
    raw = public_presentation_fixture()
    title = "Referencia pública " + "a" * 231
    url = "https://example.org/" + "a" * (1800 - len("https://example.org/"))
    expected_pages = sorted([*range(1, 2001, 2), *range(2, 1000, 2), 2000])
    assert len(title) == 250 and len(url) == 1800 and len(expected_pages) == 1500
    raw["sources"]["a"].update(title=title, page_count=2000, official_url=url)
    raw["nodes"]["third"] = {**deepcopy(raw["nodes"]["requirements"]), "id": "third"}
    raw["nodes"]["start"]["actions"].append({"code": "2", "label": "Tercer tema", "target": "third"})
    node_ids = ["start", "requirements", "third"]
    for index, node_id in enumerate(node_ids):
        pages = expected_pages[index * 500:(index + 1) * 500]
        raw["node_evidence"][node_id] = [{"source_id": "a", "pages": pages[offset:offset + 50]}
                                         for offset in range(0, 500, 50)]
    # Each node has ten valid fifty-page references; only the presentation
    # combines the three nodes, exceeding one Meta text message if unpaged.
    publish_presentation_fixture(environment, raw)
    persisted_before = deepcopy(environment.state)
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda bundle, *a:
        [deepcopy(bundle["nodes"][node_id]) for node_id in node_ids])
    event = SimpleNamespace(content_type="text", text="Tres temas documentados")
    _, context, _, _ = pilot._answer(event, {})
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("No new selection"))
    collected, total, group = [], 1, 1
    while group <= total:
        event.text = "FUENTES" if group == 1 else "FUENTES " + str(group)
        body, context, revision, choices = pilot._answer(event, context)
        header = re.search(r"Referencias de esta orientación \((\d+)/(\d+)\):", body)
        assert header and int(header.group(1)) == group
        total = int(header.group(2))
        assert len(body) < 4096 and revision == environment.state["revision"] and choices == ()
        assert title in body and url in body and "revisión pendiente" in body
        for page_list in re.findall(r" · páginas ([0-9, ]+)", body):
            collected.extend(int(page) for page in page_list.split(", "))
        if group < total:
            assert "Para ver más, escribí FUENTES " + str(group + 1) + "." in body
        group += 1
    assert total > 1 and collected == expected_pages
    row = TenantConfig.query.filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
    assert row.json_value == persisted_before


def test_sources_fail_closed_if_any_single_entry_exceeds_the_page_budget(environment, monkeypatch):
    from services import institutional_assistant_whatsapp as presentation
    from services.institutional_assistant_content import ContentError
    assert presentation._source_pages(["x" * 2800]) == ["x" * 2800]
    with pytest.raises(ContentError, match="knowledge_reference_too_large"):
        presentation._source_pages(["x" * 2801])
    publish_presentation_fixture(environment, public_presentation_fixture())
    event = SimpleNamespace(content_type="text", text="menu")
    _, context, _, _ = pilot._answer(event, {})
    monkeypatch.setattr(presentation, "_source_entries", lambda nodes: ["PRIVATE OVERSIZED ENTRY" * 200])
    event.text = "FUENTES"
    body, next_context, revision, _ = pilot._answer(event, context)
    assert "Escribí MENÚ para elegir" in body and revision is None
    assert "PRIVATE OVERSIZED ENTRY" not in body and presentation.SOURCE_SCOPE not in next_context


def test_list_titles_preserve_codes_whole_words_and_complete_text_alternative(environment):
    revision = environment.state["revision"]
    labels = ["Certificado de discapacidad y vigencia", "Certificado de discapacidad y renovación",
              "👩🏽‍🦽" * 8 + " orientación", "A\u0301" * 40 + " documento"]
    buttons = tuple({"action_id": "knowledge:" + revision[:16] + ":topic" + str(index),
        "texto": label, "reply_code": str(index)} for index, label in enumerate(labels, 1))
    body = "\n".join(str(index) + ". " + label for index, label in enumerate(labels, 1))
    result = pilot._reply_payload(CONTACT, body, buttons, revision)
    rows = result["interactive"]["action"]["sections"][0]["rows"]
    assert sent_body(result) == body and len({row["title"] for row in rows}) == 4
    for index, row in enumerate(rows, 1):
        assert row["id"] == buttons[index - 1]["action_id"] and row["title"].startswith(str(index) + ". ")
        assert len(row["title"]) <= 24 and len(row["description"]) <= 72
        assert row["title"].endswith("…")
    assert rows[0]["title"] == "1. Certificado de…" and rows[0]["description"] == labels[0]
    assert rows[2]["title"] == "3. …" and rows[3]["title"] == "4. …"
    unnumbered = tuple({key: value for key, value in button.items() if key != "reply_code"} for button in buttons[:2])
    fallback = pilot._reply_payload(CONTACT, body, unnumbered, revision)
    assert fallback["type"] == "text" and fallback["text"]["body"] == body


def test_default_disabled_and_challenge_is_strict(environment):
    env = environment
    env.app.config["META_TDF_SANDBOX_ENABLED"] = False
    assert env.client.get(URL).status_code == 404
    assert env.client.post(URL, json={}).status_code == 404
    env.app.config["META_TDF_SANDBOX_ENABLED"] = True
    params = {"hub.mode": "subscribe", "hub.verify_token": env.app.config["META_TDF_SANDBOX_VERIFY_TOKEN"], "hub.challenge": "123456"}
    reply = env.client.get(URL, query_string=params)
    assert reply.status_code == 200 and reply.data == b"123456"
    assert "no-store" in reply.headers["Cache-Control"]
    assert env.client.get(URL, query_string=[*params.items(), ("hub.challenge", "duplicate")]).status_code == 400
    assert db.session.query(WebhookDelivery).count() == 0


def challenge_params(environment):
    return {"hub.mode": "subscribe", "hub.verify_token": environment.app.config["META_TDF_SANDBOX_VERIFY_TOKEN"],
            "hub.challenge": "123456"}


def test_challenge_get_allows_only_bounded_inert_extras_and_logs_no_free_input(environment,caplog):
    params = challenge_params(environment)
    extras = [("inert", "https://example.invalid/?hub.verify_token=not-used"),
              ("inert", "duplicate-extra-is-inert"), ("a-private-name-not-to-log", "a-private-value-not-to-log")]
    with caplog.at_level("INFO"):
        response = environment.client.get(URL,query_string=[*params.items(),*extras])
    assert response.status_code == 200 and response.data == b"123456"
    assert response.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert "no-store" in response.headers["Cache-Control"]
    assert "parameter_count=6" in caplog.text and "extra_count=3" in caplog.text
    assert "hub.verify_token" in caplog.text and params["hub.verify_token"] not in caplog.text
    for name,value in extras: assert name not in caplog.text and value not in caplog.text
    assert db.session.query(WebhookDelivery).count() == 0


@pytest.mark.parametrize("required",["hub.mode","hub.verify_token","hub.challenge"])
def test_challenge_get_required_fields_cannot_be_missing_or_duplicated_with_extras(environment,required):
    params=challenge_params(environment)
    for query in [[(k,v) for k,v in params.items() if k != required],
                  [*params.items(),(required,params[required])]]:
        reply=environment.client.get(URL,query_string=[*query,("inert","ignored")])
        assert reply.status_code == 400 and reply.json["reason_code"] == "tdf_meta_challenge_invalid"


def test_challenge_get_query_count_key_and_raw_size_limits_are_exact(environment):
    from routes.tdf_meta_sandbox import MAX_CHALLENGE_QUERY_BYTES
    params=list(challenge_params(environment).items())
    assert environment.client.get(URL,query_string=[*params,*[("extra","x")]*13]).status_code == 200
    assert environment.client.get(URL,query_string=[*params,*[("extra","x")]*14]).status_code == 400
    assert environment.client.get(URL,query_string=[*params,("k"*128,"x")]).status_code == 200
    assert environment.client.get(URL,query_string=[*params,("k"*129,"x")]).status_code == 400
    assert environment.client.get(URL,query_string=[*params,("","x")]).status_code == 400
    from urllib.parse import urlencode
    prefix=urlencode(params)+"&extra="
    exact=prefix+"x"*(MAX_CHALLENGE_QUERY_BYTES-len(prefix))
    assert environment.client.get(URL+"?"+exact).status_code == 200
    assert environment.client.get(URL+"?"+exact+"x").status_code == 400


@pytest.mark.parametrize("change",[{"hub.mode":"other"},{"hub.verify_token":"wrong-token"},
                                 {"hub.challenge":"non-numeric"},{"hub.challenge":"1"*257},
                                 {"hub.challenge":"١٢٣"}])
def test_challenge_get_extras_cannot_replace_existing_authentication(environment,change):
    query={**challenge_params(environment),**change,"inert":"subscribe"}
    response=environment.client.get(URL,query_string=query)
    assert response.status_code == 403 and response.json["reason_code"] == "tdf_meta_authentication_or_binding_denied"


def test_challenge_get_compatibility_does_not_allow_post_query_or_skip_signature(environment,monkeypatch):
    calls=[]
    monkeypatch.setattr(pilot,"process",lambda *args:calls.append(args))
    raw,signature=encoded(document())
    response=environment.client.post(URL,query_string={"inert":"ignored"},data=raw,
        content_type="application/json",headers={"X-Hub-Signature-256":signature})
    assert response.status_code == 400 and response.json["reason_code"] == "tdf_meta_json_required"
    assert calls==[] and db.session.query(WebhookDelivery).count() == 0


def test_bad_signature_is_before_graph_and_writes(environment, monkeypatch):
    monkeypatch.setattr(pilot.GraphAuthority, "__call__", lambda *args: pytest.fail("Signature must come first"))
    raw, signature = encoded(document())
    response = environment.client.post(URL, data=raw, content_type="application/json",
                                       headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert response.status_code == 403
    assert db.session.query(WebhookDelivery).count() == 0
    assert TOKEN not in response.data.decode() and SECRET not in response.data.decode()


def test_http_callback_actual_binding_knowledge_and_receipt_path(environment, monkeypatch):
    monkeypatch.setattr(pilot.time, "time", lambda: NOW)
    calls = []
    def graph(method, url, **kwargs):
        calls.append((method, url))
        if url.endswith("/debug_token"):
            body = {"data": {"is_valid": True, "app_id": pilot.TEST_APP, "expires_at": NOW + 300,
                    "scopes": ["whatsapp_business_management", "whatsapp_business_messaging"]}}
        elif url.endswith("/phone_numbers"):
            body = {"data": [{"id": pilot.TEST_PHONE}]}
        elif url.endswith("/subscribed_apps"):
            body = {"data": [{"whatsapp_business_api_data": {"id": pilot.TEST_APP}}]}
        elif kwargs.get("json", {}).get("status") == "read":
            # «Visto» and «escribiendo…» go first, before any answer is prepared or recorded.
            assert method == "POST" and url.endswith("/messages")
            assert kwargs["json"] == {"messaging_product": "whatsapp", "status": "read",
                "message_id": "wamid.inbound1", "typing_indicator": {"type": "text"}}
            assert kwargs["timeout"] == (1.5, 2.5) and db.session.query(MessagingEventLedger).count() == 0
            return SimpleNamespace(status_code=200, content=b'{"success":true}')
        else:
            assert method == "POST" and url.endswith("/messages")
            assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
            return accepted_post()
        return SimpleNamespace(status_code=200, content=json.dumps(body).encode())
    monkeypatch.setattr(pilot, "_graph_request", graph)
    # GraphAuthority's injectable adapter defaults to the function captured at
    # definition; wire this offline fake at the constructor boundary too.
    original = pilot.GraphAuthority
    monkeypatch.setattr(pilot, "GraphAuthority", lambda cfg, now: original(cfg, now, request_adapter=graph))
    raw, signature = encoded(document())
    response = environment.client.post(URL, data=raw, content_type="application/json",
                                       headers={"X-Hub-Signature-256": signature})
    assert response.status_code == 200 and response.json["accepted"] == 1
    assert response.json["delivery_verified"] is False
    assert [method for method, _ in calls] == ["GET", "GET", "GET", "POST", "POST"]
    replay = environment.client.post(URL, data=raw, content_type="application/json",
                                     headers={"X-Hub-Signature-256": signature})
    assert replay.status_code == 200 and replay.json["replayed"] == 1
    # A repeated delivery neither answers nor shows the sign again.
    assert len([method for method, _ in calls if method == "POST"]) == 2


def test_revocation_after_answer_blocks_post_with_durable_non_retryable_receipt(environment, monkeypatch):
    original = pilot._answer
    def revoke(event, context):
        result = original(event, context)
        environment.connection.status = "disconnected"
        db.session.commit()
        return result
    monkeypatch.setattr(pilot, "_answer", revoke)
    assert process(document(), post=lambda *a, **k: pytest.fail("Revoked sender must block"))["accepted"] == 0
    assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
    assert db.session.query(WebhookDelivery).one().last_error == "tdf_sandbox_processing_uncertain"


def test_disabling_pilot_after_answer_prevents_send(environment, monkeypatch):
    original = pilot._answer
    def disable(event, context):
        result = original(event, context)
        environment.app.config["META_TDF_SANDBOX_ENABLED"] = False
        return result
    monkeypatch.setattr(pilot, "_answer", disable)
    assert process(document(), post=lambda *a, **k: pytest.fail("Disabled pilot must block"))["accepted"] == 0
    assert db.session.query(WebhookDelivery).count() == 1


@pytest.mark.parametrize("change", ["retire", "replace"])
def test_knowledge_retirement_or_replacement_before_post_blocks_and_cannot_replay(environment, monkeypatch, change):
    original = pilot._answer
    def withdraw(event, context):
        result = original(event, context)
        row = db.session.query(TenantConfig).filter_by(tenant_id=46, key="institutional_assistant", channel="knowledge").one()
        state = deepcopy(row.json_value)
        state["generation"] += 1
        if change == "retire": state["visibility"] = "private"
        state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
        row.json_value = state; db.session.commit()
        return result
    monkeypatch.setattr(pilot, "_answer", withdraw)
    assert process(document(), post=lambda *a, **k: pytest.fail("Withdrawn content must never send"))["accepted"] == 0
    assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
    assert process(document(), post=lambda *a, **k: pytest.fail("No replay of withdrawn answer"))["replayed"] == 1


@pytest.mark.parametrize("change", ["production", "foreign_tenant", "duplicate_phone", "wrong_waba", "missing_vault", "expired"])
def test_exact_persisted_sandbox_binding_fail_closed(environment, change):
    env = environment
    if change == "production": env.connection.environment = "production"
    if change == "foreign_tenant": env.sender.tenant_id = 47
    if change == "wrong_waba": env.sender.waba_id = "999999"
    if change == "missing_vault": env.connection.credentials_ref = "env:META_ACCESS_TOKEN"
    if change == "expired":
        env.connection.config = {vault.PRIVATE_CONFIG_KEY: vault.seal_token(connection=env.connection, tenant_id=46,
            access_token=TOKEN, revision=1, expires_at=NOW, now=NOW - 1, app_config=env.app.config)}
    if change == "duplicate_phone":
        db.session.add(ProviderSender(tenant_id=46, provider_connection_id=env.connection.id, channel="whatsapp",
            phone_number_id=pilot.TEST_PHONE, waba_id=pilot.TEST_WABA, status="ONLINE"))
    db.session.commit()
    with pytest.raises((cloud.MetaContractError, pilot.PilotError, vault.ProviderCredentialError)):
        process(document(), post=lambda *args, **kwargs: pytest.fail("No send"))
    assert db.session.query(WebhookDelivery).count() == 0


def test_unknown_contact_or_other_number_has_no_effect(environment):
    with pytest.raises(pilot.PilotError, match="recipient_not_allowed"):
        process(document(contact="5491199999999"), post=lambda *a, **k: pytest.fail("No send"))
    foreign = document(); foreign["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "660753250460901"
    with pytest.raises(cloud.MetaContractError):
        process(foreign, post=lambda *a, **k: pytest.fail("JUNI never used"))
    assert db.session.query(WebhookDelivery).count() == 0


def test_real_knowledge_menu_replay_and_numeric_choice(environment, monkeypatch):
    # Exact-node/numeric navigation must not invoke an LLM selection.
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *args, **kwargs: pytest.fail("No LLM"))
    sent = []
    def post(url, **kwargs):
        sent.append((url, deepcopy(kwargs["json"])))
        return accepted_post()
    first = process(document(), post=post)
    assert first["accepted"] == 1 and first["delivery_verified"] is False
    assert len(sent) == 1 and sent[0][0] == "https://graph.facebook.com/v25.0/" + pilot.TEST_PHONE + "/messages"
    assert "1. " in sent_body(sent[0][1]) and "MENÚ" in sent_body(sent[0][1])
    assert sent[0][1]["type"] == "interactive"
    assert sent[0][1]["interactive"]["type"] == "button"
    row = sent[0][1]["interactive"]["action"]["buttons"][0]["reply"]
    assert row["id"] == "knowledge:" + environment.state["revision"][:16] + ":requirements"
    assert row["title"].startswith("1. ") and len(row["title"]) <= 20
    assert process(document(), post=post)["replayed"] == 1 and len(sent) == 1
    choice = document(mid="wamid.inbound2", content={"type": "text", "text": {"body": "1"}})
    assert process(choice, post=post)["accepted"] == 1
    assert "Respuesta institucional de prueba" in sent_body(sent[-1][1])
    assert db.session.query(WebhookDelivery).count() == 2
    assert db.session.query(MessagingEventLedger).count() == 2
    serialized = json.dumps([row.metadata_json for row in db.session.query(MessagingEventLedger)])
    assert CONTACT not in serialized and SECRET not in serialized and TOKEN not in serialized


def test_same_message_id_changed_content_conflicts_without_second_post(environment):
    process(document())
    changed = document(content={"type": "text", "text": {"body": "texto cambiado"}})
    with pytest.raises(pilot.PilotError, match="event_conflict"):
        process(changed, post=lambda *a, **k: pytest.fail("No second POST"))


def test_interactive_and_location_are_normalized_without_operational_mutation(environment):
    sent = []
    def post(url, **kwargs):
        sent.append(sent_body(kwargs["json"])); return accepted_post()
    action = "knowledge:" + environment.state["revision"][:16] + ":requirements"
    process(document(content={"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": action}}}), post=post)
    assert "Respuesta institucional de prueba" in sent[-1]
    process(document(mid="wamid.location", content={"type": "location", "location": {"latitude": -54.8, "longitude": -68.3}}), post=post)
    assert "Ushuaia, Río Grande o Tolhuin" in sent[-1]
    receipts = [(row.payload_digest, row.last_error) for row in db.session.query(WebhookDelivery)]
    assert "-54.8" not in str(receipts)
    assert all(row.payload is None for row in db.session.query(MessagingEventLedger))
    process(document(mid="wamid.foreignaction", content={"type": "interactive",
        "interactive": {"type": "button_reply", "button_reply": {"id": "crear_reclamo"}}}), post=post)
    assert "no está en este menú" in sent[-1]


@pytest.mark.parametrize("latitude,longitude", [(91, 0), (0, 181), (True, 0), ("0", 0), (float("nan"), 0)])
def test_invalid_location_is_before_receipt(environment, latitude, longitude):
    with pytest.raises(cloud.MetaContractError):
        process(document(content={"type": "location", "location": {"latitude": latitude, "longitude": longitude}}))
    assert db.session.query(WebhookDelivery).count() == 0


def test_audio_transcription_failure_preserves_text_and_person_help(environment, monkeypatch):
    def unavailable(*args, **kwargs):
        raise pilot.TdfAudioError("tdf_audio_unavailable")
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", unavailable)
    bodies = []
    def post(url, **kwargs):
        bodies.append(sent_body(kwargs["json"])); return accepted_post()
    process(document(content={"type": "audio", "audio": {"id": "555555", "mime_type": "audio/ogg"}}), post=post)
    assert "No pude leer esta nota de voz" in bodies[0]
    assert "persona" in bodies[0]


def test_audio_uses_published_menu_context_and_never_persists_transcript(environment, monkeypatch):
    # The first real knowledge reply advertises canonical code 1. A voice note
    # containing that code must resolve through the same persisted menu context.
    process(document())
    bodies, calls = [], []
    def transcribe(event, **kwargs):
        calls.append(event.media_id)
        assert event.media_id == "555555" and event.media_mime_type == "audio/ogg"
        return "1"
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", transcribe)
    def post(url, **kwargs):
        bodies.append(sent_body(kwargs["json"])); return accepted_post()
    doc = document(mid="wamid.voice1", content={"type": "audio", "audio": {
        "id": "555555", "mime_type": "audio/ogg"}})
    assert process(doc, post=post)["accepted"] == 1
    assert "Respuesta institucional de prueba" in bodies[0]
    assert "9." in bodies[0] and "PRIVATE" not in bodies[0]
    assert process(doc, post=post)["replayed"] == 1 and calls == ["555555"] and len(bodies) == 1
    for row in db.session.query(MessagingEventLedger):
        assert row.payload is None and set(row.metadata_json) == {"contract", "knowledge_context"}
        assert "555555" not in json.dumps(row.metadata_json)
    assert all("555555" not in row.payload_digest for row in db.session.query(WebhookDelivery))
    changed = deepcopy(doc); changed["entry"][0]["changes"][0]["value"]["messages"][0]["audio"]["id"] = "666666"
    with pytest.raises(pilot.PilotError, match="event_conflict"):
        process(changed, post=post)
    assert calls == ["555555"] and len(bodies) == 1


def test_audio_revision_retired_during_transcription_cannot_send(environment, monkeypatch):
    process(document())
    def transcribe(event, **kwargs):
        record = db.session.query(TenantConfig).filter_by(tenant_id=46, key="institutional_assistant").one()
        state = deepcopy(record.json_value); state["visibility"] = "private"
        state["generation"] += 1
        state["revision"] = digest({key: state[key] for key in ("bundle_hash", "generation", "visibility")})
        record.json_value = state
        db.session.commit()
        return "1"
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", transcribe)
    before = db.session.query(MessagingEventLedger).count()
    result = process(document(mid="wamid.retiredvoice", content={"type": "audio", "audio": {
        "id": "555555", "mime_type": "audio/ogg"}}), post=lambda *a, **k: pytest.fail("retired content must not send"))
    assert result["accepted"] == 0 and db.session.query(MessagingEventLedger).count() == before


def test_audio_allowlist_window_signature_and_batch_dedupe_precede_transcription(environment, monkeypatch):
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", lambda *a, **k: pytest.fail("STT must not start"))
    content = {"type": "audio", "audio": {"id": "555555", "mime_type": "audio/ogg"}}
    with pytest.raises(pilot.PilotError, match="recipient_not_allowed"):
        process(document(contact="5491112345688", content=content))
    raw, signature = encoded(document(content=content))
    with pytest.raises(cloud.MetaContractError, match="signature_invalid"):
        pilot.process(raw, "sha256=" + "0" * 64, now=NOW, authority=authority)
    assert process(document(content=content, timestamp=NOW - 86400))["accepted"] == 0
    doc = document(mid="wamid.batchvoice", content=content)
    message = deepcopy(doc["entry"][0]["changes"][0]["value"]["messages"][0]); message["audio"]["id"] = "666666"
    doc["entry"][0]["changes"][0]["value"]["messages"].append(message)
    with pytest.raises(cloud.MetaContractError, match="duplicate_conflict"):
        process(doc)


def test_knowledge_list_preserves_complete_text_and_falls_back_without_hiding_choices(environment):
    revision = environment.state["revision"]
    buttons = tuple({"action_id": "knowledge:" + revision[:16] + ":topic" + str(i),
        "texto": "Tema " + str(i), "reply_code": str(i)} for i in range(1, 11))
    result = pilot._reply_payload(CONTACT, "Menú. Respondé un número o abrí la lista.", buttons, revision)
    assert result["type"] == "interactive"
    rows = result["interactive"]["action"]["sections"][0]["rows"]
    assert len(rows) == 10 and rows[-1]["id"] == buttons[-1]["action_id"]
    for body, choices in [("x" * 1025, buttons), ("Menú", buttons + (buttons[0],))]:
        fallback = pilot._reply_payload(CONTACT, body, choices, revision)
        assert fallback["type"] == "text" and fallback["text"]["body"] == body
    foreign = ({"action_id": "crear_reclamo", "texto": "Reclamo", "reply_code": "1"},)
    assert pilot._reply_payload(CONTACT, "Menú", foreign, revision)["type"] == "text"


@pytest.mark.parametrize("change", ["too_many", "duplicate_id", "long_title", "long_description", "foreign_key", "control_id"])
def test_cloud_list_contract_rejects_invalid_rows(change):
    rows = [{"id": "knowledge:synthetic:start", "title": "1. Tema"}]
    if change == "too_many": rows = [{"id": str(i), "title": "Tema"} for i in range(11)]
    elif change == "duplicate_id": rows.append(deepcopy(rows[0]))
    elif change == "long_title": rows[0]["title"] = "x" * 25
    elif change == "long_description": rows[0]["description"] = "x" * 73
    elif change == "foreign_key": rows[0]["url"] = "https://untrusted.invalid"
    elif change == "control_id": rows[0]["id"] = "knowledge:\nstart"
    with pytest.raises(cloud.MetaContractError, match="list_payload_invalid"):
        cloud.list_payload(recipient=CONTACT, body="Menú", rows=tuple(rows))


def test_timeout_is_durable_uncertain_and_never_retried(environment):
    calls = []
    def post(*args, **kwargs):
        assert db.session.query(MessagingEventLedger).one().external_status == "send_uncertain"
        calls.append(1); raise TimeoutError("must never expose synthetic token " + TOKEN)
    assert process(document(), post=post)["accepted"] == 0
    assert db.session.query(MessagingEventLedger).one().external_status == "uncertain"
    assert process(document(), post=post)["replayed"] == 1 and len(calls) == 1
    assert TOKEN not in str(db.session.query(WebhookDelivery).one().last_error)


def test_signed_delivery_reconciliation_is_contact_and_sender_bound_and_monotonic(environment):
    process(document())
    environment.app.config["META_TDF_SANDBOX_RECIPIENTS"].append("5491112345679")
    def status(state, contact=CONTACT):
        doc = document(); value = doc["entry"][0]["changes"][0]["value"]
        value.pop("messages"); value["statuses"] = [{"id": "wamid.reply1", "timestamp": str(NOW), "recipient_id": contact, "status": state}]
        return doc
    assert process(status("sent", "5491112345679"))["statuses"] == 1
    assert db.session.query(MessagingEventLedger).one().external_status == "accepted"
    process(status("delivered"))
    assert db.session.query(MessagingEventLedger).one().external_status == "delivered"
    process(status("read")); process(status("failed"))
    assert db.session.query(MessagingEventLedger).one().external_status == "read"


def test_writer_fence_and_out_of_window_do_not_send(environment):
    environment.app.config["CUTOVER_WRITER_FENCE_ENABLED"] = True
    with pytest.raises(pilot.PilotError, match="writer_fenced"):
        process(document())
    assert db.session.query(WebhookDelivery).count() == 0
    environment.app.config["CUTOVER_WRITER_FENCE_ENABLED"] = False
    assert process(document(timestamp=NOW - 86400), post=lambda *a, **k: pytest.fail("Window expired"))["accepted"] == 0
    assert db.session.query(MessagingEventLedger).count() == 0


def test_graph_authority_requires_exact_app_scope_phone_and_subscription(environment):
    cfg = pilot.settings(environment.app.config)
    sender = cloud.MetaSenderSnapshot(46, 1, 1, pilot.TEST_APP, pilot.TEST_WABA, pilot.TEST_PHONE, "sandbox")
    credential = vault.MetaCredential(1, NOW + 3600, TOKEN)
    bodies = [
        {"data": {"is_valid": True, "app_id": pilot.TEST_APP, "expires_at": NOW + 300,
                  "scopes": ["whatsapp_business_messaging", "whatsapp_business_management"]}},
        {"data": [{"id": pilot.TEST_PHONE}]},
        {"data": [{"whatsapp_business_api_data": {"id": pilot.TEST_APP}}]},
    ]
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs)); body = bodies[len(calls) - 1]
        return SimpleNamespace(status_code=200, content=json.dumps(body).encode())
    verifier = pilot.GraphAuthority(cfg, NOW, request_adapter=request)
    result = verifier(sender, credential)
    assert result.messaging_permitted and result.webhook_subscribed and len(calls) == 3
    assert all(call[1].startswith("https://graph.facebook.com/v25.0/") for call in calls)
    assert all(call[2]["verify"] is True and call[2]["allow_redirects"] is False for call in calls)
    assert verifier(sender, credential) is result and len(calls) == 3
    bodies[0]["data"]["app_id"] = "999999"
    with pytest.raises(pilot.PilotError, match="token_authority_invalid"):
        pilot.GraphAuthority(cfg, NOW, request_adapter=lambda *a, **k: SimpleNamespace(status_code=200, content=json.dumps(bodies[0]).encode()))(sender, credential)


def test_runtime_transport_uses_tls_without_url_debug_logging_or_redirects(monkeypatch, capsys):
    calls, connections = [], []
    class Connection:
        def __init__(self, host, *, timeout, context):
            import ssl
            assert host == "graph.facebook.com" and timeout == 3.0
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            self.sock = SimpleNamespace(settimeout=lambda value: None)
            self.closed = False; connections.append(self)
        def set_debuglevel(self, value): assert value == 0
        def connect(self): pass
        def request(self, method, path, **kwargs): calls.append((method, path))
        def getresponse(self):
            chunks = iter([b'{"data":{}}', b''])
            return SimpleNamespace(status=302, read1=lambda size: next(chunks))
        def close(self): self.closed = True
    monkeypatch.setattr(pilot.http.client, "HTTPSConnection", Connection)
    response = pilot._graph_request("GET", "https://graph.facebook.com/v25.0/debug_token",
        params={"input_token": TOKEN}, headers={"Authorization": "Bearer synthetic"},
        allow_redirects=False, verify=True)
    assert response.status_code == 302 and len(calls) == 1 and connections[0].closed
    assert "input_token=" in calls[0][1]
    output = capsys.readouterr(); assert TOKEN not in output.out + output.err
    with pytest.raises(pilot.PilotError, match="authority_unavailable"):
        pilot._json_response(response)
    with pytest.raises(pilot.PilotError, match="transport_invalid"):
        pilot._graph_request("GET", "https://untrusted.invalid/v25.0/debug_token",
                             allow_redirects=False, verify=True)
    assert len(connections) == 1


def test_runtime_transport_limits_stream_and_closes_on_failure(monkeypatch):
    connections = []
    class Connection:
        def __init__(self, *args, **kwargs):
            self.sock = SimpleNamespace(settimeout=lambda value: None)
            self.closed = False; connections.append(self)
        def set_debuglevel(self, value): assert value == 0
        def connect(self): pass
        def request(self, *args, **kwargs): pass
        def getresponse(self):
            return SimpleNamespace(status=200, read1=lambda size: b'x' * size)
        def close(self): self.closed = True
    monkeypatch.setattr(pilot.http.client, "HTTPSConnection", Connection)
    with pytest.raises(pilot.PilotError, match="response_too_large"):
        pilot._graph_request("GET", "https://graph.facebook.com/v25.0/debug_token",
                             allow_redirects=False, verify=True)
    assert len(connections) == 1 and connections[0].closed


# --- Avisos de cuenta y plantillas: se aceptan sin procesar -------------------

ACCOUNT_FIELDS = ("message_template_status_update", "message_template_quality_update",
                  "message_template_components_update", "template_category_update",
                  "account_update", "account_review_update", "account_alerts")
PRIVATE_TEMPLATE, FOREIGN_WABA = "plantilla_privada_sintetica", "990000000000001"


def account_document(*fields, waba=FOREIGN_WABA):
    return {"object": "whatsapp_business_account", "entry": [{"id": waba, "changes": [
        {"field": field, "value": {"event": "REJECTED", "message_template_name": PRIVATE_TEMPLATE}}
        for field in fields]}]}


def _row_counts():
    return (db.session.query(WebhookDelivery).count(), db.session.query(MessagingEventLedger).count())


def _post_signed(environment, doc, signature=None):
    raw, good = encoded(doc)
    return environment.client.post(URL, data=raw, content_type="application/json",
                                   headers={"X-Hub-Signature-256": signature or good})


@pytest.mark.parametrize("field", ACCOUNT_FIELDS)
def test_account_and_template_notifications_are_acknowledged_with_no_effects(environment, monkeypatch, caplog, field):
    monkeypatch.setattr(pilot.GraphAuthority, "__call__", lambda *args: pytest.fail("Graph must not be consulted"))
    monkeypatch.setattr(pilot, "binding_loader", lambda *args: pytest.fail("No binding may be resolved"))
    before = _row_counts()
    with caplog.at_level("INFO"):
        response = _post_signed(environment, account_document(field))

    assert response.status_code == 200 and response.json == {"result": "acknowledged_unprocessed"}
    assert _row_counts() == before == (0, 0)
    assert "acknowledged unprocessed events=1 fields=" + field in caplog.text
    for private in (PRIVATE_TEMPLATE, FOREIGN_WABA, SECRET, TOKEN, "REJECTED"):
        assert private not in caplog.text and private not in response.data.decode()


def test_account_notification_with_bad_signature_is_denied_like_any_other(environment, monkeypatch, caplog):
    monkeypatch.setattr(pilot.GraphAuthority, "__call__", lambda *args: pytest.fail("Signature must come first"))
    response = _post_signed(environment, account_document("account_update"), signature="sha256=" + "0" * 64)

    assert response.status_code == 403
    assert _row_counts() == (0, 0)
    assert "acknowledged" not in caplog.text
    assert "Meta TDF incoming POST rejected reason=meta_webhook_signature_invalid" in caplog.text


@pytest.mark.parametrize("fields", [("security",), ("phone_number_quality_update",), ("account_update", "messages")])
def test_unknown_fields_and_mixed_batches_keep_being_rejected(environment, monkeypatch, fields):
    # Decisión explícita: un lote mixto NO se divide. Aceptar una parte cambiaría
    # la semántica de entrega; se rechaza entero, igual que antes de este cambio.
    monkeypatch.setattr(pilot.GraphAuthority, "__call__", lambda *args: pytest.fail("Graph must not be consulted"))
    response = _post_signed(environment, account_document(*fields))

    assert response.status_code == 403
    assert response.json["reason_code"] == "tdf_meta_authentication_or_binding_denied"
    assert _row_counts() == (0, 0)


def test_messages_from_another_number_never_enter_the_pilot(environment, monkeypatch):
    """Another number of the same app is handed to the production callback, never to TDF."""
    monkeypatch.setattr(pilot.GraphAuthority, "__call__", lambda *args: pytest.fail("Graph must not be consulted"))
    foreign = document()
    foreign["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "990000000000002"
    response = _post_signed(environment, foreign)

    # Production callback is not configured in this environment: unavailable, nothing staged by the pilot.
    assert response.status_code == 404 and response.json["reason_code"] == "meta_callback_unavailable"
    assert _row_counts() == (0, 0)


def test_account_notifications_respect_the_writer_fence_and_the_disabled_pilot(environment):
    environment.app.config["CUTOVER_WRITER_FENCE_ENABLED"] = True
    fenced = _post_signed(environment, account_document("account_update"))
    assert fenced.status_code == 503 and fenced.json["reason_code"] == "tdf_sandbox_writer_fenced"

    environment.app.config.update(CUTOVER_WRITER_FENCE_ENABLED=False, META_TDF_SANDBOX_ENABLED=False)
    disabled = _post_signed(environment, account_document("account_update"))
    assert disabled.status_code == 404


def test_topic_continuity_uncovered_question_and_typed_menu_return_e2e(environment, monkeypatch):
    revision = environment.state["revision"]
    sent = []

    def post(url, **kwargs):
        sent.append(deepcopy(kwargs["json"]))
        return accepted_post(url, **kwargs)

    def send_text(mid, text):
        doc = document(mid=mid, content={"type": "text", "text": {"body": text}})
        assert process(doc, post=post)["accepted"] == 1
        ledger = db.session.query(MessagingEventLedger).order_by(MessagingEventLedger.id.desc()).first()
        return sent_body(sent[-1]), ledger

    def forbid_selector(*args, **kwargs):
        pytest.fail("Explicit menu and numeric navigation must not call the selector")

    # 1. "menu" y después elegir un tema con su código numérico.
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", forbid_selector)
    menu_body, menu_ledger = send_text("wamid.e2emenu", "menu")
    assert "Elegí una consulta." in menu_body and "1. Requisitos" in menu_body
    assert menu_ledger.metadata_json["knowledge_context"]["institutional_knowledge"] == {
        "revision": revision,
        "node_id": "start",
        "reply_node_id": "start",
        "reply_choices": {"1": "requirements"},
    }

    topic_body, topic_ledger = send_text("wamid.e2etopic", "1")
    assert "Respuesta institucional de prueba." in topic_body and "9. Volver" in topic_body
    expected_topic_context = {
        "revision": revision,
        "node_id": "requirements",
        "reply_node_id": "requirements",
        "reply_choices": {"9": "start"},
        # The menu shown just before stays readable by number (UX review, 16/12).
        "reply_previous": {"1": "requirements"},
        "reply_previous_node_id": "start",
    }
    assert topic_ledger.metadata_json["knowledge_context"]["institutional_knowledge"] == expected_topic_context

    # 2. Pregunta libre dentro del tema con el selector simulado devolviendo {"node_ids": []}.
    selector_requests = []

    def empty_selector(instructions, request):
        selector_requests.append(json.loads(request))
        return {"node_ids": []}

    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", empty_selector)
    question_text = "¿Atienden los sábados en Ushuaia?"
    uncovered_body, uncovered_ledger = send_text("wamid.e2euncovered1", question_text)
    assert len(selector_requests) == 1
    assert selector_requests[0]["current_node"] == "requirements"
    assert selector_requests[0]["current_topic"] == {"id": "requirements", "title": "Requisitos"}
    assert "Seguís en «Requisitos»" in uncovered_body
    assert "9. Volver" in uncovered_body
    assert uncovered_body.count("Escribí MENÚ") == 1
    assert len(re.findall(r"escrib[íi]\s+«?men[úu]»?", uncovered_body, flags=re.IGNORECASE)) == 1
    uncovered_context = uncovered_ledger.metadata_json["knowledge_context"]
    assert uncovered_context["institutional_knowledge"] == expected_topic_context
    serialized_context = json.dumps(uncovered_context, ensure_ascii=False)
    assert question_text not in serialized_context
    assert "sábados" not in serialized_context and "Ushuaia" not in serialized_context

    # 3. "volver al menu inicial" escrito vuelve al menú de inicio sin llamar al selector.
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", forbid_selector)
    returned_body, returned_ledger = send_text("wamid.e2etypedreturn", "volver al menu inicial")
    assert "Elegí una consulta." in returned_body and "1. Requisitos" in returned_body
    assert returned_ledger.metadata_json["knowledge_context"]["institutional_knowledge"] == {
        "revision": revision,
        "node_id": "start",
        "reply_node_id": "start",
        "reply_choices": {"1": "requirements"},
        "reply_previous": {"9": "start"},
        "reply_previous_node_id": "requirements",
    }

    # 4. Un código numérico mostrado en el paso 2 sigue funcionando.
    send_text("wamid.e2etopicagain", "1")
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", empty_selector)
    uncovered_body_2, uncovered_ledger_2 = send_text("wamid.e2euncovered2", "¿Y en Tolhuin?")
    assert "Seguís en «Requisitos»" in uncovered_body_2 and "9. Volver" in uncovered_body_2
    assert uncovered_ledger_2.metadata_json["knowledge_context"]["institutional_knowledge"] == expected_topic_context
    assert "Tolhuin" not in json.dumps(uncovered_ledger_2.metadata_json["knowledge_context"], ensure_ascii=False)

    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", forbid_selector)
    numeric_back_body, numeric_back_ledger = send_text("wamid.e2enumericafteruncovered", "9")
    assert "Elegí una consulta." in numeric_back_body and "1. Requisitos" in numeric_back_body
    assert numeric_back_ledger.metadata_json["knowledge_context"]["institutional_knowledge"] == {
        "revision": revision,
        "node_id": "start",
        "reply_node_id": "start",
        "reply_choices": {"1": "requirements"},
        "reply_previous": {"9": "start"},
        "reply_previous_node_id": "requirements",
    }


def test_uncovered_topic_keeps_its_sources_and_natural_source_requests_use_the_pilot_catalogue(environment, monkeypatch):
    # Second review (#2854): FUENTES still lists the topic's public references
    # after an uncovered question in that topic, and natural-language source
    # requests never use the general catalogue in this channel.
    publish_presentation_fixture(environment, public_presentation_fixture())
    sent = []

    def post(url, **kw):
        # Published documents travel as a second message with their own test.
        if kw["json"]["type"] != "document":
            sent.append(deepcopy(kw["json"]))
        return accepted_post()

    def send(mid, text):
        assert process(document(mid=mid, content={"type": "text", "text": {"body": text}}), post=post)["accepted"] == 1
        return sent_body(sent[-1])

    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", lambda *a: {"node_ids": []})
    send("wamid.srcmenu", "menu")
    assert "Respuesta institucional de prueba" in send("wamid.srctopic", "1")
    assert "Seguís en «Requisitos»" in send("wamid.srcuncovered", "¿Y si soy de Ushuaia?")
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado",
                        lambda *a: pytest.fail("Source requests must not call the selector"))
    for index, request in enumerate(("FUENTES", "Ver las fuentes.", "¿Dónde puedo ver los documentos que respaldan esta información?")):
        body = send("wamid.srcrequest" + str(index), request)
        assert "Documento de prueba" in body and "páginas 2" in body, request
        assert "https://example.org/public-document.pdf" in body
        for private in ("INTERNAL PROVENANCE", "INTERNAL REVISION", "drive.google.com", "documento de uso interno"):
            assert private not in body


def test_operational_command_in_the_pilot_answers_without_failing_the_delivery(environment, monkeypatch):
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado",
                        lambda *a: pytest.fail("An operational command must not call the selector"))
    sent = []

    def post(url, **kw):
        # Published documents travel as a second message with their own test.
        if kw["json"]["type"] != "document":
            sent.append(deepcopy(kw["json"]))
        return accepted_post()

    result = process(document(mid="wamid.claim", content={"type": "text", "text": {"body": "iniciar un reclamo"}}), post=post)
    assert result["accepted"] == 1
    assert "no está en este menú" in sent_body(sent[-1])
    assert "Escribí MENÚ" in sent_body(sent[-1])


def test_location_pin_chooses_the_conversation_city_without_keeping_coordinates(environment, monkeypatch):
    bundle = {"localities": [{"label": "Norte", "target": "a", "lat": -53.7877, "lng": -67.7095},
                             {"label": "Sur", "target": "b", "lat": -54.8019, "lng": -68.303}]}
    monkeypatch.setattr(pilot, "read_state", lambda tenant, public=False: {"bundle": bundle})
    body, context, revision, buttons = pilot._answer(
        SimpleNamespace(content_type="location", location=(-54.79, -68.31)), {"institutional_knowledge": {"node_id": "x"}})
    assert "estás cerca de Sur" in body and "No la guardo" in body and revision is None and buttons == ()
    assert context["institutional_knowledge"] == {"node_id": "x", "locality": "Sur"}
    assert "-54" not in repr(context)
    body, context, _, _ = pilot._answer(SimpleNamespace(content_type="location", location=(-34.6, -58.38)), {})
    assert "¿En qué ciudad necesitás orientación" in body and "institutional_knowledge" not in context


def test_published_pdf_follows_the_reply_as_a_document_and_private_ones_never_do(environment):
    raw = public_presentation_fixture()
    publish_presentation_fixture(environment, raw)
    sent = []
    def post(url, **kw):
        sent.append(deepcopy(kw["json"])); return accepted_post()
    process(document(mid="wamid.doc1", content={"type": "text", "text": {"body": "menu"}}), post=post)
    process(document(mid="wamid.doc2", content={"type": "text", "text": {"body": "1"}}), post=post)
    sent = sent[1 + (len(sent) > 2 and sent[1]["type"] == "document"):]  # keep the topic answer and what followed it
    revision = pilot.read_state(db.session.get(TenantProfile, pilot.TENANT_ID), public=True)["revision"]
    documents = [item for item in sent if item["type"] == "document"]
    assert sent[0]["type"] in ("interactive", "text")
    if True:
        assert len(documents) >= 1 and sent[1]["type"] == "document"
        link = documents[0]["document"]["link"]
        assert link.startswith("https://api.chatboc.ar/api/public/tenants/" + pilot.TENANT_SLUG + "/institutional-assistant/sources/")
        assert link.endswith("?revision=" + revision) and documents[0]["document"]["filename"].endswith(".pdf")
        rows = db.session.query(MessagingEventLedger).filter_by(event_type="tdf_sandbox_document").all()
        assert rows and all(row.external_status == "accepted" and "knowledge_context" not in (row.metadata_json or {}) for row in rows)


def test_document_payload_accepts_only_the_platform_public_source_route():
    good = dict(recipient=CONTACT, filename="Planilla RECS 01.pdf",
                link="https://api.chatboc.ar/api/public/tenants/demo/institutional-assistant/sources/form-1?revision=" + "a" * 64)
    payload = cloud.document_payload(**good, caption="Planilla")
    assert payload["type"] == "document" and payload["document"] == {"link": good["link"], "filename": good["filename"], "caption": "Planilla"}
    for change in ({"link": "https://example.org/x.pdf"}, {"link": good["link"] + "&x=1"}, {"link": good["link"].replace("https", "http")},
                   {"link": good["link"].replace("/public/", "/admin/")}, {"filename": "x.exe"}, {"filename": "../x.pdf"}):
        with pytest.raises(cloud.MetaContractError):
            cloud.document_payload(**{**good, **change})


def test_private_original_is_never_sent_as_a_document(environment):
    raw = public_presentation_fixture()
    raw["sources"]["a"]["document_visibility"] = "private"
    raw["sources"]["a"].pop("official_url", None)
    publish_presentation_fixture(environment, raw)
    sent = []
    def post(url, **kw):
        sent.append(kw["json"]["type"]); return accepted_post()
    process(document(mid="wamid.priv1", content={"type": "text", "text": {"body": "menu"}}), post=post)
    process(document(mid="wamid.priv2", content={"type": "text", "text": {"body": "1"}}), post=post)
    assert len(sent) == 2 and "document" not in sent
    assert db.session.query(MessagingEventLedger).filter_by(event_type="tdf_sandbox_document").count() == 0


def test_news_sign_up_is_inert_until_enabled_and_then_records_only_explicit_choices(environment):
    from models import ConsentLedger
    def say(text, mid):
        return pilot._answer(SimpleNamespace(content_type="text", text=text, contact=CONTACT, event_key="meta:" + mid), {})[0]
    # Off: the words are ordinary questions and nothing is recorded.
    say("ALTA", "a0")
    assert db.session.query(ConsentLedger).count() == 0 and pilot.news_opted_in(CONTACT) is False
    from flask import current_app
    current_app.config[pilot.NEWS_FLAG] = True
    try:
        assert "escribí ALTA" in say("Novedades", "a1") and db.session.query(ConsentLedger).count() == 0
        assert "Para dejar de recibir avisos, escribí BAJA." in say(" alta ", "a2")
        row = db.session.query(ConsentLedger).one()
        assert (row.contact_key, row.status, row.channel, row.source) == (CONTACT, "opt_in", "whatsapp", "tdf_whatsapp_assistant")
        assert row.evidence_payload["event"] == "meta:a2" and "text" not in row.evidence_payload
        assert pilot.news_opted_in(CONTACT) is True
        assert "No vas a recibir más avisos" in say("BAJA.", "a3")
        assert pilot.news_opted_in(CONTACT) is False and db.session.query(ConsentLedger).count() == 2
        say("quiero darme de alta en el registro laboral", "a4")  # a sentence is never a command
        assert db.session.query(ConsentLedger).count() == 2
    finally:
        current_app.config.pop(pilot.NEWS_FLAG, None)


def test_handout_is_found_in_an_answer_that_joins_several_topics(environment):
    raw = public_presentation_fixture()
    state = publish_presentation_fixture(environment, raw)
    from services.institutional_assistant_whatsapp import SOURCE_SCOPE
    revision = pilot.read_state(db.session.get(TenantProfile, pilot.TENANT_ID), public=True)["revision"]
    scope = lambda ids: {SOURCE_SCOPE: {"tenant": {"id": pilot.TENANT_ID, "slug": pilot.TENANT_SLUG}, "revision": revision, "node_ids": ids}}
    single = pilot._handout(scope(["requirements"]), revision)
    assert single is not None and single["filename"].endswith(".pdf")
    assert pilot._handout(scope(["start", "requirements"]), revision) == single
    assert pilot._handout(scope(["start", "requirements", "start", "requirements"]), revision) is None
    assert pilot._handout(scope(["requirements"]), "0" * 64) is None


def test_a_row_from_an_older_message_answers_from_the_published_version(environment):
    publish_presentation_fixture(environment, public_presentation_fixture())
    current, _, revision, _ = pilot._answer(SimpleNamespace(
        content_type="interactive", selection="knowledge:" + "0" * 16 + ":requirements"), {})
    expected, _, same, _ = pilot._answer(SimpleNamespace(
        content_type="interactive", selection="knowledge:" + pilot.read_state(
            db.session.get(TenantProfile, pilot.TENANT_ID), public=True)["revision"][:16] + ":requirements"), {})
    assert current == expected and revision == same and revision
    assert "No se pudo completar" not in current
    menu, _, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    gone, _, _, _ = pilot._answer(SimpleNamespace(
        content_type="interactive", selection="knowledge:" + "0" * 16 + ":retired-topic"), {})
    assert gone == menu


def test_the_opening_menu_tells_how_to_get_news_only_when_enabled(environment):
    publish_presentation_fixture(environment, public_presentation_fixture())
    menu = lambda text="menu": pilot._answer(SimpleNamespace(content_type="text", text=text), {})[0]
    plain = menu()
    assert "NOVEDADES" not in plain
    from flask import current_app
    current_app.config[pilot.NEWS_FLAG] = True
    try:
        assert menu() == plain + "\n\n" + pilot.NEWS_HINT
        assert menu("hola").endswith(pilot.NEWS_HINT)
        assert "NOVEDADES" not in menu("requisitos")
    finally:
        current_app.config[pilot.NEWS_FLAG] = False


@pytest.mark.parametrize("text,code", [
    ("estado de mi reclamo", None), ("como va mi reclamo?", None), ("Reclamo 123456", "123456"),
    ("quiero ver el seguimiento del reclamo M-0045871", "0045871"), ("cómo sigue el reclamo 98765", "98765"),
    ("reclamo T-12", "T-12"), ("estado del reclamo t 7", "T-7"), ("mi reclamo es T-204 cómo va", "T-204")])
def test_a_filed_complaint_is_followed_on_its_page_never_in_the_chat(text, code):
    reply = pilot._claim_tracking(text)
    assert reply is not None and "PIN" in reply and "no se muestra en este chat" in reply
    assert (pilot.CLAIM_TRACKING_URL + ("/" + code if code else "") + "\n") in reply
    assert len(reply) <= 1024


@pytest.mark.parametrize("text", [
    "cómo hago un reclamo", "quiero iniciar un reclamo", "dónde presento un reclamo", "estado de mi CUD",
    "seguimiento del trámite 123456", "reclamo", "mi teléfono es 2901407413", None, "reclamo " + "x" * 200])
def test_other_questions_are_not_taken_for_complaint_tracking(text):
    assert pilot._claim_tracking(text) is None


def test_complaint_tracking_answers_before_the_knowledge(environment):
    publish_presentation_fixture(environment, public_presentation_fixture())
    body, context, revision, buttons = pilot._answer(SimpleNamespace(content_type="text", text="estado del reclamo 123456"), {})
    assert pilot.CLAIM_TRACKING_URL + "/123456" in body and revision is None and buttons == ()


def test_an_answer_asks_if_it_helped_and_counts_one_yes_or_no(environment, monkeypatch):
    publish_presentation_fixture(environment, public_presentation_fixture())
    recorded = []
    import services.institutional_assistant_metrics as metrics
    monkeypatch.setattr(metrics, "record_answer_feedback", lambda *args: recorded.append(args) or True)
    menu, context, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    assert pilot.FEEDBACK_HINT not in menu and pilot.FEEDBACK_PENDING not in context
    action = next(b["action_id"] for b in pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})[3])
    body, context, revision, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection=action), context)
    assert body.endswith(pilot.FEEDBACK_HINT)
    assert context[pilot.FEEDBACK_PENDING]["revision"] == revision
    thanks, after, _, buttons = pilot._answer(SimpleNamespace(content_type="text", text="No"), context)
    # A «no» is followed by one more tap: what was wrong with the answer.
    assert thanks == pilot.FEEDBACK_WHY_TEXT and buttons == pilot.FEEDBACK_WHY_CHOICES and pilot.FEEDBACK_PENDING not in after
    assert recorded == [(pilot.TENANT_ID, "municipio", "whatsapp", revision, context[pilot.FEEDBACK_PENDING]["node_id"], False)]
    again, later, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="no"), after)
    assert len(recorded) == 1 and again != pilot.FEEDBACK_WHY_TEXT and pilot.FEEDBACK_WHY_PENDING not in later


def test_after_a_no_one_tap_says_what_was_wrong_and_each_reason_gets_its_next_step(environment, monkeypatch):
    publish_presentation_fixture(environment, public_presentation_fixture())
    import services.institutional_assistant_metrics as metrics
    monkeypatch.setattr(metrics, "record_answer_feedback", lambda *args: True)
    reasons = []
    monkeypatch.setattr(metrics, "record_feedback_reason", lambda *args: reasons.append(args) or True)
    action = next(b["action_id"] for b in pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})[3])
    _, context, revision, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection=action), {})
    node = context[pilot.FEEDBACK_PENDING]["node_id"]

    def after_no():
        return pilot._answer(SimpleNamespace(content_type="interactive", selection="pref:helpful-no", text=None), dict(context))[1]
    asked = after_no()
    assert asked[pilot.FEEDBACK_WHY_PENDING] == {"revision": revision, "node_id": node}
    # Typed 2: the same as tapping «Faltaba información».
    body, following, _, buttons = pilot._answer(SimpleNamespace(content_type="text", text="2"), asked)
    assert body == pilot.FEEDBACK_WHY_NEXT["incomplete"] and buttons == () and pilot.FEEDBACK_WHY_PENDING not in following
    body, following, _, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection="pref:why-unclear", text=None), after_no())
    assert "MÁS SIMPLE" in body and "ESCUCHAR" in body
    # The answer stays in scope, so those two words act on it.
    assert following.get(pilot.SOURCE_SCOPE) == context.get(pilot.SOURCE_SCOPE)
    body, _, _, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection="pref:why-other", text=None), after_no())
    assert "MENÚ" in body
    assert reasons == [(pilot.TENANT_ID, "municipio", "whatsapp", revision, node, reason) for reason in ("incomplete", "unclear", "off_topic")]
    # A tap on an old message is thanked and not counted.
    late, _, _, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection="pref:why-other", text=None), following)
    assert late.startswith("Gracias") and len(reasons) == 3
    # Buttons on screen, never cut short.
    payload = pilot._reply_payload("5492901000000", pilot.FEEDBACK_WHY_TEXT, pilot.FEEDBACK_WHY_CHOICES, None)
    assert [b["reply"]["title"] for b in payload["interactive"]["action"]["buttons"]] == ["No la entendí", "Faltaba información", "Buscaba otra cosa"]


def test_the_reason_is_stored_as_a_fixed_word_and_counted_on_the_board(environment):
    import services.institutional_assistant_metrics as metrics
    from models import AnalyticsEventV2
    revision = "a" * 64
    assert metrics.record_feedback_reason(pilot.TENANT_ID, "municipio", "whatsapp", revision, "requirements", "unclear") is True
    db.session.commit()
    for bad in ("porque sí", "", None, "UNCLEAR"):
        assert metrics.record_feedback_reason(pilot.TENANT_ID, "municipio", "whatsapp", revision, "requirements", bad) is False
    assert metrics.record_feedback_reason(pilot.TENANT_ID, "municipio", "sms", revision, "requirements", "unclear") is False
    rows = AnalyticsEventV2.query.filter_by(event_name=metrics.FEEDBACK_REASON_EVENT).all()
    assert [row.metadata_payload for row in rows] == [{"node": "requirements", "revision": "a" * 16, "reason": "unclear"}]
    tenant = db.session.get(TenantProfile, pilot.TENANT_ID)
    board = metrics.question_metrics(tenant, None, days=7)
    assert board["feedback"]["reasons"] == {"unclear": 1, "incomplete": 0, "off_topic": 0}


def test_flow_reply_keeps_only_chosen_option_ids():
    from services.meta_whatsapp_webhook import flow_reply_selection
    reply = {"response_json": json.dumps({"flow_token": "tdf-consulta", "ciudad": "rio-grande", "tema": "rupe"}), "name": "flow"}
    assert flow_reply_selection(reply) == 'flow:{"ciudad":"rio-grande","tema":"rupe"}'
    for bad in ({}, {"response_json": "[]"}, {"response_json": json.dumps({"tema": "Texto libre con espacios"})},
                {"response_json": json.dumps({"flow_token": "x"})}, {"response_json": json.dumps({"tema": 3})},
                {"response_json": json.dumps({k: "a" for k in "abcde"})}, {"response_json": "{" * 3000}):
        with pytest.raises((ValueError, TypeError)):
            flow_reply_selection(bad)


def test_flow_payload_is_static_and_survives_send_validation():
    payload = cloud.flow_payload(recipient="5492901000000", body="Elegí un tema", flow_id="1168278078982203",
                                 cta=pilot.FLOW_CTA, token="tdf-consulta", screen="CONSULTA", draft=True)
    assert payload["interactive"]["action"]["parameters"] == {
        "flow_message_version": "3", "flow_token": "tdf-consulta", "flow_id": "1168278078982203",
        "flow_cta": "Elegir ciudad y tema", "flow_action": "navigate",
        "flow_action_payload": {"screen": "CONSULTA"}, "mode": "draft"}
    with pytest.raises(cloud.MetaContractError):
        cloud.send_once(binding_loader=lambda: None, now=0, policy_check=lambda *a: True, post=lambda *a, **k: None,
                        payload={**payload, "interactive": {**payload["interactive"], "action": {"name": "flow", "parameters": {
                            **payload["interactive"]["action"]["parameters"], "flow_action_payload": {"screen": "X", "data": {"a": 1}}}}}})
    for bad in ({"flow_id": "abc"}, {"cta": "x" * 21}, {"token": "con espacio"}, {"screen": "consulta"}):
        with pytest.raises(cloud.MetaContractError):
            cloud.flow_payload(**{"recipient": "5492901000000", "body": "b", "flow_id": "1168278078982203", "cta": "c",
                                  "token": "t", "screen": "CONSULTA", **bad})


def test_the_flow_opens_on_first_contact_and_its_choice_answers_the_topic(environment):
    from flask import current_app
    raw = public_presentation_fixture()
    raw["localities"] = [{"label": "Río Grande", "target": "requirements"}, {"label": "Ushuaia", "target": "requirements"}]
    publish_presentation_fixture(environment, raw)
    plain_menu, _, _, list_buttons = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    assert list_buttons and list_buttons != (pilot.FLOW_MENU,)
    current_app.config["META_TDF_SANDBOX_FLOW_ID"] = "1168278078982203"
    try:
        body, context, revision, buttons = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
        assert list(buttons) == [pilot.FLOW_MENU] and body == plain_menu
        payload = pilot._reply_payload("5492901000000", body, buttons, revision)
        assert payload["interactive"]["type"] == "flow"
        chosen = 'flow:{"ciudad":"rio-grande","tema":"requirements"}'
        answer, after, same, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection=chosen), context)
        expected, _, _, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection="knowledge:" + revision[:16] + ":requirements"), {})
        assert answer.split("\n\n")[0] == expected.split("\n\n")[0] and same == revision
        assert after["institutional_knowledge"]["locality"] == "Río Grande"
        again, _, _, again_buttons = pilot._answer(SimpleNamespace(content_type="text", text="menu"), after)
        assert list(again_buttons) != [pilot.FLOW_MENU]
        unknown, _, _, _ = pilot._answer(SimpleNamespace(content_type="interactive", selection='flow:{"tema":"nope"}'), {})
        assert "no corresponde" not in unknown
    finally:
        current_app.config["META_TDF_SANDBOX_FLOW_ID"] = ""


def test_number_is_kept_with_notice_and_erased_on_borrar_only_when_enabled(environment):
    from datetime import datetime, timezone
    from flask import current_app
    from models import ConsentLedger, WhatsAppContactState
    cfg = {"APP_SECRET": "s" * 32}
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    event = lambda text="hola": SimpleNamespace(content_type="text", text=text, contact=CONTACT, event_key="meta:n")
    assert pilot._keep_number(event(), "Hola", (), cfg, now) == "Hola"
    assert db.session.query(WhatsAppContactState).count() == 0
    current_app.config[pilot.KEEP_NUMBER_FLAG] = True
    try:
        first = pilot._keep_number(event(), "Hola", (), cfg, now)
        assert first.startswith(pilot.NUMBER_NOTICE) and first.endswith("Hola")
        assert db.session.query(WhatsAppContactState).one().recipient == CONTACT
        assert pilot._keep_number(event(), "Hola", (), cfg, now) == "Hola"  # notice only once
        # A long interactive body that cannot carry the notice is sent plainly; nothing new is kept.
        db.session.query(WhatsAppContactState).delete(); db.session.commit()
        assert pilot._keep_number(event(), "x" * 1000, ("row",), cfg, now) == "x" * 1000
        assert db.session.query(WhatsAppContactState).count() == 0
        pilot._keep_number(event(), "Hola", (), cfg, now)
        db.session.add(ConsentLedger(tenant_id=pilot.TENANT_ID, contact_key=CONTACT, status="opt_in"))
        db.session.commit()
        reply = pilot._erase_number(event(" Borrar. "), {}, cfg)
        assert "Borramos tu número" in reply[0]
        assert db.session.query(WhatsAppContactState).count() == 0
        rows = db.session.query(ConsentLedger).all()
        assert [row.status for row in rows] == ["no_store"] and CONTACT not in rows[0].contact_key
        assert pilot._keep_number(event(), "Hola", (), cfg, now) == "Hola"  # never kept again
        assert db.session.query(WhatsAppContactState).count() == 0
        assert pilot._erase_number(event("quiero borrar mi reclamo"), {}, cfg) is None
    finally:
        current_app.config.pop(pilot.KEEP_NUMBER_FLAG, None)


def _store(environment):
    from flask import current_app
    from models import CatalogoItem
    store = TenantProfile(slug="junin-demo", nombre="Municipalidad de Junín", tipo="municipio",
                          municipio_id=environment.owner.id, is_active=True)
    db.session.add(store); db.session.flush()
    rows = [CatalogoItem(user_id=environment.owner.id, tenant_id=store.id, nombre="Kit escolar solidario",
                         categoria="Educación", modalidad="canje", precio_puntos=1500, disponible=True),
            CatalogoItem(user_id=environment.owner.id, tenant_id=store.id, nombre="Bolsón saludable",
                         categoria="Producción local", modalidad="compra", precio="3.500", cantidad="4", disponible=True),
            CatalogoItem(user_id=environment.owner.id, tenant_id=store.id, nombre="Árbol nativo",
                         categoria="Ambiente", modalidad="donacion", disponible=True)]
    db.session.add_all(rows); db.session.commit()
    current_app.config.update(META_TDF_SANDBOX_MARKET_FLOW_ID="2233445566778899",
                              META_TDF_SANDBOX_MARKET_TENANT_SLUG="junin-demo")
    return store, {row.nombre: row.id for row in rows}


def test_store_is_off_until_its_flow_and_catalog_are_configured(environment):
    from services import tdf_meta_market as store
    event = SimpleNamespace(content_type="text", text="TIENDA")
    assert store.answer(event, {}, "pseudo", pilot.clear_source_scope) is None
    menu, _, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    assert store.MENU_HINT not in menu


def test_store_opens_adds_finishes_and_tracks_without_storing_the_number(environment):
    from models import MarketOrder
    from services import tdf_meta_market as store
    _, ids = _store(environment)
    clear = pilot.clear_source_scope
    menu, _, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    # Another organization's store on this shared test number: reachable by TIENDA, never offered in TDF's menu.
    assert store.MENU_HINT not in menu

    body, _, _, buttons = store.answer(SimpleNamespace(content_type="text", text="Canjear"), {}, "pseudo-1", clear)
    payload = pilot._reply_payload("5492901000000", body, buttons, None)
    assert payload["interactive"]["type"] == "flow"
    parameters = payload["interactive"]["action"]["parameters"]
    assert parameters["flow_id"] == "2233445566778899" and parameters["flow_action_payload"] == {"screen": "TIENDA"}

    kit = 'flow:{"cantidad":"2","producto":"p%d"}' % ids["Kit escolar solidario"]
    body, _, _, buttons = store.answer(SimpleNamespace(content_type="interactive", selection=kit), {}, "pseudo-1", clear)
    # A benefit is one per person: asking for two leaves one, and says so.
    assert "1 x Kit escolar solidario · 1.500 puntos" in body and "uno por persona" in body
    assert [title for _, title in buttons[0][store.MENU_KEY]] == ["Enviar pedido", "Seguir eligiendo", "Ver pedido"]
    again, _, _, _ = store.answer(SimpleNamespace(content_type="interactive", selection=kit), {}, "pseudo-1", clear)
    assert "máximo permitido por persona" in again
    bolson = 'flow:{"cantidad":"5","producto":"p%d"}' % ids["Bolsón saludable"]
    body, _, _, _ = store.answer(SimpleNamespace(content_type="interactive", selection=bolson), {}, "pseudo-1", clear)
    assert "No hay stock suficiente" in body
    arbol = 'flow:{"cantidad":"1","producto":"p%d"}' % ids["Árbol nativo"]
    store.answer(SimpleNamespace(content_type="interactive", selection=arbol), {}, "pseudo-1", clear)

    body, _, _, buttons = store.answer(SimpleNamespace(content_type="text", text="listo"), {}, "pseudo-1", clear)
    order = MarketOrder.query.one()
    assert order.status == "pending" and order.contact_key == "wa_flow:pseudo-1"
    # One code: WhatsApp shows a «Ver mi código» button to its page instead of the written link.
    (link,) = buttons
    assert link["label"] == "Ver mi código" and link[store.LINK_KEY].startswith("https://www.chatboc.ar/v/")
    assert link[store.LINK_KEY] not in link["body"] and "Tocá «Ver mi código»" in link["body"]
    message = pilot._reply_payload("5492901000000", body, buttons, None)
    assert message["interactive"]["type"] == "cta_url"
    assert message["interactive"]["action"]["parameters"] == {"display_text": "Ver mi código", "url": link[store.LINK_KEY]}
    assert f"pedido #{order.id}" in body and "1 x Árbol nativo · Donación" in body and "portal ciudadano" in body
    # The redemption gets its own code with a page; the donation does not.
    assert "🎟️ Tus códigos" in body and "• Kit escolar solidario: " in body and "https://www.chatboc.ar/v/" in body
    assert "• Árbol nativo: " not in body
    assert CONTACT not in json.dumps(order.metadata_payload or {})
    status, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="Pedido"), {}, "pseudo-1", clear)
    assert "lo están revisando" in status
    # Another person has their own cart; a consult form is not a store choice.
    other, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="pedido"), {}, "pseudo-2", clear)
    assert "Todavía no tenés pedidos" in other
    assert store.answer(SimpleNamespace(content_type="interactive", selection='flow:{"tema":"x"}'), {}, "pseudo-1", clear) is None
    assert store.answer(SimpleNamespace(content_type="text", text="hola"), {}, "pseudo-1", clear) is None


def test_store_choice_arrives_through_the_signed_webhook(environment):
    from models import MarketOrder
    _, ids = _store(environment)
    reply = {"type": "interactive", "interactive": {"type": "nfm_reply", "nfm_reply": {
        "name": "flow", "body": "Sent", "response_json": json.dumps(
            {"flow_token": "tdf-tienda", "producto": "p%d" % ids["Kit escolar solidario"], "cantidad": "1"})}}}
    sent = []
    process(document(content=reply), post=lambda *a, **k: sent.append(k.get("json") or (a[1] if len(a) > 1 else None)) or accepted_post())
    order = MarketOrder.query.one()
    assert order.status == "draft" and order.items[0].price_points == 1500


def test_paying_order_gets_a_mercado_pago_link_and_a_receipt(environment, monkeypatch):
    from models import MarketOrder
    from services import commerce_contracts, tdf_meta_market as store, whatsapp_payments
    tenant, ids = _store(environment)
    tenant.configuracion = {"mercadopago_access_token": "TEST-token", "whatsapp_number": "+54 9 2901 555-000"}
    db.session.commit()
    sent = {}

    def fake_preference(token, payload):
        sent.update(token=token, payload=payload)
        return {"id": "pref-1", "init_point": "https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=pref-1"}

    monkeypatch.setattr(whatsapp_payments, "payment_ready", lambda tenant: True)
    monkeypatch.setattr(commerce_contracts, "create_mercadopago_preference", fake_preference)
    clear = pilot.clear_source_scope
    bolson = 'flow:{"cantidad":"2","producto":"p%d"}' % ids["Bolsón saludable"]
    store.answer(SimpleNamespace(content_type="interactive", selection=bolson), {}, "pseudo-9", clear)
    kit = 'flow:{"producto":"p%d"}' % ids["Kit escolar solidario"]
    store.answer(SimpleNamespace(content_type="interactive", selection=kit), {}, "pseudo-9", clear)
    body, _, _, buttons = store.answer(SimpleNamespace(content_type="text", text="listo"), {}, "pseudo-9", clear)

    order = MarketOrder.query.one()
    assert order.status == "pending_payment"
    assert "💳 Pagá con Mercado Pago:\nhttps://www.mercadopago.com.ar/" in body
    (pay,) = buttons
    assert pay["label"] == "Pagar $ 7.000" and pay[store.LINK_KEY].startswith("https://www.mercadopago.com.ar/")
    assert pilot._reply_payload("5492901000000", body, buttons, None)["interactive"]["type"] == "cta_url"
    # Only money is charged: the points line is not in the payment.
    items = sent["payload"]["items"]
    assert items == [{"title": "Bolsón saludable", "quantity": 2, "unit_price": 3500.0, "currency_id": "ARS"}]
    assert sent["payload"]["external_reference"] == f"MO-{order.id}"
    receipt_url = sent["payload"]["back_urls"]["success"]
    assert receipt_url.startswith(whatsapp_payments.RECEIPT_PAGE)
    code = receipt_url.rsplit("/", 1)[1]
    assert "+54" not in json.dumps(order.metadata_payload)

    pending = whatsapp_payments.public_view(code)
    assert pending["status"] == "pending" and pending["total"] == "$ 7.000" and pending["pay_url"]
    assert pending["return_to_chat_url"] == "https://wa.me/5492901555000?text=PEDIDO"
    status, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="pedido"), {}, "pseudo-9", clear)
    assert "falta el pago" in status and "https://www.mercadopago.com.ar/" in status
    _, _, _, again = store.answer(SimpleNamespace(content_type="text", text="pedido"), {}, "pseudo-9", clear)
    assert again[0]["label"] == "Pagar"

    # Mercado Pago's webhook marks it paid.
    order.status = "paid"
    order.metadata_payload = {**order.metadata_payload, "checkout": {**order.metadata_payload["checkout"],
                                                                     "payment_id": "123456789"}}
    db.session.commit()
    paid = whatsapp_payments.public_view(code)
    assert paid["status"] == "paid" and paid["paid_reference"] == "456789" and paid["pay_url"] is None
    status, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="pedido"), {}, "pseudo-9", clear)
    assert "Pago acreditado" in status
    assert whatsapp_payments.public_view("AAAAAAAAAA") is None


def test_without_mercado_pago_the_order_is_paid_as_agreed(environment):
    from models import MarketOrder
    from services import tdf_meta_market as store
    _, ids = _store(environment)
    clear = pilot.clear_source_scope
    bolson = 'flow:{"cantidad":"1","producto":"p%d"}' % ids["Bolsón saludable"]
    store.answer(SimpleNamespace(content_type="interactive", selection=bolson), {}, "pseudo-8", clear)
    body, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="listo"), {}, "pseudo-8", clear)
    assert "Mercado Pago" not in body and MarketOrder.query.one().status == "pending"


def test_a_link_button_only_opens_payment_receipt_and_voucher_pages():
    from services import meta_whatsapp_cloud as cloud
    ok = ["https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=123-abc",
          "https://www.chatboc.ar/r/K7MQ4XPZ2R", "https://www.chatboc.ar/v/K7MQ4XPZ2R",
          "https://www.chatboc.ar/pagar/k7mq4xpz"]
    for url in ok:
        assert cloud.cta_url_payload(recipient="5492901000000", body="Hola", label="Pagar", url=url)
    for url in ["https://evil.example/r/K7MQ4XPZ2R", "http://www.chatboc.ar/r/K7MQ4XPZ2R",
                "https://www.chatboc.ar/admin", "https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=1&x=y"]:
        with pytest.raises(cloud.MetaContractError):
            cloud.cta_url_payload(recipient="5492901000000", body="Hola", label="Pagar", url=url)
    with pytest.raises(cloud.MetaContractError):
        cloud.cta_url_payload(recipient="5492901000000", body="x" * 1025, label="Pagar", url=ok[0])


def test_the_cart_has_a_small_menu_of_buttons(environment):
    from models import MarketOrder
    from services import meta_whatsapp_cloud as cloud, tdf_meta_market as store
    _, ids = _store(environment)
    clear = pilot.clear_source_scope
    arbol = 'flow:{"cantidad":"1","producto":"p%d"}' % ids["Árbol nativo"]
    body, _, _, buttons = store.answer(SimpleNamespace(content_type="interactive", selection=arbol), {}, "p-7", clear)
    assert "LISTO" in body  # the words still work without buttons
    message = pilot._reply_payload("5492901000000", body, buttons, None)
    assert message["interactive"]["type"] == "button"
    assert [b["reply"]["title"] for b in message["interactive"]["action"]["buttons"]] == [
        "Enviar pedido", "Seguir eligiendo", "Ver pedido"]
    # The send check accepts it as it is.
    assert cloud.reply_buttons_payload(recipient="5492901000000", body=message["interactive"]["body"]["text"],
        buttons=tuple((b["reply"]["id"], b["reply"]["title"]) for b in message["interactive"]["action"]["buttons"])) == message

    # Each button is a command.
    seen, _, _, again = store.answer(SimpleNamespace(content_type="interactive", selection="tienda:pedido"), {}, "p-7", clear)
    assert "Tu pedido (sin enviar)" in seen and [t for _, t in again[0][store.MENU_KEY]][-1] == "Vaciar pedido"
    gone, _, _, _ = store.answer(SimpleNamespace(content_type="interactive", selection="tienda:vaciar"), {}, "p-7", clear)
    assert "vaciamos tu pedido" in gone
    empty, _, _, _ = store.answer(SimpleNamespace(content_type="interactive", selection="tienda:listo"), {}, "p-7", clear)
    assert "Todavía no sumaste nada" in empty
    nothing, _, _, _ = store.answer(SimpleNamespace(content_type="text", text="pedido"), {}, "p-7", clear)
    assert "Todavía no tenés pedidos" in nothing
    store.answer(SimpleNamespace(content_type="interactive", selection=arbol), {}, "p-7", clear)
    sent, _, _, _ = store.answer(SimpleNamespace(content_type="interactive", selection="tienda:listo"), {}, "p-7", clear)
    assert "Enviamos tu pedido" in sent and MarketOrder.query.filter_by(status="pending").count() == 1


def test_every_reply_the_store_builds_passes_the_send_check(environment):
    """What the store answers must survive the last check before Meta, or the person hears nothing."""
    from services import meta_whatsapp_cloud as cloud, tdf_meta_market as store
    _, ids = _store(environment)
    clear = pilot.clear_source_scope
    kit = 'flow:{"producto":"p%d"}' % ids["Kit escolar solidario"]
    steps = [SimpleNamespace(content_type="text", text="tienda"),
             SimpleNamespace(content_type="interactive", selection=kit),
             SimpleNamespace(content_type="interactive", selection="tienda:pedido"),
             SimpleNamespace(content_type="interactive", selection="tienda:listo"),
             SimpleNamespace(content_type="text", text="pedido")]
    for event in steps:
        body, _, revision, buttons = store.answer(event, {}, "p-8", clear)
        payload = pilot._reply_payload("5492901000000", body, buttons, revision)
        # Rebuild exactly as send_once does: an invalid body raises meta_message_payload_invalid.
        try:
            cloud.send_once(binding_loader=lambda: (_ for _ in ()).throw(RuntimeError("no binding in tests")),
                            payload=payload, now=1, policy_check=lambda *a, **k: True, post=lambda *a, **k: None)
        except cloud.MetaContractError as error:
            assert str(error) != "meta_message_payload_invalid", (event, payload["type"])


def text_document(text, mid):
    return document(mid=mid, content={"type": "text", "text": {"body": text}})


def test_accessible_mode_plain_text_without_emoji_or_lists_and_it_lasts(environment):
    """Screen-reader review (TDF): emoji are read by name and lists open extra panels."""
    raw = sample(46, pilot.TENANT_SLUG)
    raw["nodes"]["start"]["actions"][0]["label"] = "🪪 Consultar requisitos"
    publish_presentation_fixture(environment, raw)
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(document(), post=post)
    assert sent[0]["type"] == "interactive" and "ACCESIBLE: solo texto" in sent_body(sent[0])
    process(text_document("Modo accesible", "wamid.a11y-on"), post=post)
    assert sent[1]["type"] == "text" and sent[1]["text"]["body"] == pilot.ACCESSIBLE_ON_TEXT
    process(text_document("menú", "wamid.a11y-menu"), post=post)
    body = sent[2]["text"]["body"]
    assert sent[2]["type"] == "text" and "1. Consultar requisitos" in body
    assert "🪪" not in body and "ACCESIBLE: solo texto" not in body
    process(text_document("1", "wamid.a11y-choice"), post=post)
    assert sent[3]["type"] == "text"  # still accessible after a choice
    process(text_document("MODO NORMAL", "wamid.a11y-off"), post=post)
    assert sent[4]["text"]["body"] == pilot.ACCESSIBLE_OFF_TEXT
    process(text_document("menu", "wamid.a11y-back"), post=post)
    assert sent[5]["type"] == "interactive"


def test_accessible_text_keeps_words_and_drops_pictograms():
    assert pilot.accessible_text("🪪 CUD\n• Paso 1 · listo\n\n\n⌂ Volver") == "CUD\n- Paso 1 - listo\n\nVolver"


def test_audio_answers_send_a_signed_voice_note_after_the_text(environment):
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("AUDIO", "wamid.voice-on"), post=post)
    assert sent[0]["text"]["body"] == pilot.VOICE_ON_TEXT
    process(text_document("requisitos", "wamid.voice-choice"), post=post)
    voice = [payload for payload in sent[1:] if payload["type"] == "audio"]
    # TalkBack review 9/12: the voice note first, then only the options and TEXTO.
    assert len(voice) == 1 and sent[1]["type"] == "audio"
    assert pilot.AFTER_VOICE_OPTIONS in sent_body(sent[2]) or pilot.AFTER_VOICE_NO_OPTIONS in sent_body(sent[2])
    link = voice[0]["audio"]["link"]
    assert link.startswith("https://api.chatboc.ar/api/public/tenants/" + pilot.TENANT_SLUG + "/institutional-assistant/audio/whatsapp/")
    from services.institutional_assistant_audio import verify_whatsapp_audio_link
    path, signature = link.split("?sig=")
    revision, nodes = path.rsplit("/", 2)[1], path.rsplit("/", 1)[1][:-4].split(",")
    assert verify_whatsapp_audio_link(pilot.TENANT_SLUG, revision, nodes, signature)
    assert not verify_whatsapp_audio_link("otra-organizacion", revision, nodes, signature)
    assert not verify_whatsapp_audio_link(pilot.TENANT_SLUG, revision, nodes, "0" * 64)
    process(text_document("sin audio", "wamid.voice-off"), post=post)
    count = len(sent)
    process(text_document("requisitos", "wamid.voice-after"), post=post)
    assert all(payload["type"] != "audio" for payload in sent[count:])


def test_audio_links_need_a_real_server_secret(environment):
    from services.institutional_assistant_content import ContentError
    from services.institutional_assistant_audio import signed_whatsapp_audio_link
    environment.app.config["SECRET_KEY"] = "una-llave-secreta-muy-segura-para-desarrollo-local"
    with pytest.raises(ContentError):
        signed_whatsapp_audio_link(pilot.TENANT_SLUG, "a" * 64, ["requirements"])


def test_only_chatboc_audio_links_are_sent():
    ok = ("https://api.chatboc.ar/api/public/tenants/tierra-del-fuego/institutional-assistant/audio/whatsapp/"
          + "a" * 64 + "/requirements,cud.mp3?sig=" + "b" * 64)
    assert cloud.audio_link_payload(recipient=CONTACT, link=ok)["audio"]["link"] == ok
    for bad in ("https://evil.example/a.mp3", ok.replace("api.chatboc.ar", "api.chatboc.ar.evil.example"),
                ok.split("?sig=")[0]):
        with pytest.raises(cloud.MetaContractError):
            cloud.audio_link_payload(recipient=CONTACT, link=bad)


def test_listen_once_and_the_audio_row_of_the_menu(environment):
    """TDF, 9/12: AUDIO and ESCUCHAR are shown, not hidden behind words nobody knows."""
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("ESCUCHAR", "wamid.listen-early"), post=post)
    assert sent[-1]["text"]["body"] == pilot.LISTEN_NOTHING_TEXT
    process(text_document("requisitos", "wamid.listen-answer"), post=post)
    assert pilot.LISTEN_HINT in sent_body(sent[-1])
    count = len(sent)
    process(text_document("escuchar", "wamid.listen-once"), post=post)
    assert sent[count]["text"]["body"] == pilot.LISTEN_ONCE_TEXT
    assert [payload["type"] for payload in sent[count:]] == ["text", "audio"]
    count = len(sent)
    process(text_document("requisitos", "wamid.listen-after"), post=post)
    assert all(payload["type"] != "audio" for payload in sent[count:])  # only once
    process(document(mid="wamid.row-audio", content={"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": "pref:audio"}}}), post=post)
    assert sent[-1]["text"]["body"] == pilot.VOICE_ON_TEXT
    count = len(sent)
    process(text_document("requisitos", "wamid.row-audio-after"), post=post)
    assert [payload["type"] for payload in sent[count:]][0] == "audio"
    assert pilot.LISTEN_HINT not in sent_body(sent[count + 1])


def test_a_voice_note_is_answered_with_text_and_also_with_a_voice_note(environment, monkeypatch):
    """Someone who asks by voice probably prefers to listen: no word to learn first."""
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    monkeypatch.setattr(pilot, "transcribe_meta_voice_note", lambda event, **kwargs: "requisitos")
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    voice = lambda mid, media: document(mid=mid, content={"type": "audio", "audio": {"id": media, "mime_type": "audio/ogg"}})
    process(voice("wamid.auto-voice-1", "777001"), post=post)
    kinds = [payload["type"] for payload in sent if payload.get("type") in ("text", "interactive", "audio")]
    assert kinds[-1] == "audio" and len(kinds) >= 2
    first = next(sent_body(payload) for payload in sent if payload.get("type") in ("text", "interactive"))
    assert "Respuesta institucional de prueba" in first and pilot.VOICE_AUTO_HINT in first and pilot.LISTEN_HINT not in first
    # Said once; the voice note keeps coming.
    count = len(sent)
    process(voice("wamid.auto-voice-2", "777002"), post=post)
    later = [payload for payload in sent[count:] if payload.get("type") in ("text", "interactive", "audio")]
    assert later[-1]["type"] == "audio" and pilot.VOICE_AUTO_HINT not in sent_body(later[0])
    # A typed question gets no voice note it did not ask for.
    count = len(sent)
    process(text_document("requisitos", "wamid.auto-voice-typed"), post=post)
    assert all(payload.get("type") != "audio" for payload in sent[count:])
    # SIN AUDIO also covers the answers to their own voice notes, until they write AUDIO again.
    process(text_document("sin audio", "wamid.auto-voice-off"), post=post)
    count = len(sent)
    process(voice("wamid.auto-voice-3", "777003"), post=post)
    assert all(payload.get("type") != "audio" for payload in sent[count:])


def test_simpler_and_listen_are_offered_under_answers(environment, monkeypatch):
    """TDF, 9/12: «Más simple» and «Escuchar» are options people can see and press."""
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_capability",
                        lambda: {"label": "Explicámelo más simple", "disclosure": "Versión simplificada."})
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_node",
                        lambda tenant, state, node_id, **kw: "Texto fácil y verificado.")
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("requisitos", "wamid.simple-answer"), post=post)
    body = sent_body(sent[-1])
    assert pilot.LISTEN_HINT in body and pilot.SIMPLE_HINT in body
    if sent[-1]["type"] == "interactive":
        ids = [row["id"] for row in sent[-1]["interactive"]["action"]["sections"][0]["rows"]]
        # «¿Te sirvió?» is two options of the same list, after an answer with content.
        assert ids[-4:] == ["pref:listen", pilot.SIMPLE_ROW, "pref:helpful-yes", "pref:helpful-no"]
    process(document(mid="wamid.simple-row", content={"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": pilot.SIMPLE_ROW}}}), post=post)
    simple = sent_body(sent[-1])
    assert "Texto fácil y verificado." in simple and pilot.SIMPLE_HINT not in simple
    count = len(sent)
    process(document(mid="wamid.listen-row", content={"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": "pref:listen"}}}), post=post)
    assert [payload["type"] for payload in sent[count:]] == ["text", "audio"]


def test_reply_retries_once_with_the_other_spelling_of_the_same_argentine_line(environment):
    """TDF 9/12: Meta's test list stored some testers without the 9 (error 131030)."""
    pilot._LEARNED_RECIPIENT.clear()
    calls = []
    def meta(url, **kwargs):
        calls.append(kwargs["json"]["to"])
        if kwargs["json"]["to"] == CONTACT:
            return SimpleNamespace(status_code=400, content=b'{"error":{"code":131030}}')
        return accepted_post(url, **kwargs)
    assert process(text_document("hola", "wamid.twin-first"), post=meta)["accepted"] == 1
    assert calls == [CONTACT, "541112345678"]
    calls.clear()
    process(text_document("requisitos", "wamid.twin-second"), post=meta)
    assert calls and set(calls) == {"541112345678"}  # learned: no failed call first
    assert pilot.argentine_twin("541112345678") == CONTACT
    assert pilot.argentine_spellings("5492901000123") == [
        "542901000123", "54290115000123", "54290151000123", "54291501000123"]
    assert pilot.argentine_twin("11122233344") is None and pilot.argentine_twin("5411") is None
    pilot._LEARNED_RECIPIENT.clear()


def test_reply_finds_the_spelling_with_15(environment):
    pilot._LEARNED_RECIPIENT.clear()
    calls = []
    def meta(url, **kwargs):
        calls.append(kwargs["json"]["to"])
        if kwargs["json"]["to"] != "54111215345678":
            return SimpleNamespace(status_code=400, content=b'{"error":{"code":131030}}')
        return accepted_post(url, **kwargs)
    assert process(text_document("hola", "wamid.fifteen"), post=meta)["accepted"] == 1
    assert calls == [CONTACT, "541112345678", "54111215345678"]
    pilot._LEARNED_RECIPIENT.clear()


def test_greetings_with_punctuation_open_the_menu():
    """TDF 9/12: «Hola!» answered «no está incluida en las fuentes»."""
    for text in ("Hola!", "hola", "¡Hola!", "Hola, buen día", "Buenas tardes!!", "holaa", "Hola 👋", "buenas noches"):
        assert pilot.is_greeting(text), text
    for text in ("hola quiero el CUD", "¿cómo saco el CUD?", "holanda", ""):
        assert not pilot.is_greeting(text), text


def test_pictograms_send_a_board_of_the_options_that_opens(environment):
    """TDF 9/12: WhatsApp lists cannot carry pictures; the options also go as a board."""
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("PICTOGRAMAS", "wamid.picto-on"), post=post)
    assert sent[-1]["text"]["body"] == pilot.PICTO_ON_TEXT
    count = len(sent)
    process(text_document("menu", "wamid.picto-menu"), post=post)
    kinds = [payload["type"] for payload in sent[count:]]
    assert kinds[-1] == "image" and kinds.count("image") == 1
    image = sent[-1]["image"]
    assert image["caption"] == pilot.PICTO_CAPTION
    assert "SIN PICTOGRAMAS" in sent_body(sent[count])
    # The route (registered in the app, not in this pilot fixture) checks this
    # signature and draws the board from the same published node.
    from services.whatsapp_pictogram_board import public_board, verify_board_link
    import re as _re
    slug, revision, node, sig = _re.match(
        r"https://api\.chatboc\.ar/api/public/tenants/([^/]+)/institutional-assistant/pictograms/whatsapp/"
        r"([a-f0-9]{64})/([^/]+)\.png\?sig=([a-f0-9]{64})$", image["link"]).groups()
    assert verify_board_link(slug, revision, node, sig) and not verify_board_link(slug, revision, node, "0" * 64)
    tenant = db.session.get(pilot.TenantProfile, pilot.TENANT_ID)
    assert public_board(tenant, revision, node)[:8] == b"\x89PNG\r\n\x1a\n"
    count = len(sent)
    process(text_document("sin pictogramas", "wamid.picto-off"), post=post)
    process(text_document("menu", "wamid.picto-menu-2"), post=post)
    assert all(payload["type"] != "image" for payload in sent[count:])


def test_image_payload_only_carries_signed_board_links():
    from services.meta_whatsapp_cloud import image_link_payload, MetaContractError
    ok = ("https://api.chatboc.ar/api/public/tenants/tierra-del-fuego/institutional-assistant/pictograms/whatsapp/"
          + "a" * 64 + "/start.png?sig=" + "b" * 64)
    assert image_link_payload(recipient="5491112345678", link=ok, caption="x")["image"]["link"] == ok
    for bad in ("https://evil.example/x.png", ok.replace("api.chatboc.ar", "api.chatboc.ar.evil.com"), ok + "&x=1"):
        with pytest.raises(MetaContractError):
            image_link_payload(recipient="5491112345678", link=bad, caption="x")


def test_first_greeting_asks_how_to_answer_and_the_choice_opens_the_menu(environment, monkeypatch):
    """TDF 9/12: nobody should have to guess AUDIO or PICTOGRAMAS."""
    monkeypatch.setattr(pilot, "ASK_STYLE_ON_GREETING", True)
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("Hola!", "wamid.style-hello"), post=post)
    first = sent[-1]
    assert sent_body(first) == pilot.PROFILE_TEXT
    assert first["type"] == "interactive" and first["interactive"]["action"]["button"] == "Elegir"
    ids = [row["id"] for row in first["interactive"]["action"]["sections"][0]["rows"]]
    assert ids == ["pref:style-text", "pref:style-audio", "pref:style-pictos", "pref:style-reader"]
    count = len(sent)
    process(document(mid="wamid.style-pictos", content={"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": "pref:style-pictos"}}}), post=post)
    kinds = [payload["type"] for payload in sent[count:]]
    assert sent_body(sent[count]).startswith("✅ Listo: cuando haya opciones")
    assert "Elegí una consulta." in sent_body(sent[count]) and kinds[-1] == "image"
    assert sent_body(sent[count]).count("Hola") <= sent_body(sent[count]).count("Hola,") and \
        not sent_body(sent[count]).split("\n\n", 1)[1].startswith("Hola")
    assert "ACCESIBILIDAD" in sent_body(sent[count]) and "• ACCESIBLE" not in sent_body(sent[count])
    assert "PREFERENCIAS" not in sent_body(sent[count])
    # Not asked again on the next greeting; PREFERENCIAS asks again.
    count = len(sent)
    process(text_document("hola", "wamid.style-hello-2"), post=post)
    assert sent_body(sent[count]) != pilot.PROFILE_TEXT
    process(text_document("PREFERENCIAS", "wamid.style-again"), post=post)
    again = sent_body(sent[-1])
    assert again.startswith("Accesibilidad: ¿cómo te respondo?") and "(activo)" in again
    assert "3. 🖼️ Ver con dibujos (activo)" in again and "PREFERENCIAS" not in again
    count = len(sent)
    process(text_document("4", "wamid.style-reader"), post=post)
    reply = sent[count]
    assert reply["type"] == "text" and reply["text"]["body"].startswith("Listo: te respondo solo con texto")
    assert all(payload["type"] != "image" for payload in sent[count:])


def test_no_entiendo_simplifies_the_answer_that_was_shown(environment, monkeypatch):
    """WhatsApp 9/12: «no entiendo nada» and «más simple» repeated the long answer."""
    from services.institutional_assistant_easy_read import is_easy_read_command
    for text in ("no entiendo nada", "No entendí", "más simple", "explicame mejor", "es muy difícil", "no sé qué significa"):
        assert is_easy_read_command(text), text
    for text in ("no entiendo el trámite del CUD", "¿qué es más simple, A o B?"):
        assert not is_easy_read_command(text), text
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_capability",
                        lambda: {"label": "Explicámelo más simple", "disclosure": "Versión simplificada."})
    asked = []
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_node",
                        lambda tenant, state, node_id, **kw: asked.append(node_id) or "Texto fácil.")
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("requisitos", "wamid.ne-answer"), post=post)
    process(text_document("no entiendo nada", "wamid.ne-simple"), post=post)
    assert asked and "Texto fácil." in sent_body(sent[-1])


def test_a_failed_simplification_is_said_not_hidden(environment, monkeypatch):
    from services.institutional_assistant_content import ContentError
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_capability",
                        lambda: {"label": "Explicámelo más simple", "disclosure": "Versión simplificada."})
    def fail(*a, **kw):
        raise ContentError("knowledge_easy_read_unverified", 502)
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_node", fail)
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("requisitos", "wamid.nf-answer"), post=post)
    process(text_document("más simple", "wamid.nf-simple"), post=post)
    assert sent_body(sent[-1]).startswith("No se pudo preparar una versión más simple.")


def test_simple_version_replaces_a_long_answer_instead_of_being_dropped(environment, monkeypatch):
    raw = public_presentation_fixture()
    raw["nodes"]["requirements"]["text"] = "Texto largo de la respuesta. " * 30
    publish_presentation_fixture(environment, raw)
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_capability",
                        lambda: {"label": "Explicámelo más simple", "disclosure": "Versión simplificada."})
    monkeypatch.setattr("services.institutional_assistant_easy_read.easy_read_node",
                        lambda tenant, state, node_id, **kw: "Texto fácil.")
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("requisitos", "wamid.long-answer"), post=post)
    process(text_document("no entiendo nada", "wamid.long-simple"), post=post)
    replies = [message for message in sent if message["type"] in {"text", "interactive"}]
    body = sent_body(replies[-1])
    assert body.startswith("Texto fácil.") and "Texto largo de la respuesta." not in body, [m["type"] for m in sent]


def test_talkback_review_short_menu_accessibility_and_text_again(environment, monkeypatch):
    waits = []
    monkeypatch.setattr(pilot, "VOICE_HEAD_START_SECONDS", 3)
    monkeypatch.setattr(pilot.time, "sleep", waits.append)
    """Gonzalo with TalkBack, 9/12: MENÚ only the topics, ACCESIBILIDAD alone,
    no emoji read aloud in audio mode, TEXTO for the written answer."""
    environment.app.config["SECRET_KEY"] = "synthetic-secret-key-for-audio-links"
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("menu", "wamid.tb-menu-1"), post=post)
    first = sent_body(sent[-1])
    process(text_document("menu", "wamid.tb-menu-2"), post=post)
    second = sent_body(sent[-1])
    assert second.startswith("Temas:") and len(second) < len(first) and "ACCESIBILIDAD" in second
    process(text_document("Accesibilidad", "wamid.tb-access"), post=post)
    access = sent_body(sent[-1])
    # One list, not two nearly equal ones (Gonzalo, 11/12): the same as PREFERENCIAS.
    assert access.startswith("Accesibilidad: ¿cómo te respondo?") and "PREFERENCIAS" not in access
    assert "1. Leer en texto" in access or "1. 📝 Leer en texto" in access
    process(text_document("preferencias", "wamid.tb-prefs"), post=post)
    assert sent_body(sent[-1]) == access
    process(text_document("AUDIO", "wamid.tb-audio"), post=post)
    count = len(sent)
    process(text_document("requisitos", "wamid.tb-answer"), post=post)
    assert sent[count]["type"] == "audio"
    assert waits == [3]  # the voice note gets a head start over the options text
    assert not pilot._PICTOGRAMS.search(sent_body(sent[count + 1]))
    count = len(sent)
    process(text_document("texto", "wamid.tb-text"), post=post)
    assert all(payload["type"] != "audio" for payload in sent[count:])
    assert "Respuesta institucional" in sent_body(sent[count])


def test_accessible_mode_sends_long_answers_as_short_messages(environment):
    """TalkBack 9/12: «Leer más» is hard to press and re-reads everything."""
    parts = pilot.accessible_parts("Primer párrafo. " * 60 + "\n\n" + "Segundo párrafo." + "\n\n" + "1. Opción")
    assert len(parts) >= 2 and all(len(part) <= pilot.ACCESSIBLE_PART_CHARS for part in parts)
    assert parts[-1].endswith("1. Opción")
    raw = public_presentation_fixture()
    raw["nodes"]["requirements"]["text"] = "\n\n".join(["Párrafo largo de la respuesta número %d. " % i * 6 for i in range(5)])
    publish_presentation_fixture(environment, raw)
    sent = []
    post = lambda url, **kw: sent.append(deepcopy(kw["json"])) or accepted_post()
    process(text_document("ACCESIBLE", "wamid.ap-on"), post=post)
    count = len(sent)
    process(text_document("requisitos", "wamid.ap-answer"), post=post)
    texts = [payload["text"]["body"] for payload in sent[count:] if payload["type"] == "text"]
    assert len(texts) >= 2 and all(len(text) <= pilot.ACCESSIBLE_PART_CHARS for text in texts)
    assert "Párrafo largo de la respuesta número 0." in texts[0]


def test_a_remembered_city_is_named_when_it_shapes_the_answer(environment):
    """Persona test 9/12: the city of an earlier turn was applied silently."""
    raw = public_presentation_fixture()
    raw["localities"] = [{"label": "Río Grande", "target": "requirements"}, {"label": "Ushuaia", "target": "requirements"}]
    raw["nodes"]["requirements"]["text"] = "En Río Grande atienden en la oficina central."
    publish_presentation_fixture(environment, raw)
    _, context, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="menu"), {})
    first, context, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="requisitos en Río Grande"), context)
    assert "Te respondo para Río Grande" not in first
    assert context["institutional_knowledge"]["locality"] == "Río Grande"
    later, _, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="requisitos"), context)
    assert later.startswith("Te respondo para Río Grande. Si es otra ciudad, escribí su nombre.")


def test_accessible_parts_never_cut_a_sentence_in_two():
    """Live test 9/12: an easy-read answer (one sentence per line) was cut mid-sentence."""
    lines = ["Esta es la oración número %d de una respuesta en lectura fácil." % i for i in range(30)]
    parts = pilot.accessible_parts("\n".join(lines) + "\n\n0. Contacto\n9. Volver")
    assert len(parts) > 2 and all(len(part) <= pilot.ACCESSIBLE_PART_CHARS for part in parts)
    assert all(part.split("\n")[0] in lines or part.startswith("0.") for part in parts)
    assert all(part.rstrip().endswith((".", "Volver")) for part in parts)
    prose = " ".join(lines)
    assert all(part.endswith(".") for part in pilot.accessible_parts(prose))
    assert " ".join(pilot.accessible_parts(prose)) == prose


def test_a_question_naming_another_topic_is_answered_from_inside_a_topic(environment, monkeypatch):
    """Live 9/12: «dónde tramito el módulo alimentario», asked inside the CUD topic, was unknown."""
    raw = public_presentation_fixture()
    food = deepcopy(raw["nodes"]["requirements"])
    food.update(id="food", title="Módulo Alimentario", text="El Módulo Alimentario se pide en la oficina de asistencia.")
    raw["nodes"]["food"] = food
    raw["node_evidence"]["food"] = deepcopy(raw["node_evidence"]["requirements"])
    raw["nodes"]["start"]["actions"].append({"code": "2", "label": "Módulo Alimentario", "target": "food"})
    publish_presentation_fixture(environment, raw)
    _, context, revision, _ = pilot._answer(SimpleNamespace(content_type="interactive",
        selection="knowledge:" + publish_presentation_fixture(environment, raw)["revision"][:16] + ":requirements"), {})
    monkeypatch.setattr("services.llm_utils.llamar_llm_para_json_estructurado", lambda *a, **k: {"node_ids": []})
    body, _, _, _ = pilot._answer(SimpleNamespace(content_type="text", text="donde tramito el modulo alimentario"), context)
    assert "El Módulo Alimentario se pide en la oficina de asistencia." in body


def test_a_recent_correction_is_dated_in_words_and_gives_way_before_the_list():
    from datetime import date
    from services.institutional_assistant_whatsapp import updated_notice
    today = date(2026, 12, 30)
    corrected = {"id": "a", "updated_at": "2026-12-28", "updated_by": "correction"}
    # In words: a screen reader says «28/12/2026» digit by digit.
    assert updated_notice([corrected], today) == "Actualizado el 28 de diciembre de 2026."
    # The newest correction of the answer; never a date for what was only loaded, nor for an old correction.
    assert updated_notice([corrected, {"id": "b", "updated_at": "2026-12-29", "updated_by": "correction"}], today) == "Actualizado el 29 de diciembre de 2026."
    assert updated_notice([{"id": "c", "updated_at": "2026-12-28", "updated_by": "publication"}], today) == ""
    assert updated_notice([{"id": "d", "updated_at": "2026-11-01", "updated_by": "correction"}], today) == ""
    assert updated_notice([{"id": "e", "updated_at": "no es una fecha", "updated_by": "correction"}, {"id": "f"}], today) == ""
    line = "Actualizado el 28 de diciembre de 2026."
    acronyms = "Siglas:\n• CUD: Certificado Único de Discapacidad"
    buttons = [{"reply_code": "1", "texto": "Opción"}]
    parts = {"text": "Texto.", "links": [], "notices": "", "acronyms": acronyms, "updated": line}
    body = pilot._compose_menu_answer(parts, buttons)
    # After the text and before the acronyms and the options.
    assert body.index("Texto.") < body.index(line) < body.index("Siglas:") < body.index("1. Opción")
    # Short of room for both, the date gives way first; short of room for either, the list of options stays.
    base = pilot._compose_menu_answer({**parts, "acronyms": "", "updated": ""}, buttons)
    room = 1024 - len(base)
    tight = {**parts, "text": "Texto." + "x" * (room - len(acronyms) - 2)}
    kept = pilot._compose_menu_answer(tight, buttons)
    assert len(kept) <= 1024 and "Siglas:" in kept and line not in kept
    only_date = {**parts, "acronyms": "", "text": "Texto." + "x" * (room - len(line) - 2)}
    assert line in pilot._compose_menu_answer(only_date, buttons)
    full = {**parts, "text": "Texto." + "x" * room}
    assert pilot._compose_menu_answer(full, buttons) == pilot._compose_menu_answer({**full, "acronyms": "", "updated": ""}, buttons)


def test_the_person_sees_read_and_typing_before_the_answer_and_a_failure_never_stops_it(environment):
    order = []
    def signal(url, **kwargs):
        order.append(("sign", kwargs["json"]))
        return SimpleNamespace(status_code=200, content=b'{"success":true}')
    def post(url, **kwargs):
        order.append(("answer", kwargs["json"]))
        return accepted_post()
    raw, signature = encoded(document(mid="wamid.typing1"))
    assert pilot.process(raw, signature, now=NOW, authority=authority, post=post, signal=signal)["accepted"] == 1
    assert [kind for kind, _ in order] == ["sign", "answer"]
    assert order[0][1] == {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.typing1",
                           "typing_indicator": {"type": "text"}}
    # Refused, broken or slow: the answer goes out the same.
    for number, broken in enumerate((lambda url, **kw: SimpleNamespace(status_code=400, content=b"{}"),
                                     lambda url, **kw: (_ for _ in ()).throw(TimeoutError()))):
        sent = []
        raw, signature = encoded(document(mid="wamid.typing-broken%d" % number))
        result = pilot.process(raw, signature, now=NOW, authority=authority, signal=broken,
                               post=lambda url, **kw: sent.append(kw["json"]) or accepted_post())
        assert result["accepted"] == 1 and len(sent) == 1
    # A reaction or a sticker gets no answer, so no sign either (Meta: only if you are going to respond).
    signs = []
    raw, signature = encoded(document(mid="wamid.typing-reaction", content={"type": "reaction",
        "reaction": {"message_id": "wamid.reply1", "emoji": "\U0001F44D"}}))
    pilot.process(raw, signature, now=NOW, authority=authority, post=accepted_post,
                  signal=lambda url, **kw: signs.append(kw) or SimpleNamespace(status_code=200, content=b"{}"))
    assert signs == []
    # Never a message id that is not WhatsApp's own.
    assert pilot.cloud.signal_reading(binding_loader=lambda: pytest.fail("no binding for an invalid id"),
        message_id="otra-cosa", now=NOW, policy_check=lambda *a: True, post=lambda *a, **k: pytest.fail("no POST")) is False


def test_the_menu_opens_the_form_published_from_the_panel_for_its_own_account(environment):
    from flask import current_app
    from sqlalchemy.orm.attributes import flag_modified
    from models import TenantProfile
    saved = {key: current_app.config.get(key) for key in
             ("META_TDF_SANDBOX_FLOW_ID", "META_TDF_SANDBOX_FLOW_DRAFT", "META_TDF_SANDBOX_WABA_ID")}
    tenant = db.session.get(TenantProfile, pilot.TENANT_ID)
    before = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}

    def configure(value):
        tenant.configuracion = {**before, **({"institutional_consult_flow": value} if value is not None else {})}
        flag_modified(tenant, "configuracion"); db.session.commit()
    try:
        current_app.config.update(META_TDF_SANDBOX_FLOW_ID="1168278078982203", META_TDF_SANDBOX_FLOW_DRAFT=True,
                                  META_TDF_SANDBOX_WABA_ID=pilot.TEST_WABA)
        # Nothing published from the panel: the configured form, as a draft on the test number.
        assert pilot._panel_flow_id() == "" and pilot._menu_flow_id() == "1168278078982203"
        # Published in another account: a form belongs to one account, so it is not used here.
        configure({"999999999999": {"flow_id": "900000000000001", "publicado": True}})
        assert pilot._menu_flow_id() == "1168278078982203"
        # Published in this number's account: it comes first, and it is no longer a draft.
        configure({pilot.TEST_WABA: {"flow_id": "900000000000001", "publicado": True}})
        assert pilot._menu_flow_id() == "900000000000001"
        payload = pilot._reply_payload(CONTACT, "Elegí", (pilot.FLOW_MENU,), None)
        parameters = payload["interactive"]["action"]["parameters"]
        assert parameters["flow_id"] == "900000000000001" and parameters.get("mode") != "draft"
        # A new version left half-way keeps the form people already use.
        configure({pilot.TEST_WABA: {"flow_id": "900000000000002", "publicado": False, "sirve": "900000000000001"}})
        assert pilot._menu_flow_id() == "900000000000001"
        configure({pilot.TEST_WABA: {"flow_id": "no-es-un-id", "publicado": True}})
        assert pilot._menu_flow_id() == "1168278078982203"
    finally:
        configure(None)
        current_app.config.update(saved)
