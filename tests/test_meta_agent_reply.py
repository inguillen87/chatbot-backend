"""A person of the team answers a citizen on Meta inside the 24 h customer-service window."""
import dataclasses
import json
from types import SimpleNamespace

import pytest

from models import WhatsAppOutboundAttempt, db
from services import whatsapp_inbound_worker as worker
from services.meta_whatsapp_outbox import (AGENT_REPLY_KIND, RUNTIME_EXTENSION, MetaAgentReplyUnavailable,
                                           stage_meta_agent_reply)
from tests.test_meta_whatsapp_claim_journey import Person
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_outbox import CONTACT
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


@pytest.fixture
def sent(study):
    env = study.environment
    posts = []

    def post(method, url, **kwargs):
        posts.append(kwargs.get("json"))
        return SimpleNamespace(status_code=200, content=json.dumps(
            {"messaging_product": "whatsapp", "contacts": [{"wa_id": CONTACT.lstrip("+")}],
             "messages": [{"id": f"wamid.agent/{len(posts)}+="}]}).encode())

    env.app.config["META_WHATSAPP_OUTBOUND_ENABLED"] = True
    env.app.extensions[RUNTIME_EXTENSION] = dataclasses.replace(env.app.extensions[RUNTIME_EXTENSION], post=post)
    return posts


def _drain(env):
    for _ in range(20):
        result = worker.dispatch_next_whatsapp_outbound_attempt(tenant_id=env.tenant.id)
        if result is None or getattr(result, "status", None) in {None, "idle", "empty"}:
            break


def test_a_team_reply_reaches_the_person_inside_the_window(study, sent):
    env = study.environment
    Person(env).says("hola")
    _drain(env)
    before = len(sent)
    attempt_id = stage_meta_agent_reply(tenant_id=env.tenant.id, recipient_phone=CONTACT,
                                        body="Hola, soy Laura del municipio. Ya mandamos una cuadrilla.",
                                        reply_key="reply-event-0001")
    db.session.commit()
    row = WhatsAppOutboundAttempt.query.filter_by(attempt_id=attempt_id).one()
    assert row.payload_json["authorization_kind"] == AGENT_REPLY_KIND and row.sequence_no >= 1001
    again = stage_meta_agent_reply(tenant_id=env.tenant.id, recipient_phone=CONTACT, body="otro",
                                   reply_key="reply-event-0001")
    assert again == attempt_id, "the same reply is never staged twice"
    _drain(env)
    db.session.expire_all()
    assert WhatsAppOutboundAttempt.query.filter_by(attempt_id=attempt_id).one().status == "accepted"
    assert sent[before:] and sent[-1]["text"]["body"].startswith("Hola, soy Laura")


def test_outside_the_window_a_template_is_needed(study, sent):
    env = study.environment
    Person(env).says("hola")
    env.clock[0] += 25 * 3600
    with pytest.raises(MetaAgentReplyUnavailable):
        stage_meta_agent_reply(tenant_id=env.tenant.id, recipient_phone=CONTACT, body="Hola",
                               reply_key="reply-event-0002")


def test_someone_who_never_wrote_cannot_be_messaged(study, sent):
    with pytest.raises(MetaAgentReplyUnavailable):
        stage_meta_agent_reply(tenant_id=study.environment.tenant.id, recipient_phone="+5491100000000",
                               body="Hola", reply_key="reply-event-0003")



def test_a_reply_from_the_claims_panel_goes_out_through_meta(study, sent):
    from models import MunicipioTicket, MunicipioTicketReplyEvent
    from services.ticket_service import ServicioTickets
    from tests.test_meta_whatsapp_claim_journey import start_until_review

    env = study.environment
    env.app.config["META_WHATSAPP_QUEUE_TENANT_IDS"] = str(env.tenant.id)
    person = Person(env)
    start_until_review(person)
    person.taps("reclamo:confirmar", "✅ Confirmar")
    _drain(env)
    ticket = MunicipioTicket.query.one()
    actor = env.owner
    result = ServicioTickets().crear_respuesta_municipio(
        ticket, {"body": "Hola, ya enviamos la cuadrilla. Mañana queda arreglado.",
                 "actor_user_id": actor.id, "requested_channels": ["whatsapp"]},
        idempotency_key="panel-reply-0001", idempotency_tenant_id=env.tenant.id, reply_actor=actor)
    record = MunicipioTicketReplyEvent.query.one()
    assert record.whatsapp_policy_snapshot["provider"] == "meta" and result["effects_queued"]
    _drain(env)
    assert sent[-1]["text"]["body"].startswith("Hola, ya enviamos la cuadrilla")
