"""«Líneas de ayuda»: the emergency and assistance phones a municipality wants always at hand.

Each organization loads its own list, because the numbers change from one province to another and a phone
that does not answer is worse than none. Nothing is built in. Stored in `tenant.configuracion['help_lines']`.
"""
import re
import unicodedata

KEY = 'help_lines'
MAX_LINES = 12
_PHONE = re.compile(r'[0-9+][0-9 ()+-]{1,22}')
# The whole message has to be the request: a claim that mentions an emergency keeps its usual path.
_ASKS = {'ayuda', 'emergencia', 'emergencias', 'urgencia', 'urgencias', 'necesito ayuda', 'telefonos utiles', 'telefonos de ayuda',
         'telefonos de emergencia', 'numeros de emergencia', 'numeros utiles', 'lineas de ayuda', 'linea de ayuda'}
UI = {'title': 'Teléfonos de ayuda', 'danger': 'Si alguien está en peligro ahora, llamá ya.', 'menu': 'Para ver el menú, escribí MENÚ.',
      'empty': 'Todavía no hay teléfonos de ayuda cargados.', 'invalid': 'Revisá la lista: cada línea necesita un nombre y un teléfono.'}


def _text(value, limit):
    return re.sub(r'\s+', ' ', value).strip()[:limit] if isinstance(value, str) else ''


def clean(lines):
    """The list as it may be stored, or None when it is not a valid list. Order is the organization's."""
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        return None
    out, seen = [], set()
    for line in lines:
        if not isinstance(line, dict) or set(line) - {'name', 'phone', 'note'}:
            return None
        name, phone, note = _text(line.get('name'), 60), _text(line.get('phone'), 24), _text(line.get('note', ''), 120)
        if not name or not _PHONE.fullmatch(phone) or sum(c.isdigit() for c in phone) < 3 or phone in seen:
            return None
        seen.add(phone)
        out.append({'name': name, 'phone': phone, **({'note': note} if note else {})})
    return out


def read(tenant):
    """The organization's help lines; an empty list when it loaded none (or what is stored is not valid)."""
    stored = (getattr(tenant, 'configuracion', None) or {}).get(KEY)
    return clean(stored) or []


def save(tenant, lines):
    """Replace the organization's list. Returns the stored list, or None when the command is not valid."""
    from sqlalchemy.orm.attributes import flag_modified
    cleaned = clean(lines)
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


def asked(question):
    """True when a short message is, whole, a request for help phones («ayuda», «emergencia», «teléfonos útiles»)."""
    if not isinstance(question, str) or len(question) > 40:
        return False
    plain = ''.join(c for c in unicodedata.normalize('NFD', question.lower()) if unicodedata.category(c) != 'Mn')
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z ]+', ' ', plain)).strip() in _ASKS


def describe(lines):
    """One phone per line, the number first: it is what a person in a hurry looks for, and it reads well aloud."""
    rows = [f"{line['phone']}: {line['name']}" + (f" ({line['note']})" if line.get('note') else '') + '.' for line in lines]
    return '\n'.join([UI['title'] + '.', *rows, UI['danger'], UI['menu']])


def maybe_handle_help_lines(question, owner):
    """Answer «ayuda» / «emergencia» with the organization's phones (web and WhatsApp), where it loaded any.

    Returns a reply in the responder's shape, or None so the message follows its usual path."""
    if not asked(question) or not getattr(owner, 'id', None):
        return None
    from services.transit_arrivals import tenant_of_owner
    tenant = tenant_of_owner(owner)
    lines = read(tenant) if tenant is not None else []
    if not lines:
        return None
    return {'message_body': describe(lines), 'message_type': 'text', 'botones': [], 'fuente': 'help_lines'}
