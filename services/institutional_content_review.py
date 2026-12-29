"""A second pair of eyes on what the assistant already says.

An organization repeats the same phone, e-mail and opening hours across many topics. When one
copy is corrected and another is not, a person gets two different answers and cannot tell which
one is true. This module reads the stored answers and points at those places, and at the links
whose review date has passed or is about to. It never changes an answer and never decides which
value is the right one: that is the team's call.

Only the words of the answers are read. Nothing a person asked is involved.
"""
import hashlib
import re
import unicodedata
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm.attributes import flag_modified

CONTRACT = 'chatboc.institutional_review.v1'
KEY = 'institutional_content_review'
SOON_DAYS = 30
STALE_DAYS = 180
MAX_FINDINGS = 60
MAX_ACCEPTED = 200
MAX_TOPICS = 12
MAX_STALE = 30

UI = {
    'title': 'Revisión del contenido',
    'intro': 'La plataforma compara teléfonos, correos y horarios entre todos los temas, y avisa qué enlaces hay que volver a revisar.',
    'show': 'Ver la revisión', 'hide': 'Cerrar',
    'badge_one': '1 punto para revisar', 'badge_many': '{n} puntos para revisar', 'badge_none': 'Sin puntos para revisar',
    'unavailable': 'No se pudo hacer la revisión. Probá de nuevo en un momento.',
    'empty': 'No hay contenido cargado para revisar.',
    'checked': 'Se revisaron {topics} temas y {links} enlaces.',
    'all_good': 'No se encontraron datos que se contradigan ni enlaces por vencer.',
    'findings_title': 'Datos que no coinciden',
    'findings_help': 'La plataforma no sabe cuál es el correcto. Abrí el tema, corregilo, o marcá que está bien así.',
    'kind_phone_area': 'El mismo número figura con dos características distintas',
    'kind_phone_length': 'Este teléfono tiene un dígito de más o de menos',
    'kind_phone_alike': 'Dos teléfonos casi iguales: puede haber un dígito mal escrito',
    'kind_email_alike': 'Dos correos casi iguales: puede haber una letra mal escrita',
    'kind_hours': 'El mismo contacto figura con horarios distintos',
    'kind_address': 'El mismo contacto figura con direcciones distintas',
    'appears_in': 'Figura en', 'open_topic': 'Abrir «{title}»',
    'accept': 'Está bien así', 'accepting': 'Guardando…', 'accepted_done': 'Listo. No se vuelve a avisar mientras esos datos no cambien.',
    'accept_failed': 'No se pudo guardar. Probá de nuevo.',
    'accepted_title_one': '1 punto marcado como correcto', 'accepted_title_many': '{n} puntos marcados como correctos',
    'restore': 'Volver a avisar', 'restored_done': 'Listo. Vuelve a aparecer en la revisión.',
    'links_title': 'Enlaces para volver a revisar',
    'links_help': 'Cada enlace tiene una fecha de revisión. Cuando esa fecha pasa, el asistente deja de mostrarlo hasta que el equipo confirme que sigue funcionando.',
    'link_open': 'Abrir el enlace', 'link_renew': 'Sigue funcionando: mostrarlo seis meses más', 'link_renewing': 'Guardando…',
    'link_renewed': 'Listo. El enlace se muestra seis meses más.', 'link_renew_failed': 'No se pudo guardar. Recargá la página y probá de nuevo.',
    'link_check': 'Abrí el enlace y confirmá que sigue llevando a donde dice. Si ya no sirve, quitalo desde el tema.',
    'link_expired': 'Dejó de mostrarse el {date}', 'link_today': 'Deja de mostrarse hoy',
    'link_soon_one': 'Deja de mostrarse mañana', 'link_soon_many': 'Deja de mostrarse en {n} días, el {date}',
    'stale_title': 'Temas sin cambios hace más de seis meses',
    'stale_help': 'Puede que sigan vigentes. Conviene leerlos de nuevo para confirmar que nada cambió.',
    'stale_since': 'Sin cambios desde el {date}',
    'more': 'Y {n} más.',
}

