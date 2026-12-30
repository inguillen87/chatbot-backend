"""Next bus arrivals at a stop: two open formats, one plain answer. Invented stops, lines and times."""
from datetime import datetime, timezone
from types import SimpleNamespace

from services import transit_arrivals as transit

NOW = datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)  # 14:00 in Argentina
S = int(NOW.timestamp())


def tenant(**transit_config):
    return SimpleNamespace(configuracion={'transit': transit_config} if transit_config else {})


OBA = {'data': {'entry': {'stopId': 'DEMO_1234', 'arrivalsAndDepartures': [
    {'routeShortName': '110', 'tripHeadsign': 'Barrio  Ejemplo', 'predictedArrivalTime': (S + 190) * 1000, 'scheduledArrivalTime': (S + 120) * 1000},
    {'routeShortName': '45', 'tripHeadsign': 'Centro', 'predictedArrivalTime': 0, 'scheduledArrivalTime': (S + 35 * 60) * 1000},
    {'routeShortName': '110', 'tripHeadsign': 'Barrio Ejemplo', 'predictedArrivalTime': (S + 20) * 1000},
    {'routeShortName': '7', 'tripHeadsign': 'Ya pasó', 'predictedArrivalTime': (S - 600) * 1000},
    {'routeShortName': '9', 'tripHeadsign': 'Muy lejos', 'predictedArrivalTime': (S + 4 * 3600) * 1000},
    {'routeShortName': '', 'predictedArrivalTime': (S + 60) * 1000}, 'basura', None,
]}, 'references': {'stops': [{'id': 'OTRA', 'name': 'Otra'}, {'id': 'DEMO_1234', 'name': 'Av. Ejemplo y Calle Uno'}]}}}


def test_onebusaway_arrivals_are_ordered_bounded_and_say_live_or_scheduled():
    name, found = transit.parse_onebusaway(OBA, S)
    assert name == 'Av. Ejemplo y Calle Uno'
    assert [(a['route'], a['headsign'], a['minutes'], a['realtime']) for a in found] == [
        ('110', 'Barrio Ejemplo', 0, True), ('110', 'Barrio Ejemplo', 3, True), ('45', 'Centro', 35, False)]
    assert transit.parse_onebusaway({'data': None}, S) == ('', []) and transit.parse_onebusaway('x', S) == ('', [])


def test_the_answer_reads_well_aloud():
    name, found = transit.parse_onebusaway(OBA, S)
    assert transit.describe('1234', name, found) == (
        'Parada 1234, Av. Ejemplo y Calle Uno.\n'
        'Línea 110 a Barrio Ejemplo: está llegando.\n'
        'Línea 110 a Barrio Ejemplo: llega en 3 minutos.\n'
        'Línea 45 a Centro: pasa a las 14:35 según el horario (sin seguimiento en vivo).\n'
        'Los minutos son una estimación y pueden cambiar.')
    assert transit.describe('1234', '', []) == 'No hay colectivos por llegar a la parada 1234 en la próxima hora y media.'
    one = [{'route': '8', 'headsign': '', 'minutes': 1, 'realtime': True, 'at': S + 70}]
    assert transit.describe('9', '', one).splitlines()[:2] == ['Parada 9.', 'Línea 8: llega en 1 minuto.']


def test_gtfs_realtime_json_in_both_spellings():
    feed = {'entity': [
        {'trip_update': {'trip': {'route_id': 'L20'}, 'stop_time_update': [{'stop_id': 'P7', 'arrival': {'time': S + 300}}, {'stop_id': 'P8', 'arrival': {'time': S + 400}}]}},
        {'tripUpdate': {'trip': {'routeId': 'L5'}, 'stopTimeUpdate': [{'stopId': 'P7', 'departure': {'time': str(S + 60)}}]}},
        {'tripUpdate': {'trip': {'routeId': 'L6'}, 'stopTimeUpdate': [{'stopId': 'P7', 'arrival': {'time': 'mal'}}]}}, {'vehicle': {}}, 7]}
    assert [(a['route'], a['minutes']) for a in transit.parse_gtfs_rt_json(feed, 'P7', S)[1]] == [('L5', 1), ('L20', 5)]
    assert transit.parse_gtfs_rt_json({}, 'P7', S) == ('', [])


