"""The monthly report: the board's figures cut by calendar month and put in words. Every figure is invented."""
from datetime import datetime
from types import SimpleNamespace

from services import institutional_monthly_report as monthly

TODAY = datetime(2026, 12, 29, 12, 0, tzinfo=monthly.ART)
TENANT = SimpleNamespace(id=7, slug='organismo-demo', nombre='Organismo Demo')
STATE = {'revision': 'r1', 'bundle': {'start': 'inicio', 'sources': {'a': {}, 'b': {}}, 'nodes': {
    'inicio': {'title': 'Inicio'}, 'cud': {'title': 'Certificado'}, 'pase': {'title': 'Pase de transporte'}, 'turnos': {'title': 'Turnos'}}}}


def _row(node, count, title=None, start=False):
    return {'node_id': node, 'count': count, 'title': title, 'is_start': start}


def _metrics(calls):
    def metrics(tenant, state, *, days, utc_offset_minutes, now):
        calls.append((days, utc_offset_minutes, now.isoformat()))
        december = now.month == 12
        return {'activity': {'total': 240 if december else 200, 'visits': 180 if december else 150, 'questions': 60 if december else 50,
                             'by_channel': {'web_reader': 200, 'whatsapp': 40} if december else {'web_reader': 200, 'whatsapp': 0},
                             'by_day': [{'date': f'2026-12-{day:02d}', 'count': day} for day in range(1, days + 1)],
                             'by_node': [_row('inicio', 90, 'Inicio', True), _row('cud', 50, 'Certificado'), _row('pase', 20, 'Pase de transporte')]},
                'totals': {'answered': 40, 'uncovered': 10}, 'interpreted': 50, 'resolution_rate': 0.8 if december else 0.7,
                'answered_by_node': [_row('pase', 35, 'Pase de transporte'), _row('viejo', 3, None)],
                'uncovered_by_node': [_row('inicio', 6, 'Inicio', True), _row('turnos', 4, 'Turnos')],
                'feedback': {'helpful': 12, 'unhelpful': 3, 'reasons': {'unclear': 2, 'incomplete': 0, 'off_topic': 1}}, 'truncated': False}
    return metrics


def _report(monkeypatch, **extra):
    monkeypatch.setattr(monthly, '_changes', lambda tenant, start, end: {'corrections': 1, 'topics_corrected': 12, 'links_renewed': 3, 'versions_loaded': 0, 'publications': 0})
    calls = []
    return monthly.report(TENANT, STATE, today=TODAY, metrics=_metrics(calls), pending_review=5, first_publication=None, **extra), calls


def test_the_running_month_is_read_up_to_today_and_compared_with_the_whole_previous_one(monkeypatch):
    data, calls = _report(monkeypatch)
    assert calls == [(29, -180, '2026-12-29T23:59:59-03:00'), (30, -180, '2026-11-30T23:59:59-03:00')]
    assert (data['month'], data['month_label'], data['partial'], data['generated']) == ('2026-12', 'diciembre de 2026', True, '29 de diciembre de 2026')
    assert data['activity']['total'] == 240 and data['activity']['previous_total'] == 200 and len(data['activity']['by_day']) == 29
    assert data['answers'] == {'answered': 40, 'uncovered': 10, 'interpreted': 50, 'resolution': 80, 'previous_resolution': 70}
    # Taps and questions add up per topic; the menu and topics of old versions are left out.
    assert data['top_topics'] == [{'title': 'Pase de transporte', 'count': 55}, {'title': 'Certificado', 'count': 50}]
    assert data['missing_topics'] == [{'title': 'Turnos', 'count': 4}]
    assert data['content'] == {'topics': 3, 'sources': 2, 'pending_review': 5}
    assert [m['value'] for m in data['months']] == ['2026-12', '2026-11', '2026-10', '2026-09', '2026-08', '2026-07']
    assert data['organization'] == 'Organismo Demo' and data['ui']['title'] == 'Informe mensual'
    assert data['work'] == ['Se corrigieron 12 temas.', 'Se confirmó que 3 enlaces siguen funcionando.']
    assert data['feedback'] == {'helpful': 12, 'unhelpful': 3, 'reasons': [{'label': 'No la entendieron', 'count': 2}, {'label': 'Buscaban otra cosa', 'count': 1}]}


def test_the_month_in_words_states_figures_and_never_compares_a_running_month(monkeypatch):
    running, _ = _report(monkeypatch)
    assert running['summary'] == [
        'En diciembre de 2026 el asistente recibió 240 consultas: 200 por la web y 40 por WhatsApp.',
        'De las 50 preguntas escritas o dictadas, el contenido publicado respondió 80 %.',
        'Lo más consultado fue «Pase de transporte».',
        'Donde más faltó información fue en «Turnos» (4 preguntas sin respuesta).',
        'El equipo corrigió 12 temas y confirmó 3 enlaces.']
    closed, calls = _report(monkeypatch, month='2026-11')
    assert calls[0] == (30, -180, '2026-11-30T23:59:59-03:00') and calls[1] == (31, -180, '2026-10-31T23:59:59-03:00')
    assert closed['partial'] is False
    assert closed['summary'][0] == 'En noviembre de 2026 el asistente recibió 200 consultas, todas por la web.'
    assert closed['summary'][1] == 'Es la misma cantidad que el mes anterior.'


