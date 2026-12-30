"""Help phones a municipality loads for itself. Invented names and numbers."""
from types import SimpleNamespace

from services import help_lines

LINES = [{'name': 'Emergencias médicas', 'phone': '107', 'note': 'gratis, las 24 horas'}, {'name': 'Guardia urbana', 'phone': '0800 555 0100'}]


def test_a_list_is_stored_only_when_every_line_has_a_name_and_a_phone():
    assert help_lines.clean([{'name': '  Emergencias   médicas ', 'phone': ' 107 ', 'note': ''}]) == [{'name': 'Emergencias médicas', 'phone': '107'}]
    assert help_lines.clean(LINES) == LINES and help_lines.clean([]) == []
    for bad in (None, 'x', [{'name': 'Sin teléfono'}], [{'name': '', 'phone': '107'}], [{'name': 'Letras', 'phone': 'llamar ya'}],
                [{'name': 'Corto', 'phone': '1'}], [{'name': 'A', 'phone': '107'}, {'name': 'B', 'phone': '107'}],
                [{'name': 'A', 'phone': '107', 'otra': 1}], [{'name': 'A', 'phone': '107'}] * 13, ['107']):
        assert help_lines.clean(bad) is None
    assert help_lines.read(SimpleNamespace(configuracion={'help_lines': 'roto'})) == [] and help_lines.read(SimpleNamespace(configuracion=None)) == []


def test_only_a_message_that_is_the_request_asks_for_the_phones():
    for text in ('ayuda', 'AYUDA!', 'Emergencia', 'necesito ayuda', 'Teléfonos útiles', 'números de emergencia', ' urgencia '):
        assert help_lines.asked(text)
    for text in ('ayuda con mi reclamo', 'hay una emergencia en la plaza', 'hola', '', None, 7, 'necesito ayuda para pagar la tasa'):
        assert not help_lines.asked(text)


def test_the_answer_puts_the_number_first_and_reads_well_aloud():
    assert help_lines.describe(LINES) == ('Teléfonos de ayuda.\n107: Emergencias médicas (gratis, las 24 horas).\n'
                                          '0800 555 0100: Guardia urbana.\nSi alguien está en peligro ahora, llamá ya.\nPara ver el menú, escribí MENÚ.')


def test_nothing_is_answered_without_an_owner_or_for_another_kind_of_message():
    assert help_lines.maybe_handle_help_lines('ayuda', None) is None
    assert help_lines.maybe_handle_help_lines('hola', SimpleNamespace(id=1, tenant_id=1)) is None


def test_the_institutional_whatsapp_flow_answers_help_only_with_a_loaded_list_and_before_the_knowledge_base():
    """A guard on the wiring of the live flow: phones first, and nothing changes when no list is loaded."""
    import inspect
    from services import tdf_meta_sandbox
    flow = inspect.getsource(tdf_meta_sandbox._answer)
    asked, phones, knowledge = flow.index('help_lines.asked(question)'), flow.index('if phones:'), flow.index('maybe_handle_institutional_question(question, owner, session)')
    assert asked < phones < knowledge
    assert 'return help_lines.describe(phones), clear_source_scope(context), None, ()' in flow
    # With no list the same message is not a help request for the flow: it reaches the knowledge base as before.
    assert help_lines.read(SimpleNamespace(configuracion={})) == [] and help_lines.describe([{'name': 'A', 'phone': '107'}]).endswith('Para ver el menú, escribí MENÚ.')