def test_nothing_is_asked_without_a_valid_stop_or_an_authorized_source(monkeypatch):
    asked = []
    fetch = lambda url, params: asked.append((url, params)) or OBA
    assert transit.arrivals_for_stop(tenant(), '1234', fetch=fetch)['reason'] == 'not_configured'
    for bad in ('', '../etc', 'a b', 'x' * 40, None, '12;34'):
        assert transit.arrivals_for_stop(tenant(provider='onebusaway', base_url='https://transporte.example.invalid'), bad, fetch=fetch)['reason'] == 'invalid_stop'
    for config in ({'provider': 'otro', 'base_url': 'https://a.example.invalid'}, {'provider': 'onebusaway', 'base_url': 'http://sin-cifrar.example.invalid'},
                   {'provider': 'onebusaway', 'base_url': 'https://a.example.invalid/?x=1'}, {'provider': 'onebusaway'}):
        assert transit.arrivals_for_stop(tenant(**config), '1234', fetch=fetch)['reason'] == 'not_configured'
    assert asked == []
    monkeypatch.setenv('TRANSIT_DEMO_KEY', 'clave-de-prueba')
    good = tenant(provider='onebusaway', base_url='https://transporte.example.invalid/oba/', key_env='TRANSIT_DEMO_KEY', city='Ciudad Ejemplo')
    answer = transit.arrivals_for_stop(good, 'DEMO_1234', fetch=fetch, now=NOW)
    assert answer['ok'] and len(answer['arrivals']) == 3 and answer['text'].startswith('Parada DEMO_1234, Av. Ejemplo y Calle Uno.')
    assert asked == [('https://transporte.example.invalid/oba/api/where/arrivals-and-departures-for-stop/DEMO_1234.json', {'key': 'clave-de-prueba', 'minutesBefore': 1, 'minutesAfter': 90})]
    # The key lives in the environment only; a name that is not an environment variable name reads nothing.
    assert transit.read_config(tenant(provider='onebusaway', base_url='https://a.example.invalid', key_env='no valido'))['key'] == ''


def test_a_provider_that_fails_gives_a_calm_answer_and_never_raises():
    def broken(url, params): raise RuntimeError('sin red')
    good = tenant(provider='gtfs_rt_json', base_url='https://transporte.example.invalid/feed.json')
    assert transit.arrivals_for_stop(good, 'P7', fetch=broken) == {'ok': False, 'reason': 'unavailable', 'text': transit.UI['unavailable'], 'arrivals': []}
    assert transit.arrivals_for_stop(good, 'P7', fetch=lambda url, params: 'no es json', now=NOW)['text'] == 'No hay colectivos por llegar a la parada P7 en la próxima hora y media.'


STOPS = ('\ufeffstop_id,stop_code,stop_name,stop_lat,stop_lon\n'
         'a,1001,Av. Ejemplo y Calle Uno,-32.8900,-68.8400\n'
         'b,1002,Plaza de ejemplo,-32.8912,-68.8400\n'
         'c,1003,,-32.8950,-68.8400\n'
         'd,1004,Lejos,-33.5000,-68.8400\n'
         'e,1005,Sin posición,,\n'
         'f,1006,Mal,noventa,-68.84\n'
         'g,,Sin código de parada,-32.8901,-68.8401\n')


def test_gtfs_stops_are_read_and_the_closest_come_first_with_metres_and_blocks():
    stops = transit.parse_gtfs_stops(STOPS)
    assert [s['code'] for s in stops] == ['1001', '1002', '1003', '1004', 'g'] and transit.parse_gtfs_stops(None) == []
    found = transit.nearest(stops, -32.8903, -68.8400)
    assert [(s['code'], s['metres']) for s in found] == [('g', 20), ('1001', 30), ('1002', 100)]
    assert transit.describe_nearby(found, 'la Ciudad de Ejemplo') == (
        'La parada más cercana es la g, Sin código de parada, a 20 metros (1 cuadra).\n'
        'También tenés la 1001, Av. Ejemplo y Calle Uno, a 30 metros.\n'
        'También tenés la 1002, Plaza de ejemplo, a 100 metros.\n'
        'Paradas: datos abiertos de la Ciudad de Ejemplo.')
    assert transit.describe_nearby(transit.nearest(stops, -32.8953, -68.8400)[:1]) == 'La parada más cercana es la 1003, a 30 metros (1 cuadra).'
    assert '(unas 4 cuadras)' in transit.describe_nearby([{'code': '9', 'name': '', 'metres': 420}])
    assert transit.describe_nearby(transit.nearest(stops, -31.0, -68.84)) == 'No encontré paradas a menos de 600 metros de donde estás.'