_MONTHS = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre',
           'octubre', 'noviembre', 'diciembre')
# Dates and decimal times are not phone numbers: they are blanked before looking for digits.
_DATE = re.compile(r'(?<!\d)\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(?!\d)|(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)'
                   r'|(?<!\d)\d{2}-\d{8}-\d(?!\d)|(?<!\d)\d{1,2}\.\d{3}\.\d{3}(?!\d)')
_DIGIT_RUN = re.compile(r'(?<![\w/@])\+?\(?\d+\)?(?:[ .-]{1,2}\(?\d+\)?)*(?![\w@])')
_WA_LINK = re.compile(r'(?:wa\.me/|phone=|tel:)\+?(\d{10,15})')
_EMAIL = re.compile(r'(?<![\w.+-])[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+')
_CLOCK = r'(\d{1,2})(?:[:.](\d{2}))?\s*(h(?:s|oras?)?\b\.?)?'
_HOURS = re.compile(r'(?<![\d:.,/-])' + _CLOCK + r'\s*(?:a|hasta|-|–|—)\s*(?:las?\s+)?' + _CLOCK + r'(?![\d:/-])', re.IGNORECASE)
_TITLE = (r'(?:Av(?:da)?|Avenida|Calle|Pasaje|Pje|Bv|Boulevard|Ruta|Gob|Gdor|Gral|Dr|Dra|Pte|Tte|Cnel|Cap|Sgto|Ing|Mtro|Pbro|Mons|Fray|'
          r'San|Santa|Don|Isla|Islas)')
_STREET = re.compile(
    r'(?<![\w.])((?:' + _TITLE + r'\.?\s+)*(?:(?:de|del)\s+(?:(?:la|las|los)\s+)?)?'
    r'[A-ZÁÉÍÓÚÑ][\wáéíóúñü]+(?:\s+(?:(?:de|del|y)\s+(?:(?:la|las|los)\s+)?)?[A-ZÁÉÍÓÚÑ][\wáéíóúñü]+){0,3})'
    r'\s+(?:N[°ºro.]*\s*)?(\d{2,5})(?![\w/:-]|\s*(?:h|hs|horas|años|días|personas|lugares|minutos|pesos|%)\b)')
_NOT_STREET = frozenset('''ley leyes ordenanza ordenanzas decretos resoluciones articulos edicion cp decreto resolucion res disposicion articulo art inciso expediente nota formulario planilla
anexo pagina pag codigo interno int piso telefono tel celular cel whatsapp linea dni cuit cuil ano año mayores menores
hasta desde entre cada mas menos unos unas son hay tiene tienen edad dias horas pesos
enero febrero marzo abril mayo junio julio agosto septiembre setiembre octubre noviembre diciembre
lunes martes miercoles jueves viernes sabado sabados domingo domingos'''.split())


def _fold(value):
    plain = unicodedata.normalize('NFKD', str(value)).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', ' ', plain).strip()


def _national(digits):
    """The ten digits of an Argentine number, however it was written. None when it is not one."""
    if digits[:4] in ('0800', '0810') and len(digits) in (10, 11):
        return digits
    if len(digits) >= 12 and digits.startswith('54'):
        digits = digits[2:]
    if len(digits) == 11 and digits[0] in '09':
        digits = digits[1:]
    if len(digits) == 12 and digits[0] == '0':
        digits = digits[1:]
    if len(digits) == 12:
        # The old mobile «15» after the area code.
        for area in (2, 3, 4):
            if digits[area:area + 2] == '15':
                digits = digits[:area] + digits[area + 2:]
                break
    if len(digits) == 10 and digits[0] in '123':
        return digits
    return None


