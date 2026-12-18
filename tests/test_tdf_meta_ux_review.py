"""UX review of the WhatsApp channel (16/12): the reviewer's own journey, replayed.

«Hola» → topic → «Vigencia» → «6» → «9», on a menu numbered with a gap like the published one."""
from copy import deepcopy

import pytest

from services import tdf_meta_sandbox as pilot
from tests.test_tdf_meta_sandbox import (accepted_post, document, environment, public_presentation_fixture,  # noqa: F401
                                         process, publish_presentation_fixture, sent_body, text_document)


def fixture():
    raw = public_presentation_fixture()
    evidence = raw["node_evidence"]["requirements"]
    leaf = lambda node_id, title, text, actions: {"id": node_id, "title": title, "text": text, "actions": actions}
    back = [{"code": "0", "label": "🤝 Contacto y ayuda", "target": "contacts"}, {"code": "9", "label": "⌂ Volver al menú", "target": "start"}]
    raw["nodes"].update({
        "start": leaf("start", "Inicio", "Elegí una consulta.", [
            {"code": "1", "label": "🪪 Certificados: CUD y CMO", "target": "documentation"},
            {"code": "0", "label": "🤝 Contactos por ciudad", "target": "contacts"}]),
        "documentation": leaf("documentation", "Documentación", "Elegí qué necesitás. Confirmá los requisitos con el equipo de tu ciudad.", [
            {"code": "1", "label": "🪪 Tramitar CUD", "target": "requirements"},
            {"code": "2", "label": "📅 Vigencia del CUD", "target": "validity"},
            {"code": "3", "label": "📋 Trámite CMO", "target": "cmo"},
            {"code": "5", "label": "🚗 Oblea del auto", "target": "oblea"},
            {"code": "6", "label": "🚌 Viajes con CUD", "target": "travel"},
            {"code": "9", "label": "⌂ Volver al menú", "target": "start"}]),
        "validity": leaf("validity", "Vigencia", "La fecha de vencimiento está impresa en tu CUD.", deepcopy(back)),
        "cmo": leaf("cmo", "CMO", "Orientación sobre el CMO.", deepcopy(back)),
        "oblea": leaf("oblea", "Oblea", "Orientación sobre la oblea.", deepcopy(back)),
        "travel": leaf("travel", "Viajes con CUD", "Para pasajes, consultá en la oficina de tu ciudad.", deepcopy(back)),
        "contacts": leaf("contacts", "Contactos", "Elegí una ciudad.", [
            {"code": "1", "label": "📍 Ushuaia", "target": "contact-a"}, {"code": "2", "label": "📍 Río Grande", "target": "contact-b"},
            {"code": "9", "label": "⌂ Volver al menú", "target": "start"}]),
        "contact-a": leaf("contact-a", "Oficina en Ushuaia", "Dirección de prueba 123.", deepcopy(back)),
        "contact-b": leaf("contact-b", "Oficina en Río Grande", "Dirección de prueba 456.", deepcopy(back)),
    })
    raw["nodes"]["requirements"]["actions"] = deepcopy(back)
    for node_id in raw["nodes"]:
        raw["node_evidence"].setdefault(node_id, deepcopy(evidence))
    raw["localities"] = [{"label": "Ushuaia", "target": "contact-a"}, {"label": "Río Grande", "target": "contact-b"}]
    return raw


@pytest.fixture
def chat(environment, monkeypatch):
    publish_presentation_fixture(environment, fixture())
    monkeypatch.setattr("services.institutional_assistant.select_nodes", lambda *a: pytest.fail("menus need no selector"))
    sent, count = [], [0]

    def post(url, **kw):
        if kw["json"]["type"] != "document":
            sent.append(deepcopy(kw["json"]))
        return accepted_post()

    def say(text):
        count[0] += 1
        process(text_document(text, "wamid.ux" + str(count[0])), post=post)
        return sent_body(sent[-1])
    say.sent = sent
    say.rows = lambda: [(row["id"].split(":")[-1], row["title"]) for row in sent[-1]["interactive"]["action"]["sections"][0]["rows"]]
    return say


def test_recorrido_de_la_revision(chat):
    chat("menu")
    menu = chat("1")
    # 2. Numbered 1 to 5 with no gap; 9 keeps its place and its name.
    assert all(line in menu for line in ("1. Tramitar CUD 🪪", "2. Vigencia del CUD 📅", "3. Trámite CMO 📋", "4. Oblea del auto 🚗",
                                         "5. Viajes con CUD 🚌", "9. Menú principal"))
    assert "6." not in menu
    # 6. A list of options answers nothing yet: no «¿Te sirvió?».
    assert pilot.FEEDBACK_HINT not in menu
    # 3. The welcome explained FUENTES and MENÚ; later messages carry one short line.
    assert pilot.SOURCES_NOTICE not in menu and "Podés responder con el número" not in menu and pilot.BRIEF_FOOTER in menu

    answer = chat("2")
    assert answer.startswith("La fecha de vencimiento está impresa en tu CUD")
    assert "0. Contacto\n9. Menú principal" in answer and pilot.FEEDBACK_HINT in answer
    assert chat.rows()[-2:] == [("helpful-yes", "Sí, me sirvió"), ("helpful-no", "No me sirvió")]

    # 1. «5» is not in the answer (0 and 9 only): it is the fifth option of the menu shown just before.
    travel = chat("5")
    assert travel.startswith("Para pasajes") and "no está incluida" not in travel
    # A number that is nowhere says so and shows the options; never «not in the sources».
    missing = chat("7")
    assert missing.startswith("No tengo la opción 7 acá. Estas son las opciones:\n\n0. Contacto\n9. Menú principal")
    assert "no está incluida" not in missing and pilot.FEEDBACK_HINT not in missing
    assert "Elegí una consulta." in chat("9") or "Temas:" in sent_body(chat.sent[-1])