def test_a_month_outside_the_last_six_is_not_offered_and_an_empty_one_says_so(monkeypatch):
    data, _ = _report(monkeypatch, month='2026-06')
    assert data is None
    monkeypatch.setattr(monthly, '_changes', lambda *args: {'corrections': 0, 'topics_corrected': 0, 'links_renewed': 0, 'versions_loaded': 0, 'publications': 0})
    empty = {'activity': {'total': 0, 'visits': 0, 'questions': 0, 'by_channel': {'web_reader': 0, 'whatsapp': 0}, 'by_day': [], 'by_node': []},
             'totals': {'answered': 0, 'uncovered': 0}, 'interpreted': 0, 'resolution_rate': None, 'answered_by_node': [], 'uncovered_by_node': [],
             'feedback': {'helpful': 0, 'unhelpful': 0}, 'truncated': False}
    quiet = monthly.report(TENANT, None, today=TODAY, metrics=lambda *a, **k: empty, first_publication=None)
    assert quiet['summary'] == ['En diciembre de 2026 no hubo consultas registradas.']
    assert quiet['content'] == {'topics': 0, 'sources': 0, 'pending_review': None} and quiet['answers']['resolution'] is None


def test_a_period_between_two_dates_matches_an_invoice(monkeypatch):
    from datetime import date
    seen = []
    monkeypatch.setattr(monthly, '_changes', lambda tenant, start, end: seen.append((start.isoformat(), end.isoformat())) or
                        {'corrections': 0, 'topics_corrected': 0, 'links_renewed': 0, 'versions_loaded': 1, 'publications': 1})
    calls = []
    data = monthly.report(TENANT, STATE, start=date(2026, 11, 17), end=date(2026, 12, 16), today=TODAY, metrics=_metrics(calls), pending_review=0, first_publication=None)
    # Thirty days ending on the 16th, compared with the thirty days before them.
    assert calls == [(30, -180, '2026-12-16T23:59:59-03:00'), (30, -180, '2026-11-16T23:59:59-03:00')]
    assert seen == [('2026-11-17T00:00:00-03:00', '2026-12-17T00:00:00-03:00')]
    assert data['title'] == 'Informe del 17 de noviembre al 16 de diciembre de 2026' and data['period'] == {'from': '2026-11-17', 'to': '2026-12-16'}
    assert data['partial'] is False and data['summary'][0].startswith('Entre el 17 de noviembre y el 16 de diciembre de 2026 el asistente recibió 240 consultas')
    assert 'que el período anterior (200)' in data['summary'][1]
    assert data['ui']['previous'] == 'Período anterior: {n}' and data['work'] == ['Se cargó 1 versión nueva del contenido.']
    # A running period is read up to today; a year change is written out.
    running = monthly.report(TENANT, STATE, start=date(2026, 12, 17), end=date(2027, 1, 16), today=TODAY, metrics=_metrics([]), first_publication=None)
    assert running['partial'] is True and running['title'] == 'Informe del 17 de diciembre de 2026 al 16 de enero de 2027'
    assert len(running['activity']['by_day']) == 13 and running['ui']['partial'] == 'Período en curso: datos hasta hoy.'
    for bad in ((date(2026, 12, 16), date(2026, 11, 17)), (date(2026, 9, 1), date(2026, 12, 16)), (date(2027, 2, 1), date(2027, 2, 20)),
                (date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 11, 17), None)):
        assert monthly.report(TENANT, STATE, start=bad[0], end=bad[1], today=TODAY, metrics=_metrics([]), first_publication=None) is None


def test_a_month_report_carries_its_title(monkeypatch):
    data, _ = _report(monkeypatch)
    assert data['title'] == 'Informe de diciembre de 2026' and data['period'] is None and data['ui']['previous'] == 'Mes anterior: {n}'


def test_activity_before_the_assistant_opened_to_the_public_is_named_as_trials(monkeypatch):
    from datetime import date
    monkeypatch.setattr(monthly, '_changes', lambda *args: {'corrections': 0, 'topics_corrected': 0, 'links_renewed': 0, 'versions_loaded': 0, 'publications': 1})
    opened = lambda tenant: date(2026, 12, 9)
    data = monthly.report(TENANT, STATE, today=TODAY, metrics=_metrics([]), first_publication=opened)
    # The fake board counts as many consultations as the day of the month: 1 + … + 8 before the 9th.
    assert data['summary'][1] == ('El asistente se abrió al público el 9 de diciembre: 36 de las consultas son anteriores '
                                  'y corresponden a las pruebas de la puesta en marcha.')
    earlier = monthly.report(TENANT, STATE, today=TODAY, metrics=_metrics([]), first_publication=lambda tenant: date(2026, 10, 1))
    assert not any('pruebas' in line for line in earlier['summary'])
    assert monthly._trial_note(date(2026, 12, 1), [{'date': '2026-12-01', 'count': 5}]) is None
