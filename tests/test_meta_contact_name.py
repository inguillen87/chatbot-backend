"""«Me llamo Ana»: the name is remembered for the greeting and for cases."""
import pytest

from models import MunicipioTicket
from tests.test_meta_whatsapp_claim_journey import Person, start_until_review, words
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


@pytest.mark.parametrize("said, name", [("Me llamo Ana", "Ana"), ("hola, soy maría josé", "María José"),
                                        ("mi nombre es Juan Pérez", "Juan Pérez")])
def test_the_name_is_remembered_and_used(study, said, name):
    person = Person(study.environment)
    assert f"Un gusto, {name}" in words(person.says(said))
    assert f"Hola, {name}" in words(person.says("hola"))
    start_until_review(person, where="Rivadavia 300")
    person.taps("reclamo:confirmar", "✅ Confirmar")
    assert MunicipioTicket.query.one().nombre_vecino == name


@pytest.mark.parametrize("not_a_name", ["soy de junin y tengo un problema con la luz", "soy vecino"])
def test_sentences_that_are_not_names_are_not_taken(study, not_a_name):
    reply = words(Person(study.environment).says(not_a_name))
    assert "Un gusto" not in reply
