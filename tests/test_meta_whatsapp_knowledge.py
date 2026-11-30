from types import SimpleNamespace

from services import meta_whatsapp_knowledge as knowledge


class Sink:
    def __init__(self):
        self.items = []
        self.unit = SimpleNamespace(contact_identity="+5492634000000")

    def emit_text(self, body):
        self.items.append(("text", body))

    def _extend(self, items):
        self.items.extend((item.kind, item) for item in items)


def _turn(tipo="municipio"):
    return SimpleNamespace(tenant_profile=SimpleNamespace(tipo=tipo, id=22, slug="junin"),
                           owner_user=SimpleNamespace(id=1), session_context=SimpleNamespace(context_data={}))


def test_a_topic_answer_comes_with_its_tappable_options(monkeypatch):
    import services.institutional_assistant as assistant
    import services.institutional_assistant_whatsapp as presenter
    monkeypatch.setattr(assistant, "maybe_handle_institutional_question", lambda q, owner, session: {
        "message_body": "Trámites disponibles", "fuente": "institutional_knowledge",
        "botones": [{"texto": "Licencia de conducir", "action_id": "knowledge:abc:lic"}]})
    monkeypatch.setattr(presenter, "present_answer_parts", lambda result, context, **_: (
        {"text": "Trámites disponibles", "links": [], "notices": "", "acronyms": ""}, context))
    sink = Sink()
    assert knowledge.try_execute_meta_knowledge(_turn(), sink, "knowledge:abc:tramites") is True
    kind, item = sink.items[0]
    assert kind == "interactive_list" and "MENÚ" in item.body
    assert item.rows[0]["id"] == "knowledge:abc:lic"


def test_no_published_corpus_means_not_handled(monkeypatch):
    import services.institutional_assistant as assistant
    monkeypatch.setattr(assistant, "maybe_handle_institutional_question", lambda *a, **k: None)
    sink = Sink()
    assert knowledge.try_execute_meta_knowledge(_turn(), sink, "hola") is False and sink.items == []


def test_businesses_are_not_answered_from_the_municipal_corpus():
    assert knowledge.try_execute_meta_knowledge(_turn("pyme"), Sink(), "tramites") is False
