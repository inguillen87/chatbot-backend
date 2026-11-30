"""Full Meta WhatsApp claim journeys for Junín, end to end through the signed callback and worker.

hola → Iniciar reclamo → category list → what happens → where → review with
Confirmar/Cancelar buttons → ticket with number and PIN.
"""
import hashlib
import hmac
import json
import re

import pytest

from models import MunicipioTicket, WhatsAppInboundTurn, WhatsAppOutboundAttempt, db
from services import whatsapp_inbound_worker as worker
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401 (fixture)
from tests.test_meta_whatsapp_inbound_worker import APP_SECRETS_KEY
from tests.test_meta_whatsapp_outbox import APP, CONTACT, PHONE, WABA
from tests.test_meta_whatsapp_survey_journey import context, study  # noqa: F401 (fixture)


class Person:
    """One WhatsApp user writing to Junín; every message is later than the previous one."""

    def __init__(self, env):
        self.env, self.n = env, 0
        # Meta stamps each message in the past; the server clock follows the conversation.
        env.clock[0] = env.now - 600

    def _deliver(self, kind, payload):
        env = self.env
        self.n += 1
        env.clock[0] += 5
        message = {"id": f"wamid.claimjourney/{self.n}+=", "from": CONTACT,
                   "timestamp": str(env.clock[0]), "type": kind, kind: payload}
        doc = {"object": "whatsapp_business_account", "entry": [{"id": WABA, "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp", "metadata": {"phone_number_id": PHONE}, "messages": [message]}}]}]}
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
        signature = "sha256=" + hmac.new(env.app.config[APP_SECRETS_KEY][APP].encode(), raw, hashlib.sha256).hexdigest()
        response = env.app.test_client().post(f"/webhook/meta/whatsapp/{APP}", data=raw, content_type="application/json",
                                              headers={"X-Hub-Signature-256": signature})
        assert response.status_code == 200, response.get_json()
        db.session.commit()
        env.clock[0] += 1
        result = worker.process_whatsapp_inbound_stream(tenant_id=env.tenant.id, limit=1)
        assert result["completed"] == 1, result
        row = WhatsAppInboundTurn.query.filter_by(provider="meta", provider_message_sid=message["id"]).one()
        self.row = row
        return [a.payload_json["message"] for a in
                WhatsAppOutboundAttempt.query.filter_by(inbound_turn_id=row.id).order_by(WhatsAppOutboundAttempt.id)]

    def says(self, text):
        return self._deliver("text", {"body": text})

    def taps(self, reply_id, title="Opción"):
        kind = "list_reply" if reply_id.startswith(("reclamo_cat:", "encuesta:", "news:", "knowledge:")) else "button_reply"
        return self._deliver("interactive", {"type": kind, kind: {"id": reply_id, "title": title}})

    def shares_location(self, lat, lon):
        return self._deliver("location", {"latitude": lat, "longitude": lon})

    def state(self):
        db.session.expire_all()
        data = context(self.row).context_data
        return ((data.get("contexto_municipio_v2") or {}).get("reclamo_flow_v2") or {}).get("state")


def words(messages):
    out = []
    for m in messages:
        if m["type"] == "text":
            out.append(m["text"]["body"])
        elif m["type"] == "interactive":
            out.append(m["interactive"]["body"]["text"])
    return "\n".join(out)


def buttons(message):
    assert message["type"] == "interactive" and message["interactive"]["type"] == "button", message
    return [b["reply"]["id"] for b in message["interactive"]["action"]["buttons"]]


def start_until_review(person, *, description="Hay un pozo enorme que rompe los autos",
                       where="Av. Arias 245, Junín"):
    welcome = person.says("hola")
    assert [m["type"] for m in welcome][:3] == ["text", "sticker", "interactive"]
    assert "menu:reclamo" in buttons(welcome[2])

    categories = person.taps("menu:reclamo", "Iniciar reclamo")
    assert person.state() == "ESPERANDO_CATEGORIA"
    rows = categories[-1]["interactive"]["action"]["sections"][0]["rows"]
    chosen = next(r for r in rows if r["title"] == "Bacheo")
    asked = person.taps(chosen["id"], chosen["title"])
    assert person.state() == "ESPERANDO_DESCRIPCION" and "qué está pasando" in words(asked)

    asked = person.says(description)
    assert person.state() == "ESPERANDO_DIRECCION" and "Bacheo" in words(asked) and "Dónde" in words(asked)

    if where is None:
        return asked
    review = person.says(where)
    assert person.state() == "ESPERANDO_CONFIRMACION"
    assert buttons(review[-1]) == ["reclamo:confirmar", "reclamo:cancelar"]
    text = words(review)
    assert "Bacheo" in text and description in text and where in text
    return review


