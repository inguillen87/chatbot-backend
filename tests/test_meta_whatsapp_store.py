"""The WhatsApp store on an organization's own Meta number, through the production worker and outbox."""
import hashlib
import hmac
import json

import pytest

from models import CatalogoItem, MarketOrder, WhatsAppInboundTurn, WhatsAppOutboundAttempt, db
from services import whatsapp_inbound_worker as worker
from services.meta_whatsapp_runtime import APP_SECRETS_KEY
from routes.meta_whatsapp_callback import meta_whatsapp_callback_bp
from tests.test_meta_whatsapp_outbox import APP, CONTACT, PHONE, WABA, environment  # noqa: F401

FLOW_ID = "1234567890123456"
_seq = {"n": 0}


def _post(env, message):
    _seq["n"] += 1
    message_id = f"wamid.STORE{_seq['n']:08d}"
    message = {"id": message_id, "from": CONTACT, "timestamp": str(env.now - 30), **message}
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": PHONE}, "messages": [message]}
    doc = {"object": "whatsapp_business_account", "entry": [{"id": WABA, "changes": [
        {"field": "messages", "value": value}]}]}
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    secret = env.app.config[APP_SECRETS_KEY][APP].encode()
    signature = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    response = env.app.test_client().post(f"/webhook/meta/whatsapp/{APP}", data=raw,
        content_type="application/json", headers={"X-Hub-Signature-256": signature})
    assert response.status_code == 200, response.get_json()
    db.session.commit()
    report = worker.process_whatsapp_inbound_stream(tenant_id=env.tenant.id, limit=1)
    assert report["completed"] == 1, report
    row = WhatsAppInboundTurn.query.filter_by(provider="meta", provider_message_sid=message_id).one()
    attempt = WhatsAppOutboundAttempt.query.filter_by(inbound_turn_id=row.id).one()
    # What the outbox would send must pass the same checks the dispatcher runs.
    assert worker.dispatch_next_whatsapp_outbound_attempt(tenant_id=env.tenant.id).status == "accepted"
    return attempt.payload_json["message"]


def text(env, body):
    return _post(env, {"type": "text", "text": {"body": body}})


def button(env, reply_id, title="x"):
    return _post(env, {"type": "interactive", "interactive": {"type": "button_reply",
                                                              "button_reply": {"id": reply_id, "title": title}}})


def flow(env, answers):
    return _post(env, {"type": "interactive", "interactive": {"type": "nfm_reply", "nfm_reply": {
        "name": "flow", "body": "Sent", "response_json": json.dumps({"flow_token": "tienda", **answers})}}})


@pytest.fixture
def store(environment):
    env = environment
    env.app.config.update(
        META_WHATSAPP_CALLBACK_ENABLED=True,
        META_WHATSAPP_CALLBACK_VERIFY_TOKENS={APP: "synthetic-callback-token"},
        META_WHATSAPP_CALLBACK_CANARY_RECIPIENTS_JSON=json.dumps([
            {"app_id": APP, "waba_id": WABA, "phone_number_id": PHONE, "tenant_id": env.tenant.id, "contact": CONTACT}]),
        META_WHATSAPP_INBOUND_WORKER_ENABLED=True,
        DOMAIN_EFFECT_OUTBOX_MODE="queue",
        DOMAIN_EFFECT_OUTBOX_SECRET="synthetic-domain-outbox-" + "x" * 32,
        DOMAIN_EFFECT_OUTBOX_TENANT_IDS=str(env.tenant.id),
    )
    env.app.register_blueprint(meta_whatsapp_callback_bp)
    env.tenant.tipo = env.owner.tipo_chat = "municipio"
    env.tenant.municipio_id, env.tenant.pyme_id = env.owner.id, None
    env.tenant.configuracion = {"whatsapp_store": {"enabled": True, "flow_id": FLOW_ID}}
    kit = CatalogoItem(user_id=env.owner.id, tenant_id=env.tenant.id, nombre="Kit escolar",
                       categoria="Educación", modalidad="canje", precio_puntos=1500, disponible=True)
    db.session.add(kit)
    db.session.commit()
    return env, kit


def test_any_organization_runs_its_own_store_on_its_own_number(store):
    env, kit = store
    opened = text(env, "TIENDA")
    assert opened["interactive"]["type"] == "flow"
    assert opened["interactive"]["action"]["parameters"]["flow_id"] == FLOW_ID

    added = flow(env, {"producto": f"p{kit.id}"})
    assert added["interactive"]["type"] == "button"
    assert [b["reply"]["title"] for b in added["interactive"]["action"]["buttons"]] == [
        "Enviar pedido", "Seguir eligiendo", "Ver pedido"]

    sent = button(env, "tienda:listo", "Enviar pedido")
    assert sent["interactive"]["type"] == "cta_url"
    assert sent["interactive"]["action"]["parameters"]["display_text"] == "Ver mi código"
    order = MarketOrder.query.filter_by(tenant_id=env.tenant.id).one()
    assert order.status == "pending"
    # The person is a per-organization pseudonym: the number is not stored with the order.
    assert CONTACT not in (order.contact_key or "") and CONTACT not in json.dumps(order.metadata_payload or {})


def test_the_store_stays_off_until_the_organization_turns_it_on(store):
    env, _ = store
    env.tenant.configuracion = {}
    db.session.commit()
    stray = button(env, "tienda:listo", "Enviar pedido")
    assert stray["type"] == "text" and "MENÚ" in stray["text"]["body"]
    assert MarketOrder.query.count() == 0
