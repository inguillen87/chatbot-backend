"""What happens in each zone and when. Invented zones and schedules."""
from types import SimpleNamespace

from services import zone_calendar as zc

ZONES = [{'name': 'Centro', 'lines': [{'service': 'Recolección de residuos', 'when': 'lunes, miércoles y viernes, de noche'}, {'service': 'Poda', 'when': 'primera semana de agosto'}]},
         {'name': 'Barrio Norte', 'lines': [{'service': 'Recolección de residuos', 'when': 'martes, jueves y sábados, de mañana'}]}]


def test_a_calendar_is_stored_only_when_every_zone_and_line_is_complete():
    assert zc.clean(ZONES) == ZONES and zc.clean([]) == []
    for bad in (None, 'x', [{'name': 'Centro'}], [{'name': 'Centro', 'lines': []}], [{'name': '', 'lines': ZONES[0]['lines']}],
                [{'name': 'Centro', 'lines': [{'service': 'Poda'}]}], [{'name': 'Centro', 'lines': [{'service': 'Poda', 'when': ''}]}],
                [ZONES[0], {'name': ' centro ', 'lines': ZONES[0]['lines']}], [{'name': 'Centro', 'lines': ZONES[0]['lines'], 'otra': 1}], [ZONES[0]] * 41):
        assert zc.clean(bad) is None
    assert zc.read(SimpleNamespace(configuracion={'zone_calendar': 'roto'})) == [] and zc.read(SimpleNamespace(configuracion=None)) == []


def test_the_zone_answer_shows_what_was_asked_and_falls_back_to_everything():
    assert zc.answer_text(ZONES, 'recolección Centro') == 'Zona Centro.\nRecolección de residuos: lunes, miércoles y viernes, de noche.\nPara ver el menú, escribí MENÚ.'
    assert zc.answer_text(ZONES, '¿Poda en el centro?') == 'Zona Centro.\nPoda: primera semana de agosto.\nPara ver el menú, escribí MENÚ.'
    assert zc.answer_text(ZONES, 'basura barrio norte').startswith('Zona Barrio Norte.\nRecolección de residuos: martes, jueves y sábados, de mañana.')
    assert zc.answer_text(ZONES, 'recolección en Norte').startswith('Zona Barrio Norte.')
    # Asked about something the zone has no line for: everything the zone has, rather than nothing.
    assert zc.answer_text(ZONES, 'poda Barrio Norte').startswith('Zona Barrio Norte.\nRecolección de residuos:')
    assert zc.answer_text(ZONES, 'mi cuadra Centro').count('\n') == 3


def test_without_a_zone_it_asks_which_one_and_other_messages_are_not_its_business():
    assert zc.answer_text(ZONES, 'recolección') == ('¿De qué zona? Escribí RECOLECCIÓN y el nombre de tu zona. Por ejemplo: RECOLECCIÓN Centro.\n'
                                                     'Zonas: Centro, Barrio Norte.\nPara ver el menú, escribí MENÚ.')
    assert zc.answer_text(ZONES, 'Poda').startswith('¿De qué zona? Escribí PODA y el nombre de tu zona.')
    for text in ('no pasó la recolección en Centro', 'recolección Villa Desconocida', 'hola', '', None, 7, 'recolección ' + 'x' * 90, 'Centro'):
        assert zc.answer_text(ZONES, text) is None
    assert zc.answer_text([], 'recolección Centro') is None
    assert zc.maybe_handle_zone_calendar('recolección Centro', None) is None and zc.maybe_handle_zone_calendar('hola', SimpleNamespace(id=1, tenant_id=1)) is None


def test_the_institutional_whatsapp_flow_answers_a_zone_only_with_a_loaded_calendar_and_before_the_knowledge_base():
    """A guard on the wiring of the live flow."""
    import inspect
    from services import tdf_meta_sandbox
    flow = inspect.getsource(tdf_meta_sandbox._answer)
    assert flow.index('zone_calendar.answer_text(zone_calendar.read(tenant), question)') < flow.index('maybe_handle_institutional_question(question, owner, session)')
    assert 'if zone_text:' in flow and zc.answer_text([], 'recolección Centro') is None
