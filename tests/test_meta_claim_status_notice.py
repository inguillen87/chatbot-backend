"""Status notice and «¿Cómo te atendimos?» on Meta WhatsApp, rating stored once."""
from models import MunicipioTicket, TicketSatisfaccion, db
from services.meta_claim_status_notice import notify_meta_claim_status, parse_rating
from tests.test_meta_agent_reply import _drain, sent  # noqa: F401 (fixture)
from tests.test_meta_whatsapp_claim_journey import Person, start_until_review, words
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


def _registered(env):
    env.app.config["META_WHATSAPP_QUEUE_TENANT_IDS"] = str(env.tenant.id)
    person = Person(env)
    start_until_review(person)
    person.taps("reclamo:confirmar", "✅ Confirmar")
    _drain(env)
    return person, MunicipioTicket.query.one()


def test_resolving_sends_the_notice_with_the_rating_question_and_the_answer_is_stored(study, sent):
    env = study.environment
    person, ticket = _registered(env)
    ticket.estado = "resuelto"
    db.session.commit()
    assert notify_meta_claim_status(ticket, "resuelto") is True
    _drain(env)
    notice = sent[-1]["text"]["body"]
    assert f"M-{ticket.nro_ticket}" in notice and "Cómo te atendimos" in notice

    thanks = words(person.says("5"))
    assert "Gracias" in thanks and "5 de 5" in thanks
    stored = TicketSatisfaccion.query.filter_by(ticket_id=ticket.id, tipo="municipio").one()
    assert stored.puntuacion == 10
    again = words(person.says("1"))
    assert TicketSatisfaccion.query.count() == 1 and "Calificaste" not in again


def test_an_in_progress_notice_does_not_ask_for_a_rating(study, sent):
    env = study.environment
    _, ticket = _registered(env)
    ticket.estado = "en_proceso"
    db.session.commit()
    assert notify_meta_claim_status(ticket, "en_proceso") is True
    _drain(env)
    assert "Cómo te atendimos" not in sent[-1]["text"]["body"]


def test_ratings_are_understood_as_numbers_emojis_or_words():
    assert [parse_rating(x) for x in ("5", "😀", "muy mal", "Regular.", "hola", "7")] == [5, 5, 1, 3, None, None]
