"""«Qué pasa en mi cuadra»: what the municipality does in each zone and when (waste collection, pruning, cuts).

Each organization loads its own zones and lines; nothing is built in. A neighbour asks with a short message
(«recolección Centro», «poda en Barrio Norte») and gets that zone's lines. No state is kept between messages.
Stored in `tenant.configuracion['zone_calendar']`.
"""
import re
import unicodedata

KEY = 'zone_calendar'
MAX_ZONES, MAX_LINES = 40, 8
# What the person may ask about, and the words in a line's service that belong to it (empty: every line).
_TOPICS = {'recoleccion': ('recolec', 'residu', 'basura'), 'basura': ('recolec', 'residu', 'basura'), 'residuos': ('recolec', 'residu', 'basura'),
           'poda': ('poda',), 'cortes': ('corte',), 'corte': ('corte',), 'mi cuadra': (), 'mi zona': (), 'mi barrio': (), 'que pasa en mi cuadra': ()}
_ASK = re.compile(r'(' + '|'.join(sorted(map(re.escape, _TOPICS), key=len, reverse=True)) + r')(?: (?:en|de|del|para))?(?: (?:el|la|los|las))?(?: (?:zona|barrio))?(?: (.+))?')
UI = {'title': 'Qué pasa en mi cuadra', 'zone': 'Zona {name}.', 'menu': 'Para ver el menú, escribí MENÚ.', 'empty': 'Todavía no hay zonas cargadas.',
      'which': '¿De qué zona? Escribí {word} y el nombre de tu zona. Por ejemplo: {word} {example}.', 'zones': 'Zonas: {names}.'}


def _plain(value):
    text = ''.join(c for c in unicodedata.normalize('NFD', str(value).lower()) if unicodedata.category(c) != 'Mn')
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]+', ' ', text)).strip()


def _text(value, limit):
    return re.sub(r'\s+', ' ', value).strip()[:limit] if isinstance(value, str) else ''


def clean(zones):
    """The calendar as it may be stored, or None when it is not valid. Order is the organization's."""
    if not isinstance(zones, list) or len(zones) > MAX_ZONES:
        return None
    out, seen = [], set()
    for zone in zones:
        if not isinstance(zone, dict) or set(zone) != {'name', 'lines'} or not isinstance(zone['lines'], list) or not 0 < len(zone['lines']) <= MAX_LINES:
            return None
        name = _text(zone['name'], 40)
        if not _plain(name) or _plain(name) in seen:
            return None
        seen.add(_plain(name))
        lines = []
        for line in zone['lines']:
            if not isinstance(line, dict) or set(line) != {'service', 'when'}:
                return None
            service, when = _text(line['service'], 40), _text(line['when'], 120)
            if not service or not when:
                return None
            lines.append({'service': service, 'when': when})
        out.append({'name': name, 'lines': lines})
    return out


def read(tenant):
    """The organization's zones; an empty list when it loaded none (or what is stored is not valid)."""
    return clean((getattr(tenant, 'configuracion', None) or {}).get(KEY)) or []


def save(tenant, zones):
    """Replace the organization's calendar. Returns what was stored, or None when the command is not valid."""
    from sqlalchemy.orm.attributes import flag_modified
    cleaned = clean(zones)
    if cleaned is None:
        return None
    config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    if cleaned:
        config[KEY] = cleaned
    else:
        config.pop(KEY, None)
    tenant.configuracion = config
    flag_modified(tenant, 'configuracion')
    return cleaned


def answer_text(zones, question):
    """The reply to a short «recolección Centro», or None when the message is not such a question.

    The whole message has to be the question, so a claim that mentions the rubbish keeps its usual path."""
    if not zones or not isinstance(question, str) or len(question) > 80:
        return None
    match = _ASK.fullmatch(_plain(question))
    if not match:
        return None
    topic, rest = match.group(1), match.group(2)
    if not rest:
        return '\n'.join([UI['which'].format(word=topic.upper() if topic in ('poda', 'cortes', 'corte', 'basura', 'residuos') else 'RECOLECCIÓN' if topic == 'recoleccion' else 'ZONA', example=zones[0]['name']),
                          UI['zones'].format(names=', '.join(zone['name'] for zone in zones)), UI['menu']])
    zone = next((z for z in zones if _plain(z['name']) == rest), None) or next((z for z in zones if _plain(z['name']) in rest.split(' ') or rest in _plain(z['name']).split(' ')), None)
    if zone is None:
        return None
    wanted = _TOPICS[topic]
    lines = [line for line in zone['lines'] if any(word in _plain(line['service']) for word in wanted)] or zone['lines']
    return '\n'.join([UI['zone'].format(name=zone['name']), *[f"{line['service']}: {line['when']}." for line in lines], UI['menu']])


def maybe_handle_zone_calendar(question, owner):
    """Answer the zone question in the chat (web and WhatsApp), where the organization loaded its calendar."""
    if not isinstance(question, str) or len(question) > 80 or not getattr(owner, 'id', None) or not _ASK.fullmatch(_plain(question)):
        return None
    from services.transit_arrivals import tenant_of_owner
    tenant = tenant_of_owner(owner)
    text = answer_text(read(tenant), question) if tenant is not None else None
    return {'message_body': text, 'message_type': 'text', 'botones': [], 'fuente': 'zone_calendar'} if text else None
