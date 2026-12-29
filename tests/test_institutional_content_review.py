"""The content review: what counts as a contradiction and what does not. Every datum here is invented."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from services import institutional_content_review as review

ART = timezone(timedelta(hours=-3))
TODAY = datetime(2026, 12, 29, 12, 0, tzinfo=ART)


def _node(key, text, links=()):
    return {'id': key, 'title': key.replace('-', ' ').capitalize(), 'text': text, 'actions': [], 'sources': [], 'links': list(links)}


def _bundle(*nodes):
    return {'start': nodes[0]['id'], 'nodes': {node['id']: node for node in nodes}}


def _kinds(bundle):
    return [item['kind'] for item in review.scan(bundle)]


def test_phones_are_read_however_they_are_written():
    numbers = [n for n, _ in review.phones('Tel: (02901) 44-1100, 2964 15 441200, +54 9 2901 441300 o 0800-333-1234.')]
    assert numbers == ['2901441100', '2964441200', '2901441300', '08003331234']


def test_dates_identity_numbers_and_laws_are_not_phones():
    text = 'El 28/12/2026 a las 10. CUIT 30-71234567-9. DNI 30.123.456. Ley 26.653. Expediente 2026-00012345. De 8.30 a 13.30 h.'
    assert review.phones(text) == []


def test_two_phones_side_by_side_stay_two():
    assert [n for n, _ in review.phones('2901-441100 2901-441101')] == ['2901441100', '2901441101']


def test_same_line_with_another_area_code_is_a_finding():
    bundle = _bundle(_node('inicio', 'Hola.'), _node('uno', 'Tolhuin: teléfono 2901-584700.'), _node('dos', 'Tolhuin: teléfono 2964-584700.'),
                     _node('tres', 'Otra vez: 2964 584700.'))
    found = review.scan(bundle)
    assert [item['kind'] for item in found] == ['phone_area']
    values = found[0]['values']
    # The value that appears in more topics comes first; nobody is told which one is right.
    assert [value['value'] for value in values] == ['2964-584700', '2901-584700']
    assert [topic['id'] for topic in values[0]['topics']] == ['dos', 'tres']


def test_two_lines_listed_together_are_not_a_slip_but_lookalikes_apart_are():
    assert _kinds(_bundle(_node('a', 'Tel 2901-441100 o 2901-441101.'))) == []
    assert _kinds(_bundle(_node('a', 'Tel 2901-441100 o 2901-441101.'), _node('b', 'Tel 2901-441101.'))) == []
    assert _kinds(_bundle(_node('a', 'Tel 2901-441100.'), _node('b', 'Tel 2901-441101.'))) == ['phone_alike']
    assert _kinds(_bundle(_node('a', 'Tel 2901-441100.'), _node('b', 'Tel 2901-414100.'))) == ['phone_alike']


def test_a_phone_with_a_digit_too_many():
    usual = [_node(f'n{i}', f'Tel 2901-{line}.') for i, line in enumerate(('441100', '523377', '609842'))]
    found = review.scan(_bundle(*usual, _node('raro', 'Guardia: (02901) 4414250. Fax 2901 44119.')))
    assert [(item['kind'], item['values'][0]['value']) for item in found] == [('phone_length', '(02901) 4414250'), ('phone_length', '2901 44119')]
    # Without other phones of that area there is nothing to compare with.
    assert _kinds(_bundle(_node('raro', 'Código 29014414250.'))) == []


def test_emails_one_letter_apart():
    bundle = _bundle(_node('a', 'Correo: discapacidad@ejemplo.gob.ar.'), _node('b', 'Correo: discapasidad@ejemplo.gob.ar'),
                     _node('c', 'Correo: turnos@ejemplo.gob.ar'))
    found = review.scan(bundle)
    assert [item['kind'] for item in found] == ['email_alike']
    assert {value['value'] for value in found[0]['values']} == {'discapacidad@ejemplo.gob.ar', 'discapasidad@ejemplo.gob.ar'}


def test_hours_need_a_clock_mark():
    assert review.hours('Grupos de 2 a 4 personas, de 3 a 5 días.') == []
    assert [h for h, _ in review.hours('Lunes a viernes de 8 a 16 h, sábados 9:30 a 12.')] == ['08:00–16:00', '09:30–12:00']
    assert [h for h, _ in review.hours('De 08:00 hs a 14:30 hs.')] == ['08:00–14:30']
    # Without a mark, only where the sentence speaks of opening hours.
    assert [h for h, _ in review.hours('Atienden de 9 a 15.')] == ['09:00–15:00']


def test_a_card_of_one_place_is_read_as_a_whole_and_a_list_of_places_line_by_line():
    card = 'La oficina orienta en trámites.\n\n• Dirección: Mitre 123, 1.º piso.\n• Teléfono: 2901-441100.\n• Horario: lunes a viernes de 08:00 a 16:00.'
    places = '• Ushuaia: Mitre 123. De 08:00 a 15:00. Tel. 2901-441100.\n• Río Grande: Roca 456. De 09:00 a 14:00. Tel. 2964-523377.'
    found = review.scan(_bundle(_node('ficha', card), _node('sedes', places)))
    assert [item['kind'] for item in found] == ['hours']
    assert {value['value'] for value in found[0]['values']} == {'08:00 a 16:00', '08:00 a 15:00'}
    # Río Grande has one schedule only: nothing to say about it.
    assert all('09:00' not in value['value'] for value in found[0]['values'])


def test_a_place_without_a_street_does_not_borrow_the_street_of_its_neighbour():
    listing = 'Transporte:\n• Río Grande: Roca 377. Teléfono: 2964-401400.\n• Tolhuin: la dirección está en actualización. Teléfono: 2964-479800.'
    other = '• Tolhuin: Gob. Campos 246. Teléfono: 2964-479800.'
    assert _kinds(_bundle(_node('transporte', listing), _node('sedes', other))) == []


def test_fewer_details_are_not_a_contradiction():
    full = '• Mesa: Mitre 123. Tel. 2901-441100. Atención de 08:00 a 15:00; llamadas de 09:00 a 11:30.'
    short = '• Mesa: Mitre 123. Tel. 2901-441100. Atención de 08:00 a 15:00.'
    assert _kinds(_bundle(_node('a', full), _node('b', short))) == []


def test_same_contact_with_different_hours():
    bundle = _bundle(_node('a', '• Oficina: Mitre 123. Teléfono 2901-441100. Lunes a viernes de 8 a 16 h.'),
                     _node('b', '• Oficina: Mitre 123. Teléfono 2901-441100. Lunes a viernes de 8 a 15 h.'),
                     _node('c', '• Otra: Roca 456. Teléfono 2901-442200. Lunes a viernes de 8 a 15 h.'))
    found = review.scan(bundle)
    assert [item['kind'] for item in found] == ['hours']
    assert found[0]['about'] == '2901-441100'
    assert {value['value'] for value in found[0]['values']} == {'8 a 16 h', '8 a 15 h'}


def test_same_contact_with_different_addresses():
    bundle = _bundle(_node('a', '• Tolhuin: Gob. Campos 246. Teléfono: 2964-584700.'), _node('b', '• Tolhuin: Av. de los Selknam 80. Teléfono: 2964-584700.'))
    found = review.scan(bundle)
    assert [item['kind'] for item in found] == ['address']
    assert {value['value'] for value in found[0]['values']} == {'Gob. Campos 246', 'Av. de los Selknam 80'}


def test_addresses_are_streets_with_a_number_and_nothing_else():
    text = ('Atención en Thorne 1085, Río Grande. Hay 25 lugares y turnos de 40 minutos. Desde Marzo 2026 rige la Ley 22431. '
            'Hasta los 18 años. Planilla RECS 01. Teléfono 2964-441100.')
    assert [key for key, _ in review.addresses(text)] == ['thorne 1085']
    assert [key for key, _ in review.addresses('San Martín 450 y 9 de Julio 123')] == ['martin 450', 'julio 123']


def test_a_finding_keeps_its_id_while_its_values_do_and_changes_with_them():
    first = review.scan(_bundle(_node('a', 'Tel 2901-584700.'), _node('b', 'Tel 2964-584700.')))[0]['id']
    moved = review.scan(_bundle(_node('x', 'Tel 2964-584700.'), _node('y', 'Llamá al 2901 584700.')))[0]['id']
    other = review.scan(_bundle(_node('a', 'Tel 2901-584700.'), _node('b', 'Tel 2966-584700.')))[0]['id']
    assert first == moved and first != other


def _link(key, days):
    return {'id': key, 'label': f'Enlace {key}', 'url': f'https://ejemplo.gob.ar/{key}', 'review_after': (TODAY + timedelta(days=days)).astimezone(timezone.utc).isoformat()}


def test_links_past_or_near_their_review_date():
    bundle = _bundle(_node('a', 'x', [_link('vencido', -3), _link('pronto', 10), _link('lejos', 90)]), _node('b', 'y', [_link('pronto', 10)]))
    due = review.links_due(bundle, TODAY)
    assert [(item['id'], item['state'], item['days']) for item in due] == [('vencido', 'expired', -3), ('pronto', 'soon', 10)]
    assert [topic['id'] for topic in due[1]['topics']] == ['a', 'b']
    assert due[0]['date'] == '26 de diciembre de 2026'


def test_topics_untouched_for_six_months():
    bundle = _bundle(_node('inicio', 'x'), _node('viejo', 'y'), _node('nuevo', 'z'))
    dates = {'loaded': '2026-05-01', 'corrected': {'nuevo': '2026-12-01'}}
    stale = review.stale_topics(bundle, dates, TODAY)
    assert [item['id'] for item in stale] == ['viejo']
    assert stale[0]['date'] == '1 de mayo de 2026'


class _Session:
    commits = 0

    def commit(self):
        self.commits += 1


def test_the_team_can_say_a_difference_is_right_and_take_it_back(monkeypatch):
    monkeypatch.setattr(review, 'flag_modified', lambda *args: None)
    tenant = SimpleNamespace(id=7, slug='organismo-demo', configuracion={'otra_cosa': 1})
    state = {'revision': 'r1', 'bundle': _bundle(_node('a', 'Tel 2901-584700.'), _node('b', 'Tel 2964-584700.'))}
    first = review.review(tenant, state, today=TODAY)
    assert first['pending'] == 1 and first['accepted'] == [] and first['checked'] == {'topics': 2, 'links': 0}
    finding = first['findings'][0]['id']
    session = _Session()
    assert review.mark(session, tenant, state, 'f' * 24, True) is None  # not a current finding
    assert review.mark(session, tenant, state, finding, True) is True
    assert tenant.configuracion['otra_cosa'] == 1 and session.commits == 1
    second = review.review(tenant, state, today=TODAY)
    assert second['pending'] == 0 and second['findings'] == [] and [item['id'] for item in second['accepted']] == [finding]
    # The data changes: the old mark no longer hides anything.
    changed = {'revision': 'r2', 'bundle': _bundle(_node('a', 'Tel 2901-584700.'), _node('b', 'Tel 2966-584700.'))}
    assert review.review(tenant, changed, today=TODAY)['pending'] == 1
    assert review.mark(session, tenant, state, finding, False) is True
    assert review.review(tenant, state, today=TODAY)['pending'] == 1


def test_no_content_is_an_empty_review():
    tenant = SimpleNamespace(id=7, slug='organismo-demo', configuracion=None)
    empty = review.review(tenant, None, today=TODAY)
    assert empty['pending'] == 0 and empty['revision'] is None and empty['ui']['title']