def assert_registered(person, receipt, *, description, where):
    assert MunicipioTicket.query.count() == 1
    ticket = MunicipioTicket.query.one()
    assert ticket.categoria == "Bacheo"
    assert ticket.detalles == description and ticket.pregunta == description
    if where:
        assert ticket.direccion == where
    assert ticket.canal_ingreso == "whatsapp"
    assert re.fullmatch(r"\d{6}", ticket.consulta_pin or "")
    text = words(receipt)
    assert str(ticket.nro_ticket) in text and ticket.consulta_pin in text, text
    assert person.state() is None
    return ticket


def test_tapping_confirmar_registers_the_claim_with_category_description_and_address(study):
    person = Person(study.environment)
    start_until_review(person)
    receipt = person.taps("reclamo:confirmar", "✅ Confirmar")
    assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos",
                      where="Av. Arias 245, Junín")


@pytest.mark.parametrize("typed", ["CONFIRMAR", "confirmar", "Sí", "dale"])
def test_typing_confirmar_without_the_code_registers_the_claim(study, typed):
    person = Person(study.environment)
    start_until_review(person)
    receipt = person.says(typed)
    assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos",
                      where="Av. Arias 245, Junín")


def test_anything_else_at_review_keeps_the_draft_and_repeats_the_buttons(study):
    person = Person(study.environment)
    start_until_review(person)
    again = person.says("2364123456")
    assert person.state() == "ESPERANDO_CONFIRMACION" and MunicipioTicket.query.count() == 0
    assert buttons(again[-1]) == ["reclamo:confirmar", "reclamo:cancelar"]


def test_cancelar_discards_the_draft_and_nothing_is_registered(study):
    person = Person(study.environment)
    start_until_review(person)
    reply = person.taps("reclamo:cancelar", "❌ Cancelar")
    assert "cancelé el borrador" in words(reply) and MunicipioTicket.query.count() == 0
    assert person.state() is None
    late = person.taps("reclamo:confirmar", "✅ Confirmar")
    assert MunicipioTicket.query.count() == 0 and "ya no está activo" in words(late)


def test_sharing_the_location_instead_of_typing_the_address(study):
    person = Person(study.environment)
    start_until_review(person, where=None)
    review = person.shares_location(-34.5871, -60.9455)
    assert person.state() == "ESPERANDO_CONFIRMACION"
    assert buttons(review[-1]) == ["reclamo:confirmar", "reclamo:cancelar"]
    receipt = person.taps("reclamo:confirmar", "✅ Confirmar")
    ticket = assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos", where=None)
    assert round(float(ticket.latitud), 4) == -34.5871 and round(float(ticket.longitud), 4) == -60.9455


def test_the_claim_can_be_followed_after_it_is_registered(study):
    person = Person(study.environment)
    start_until_review(person)
    person.taps("reclamo:confirmar", "✅ Confirmar")
    after = person.says("hola")
    assert after, "the person always gets an answer after registering"


@pytest.mark.parametrize("greeting", ["hola", "menú"])
def test_a_greeting_mid_draft_offers_to_continue_or_cancel(study, greeting):
    person = Person(study.environment)
    start_until_review(person, where=None)
    offer = person.says(greeting)
    assert buttons(offer[-1]) == ["reclamo:seguir", "reclamo:cancelar"]
    assert person.state() == "ESPERANDO_DIRECCION"
    resumed = person.taps("reclamo:seguir", "▶️ Seguir reclamo")
    assert "Dónde ocurre" in words(resumed) and person.state() == "ESPERANDO_DIRECCION"
    review = person.says("Av. Arias 245, Junín")
    assert buttons(review[-1]) == ["reclamo:confirmar", "reclamo:cancelar"]
    receipt = person.says("CONFIRMAR")
    assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos",
                      where="Av. Arias 245, Junín")


