"""«¿Cuándo pasa el colectivo?»: the next arrivals at a stop, said in plain words.

Provider-agnostic on purpose, so the same answer works in any city that publishes its data in one of
the two open formats transit agencies use: the OneBusAway REST API and GTFS-Realtime (as JSON).
Nothing here is tied to a city, and nothing is asked to a provider unless the organization configured
one it is authorized to use: `tenant.configuracion['transit'] = {provider, base_url, key_env?, city?}`.
The key is read from the environment variable it names; it is never stored with the organization.
"""
import os
import re
from datetime import datetime, timedelta, timezone

PROVIDERS = ('onebusaway', 'gtfs_rt_json')
ART = timezone(timedelta(hours=-3))
MAX_ARRIVALS = 5
HORIZON_MINUTES = 90
_STOP = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,29}')
_ENV = re.compile(r'[A-Z][A-Z0-9_]{2,60}')
UI = {
    'ask_stop': 'Decime el número de la parada. Está en el cartel, arriba del nombre.',
    'invalid_stop': 'Ese número de parada no es válido. Fijate en el cartel de la parada y escribilo de nuevo.',
    'not_configured': 'Todavía no tenemos los horarios de colectivos en tiempo real para esta ciudad.',
    'unavailable': 'No pude consultar los colectivos en este momento. Probá de nuevo en unos minutos.',
    'none': 'No hay colectivos por llegar a la parada {stop} en la próxima hora y media.',
    'header': 'Parada {stop}', 'header_named': 'Parada {stop}, {name}',
    'line': 'Línea {route}', 'line_to': 'Línea {route} a {headsign}',
    'now': 'está llegando', 'one': 'llega en 1 minuto', 'many': 'llega en {n} minutos',
    'scheduled': 'pasa a las {time} según el horario (sin seguimiento en vivo)',
    'footer': 'Los minutos son una estimación y pueden cambiar.',
}


def read_config(tenant):
    """The organization's transit source, or None when it has none or it is not safe to call."""
    raw = (getattr(tenant, 'configuracion', None) or {}).get('transit')
    if not isinstance(raw, dict) or raw.get('provider') not in PROVIDERS:
        return None
    base = str(raw.get('base_url') or '').strip().rstrip('/')
    if not re.fullmatch(r'https://[A-Za-z0-9.-]{4,120}(/[A-Za-z0-9._~/-]{0,200})?', base):
        return None
    key_env = raw.get('key_env')
    key = os.environ.get(key_env, '').strip() if isinstance(key_env, str) and _ENV.fullmatch(key_env) else ''
    return {'provider': raw['provider'], 'base_url': base, 'key': key, 'city': str(raw.get('city') or '')[:60]}


def _text(value, limit):
    return re.sub(r'\s+', ' ', str(value)).strip()[:limit] if isinstance(value, (str, int)) and not isinstance(value, bool) else ''


