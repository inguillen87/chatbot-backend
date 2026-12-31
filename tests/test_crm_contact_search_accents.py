"""The contact list of the panel finds a person or a note however the accents were typed."""

from types import SimpleNamespace

from routes.crm.routes import _contact_matches_search


def _contact(**fields):
    base = dict(name=None, phone=None, email=None, external_id=None, whatsapp_id=None, preferences={})
    base.update(fields)
    return SimpleNamespace(**base)


def test_contact_search_folds_accents_case_and_enie_on_both_sides():
    contact = _contact(name="José Gómez Núñez", phone="+54 000 0001", email="persona@example.invalid")

    for typed in ("gomez", "GÓMEZ", "jose", "nunez", "Núñez", "  josé gómez  "):
        assert _contact_matches_search(contact, None, typed), typed
    assert not _contact_matches_search(contact, None, "zzzqqq")


def test_contact_search_still_matches_phone_mail_and_notes():
    contact = _contact(name="Ines", phone="+54 000 0002", email="Ines@Example.invalid",
                       preferences={"last_reason": "Reclamo por iluminación"})
    snapshot = SimpleNamespace(summary_text="Pidió una reparación", last_intent="reclamo")

    assert _contact_matches_search(contact, snapshot, "000 0002")
    assert _contact_matches_search(contact, snapshot, "ines@example")
    assert _contact_matches_search(contact, snapshot, "iluminacion")
    assert _contact_matches_search(contact, snapshot, "REPARACIÓN")
    assert _contact_matches_search(contact, None, "")
    assert _contact_matches_search(contact, None, None)