def phones(text):
    """Every phone in a text as (ten digits, how it was written)."""
    found, clean = [], _DATE.sub(lambda m: ' ' * len(m.group()), text)
    for link in _WA_LINK.finditer(clean):
        number = _national(link.group(1))
        if number:
            found.append((number, link.group(1)))
    for run in _DIGIT_RUN.finditer(clean):
        groups = [(m.start(), m.end()) for m in re.finditer(r'\d+', run.group())]
        start = 0
        while start < len(groups):
            emitted = False
            for end in range(start, min(start + 6, len(groups))):
                digits = ''.join(run.group()[a:b] for a, b in groups[start:end + 1])
                if len(digits) > 13:
                    break
                number = _national(digits)
                if number:
                    found.append((number, run.group()[groups[start][0]:groups[end][1]].strip('() ')))
                    start, emitted = end + 1, True
                    break
            if not emitted:
                start += 1
    seen, unique = set(), []
    for number, written in found:
        if number not in seen:
            seen.add(number)
            unique.append((number, written))
    return unique


def odd_numbers(text, areas):
    """Digit runs that start like this organization's phones but have a digit too many or too few."""
    found, clean = [], _DATE.sub(lambda m: ' ' * len(m.group()), text)
    for run in _DIGIT_RUN.finditer(clean):
        written = run.group().strip()
        if phones(written):
            continue
        digits = re.sub(r'\D', '', written)
        if len(digits) >= 12 and digits.startswith('54'):
            digits = digits[2:]
        if digits[:1] == '0' and digits[:4] not in ('0800', '0810'):
            digits = digits[1:]
        if len(digits) in (9, 11) and digits[:4] in areas:
            found.append((digits, written))
    return found


def emails(text):
    seen, unique = set(), []
    for match in _EMAIL.finditer(text):
        value = match.group().rstrip('.').lower()
        if value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


_SCHEDULE_WORDS = re.compile(r'horario|atiend|atenci[oó]n|abre|abiert|lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado', re.IGNORECASE)


def hours(text):
    """Opening hours in a text as ('08:00–16:00', how it was written).

    «de 2 a 4 personas» is not a schedule: a range counts when it carries a clock mark (8:30, 15 h)
    or when the sentence around it speaks of opening hours."""
    found, schedule = [], bool(_SCHEDULE_WORDS.search(text))
    for match in _HOURS.finditer(text):
        h1, m1, mark1, h2, m2, mark2 = match.groups()
        marked = bool(m1 or m2 or mark1 or mark2)
        if not marked and not (schedule and 6 <= int(h1) <= 22):
            continue
        start, end = int(h1) * 60 + int(m1 or 0), int(h2) * 60 + int(m2 or 0)
        if int(h1) > 23 or int(h2) > 24 or int(m1 or 0) > 59 or int(m2 or 0) > 59 or not start < end:
            continue
        found.append((f'{start // 60:02d}:{start % 60:02d}–{end // 60:02d}:{end % 60:02d}', match.group().strip(' .')))
    return found


def addresses(text):
    """Street and number as ('thorne 1085', how it was written)."""
    clean = _DATE.sub(lambda m: ' ' * len(m.group()), text)
    for run in _DIGIT_RUN.finditer(clean):
        if len(re.sub(r'\D', '', run.group())) > 5:  # a phone, never a street number
            clean = clean[:run.start()] + ' ' * len(run.group()) + clean[run.end():]
    found = []
    for match in _STREET.finditer(clean):
        name, number = match.group(1).strip(), match.group(2)
        words = _fold(name).split()
        # «9 de Julio 123» is a street; «Julio 2026» is a month.
        month = words[-1] in _NOT_STREET and not (name.lower().startswith('de ') and re.search(r'\d\s*$', clean[:match.start()]))
        if not words or month or words[0] in _NOT_STREET - {words[-1]} or len(words[-1]) < 3:
            continue
        found.append((f'{words[-1]} {number}', f'{name} {number}'))
    return found