def _arrival(route, headsign, when_s, realtime, now_s):
    """One arrival within the horizon, or None. Times are epoch seconds."""
    route = _text(route, 20)
    if not route or not isinstance(when_s, (int, float)) or isinstance(when_s, bool):
        return None
    minutes = int((when_s - now_s) // 60)
    if when_s < now_s - 60 or minutes > HORIZON_MINUTES:
        return None
    return {'route': route, 'headsign': _text(headsign, 60), 'minutes': max(0, minutes), 'realtime': bool(realtime), 'at': int(when_s)}


def _ordered(found):
    seen, out = set(), []
    for item in sorted(found, key=lambda entry: entry['at']):
        key = (item['route'], item['headsign'], item['at'] // 60)
        if key not in seen:
            seen.add(key); out.append(item)
    return out[:MAX_ARRIVALS]


def parse_onebusaway(payload, now_s):
    """Arrivals from a OneBusAway «arrivals-and-departures-for-stop» answer: (stop name, arrivals)."""
    data = payload.get('data') if isinstance(payload, dict) else None
    entry = data.get('entry') if isinstance(data, dict) else None
    rows = entry.get('arrivalsAndDepartures') if isinstance(entry, dict) else None
    if not isinstance(rows, list):
        return '', []
    name = ''
    stops = (data.get('references') or {}).get('stops') if isinstance(data.get('references'), dict) else None
    for stop in stops if isinstance(stops, list) else []:
        if isinstance(stop, dict) and stop.get('id') == entry.get('stopId'):
            name = _text(stop.get('name'), 80)
    found = []
    for row in rows[:200]:
        if not isinstance(row, dict):
            continue
        predicted = row.get('predictedArrivalTime') or row.get('predictedDepartureTime')
        live = isinstance(predicted, (int, float)) and not isinstance(predicted, bool) and predicted > 0
        when = predicted if live else row.get('scheduledArrivalTime') or row.get('scheduledDepartureTime')
        item = _arrival(row.get('routeShortName') or row.get('routeLongName'), row.get('tripHeadsign'),
                        when / 1000 if isinstance(when, (int, float)) and not isinstance(when, bool) else None, live, now_s)
        if item:
            found.append(item)
    return name, _ordered(found)


def parse_gtfs_rt_json(payload, stop_id, now_s):
    """Arrivals at one stop from a GTFS-Realtime trip-updates feed rendered as JSON (snake_case or camelCase)."""
    entities = payload.get('entity') if isinstance(payload, dict) else None
    found = []
    for entity in entities[:5000] if isinstance(entities, list) else []:
        update = (entity.get('trip_update') or entity.get('tripUpdate')) if isinstance(entity, dict) else None
        if not isinstance(update, dict):
            continue
        trip = update.get('trip') if isinstance(update.get('trip'), dict) else {}
        stops = update.get('stop_time_update') or update.get('stopTimeUpdate')
        for stop in stops if isinstance(stops, list) else []:
            if not isinstance(stop, dict) or str(stop.get('stop_id') or stop.get('stopId') or '') != stop_id:
                continue
            moment = stop.get('arrival') if isinstance(stop.get('arrival'), dict) else stop.get('departure')
            when = moment.get('time') if isinstance(moment, dict) else None
            try:
                when = int(when)
            except (TypeError, ValueError):
                continue
            item = _arrival(trip.get('route_id') or trip.get('routeId'), update.get('headsign') or trip.get('trip_headsign') or '', when, True, now_s)
            if item:
                found.append(item)
    return '', _ordered(found)


def describe(stop, name, arrivals):
    """The arrivals as a short text that reads well aloud: one line per bus, no tables or symbols."""
    if not arrivals:
        return UI['none'].format(stop=stop)
    lines = [(UI['header_named'] if name else UI['header']).format(stop=stop, name=name) + '.']
    for item in arrivals:
        who = (UI['line_to'] if item['headsign'] else UI['line']).format(route=item['route'], headsign=item['headsign'])
        if not item['realtime']:
            how = UI['scheduled'].format(time=datetime.fromtimestamp(item['at'], ART).strftime('%H:%M'))
        else:
            how = UI['now'] if item['minutes'] < 1 else UI['one'] if item['minutes'] == 1 else UI['many'].format(n=item['minutes'])
        lines.append(f'{who}: {how}.')
    return '\n'.join(lines + [UI['footer']])


def arrivals_for_stop(tenant, stop_code, *, fetch=None, now=None):
    """Next arrivals at a stop for this organization's city. Never raises: {ok, reason?, text, arrivals}."""
    stop = str(stop_code or '').strip()
    if not _STOP.fullmatch(stop):
        return {'ok': False, 'reason': 'invalid_stop', 'text': UI['invalid_stop'], 'arrivals': []}
    config = read_config(tenant)
    if config is None:
        return {'ok': False, 'reason': 'not_configured', 'text': UI['not_configured'], 'arrivals': []}
    now_s = (now or datetime.now(timezone.utc)).timestamp()
    try:
        if fetch is None:
            import requests
            fetch = lambda url, params: requests.get(url, params=params, timeout=6, headers={'Accept': 'application/json'}).json()
        if config['provider'] == 'onebusaway':
            payload = fetch(f"{config['base_url']}/api/where/arrivals-and-departures-for-stop/{stop}.json",
                            {'key': config['key'], 'minutesBefore': 1, 'minutesAfter': HORIZON_MINUTES})
            name, found = parse_onebusaway(payload, now_s)
        else:
            name, found = parse_gtfs_rt_json(fetch(config['base_url'], {'key': config['key']} if config['key'] else {}), stop, now_s)
    except Exception:
        return {'ok': False, 'reason': 'unavailable', 'text': UI['unavailable'], 'arrivals': []}
    return {'ok': True, 'stop': stop, 'name': name, 'arrivals': found, 'text': describe(stop, name, found)}