def test_cancel_from_the_greeting_offer_then_the_full_menu_comes_back(study):
    person = Person(study.environment)
    start_until_review(person, where=None)
    person.says("hola")
    person.taps("reclamo:cancelar", "❌ Cancelar reclamo")
    assert person.state() is None and MunicipioTicket.query.count() == 0
    welcome = person.says("hola")
    assert "menu:reclamo" in buttons(welcome[2])


def test_mis_reclamos_lists_only_this_numbers_claims_with_their_status(study):
    person = Person(study.environment)
    welcome = person.says("hola")
    assert "menu:mis_reclamos" in buttons(welcome[2])
    empty = person.taps("menu:mis_reclamos", "Mis reclamos")
    assert "No encontré reclamos" in words(empty)

    start_until_review(person)
    person.taps("reclamo:confirmar", "✅ Confirmar")
    ticket = MunicipioTicket.query.one()
    for ask in ("mis reclamos", "¿Estado de mi reclamo?", "como va mi reclamo"):
        listing = words(person.says(ask))
        assert f"M-{ticket.nro_ticket}" in listing and "Bacheo" in listing and "Estado:" in listing, ask
        assert ticket.consulta_pin not in listing
    tapped = words(person.taps("menu:mis_reclamos", "Mis reclamos"))
    assert f"M-{ticket.nro_ticket}" in tapped

    ticket.telefono_vecino = "+5490000000000"
    db.session.commit()
    assert "No encontré reclamos" in words(person.says("mis reclamos"))


def test_resuming_an_expired_review_shows_it_fresh_and_one_tap_registers(study):
    env = study.environment
    person = Person(env)
    env.clock[0] = env.now - 1500
    start_until_review(person)
    env.clock[0] += 700  # the person comes back after the 10-minute review expired
    person.says("hola")
    review = person.taps("reclamo:seguir", "▶️ Seguir reclamo")
    assert buttons(review[-1]) == ["reclamo:confirmar", "reclamo:cancelar"] and "Revisá tu reclamo" in words(review)
    receipt = person.taps("reclamo:confirmar", "✅ Confirmar")
    assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos",
                      where="Av. Arias 245, Junín")
@pytest.mark.parametrize("said, stored", [
    ("Rivadavia y Arias", "Rivadavia y Arias"),
    ("en la esquina de Rivadavia y Arias", "Rivadavia y Arias"),
    ("Rivadavia esq. Arias", "Rivadavia y Arias"),
    ("cruce de Arias con Rivadavia", "Arias y Rivadavia"),
    ("Arias entre Rivadavia y Primera Junta", "Arias entre Rivadavia y Primera Junta"),
    ("frente a la plaza 25 de Mayo", "frente a la plaza 25 de Mayo"),
])
def test_corners_between_streets_and_landmarks_are_understood(study, said, stored):
    person = Person(study.environment)
    start_until_review(person, where=None)
    review = person.says(said)
    assert person.state() == "ESPERANDO_CONFIRMACION", words(review)
    assert stored in words(review)
    receipt = person.taps("reclamo:confirmar", "✅ Confirmar")
    assert_registered(person, receipt, description="Hay un pozo enorme que rompe los autos", where=stored)


@pytest.mark.parametrize("vague", ["acá", "en mi casa", "la plaza"])
def test_a_vague_place_gets_clear_examples_and_the_draft_waits(study, vague):
    person = Person(study.environment)
    start_until_review(person, where=None)
    help_text = words(person.says(vague))
    assert person.state() == "ESPERANDO_DIRECCION"
    assert "Rivadavia y Arias" in help_text and "Ubicación" in help_text and "audio" in help_text
    review = person.says("Rivadavia 300")
    assert buttons(review[-1]) == ["reclamo:confirmar", "reclamo:cancelar"]


def test_shared_location_review_shows_a_map_link(study):
    person = Person(study.environment)
    start_until_review(person, where=None)
    review = person.shares_location(-34.5871, -60.9455)
    assert "maps.google.com/?q=-34.587100,-60.945500" in words(review)
