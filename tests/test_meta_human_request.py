"""«Hablar con una persona»: a case in the claims CRM that the team answers through this chat."""
from models import MunicipioTicket
from tests.test_meta_whatsapp_claim_journey import Person, words
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


def test_asking_for_a_person_opens_one_case_with_the_topic(study):
    person = Person(study.environment)
    ask = words(person.says("quiero hablar con una persona"))
    assert "Contame" in ask and MunicipioTicket.query.count() == 0
    done = words(person.says("Necesito saber cómo pedir una poda en mi vereda"))
    ticket = MunicipioTicket.query.one()
    assert ticket.categoria == "Atención personalizada" and "poda" in ticket.detalles
    assert ticket.canal_ingreso == "whatsapp" and f"M-{ticket.nro_ticket}" in done
    assert "este mismo chat" in done
    more = words(person.says("Es urgente porque la rama toca los cables"))
    assert MunicipioTicket.query.count() == 1 and more


def test_the_menu_row_and_cancel(study):
    person = Person(study.environment)
    assert "Contame" in words(person.taps("menu:humano", "Hablar con una persona"))
    assert "no abrí ningún pedido" in words(person.says("cancelar"))
    assert MunicipioTicket.query.count() == 0
