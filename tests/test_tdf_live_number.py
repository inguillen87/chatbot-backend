"""The institution's real number answers anybody with the same assistant; the test number is unchanged."""
import json
from types import SimpleNamespace

import pytest
from flask import current_app

from models import MessagingEventLedger, ProviderConnection, ProviderSender, db
from services import meta_whatsapp_cloud as cloud
from services import tdf_meta_sandbox as pilot
from services import tenant_provider_credentials  # noqa: F401  (vault contract)
from tests import test_tdf_meta_sandbox as base
from tests.test_tdf_meta_sandbox import environment, greeting_opens_menu, no_voice_head_start  # noqa: F401

WABA, PHONE = "3300000000000001", "4400000000000001"
ANYONE = "5492964000001"


@pytest.fixture
def live(environment):  # noqa: F811
    app = environment.app
    app.config.update(META_TDF_LIVE_ENABLED=True, META_TDF_LIVE_WABA_ID=WABA, META_TDF_LIVE_PHONE_NUMBER_ID=PHONE)
    connection = ProviderConnection(tenant_id=46, provider="meta", channel="whatsapp", environment="production",
        status="connected", external_app_id=pilot.TEST_APP, external_account_id=WABA,
        credentials_ref=base.vault.VAULT_REF, config={})
    db.session.add(connection); db.session.flush()
    connection.config = {base.vault.PRIVATE_CONFIG_KEY: base.vault.seal_token(connection=connection, tenant_id=46,
        access_token=base.TOKEN, revision=1, expires_at=base.NOW + 3600, now=base.NOW, app_config=app.config)}
    db.session.add(ProviderSender(tenant_id=46, provider_connection_id=connection.id, channel="whatsapp",
                                  phone_number_id=PHONE, waba_id=WABA, status="ONLINE"))
    db.session.commit()
    return environment