def _distance_one(a, b):
    """True when two strings of the same kind differ by one character or one swap."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _units(node):
    """The pieces of an answer that speak of one place each.

    A block that lists several places, one per line, is read line by line. A block that is the card
    of one place (address, phone, e-mail and hours on separate lines) is read as a whole."""
    for block in re.split(r'\n[ \t]*\n', str(node.get('text') or '')):
        lines = [line for line in block.split('\n') if line.strip()]
        if not lines:
            continue
        places = {key for line in lines for key, _ in addresses(line)}
        # A line that carries both a street and a phone or e-mail is one place of a list, even when
        # the other places of that list have no street written yet.
        listed = any(addresses(line) and (phones(line) or emails(line)) for line in lines)
        if len(lines) > 1 and (listed or len(places) >= 2 or sum(1 for line in lines if hours(line)) >= 2):
            yield from lines
        else:
            yield '\n'.join(lines)
    for link in node.get('links') or []:
        if isinstance(link, dict) and link.get('url'):
            yield str(link['url'])


def _fingerprint(kind, values):
    return hashlib.sha256(('\x1f'.join([kind] + sorted(values))).encode()).hexdigest()[:24]


def _topics(nodes, ids):
    ordered = sorted(ids, key=lambda key: _fold(nodes[key]['title']))
    return [{'id': key, 'title': nodes[key]['title']} for key in ordered[:MAX_TOPICS]], max(0, len(ordered) - MAX_TOPICS)


def _finding(nodes, kind, about, variants):
    """variants: [(key, shown, {node ids})] — the values that disagree and where each one is."""
    values = []
    for _, shown, where in sorted(variants, key=lambda item: (-len(item[2]), item[1])):
        topics, more = _topics(nodes, where)
        values.append({'value': shown, 'topics': topics, 'more_topics': more})
    return {'id': _fingerprint(kind, [key for key, _, _ in variants] + ([about[0]] if about else [])), 'kind': kind,
            'about': about[1] if about else None, 'values': values}


_SCANS = {}


def scan_revision(state):
    """scan() once per stored version: the answers of a version never change."""
    key = state['revision']
    if key not in _SCANS:
        if len(_SCANS) > 16:
            _SCANS.clear()
        _SCANS[key] = scan(state['bundle'])
    return deepcopy(_SCANS[key])


def scan(bundle):
    """Every place where the stored answers disagree with each other."""
    nodes = bundle['nodes']
    phone_where, phone_shown, email_where, together = {}, {}, {}, set()
    contact_hours, contact_places, contact_shown = {}, {}, {}
    for key, node in nodes.items():
        in_node = set()
        for unit in _units(node):
            unit_phones, unit_emails = phones(unit), emails(unit)
            for number, written in unit_phones:
                phone_where.setdefault(number, set()).add(key)
                phone_shown.setdefault(number, written)
                in_node.add(number)
            for address in unit_emails:
                email_where.setdefault(address, set()).add(key)
            unit_hours, unit_places = hours(unit), list(dict(addresses(unit)).items())
            contacts = [('tel:' + number, written) for number, written in unit_phones] + [('mail:' + a, a) for a in unit_emails]
            anchors = contacts + ([('dir:' + unit_places[0][0], unit_places[0][1])] if len(unit_places) == 1 else [])
            for anchor, shown in anchors:
                contact_shown.setdefault(anchor, shown)
                if unit_hours:
                    combo = tuple(sorted({h for h, _ in unit_hours}))
                    written = ' y '.join(dict.fromkeys(w for _, w in unit_hours))
                    contact_hours.setdefault(anchor, {}).setdefault(combo, [written, set()])[1].add(key)
            # One place per piece: a piece that names several places says nothing about each contact.
            if len(unit_places) == 1 and len(contacts) <= 4:
                place, written = unit_places[0]
                for anchor, _ in contacts:
                    contact_places.setdefault(anchor, {}).setdefault((place,), [written, set()])[1].add(key)
        together.update((a, b) for a in in_node for b in in_node if a < b)
    findings = []
    by_line = {}
    for number in phone_where:
        if not number.startswith('0'):
            by_line.setdefault(number[-6:], []).append(number)
    paired = set()
    for numbers in by_line.values():
        if len(numbers) > 1:
            paired.update(numbers)
            findings.append(_finding(nodes, 'phone_area', None, [(n, phone_shown[n], phone_where[n]) for n in numbers]))
    plain = sorted(n for n in phone_where if n not in paired)
    for i, first in enumerate(plain):
        for second in plain[i + 1:]:
            # An office that lists its two lines side by side means both: that is not a slip.
            if len(first) == len(second) and (first, second) not in together and _distance_one(first, second):
                findings.append(_finding(nodes, 'phone_alike', None, [(n, phone_shown[n], phone_where[n]) for n in (first, second)]))
    counts = {}
    for number in phone_where:
        if not number.startswith('0'):
            counts[number[:4]] = counts.get(number[:4], 0) + 1
    areas = {area for area, count in counts.items() if count >= 3}
    odd = {}
    for key, node in nodes.items():
        for line in _units(node):
            for digits, written in odd_numbers(line, areas):
                odd.setdefault(digits, [written, set()])[1].add(key)
    for digits, (written, where) in odd.items():
        findings.append(_finding(nodes, 'phone_length', None, [(digits, written, where)]))
    mails = sorted(email_where)
    for i, first in enumerate(mails):
        for second in mails[i + 1:]:
            (local1, host1), (local2, host2) = first.split('@', 1), second.split('@', 1)
            alike = (host1 == host2 and len(local1) >= 5 and _distance_one(local1, local2)) or \
                    (local1 == local2 and len(local1) >= 5 and _distance_one(host1, host2))
            if alike:
                findings.append(_finding(nodes, 'email_alike', None, [(m, m, email_where[m]) for m in (first, second)]))
    for kind, table in (('address', contact_places), ('hours', contact_hours)):
        merged = {}
        for anchor, variants in table.items():
            # A topic that gives fewer details than another does not contradict it: only values that
            # neither contain the other count.
            clash = {a for a in variants for b in variants if a != b and not set(a) <= set(b) and not set(b) <= set(a)}
            if clash:
                # Two contacts of the same office disagree in the same way: one finding, not two.
                merged.setdefault(tuple(sorted(clash)), (anchor, {value: variants[value] for value in clash}))
        for anchor, variants in merged.values():
            findings.append(_finding(nodes, kind, (anchor, contact_shown[anchor]),
                                     [(' '.join(value), written, where) for value, (written, where) in variants.items()]))
    order = {'phone_area': 0, 'phone_length': 1, 'phone_alike': 2, 'email_alike': 3, 'address': 4, 'hours': 5}
    findings.sort(key=lambda item: (order[item['kind']], item['values'][0]['value']))
    return findings


def _day(value):
    return f'{value.day} de {_MONTHS[value.month - 1]} de {value.year}'


def links_due(bundle, today):
    """Links past their review date (the assistant already hides them) or about to be."""
    seen = {}
    for key, node in bundle['nodes'].items():
        for link in node.get('links') or []:
            try:
                until = datetime.fromisoformat(str(link['review_after']).replace('Z', '+00:00'))
            except (KeyError, ValueError):
                continue
            entry = seen.setdefault(link.get('id') or link.get('url'), {'label': link.get('label'), 'url': link.get('url'), 'until': until, 'where': set()})
            entry['where'].add(key)
    due = []
    for link_id, entry in seen.items():
        days = (entry['until'].astimezone(today.tzinfo).date() - today.date()).days
        if days > SOON_DAYS:
            continue
        topics, more = _topics(bundle['nodes'], entry['where'])
        due.append({'id': str(link_id)[:120], 'label': entry['label'], 'url': entry['url'], 'state': 'expired' if entry['until'] <= today else 'soon',
                    'days': days, 'date': _day(entry['until'].astimezone(today.tzinfo)), 'review_after': entry['until'].isoformat(),
                    'topics': topics, 'more_topics': more})
    due.sort(key=lambda item: item['review_after'])
    return due


def stale_topics(bundle, dates, today):
    """Topics nobody touched in six months. dates: {'loaded': day, 'corrected': {topic: day}}, days as YYYY-MM-DD."""
    stale, corrected = [], dates.get('corrected') or {}
    for key, node in bundle['nodes'].items():
        stamp = corrected.get(key) or dates.get('loaded')
        if key == bundle.get('start') or not stamp:
            continue
        try:
            when = datetime.strptime(stamp, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            continue
        days = (today.date() - when).days
        if days > STALE_DAYS:
            stale.append({'id': key, 'title': node['title'], 'updated_at': stamp, 'days': days, 'date': f'{when.day} de {_MONTHS[when.month - 1]} de {when.year}'})
    stale.sort(key=lambda item: (item['updated_at'], _fold(item['title'])))
    return stale


def _accepted(tenant):
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    saved = config.get(KEY) if isinstance(config.get(KEY), dict) else {}
    marks = saved.get('accepted') if isinstance(saved.get('accepted'), dict) else {}
    return {key: value for key, value in marks.items() if isinstance(key, str) and re.fullmatch(r'[0-9a-f]{24}', key)}


def review(tenant, state, *, dates=None, today=None):
    """The whole review for the team's panel."""
    today = today or datetime.now(timezone(timedelta(hours=-3)))
    base = {'contract_version': CONTRACT, 'tenant': {'id': tenant.id, 'slug': tenant.slug}, 'ui': deepcopy(UI)}
    if not state:
        return {**base, 'revision': None, 'checked': {'topics': 0, 'links': 0}, 'findings': [], 'accepted': [], 'links': [],
                'stale': [], 'stale_count': 0, 'pending': 0}
    bundle, marks = state['bundle'], _accepted(tenant)
    found = scan_revision(state)
    link_ids = {link.get('id') or link.get('url') for node in bundle['nodes'].values() for link in node.get('links') or []}
    due, stale = links_due(bundle, today), stale_topics(bundle, dates or {}, today)
    open_findings = [item for item in found if item['id'] not in marks][:MAX_FINDINGS]
    accepted = [{**item, 'accepted_at': marks[item['id']].get('at') if isinstance(marks[item['id']], dict) else None}
                for item in found if item['id'] in marks][:MAX_FINDINGS]
    return {**base, 'revision': state['revision'], 'checked': {'topics': len(bundle['nodes']), 'links': len(link_ids)},
            'findings': open_findings, 'accepted': accepted, 'links': due, 'stale': stale[:MAX_STALE], 'stale_count': len(stale),
            'pending': len(open_findings) + len(due)}


def mark(session, tenant, state, finding_id, accepted, *, now=None):
    """The team says a difference is right as it is, or takes that back. Returns the review again."""
    marks = _accepted(tenant)
    current = {item['id'] for item in scan_revision(state)} if state else set()
    if accepted:
        if finding_id not in current:
            return None
        marks[finding_id] = {'at': (now or datetime.now(timezone.utc)).isoformat()}
    else:
        marks.pop(finding_id, None)
    # Marks of differences that no longer exist are dropped: if the data changes back, the team hears again.
    marks = {key: value for key, value in marks.items() if key in current}
    marks = dict(sorted(marks.items(), key=lambda item: str((item[1] or {}).get('at')))[-MAX_ACCEPTED:])
    config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    config[KEY] = {'accepted': marks}
    tenant.configuracion = config
    flag_modified(tenant, 'configuracion')
    session.commit()
    return True
