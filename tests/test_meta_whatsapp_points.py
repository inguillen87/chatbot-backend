"""Welcome points once per number, balance and redemption with confirmation on Meta WhatsApp."""
import pytest
from sqlalchemy.orm.attributes import flag_modified

from models import db
from models_memory import LoyaltyAccount, PointsLedger
from tests.test_meta_whatsapp_claim_journey import Person, buttons, words
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


@pytest.fixture(autouse=True)
def _gift_on(study):
    env = study.environment
    env.tenant.configuracion = {**env.tenant.configuracion, "rewards_rules": {"welcome_points": 100}}
    flag_modified(env.tenant, "configuracion")
    db.session.commit()


def _rows(message):
    return message["interactive"]["action"]["sections"][0]["rows"]


def test_the_first_hello_gives_welcome_points_once(study):
    person = Person(study.environment)
    first = words(person.says("hola"))
    assert "100 puntos" in first and "PUNTOS" in first
    again = words(person.says("hola"))
    assert "puntos de bienvenida" not in again
    assert PointsLedger.query.filter_by(reason="welcome").count() == 1
    assert LoyaltyAccount.query.one().balance == 100


def test_points_show_the_balance_and_a_redemption_needs_confirmation(study):
    person = Person(study.environment)
    person.says("hola")
    listing = person.says("puntos")
    assert "100 puntos" in words(listing)
    rows = _rows(listing[-1])
    raffle = next(r for r in rows if r["id"] == "canje:demo_sorteo")
    confirm = person.taps(raffle["id"], raffle["title"])
    assert buttons(confirm[-1]) == ["canjeok:demo_sorteo", "menu:puntos"]
    assert LoyaltyAccount.query.one().balance == 100, "nothing is spent before confirming"
    done = words(person.taps("canjeok:demo_sorteo", "✅ Sí, canjear"))
    assert "Tu código" in done and "50 puntos" in done
    assert LoyaltyAccount.query.one().balance == 50


def test_not_enough_points_is_explained_without_spending(study):
    person = Person(study.environment)
    person.says("hola")
    reply = words(person.taps("canje:demo_comercio", "Descuento"))
    assert "necesitás 200" in reply and LoyaltyAccount.query.one().balance == 100


def test_the_organization_can_turn_the_gift_off(study):
    env = study.environment
    env.tenant.configuracion = {**env.tenant.configuracion, "rewards_rules": {"welcome_points": 0}}
    flag_modified(env.tenant, "configuracion")
    db.session.commit()
    first = words(Person(env).says("hola"))
    assert "puntos de bienvenida" not in first and PointsLedger.query.count() == 0