def _doc(**kwargs):
    doc = base.document(contact=kwargs.pop("contact", ANYONE), **kwargs)
    doc["entry"][0]["id"] = WABA
    doc["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = PHONE
    return doc


def _authority(sender, credential):
    return cloud.VerifiedMetaAuthority(sender, credential.revision, "v25.0", base.NOW, base.NOW + 60, True, True)


def _process(doc, sent, live=True):
    raw, signature = base.encoded(doc)
    def post(url, **kwargs):
        sent.append((url, kwargs["json"]))
        return SimpleNamespace(status_code=200, content=json.dumps(
            {"messaging_product": "whatsapp", "messages": [{"id": f"wamid.live{len(sent)}"}]}).encode())
    return pilot.process(raw, signature, now=base.NOW, authority=_authority, post=post, live=live)


def test_anybody_gets_an_answer_from_the_real_number(live):
    sent = []
    assert _process(_doc(), sent)["accepted"] == 1
    url, payload = sent[0]
    assert f"/{PHONE}/messages" in url and payload["to"] == ANYONE
    assert _process(_doc(), sent)["replayed"] == 1 and len(sent) == 1
    row = MessagingEventLedger.query.filter_by(event_type="tdf_sandbox_reply").one()
    assert ANYONE not in json.dumps([row.metadata_json, row.request_id, row.payload])
    # The test number keeps its closed list.
    with pytest.raises(pilot.PilotError) as closed:
        _process(base.document(contact=ANYONE, mid="wamid.t"), [], live=False)
    assert closed.value.code == "tdf_sandbox_recipient_not_allowed"


def test_the_shop_and_the_test_flow_never_reach_the_real_number(live):
    current_app.config.update(META_TDF_SANDBOX_FLOW_ID="1168278078982203", META_TDF_SANDBOX_FLOW_DRAFT=True)
    sent = []
    _process(_doc(content={"type": "text", "text": {"body": "menú"}}), sent)
    assert sent[0][1].get("interactive", {}).get("type") != "flow"
    assert pilot.market_store.enabled() is False


def test_it_is_off_unless_switched_on_with_a_number_that_is_not_the_test_one(live):
    config = current_app.config
    for change in ({"META_TDF_LIVE_ENABLED": False}, {"META_TDF_LIVE_WABA_ID": ""},
                   {"META_TDF_LIVE_PHONE_NUMBER_ID": pilot.TEST_PHONE}, {"META_TDF_LIVE_WABA_ID": pilot.TEST_WABA},
                   {"META_TDF_LIVE_PHONE_NUMBER_ID": "no-es-un-id"}):
        before = {key: config[key] for key in change}
        config.update(change)
        assert pilot.live_number(config) is None
        with pytest.raises(pilot.PilotError):
            _process(_doc(mid="wamid.off"), [])
        config.update(before)


def test_switching_it_off_stops_the_send_already_on_its_way(live):
    sent = []
    def turned_off(sender, credential):
        current_app.config["META_TDF_LIVE_ENABLED"] = False
        return _authority(sender, credential)
    raw, signature = base.encoded(_doc())
    result = pilot.process(raw, signature, now=base.NOW, authority=turned_off, live=True,
                           post=lambda *a, **k: sent.append(1))
    assert result["accepted"] == 0 and sent == []


def test_the_callback_sends_each_number_to_its_own_path(live, monkeypatch):
    seen = []
    monkeypatch.setattr(pilot, "process", lambda raw, sig, live=False: seen.append(live) or {"ok": True})
    monkeypatch.setattr("routes.meta_whatsapp_callback.process_signed_post",
                        lambda *a: seen.append("others") or ("{}", 200))
    def post(phone):
        doc = _doc()
        doc["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = phone
        raw, signature = base.encoded(doc)
        return live.client.post("/webhook/meta/tdf-sandbox", data=raw, content_type="application/json",
                                headers={"X-Hub-Signature-256": signature}).status_code
    assert [post(PHONE), post(pilot.TEST_PHONE), post("5500000000000009")] == [200, 200, 200]
    assert seen == [True, False, "others"]
    current_app.config["META_TDF_LIVE_ENABLED"] = False
    post(PHONE)
    assert seen[-1] == "others"          # off: exactly today's behaviour


@pytest.mark.parametrize("content,answered", [
    ({"type": "image", "image": {"id": "778899", "mime_type": "image/jpeg", "sha256": "x"}}, True),
    ({"type": "document", "document": {"id": "778899", "filename": "certificado.pdf"}}, True),
    ({"type": "sticker", "sticker": {"id": "778899", "mime_type": "image/webp", "sha256": "x", "animated": False}}, False),
    ({"type": "reaction", "reaction": {"message_id": "wamid.reply1", "emoji": "👍"}}, False),
    ({"type": "unsupported", "errors": [{"code": 131051, "title": "Message type unknown"}]}, False),
])
@pytest.mark.parametrize("on_live", [True, False])
def test_what_people_send_besides_text_is_never_refused(live, content, answered, on_live):
    """A refusal made Meta resend it for days while the person got silence."""
    sent = []
    doc = _doc(content=content, mid="wamid.other") if on_live else base.document(content=content, mid="wamid.other")
    result = _process(doc, sent, live=on_live)
    assert result["accepted"] == (1 if answered else 0) and len(sent) == (1 if answered else 0)
    if answered:
        assert "no puedo abrir fotos" in base.sent_body(sent[0][1])
        rows = json.dumps([[r.metadata_json, r.payload] for r in MessagingEventLedger.query.all()])
        assert "778899" not in rows and "certificado" not in rows
    # Later, the conversation goes on normally.
    follow = _doc(mid="wamid.next") if on_live else base.document(mid="wamid.next")
    assert _process(follow, sent, live=on_live)["accepted"] == 1


def test_the_board_counts_the_real_number_and_never_the_test_one(live):
    from models import AnalyticsEventV2
    def counted():
        return [(row.event_name, row.channel, dict(row.metadata_payload), row.user_id, row.anon_id)
                for row in AnalyticsEventV2.query.filter_by(tenant_id=46).all()]
    sent = []
    _process(_doc(content={"type": "text", "text": {"body": "menú"}}), sent)
    before = counted()
    offered = json.dumps(sent[-1][1])
    import re
    topic = re.search(r"knowledge:[0-9a-f]{16}:[A-Za-z0-9_.-]+", offered)
    assert topic, offered
    _process(_doc(mid="wamid.tap", content={"type": "interactive", "interactive": {
        "type": "list_reply", "list_reply": {"id": topic.group(0), "title": "Tema"}}}), sent)
    rows = [row for row in counted() if row not in before]
    assert len(rows) == 1, rows
    name, channel, payload, user, anon = rows[0]
    assert (name, channel, user, anon) == ("institutional_assistant.visit", "whatsapp", None, None)
    assert payload == {"node": topic.group(0).split(":")[2], "revision": topic.group(0).split(":")[1]}
    assert ANYONE not in json.dumps(rows)
    total = len(counted())
    _process(base.document(content={"type": "text", "text": {"body": "menú"}}, mid="wamid.test"), sent, live=False)
    assert len(counted()) == total