def test_nearby_stops_ask_the_source_once_and_never_without_a_location_or_a_source():
    transit._stops_cache.clear()
    asked = []
    fetch = lambda url: asked.append(url) or STOPS
    place = tenant(stops_url='https://datos.example.invalid/gtfs/stops.txt', stops_credit='la Ciudad de Ejemplo')
    for bad in ((None, None), ('norte', '1'), (91, 0), (0, 181), (float('nan'), 1)):
        assert transit.nearby_stops(place, *bad, fetch=fetch)['reason'] == 'invalid_location'
    for config in ({}, {'stops_url': 'http://sin-cifrar.example.invalid/stops.txt'}, {'stops_url': 'https://datos.example.invalid/stops.txt?x=1'}):
        assert transit.nearby_stops(tenant(**config) if config else tenant(), -32.89, -68.84, fetch=fetch)['reason'] == 'not_configured'
    assert asked == []
    first = transit.nearby_stops(place, '-32.8903', '-68.8400', fetch=fetch, clock=lambda: 1000)
    again = transit.nearby_stops(place, -32.8912, -68.8400, fetch=fetch, clock=lambda: 2000)
    assert first['ok'] and first['stops'][0]['code'] == 'g' and again['stops'][0]['code'] == '1002' and len(asked) == 1
    transit.nearby_stops(place, -32.8912, -68.8400, fetch=fetch, clock=lambda: 1000 + transit.STOPS_TTL_S + 1)
    assert len(asked) == 2
    transit._stops_cache.clear()
    def broken(url): raise RuntimeError('sin red')
    assert transit.nearby_stops(place, -32.89, -68.84, fetch=broken)['reason'] == 'unavailable'
    assert transit.nearby_stops(place, -32.89, -68.84, fetch=lambda url: 'no es una tabla')['reason'] == 'unavailable'


def test_only_a_message_that_is_the_question_counts_as_a_bus_query():
    for text, stop in (('parada 1234', '1234'), ('Parada N° 1234', '1234'), ('¿Cuándo pasa el colectivo en la parada M1040?', 'M1040'),
                       ('cuando llega el micro parada 77', '77'), ('  PARADA   nro 5021 ', '5021')):
        assert transit.stop_asked(text) == stop
    for text in ('hay un bache frente a la parada 1234', 'parada', 'parada 1', 'colectivo 110', 'rompieron la parada 1234 anoche', None, 7, 'parada 1234 ' + 'x' * 90):
        assert transit.stop_asked(text) is None
    # Without an owner nothing is looked up, and a message that is not a bus query never touches the database.
    assert transit.maybe_handle_transit_question('parada 1234', None) is None
    assert transit.maybe_handle_transit_question('hola', SimpleNamespace(id=1, tenant_id=1)) is None


def test_whatsapp_answers_a_stop_number_before_the_knowledge_base(monkeypatch):
    from services import meta_whatsapp_knowledge as knowledge
    sent = []
    sink = SimpleNamespace(emit_text=sent.append)
    turn = SimpleNamespace(tenant_profile=SimpleNamespace(tipo='municipio'), owner_user=SimpleNamespace(id=5), session_context=None)
    monkeypatch.setattr(transit, 'maybe_handle_transit_question', lambda question, owner: {'message_body': 'Parada 1234.'} if question == 'parada 1234' else None)
    assert knowledge.try_execute_meta_knowledge(turn, sink, 'parada 1234') is True and sent == ['Parada 1234.']
    # Another kind of organization never reaches it.
    other = SimpleNamespace(tenant_profile=SimpleNamespace(tipo='pyme'), owner_user=SimpleNamespace(id=5), session_context=None)
    assert knowledge.try_execute_meta_knowledge(other, sink, 'parada 1234') is False and len(sent) == 1


def test_a_location_shared_on_whatsapp_gets_the_closest_stops_only_where_stops_are_connected(monkeypatch):
    from services import meta_whatsapp_knowledge as knowledge
    transit._stops_cache.clear()
    sent = []
    sink = SimpleNamespace(emit_text=sent.append)
    here = {'latitude': -32.8903, 'longitude': -68.8400}
    town = SimpleNamespace(tipo='municipio', configuracion={'transit': {'stops_url': 'https://datos.example.invalid/gtfs/stops.txt'}})
    monkeypatch.setattr('requests.get', lambda url, timeout: SimpleNamespace(text=STOPS))
    assert knowledge.try_execute_meta_transit_location(SimpleNamespace(tenant_profile=town, location=here), sink) is True
    assert sent[0].startswith('La parada más cercana es la g, Sin código de parada, a 20 metros (1 cuadra).')
    # No stops connected, another kind of organization, or no location: the message keeps its usual path.
    for turn in (SimpleNamespace(tenant_profile=SimpleNamespace(tipo='municipio', configuracion={}), location=here),
                 SimpleNamespace(tenant_profile=SimpleNamespace(tipo='pyme', configuracion=town.configuracion), location=here),
                 SimpleNamespace(tenant_profile=town, location=None)):
        assert knowledge.try_execute_meta_transit_location(turn, sink) is False
    assert len(sent) == 1
    transit._stops_cache.clear()
