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