def test_la_ciudad_elegida_se_usa(chat):
    chat("menu")
    chat("0")
    office = chat("1")
    assert "Dirección de prueba 123." in office
    chat("menu")
    menu = chat("1")
    # 5. The city chosen earlier is named and its office is one tap (or one word) away.
    assert "con el equipo de Ushuaia" in menu and "tu ciudad" not in menu
    assert ("contact-a", "Contacto de Ushuaia") in chat.rows()
    assert "Dirección de prueba 123." in chat("contacto")
    chat("menu")
    chat("1")
    assert "consultá en la oficina de Ushuaia" in chat("5")


def test_emojis_despues_del_texto_y_uno_solo():
    assert pilot.option_label("📅 Vigencia del CUD") == "Vigencia del CUD 📅"
    assert pilot.option_label("🏛️ Trámites y justicia") == "Trámites y justicia 🏛️"
    assert pilot.option_label("Requisitos") == "Requisitos"
    assert pilot.option_label("⌂ Volver al menú", "9") == "Menú principal" and pilot.option_label("🤝 Contactos por ciudad", "0") == "Contacto"
    # 9 that goes somewhere else keeps its own words.
    assert pilot.option_label("← Volver", "9") == "Volver ←"



def test_ciudad_se_elige_con_un_toque_y_se_puede_cambiar(chat):
    """CIUDAD: buttons on screen for up to three cities; the menu says which city is in use and how to change it."""
    menu = chat("menu")
    assert pilot.CITY_HINT in menu
    ask = chat("ciudad")
    assert ask.startswith("¿Desde qué ciudad consultás?") and "1. Ushuaia" in ask and "2. Río Grande" in ask
    payload = chat.sent[-1]
    assert payload["interactive"]["type"] == "button"
    assert [(b["reply"]["id"], b["reply"]["title"]) for b in payload["interactive"]["action"]["buttons"]] == [("city:1", "Ushuaia"), ("city:2", "Río Grande")]
    # By name, without accents or capitals.
    chosen = chat("rio grande")
    assert chosen.startswith("Listo: te muestro primero lo de Río Grande.") and "Consultando desde: Río Grande. Para cambiarla, escribí CIUDAD." in chosen
    assert "con el equipo de Río Grande" in chat("1")
    # Changed with a tap on the button of an earlier message.
    process(document(mid="wamid.uxcity", content={"type": "interactive", "interactive": {
        "type": "button_reply", "button_reply": {"id": "city:1", "title": "Ushuaia"}}}))
    chat("menu")
    assert "con el equipo de Ushuaia" in chat("1")
    assert "Dirección de prueba 123." in chat("contacto")
    # A number is a city only right after the question; later it is an option of the menu again.
    chat("menu")
    assert "Elegí qué necesitás" in chat("1")


def test_two_or_three_choices_are_buttons_and_more_stay_a_list():
    from services import tdf_meta_sandbox as pilot
    survey = [{"action_id": "pref:helpful-yes", "texto": "Sí, me sirvió"},
              {"action_id": "pref:helpful-no", "texto": "No me sirvió"}]
    payload = pilot._reply_payload("5491100000001", "¿Te sirvió esta respuesta?", survey, None)
    assert payload["interactive"]["type"] == "button"
    assert [b["reply"]["id"] for b in payload["interactive"]["action"]["buttons"]] == ["pref:helpful-yes", "pref:helpful-no"]
    assert all(len(b["reply"]["title"]) <= 20 for b in payload["interactive"]["action"]["buttons"])
    revision = "a" * 64
    many = [{"action_id": "knowledge:" + revision[:16] + ":n%d" % i, "texto": "Tema %d" % i, "reply_code": str(i)}
            for i in range(1, 5)]
    assert pilot._reply_payload("5491100000001", "Elegí", many, revision)["interactive"]["type"] == "list"
    assert pilot._reply_payload("5491100000001", "Elegí", many[:3], revision)["interactive"]["type"] == "button"


def test_documents_know_which_topics_cite_them():
    from services.institutional_assistant_content import normalize_bundle, overview, source_topics
    bundle = normalize_bundle(fixture(), 46, "tierra-del-fuego")
    view = overview(bundle, public=True)
    topic_ids = [topic["id"] for topic in view["topics"]]
    assert set(view["source_topics"]) <= set(bundle["sources"])
    assert all(owners and set(owners) <= set(topic_ids) for owners in view["source_topics"].values())
    # «Volver al menú» does not make a topic cite what only another topic cites.
    lone = {"start": "m", "sources": {}, "nodes": {
        "m": {"id": "m", "actions": [{"target": "a"}, {"target": "b"}], "sources": []},
        "a": {"id": "a", "actions": [{"target": "a1"}, {"target": "m"}], "sources": []},
        "a1": {"id": "a1", "actions": [{"target": "m"}, {"target": "b"}], "sources": [{"id": "doc-a"}]},
        "b": {"id": "b", "actions": [{"target": "m"}], "sources": [{"id": "doc-b"}]}}}
    assert source_topics(lone, ["a", "b"]) == {"doc-a": ["a"], "doc-b": ["b"]}
    # A document belongs first to the topic that cites it in most answers.
    lone["nodes"]["a"]["sources"] = [{"id": "doc-b"}]
    lone["nodes"]["b"]["actions"].append({"target": "b1"})
    lone["nodes"]["b1"] = {"id": "b1", "actions": [], "sources": [{"id": "doc-b"}]}
    assert source_topics(lone, ["a", "b"])["doc-b"] == ["b", "a"]
