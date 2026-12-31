"""«Turnos»: appointments an organization offers (a procedure, a service, an interview), booked by the person alone.

Each organization defines its agendas (what for, where, which days and hours, how many people per slot);
nothing is built in. A booking keeps the name the person typed and the last three digits of their document,
never the whole number. Agendas live in `tenant.configuracion['appointments']`; bookings in `mun_turnos`.
"""
import hashlib
import hmac
import re
import secrets
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from services.institutional_assistant_content import ContentError

KEY = 'appointments'
MAX_AGENDAS, MAX_CLOSED, MAX_DAYS_SHOWN = 12, 80, 21
RETENTION_DAYS = 30
SAME_DAY_MARGIN_MIN = 60
ART = timezone(timedelta(hours=-3))
_WEEKDAYS = ('lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo')
_MONTHS = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre')
_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I: codes are read aloud and typed
_DEVELOPMENT_SECRET = 'una-llave-secreta-muy-segura-para-desarrollo-local'
_ASKS = {'turno', 'turnos', 'sacar turno', 'sacar un turno', 'quiero un turno', 'quiero turno', 'pedir turno', 'pedir un turno',
         'necesito un turno', 'necesito turno', 'quiero sacar un turno', 'quiero sacar turno', 'reservar turno', 'reservar un turno'}
UI = {
    'title': 'Sacar un turno', 'choose_agenda': '¿Para qué es el turno?', 'choose_day': 'Elegí el día', 'choose_time': 'Elegí el horario',
    'your_data': 'Tus datos', 'name': 'Nombre y apellido', 'document': 'Número de documento', 'confirm': 'Confirmar turno',
    'privacy': 'Guardamos tu nombre y los últimos tres números de tu documento para reconocerte cuando llegues. Se borran 30 días después del turno.',
    'booked': 'Turno confirmado', 'code': 'Tu código', 'keep_code': 'Anotalo o sacale una foto: lo vas a mostrar cuando llegues y sirve para cancelar.',
    'no_slots': 'No hay turnos disponibles en los próximos días.', 'empty': 'Todavía no hay turnos para sacar por acá.',
    'cancel_title': 'Cancelar un turno', 'cancel': 'Cancelar turno', 'cancelled': 'Turno cancelado. El horario quedó libre para otra persona.',
    'slot_taken': 'Ese horario se acaba de ocupar. Elegí otro.', 'already_booked': 'Ya tenés un turno para esto. Para cambiarlo, cancelá el anterior con tu código.',
    'invalid_name': 'Escribí tu nombre y apellido, solo con letras.', 'invalid_document': 'El documento lleva solo números, entre 6 y 10.',
    'booking_unknown': 'No encontramos un turno con ese código y ese documento.', 'unavailable': 'No pudimos guardar el turno en este momento. Probá de nuevo en unos minutos.',
    'agenda_has_bookings': 'Todavía hay personas con turno para eso. Cancelá esos turnos antes de quitarlo.',
    'staff_cancel_note': 'Al cancelar desde acá no se le avisa a la persona: no guardamos su teléfono.',
    'add_calendar': 'Agregar a mi calendario', 'copy_code': 'Copiar el código', 'code_copied': 'Código copiado.', 'searching': 'Buscando turnos…',
    'slots_failed': 'No pudimos leer los turnos disponibles.', 'retry': 'Reintentar', 'saving': 'Guardando…', 'cancelling': 'Cancelando…', 'at': 'a las',
    'share_whatsapp': 'Enviar por WhatsApp',
    'chat_title': 'Turnos.', 'chat_for': 'Podés sacar turno para: {names}.', 'chat_link': 'Elegí día y horario acá: {link}', 'menu': 'Para ver el menú, escribí MENÚ.',
}


def _text(value, limit):
    return re.sub(r'\s+', ' ', value).strip()[:limit] if isinstance(value, str) else ''


def _plain(value):
    text = ''.join(c for c in unicodedata.normalize('NFD', str(value).lower()) if unicodedata.category(c) != 'Mn')
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]+', ' ', text)).strip()


def _minutes(value):
    match = re.fullmatch(r'([01]\d|2[0-3]):([0-5]\d)', value) if isinstance(value, str) else None
    return int(match.group(1)) * 60 + int(match.group(2)) if match else None


def _whole(value, low, high, default=None):
    if value is None and default is not None:
        return default
    return value if type(value) is int and low <= value <= high else None


def clean(config):
    """The agendas as they may be stored, or None when the command is not valid. Order is the organization's."""
    if not isinstance(config, dict) or set(config) - {'agendas', 'closed'} or not isinstance(config.get('agendas'), list) or len(config['agendas']) > MAX_AGENDAS:
        return None
    closed = config.get('closed', [])
    if not isinstance(closed, list) or len(closed) > MAX_CLOSED:
        return None
    days_off = set()
    for day in closed:
        try:
            days_off.add(date.fromisoformat(day).isoformat() if isinstance(day, str) and len(day) == 10 else None)
        except ValueError:
            return None
    if None in days_off:
        return None
    agendas, ids = [], set()
    for raw in config['agendas']:
        if not isinstance(raw, dict) or set(raw) - {'id', 'name', 'place', 'note', 'days', 'start', 'end', 'every', 'capacity', 'ahead'}:
            return None
        name, start, end = _text(raw.get('name'), 60), _minutes(raw.get('start')), _minutes(raw.get('end'))
        every, capacity, ahead = _whole(raw.get('every'), 5, 240, 30), _whole(raw.get('capacity'), 1, 20, 1), _whole(raw.get('ahead'), 1, 60, 14)
        days = raw.get('days')
        if (not name or start is None or end is None or None in (every, capacity, ahead) or every % 5 or not isinstance(days, list) or not days
                or any(type(day) is not int or not 0 <= day <= 6 for day in days) or len(set(days)) != len(days)
                or not 1 <= (end - start) // every <= 96):
            return None
        given = raw.get('id')
        slug = given if isinstance(given, str) and re.fullmatch(r'[a-z0-9][a-z0-9-]{1,29}', given) else (_plain(name).replace(' ', '-')[:26].strip('-') or 'agenda')
        if given not in (None, '') and slug != given:
            return None
        base, n = slug, 2
        while slug in ids:
            if given:
                return None  # the same id twice
            slug, n = f'{base}-{n}', n + 1
        ids.add(slug)
        agendas.append({'id': slug, 'name': name, 'place': _text(raw.get('place', ''), 120), 'note': _text(raw.get('note', ''), 200), 'days': sorted(days),
                        'start': raw['start'], 'end': raw['end'], 'every': every, 'capacity': capacity, 'ahead': ahead})
    return {'agendas': agendas, 'closed': sorted(days_off)}


def read(tenant):
    """The organization's agendas; none when it loaded none (or what is stored is not valid)."""
    return clean((getattr(tenant, 'configuracion', None) or {}).get(KEY)) or {'agendas': [], 'closed': []}


def save(tenant, config, *, now=None):
    """Replace the organization's agendas. Returns what was stored, or None when the command is not valid.

    An agenda with people still booked cannot be removed: they would arrive to a desk that no longer expects them.
    """
    from sqlalchemy.orm.attributes import flag_modified
    cleaned = clean(config)
    if cleaned is None:
        return None
    gone = {agenda['id'] for agenda in read(tenant)['agendas']} - {agenda['id'] for agenda in cleaned['agendas']}
    if gone and getattr(tenant, 'id', None):
        from models_turnos import MunicipalTurno
        today = (now or datetime.now(timezone.utc)).astimezone(ART).date()
        if MunicipalTurno.query.filter(MunicipalTurno.tenant_id == tenant.id, MunicipalTurno.agenda.in_(sorted(gone)), MunicipalTurno.estado == 'confirmado',
                                       MunicipalTurno.fecha >= today).first() is not None:
            raise ContentError('appointments_agenda_has_bookings', 409)
    stored = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    if cleaned['agendas']:
        stored[KEY] = cleaned
    else:
        stored.pop(KEY, None)
    tenant.configuracion = stored
    flag_modified(tenant, 'configuracion')
    return cleaned


def public_agendas(config):
    """What anybody may know about each agenda: what it is for, where, and what to bring."""
    return [{'id': agenda['id'], 'name': agenda['name'], 'place': agenda['place'], 'note': agenda['note']} for agenda in config['agendas']]


def day_label(day):
    return f'{_WEEKDAYS[day.weekday()]} {day.day} de {_MONTHS[day.month - 1]}'


def _agenda(config, agenda_id):
    found = next((agenda for agenda in config['agendas'] if agenda['id'] == agenda_id), None)
    if found is None:
        raise ContentError('appointments_agenda_unknown', 404)
    return found


def _offered(agenda, closed, now):
    """The slots this agenda offers from now on, by day: {date: ['08:00', …]}. Today only with an hour's notice."""
    local = now.astimezone(ART)
    start, end, every = _minutes(agenda['start']), _minutes(agenda['end']), agenda['every']
    times = [f'{minute // 60:02d}:{minute % 60:02d}' for minute in range(start, end - every + 1, every)]
    offered = {}
    for offset in range(agenda['ahead'] + 1):
        day = local.date() + timedelta(days=offset)
        if day.weekday() not in agenda['days'] or day.isoformat() in closed:
            continue
        left = [time for time in times if _minutes(time) >= local.hour * 60 + local.minute + SAME_DAY_MARGIN_MIN] if offset == 0 else times
        if left:
            offered[day] = left
    return offered


def availability(tenant, agenda_id, *, now=None):
    """The next days with free slots for an agenda: [{date, label, slots: [{time, free}]}]."""
    from models_turnos import MunicipalTurno
    config = read(tenant)
    agenda = _agenda(config, agenda_id)
    offered = _offered(agenda, config['closed'], now or datetime.now(timezone.utc))
    if not offered:
        return []
    rows = (MunicipalTurno.query.with_entities(MunicipalTurno.fecha, MunicipalTurno.hora)
            .filter(MunicipalTurno.tenant_id == tenant.id, MunicipalTurno.agenda == agenda['id'], MunicipalTurno.clave.isnot(None),
                    MunicipalTurno.fecha >= min(offered), MunicipalTurno.fecha <= max(offered)).all())
    taken = Counter((row[0], row[1]) for row in rows)
    days = []
    for day, times in offered.items():
        slots = [{'time': time, 'free': agenda['capacity'] - taken[(day, time)]} for time in times if agenda['capacity'] - taken[(day, time)] > 0]
        if slots:
            days.append({'date': day.isoformat(), 'label': day_label(day), 'slots': slots})
    return days[:MAX_DAYS_SHOWN]


def _document_digest(tenant_id, document):
    from flask import current_app
    secret = str(current_app.config.get('SECRET_KEY') or '')
    if len(secret) < 16 or secret == _DEVELOPMENT_SECRET:
        # With a guessable key the digest of a document could be reversed by trying every number.
        raise ContentError('appointments_unavailable', 503)
    return hmac.new(secret.encode(), f'turnos-v1|{tenant_id}|{document}'.encode(), hashlib.sha256).hexdigest()


def _person(name, document):
    name = _text(name, 80)
    if len(re.findall(r'[^\W\d_]', name)) < 3 or not re.fullmatch(r"[^\W\d_]+(?:[ '.\-]+[^\W\d_]+)*\.?", name):
        raise ContentError('appointments_invalid_name', 400)
    digits = re.sub(r'[ .\-]', '', document) if isinstance(document, str) else ''
    if not re.fullmatch(r'\d{6,10}', digits):
        raise ContentError('appointments_invalid_document', 400)
    return name, digits


def _tidy(tenant_id, today):
    """Past bookings stop holding their slot and their person, and are deleted after the retention period."""
    from models import db
    from models_turnos import MunicipalTurno
    (MunicipalTurno.query.filter(MunicipalTurno.tenant_id == tenant_id, MunicipalTurno.fecha < today,
                                 (MunicipalTurno.clave.isnot(None)) | (MunicipalTurno.persona.isnot(None)))
     .update({'clave': None, 'persona': None}, synchronize_session=False))
    MunicipalTurno.query.filter(MunicipalTurno.tenant_id == tenant_id, MunicipalTurno.fecha < today - timedelta(days=RETENTION_DAYS)).delete(synchronize_session=False)
    db.session.commit()


def book(tenant, agenda_id, day, time, name, document, *, origin='web', now=None):
    """Book one slot. Returns what the person needs to keep; raises ContentError with the reason otherwise."""
    from sqlalchemy.exc import IntegrityError
    from models import db
    from models_turnos import MunicipalTurno
    now = now or datetime.now(timezone.utc)
    config = read(tenant)
    agenda = _agenda(config, agenda_id)
    name, digits = _person(name, document)
    try:
        wanted = date.fromisoformat(day) if isinstance(day, str) and len(day) == 10 else None
    except ValueError:
        wanted = None
    if wanted is None or time not in _offered(agenda, config['closed'], now).get(wanted, ()):
        raise ContentError('appointments_slot_unknown', 400)
    digest = _document_digest(tenant.id, digits)
    person = f'{tenant.id}:{agenda["id"]}:{digest[:48]}'
    _tidy(tenant.id, now.astimezone(ART).date())
    if MunicipalTurno.query.filter_by(persona=person).first() is not None:
        raise ContentError('appointments_already_booked', 409)
    for seat in range(agenda['capacity']):
        booking = MunicipalTurno(tenant_id=tenant.id, agenda=agenda['id'], fecha=wanted, hora=time, nombre=name, documento_fin=digits[-3:], documento_hash=digest,
                                 codigo=''.join(secrets.choice(_CODE_ALPHABET) for _ in range(6)), estado='confirmado',
                                 clave=f'{tenant.id}:{agenda["id"]}:{wanted.isoformat()}:{time}:{seat}', persona=person, origen=origin if origin in ('web', 'whatsapp', 'panel') else 'web')
        try:
            with db.session.begin_nested():
                db.session.add(booking)
        except IntegrityError:
            # The seat was taken an instant ago, or the same person booked from another screen.
            if MunicipalTurno.query.filter_by(persona=person).first() is not None:
                raise ContentError('appointments_already_booked', 409)
            continue
        db.session.commit()
        return {'code': booking.codigo, 'agenda': agenda['name'], 'date': wanted.isoformat(), 'label': day_label(wanted), 'time': time, 'place': agenda['place'], 'note': agenda['note']}
    db.session.rollback()
    raise ContentError('appointments_slot_taken', 409)


def cancel(tenant, code, document, *, now=None):
    """The person cancels with their code and document. The same answer for a wrong code and a wrong document."""
    from models import db
    from models_turnos import MunicipalTurno
    code = re.sub(r'[^A-Z0-9]', '', code.upper()) if isinstance(code, str) else ''
    digits = re.sub(r'[ .\-]', '', document) if isinstance(document, str) else ''
    booking = MunicipalTurno.query.filter_by(tenant_id=tenant.id, codigo=code, estado='confirmado').first() if 4 <= len(code) <= 8 and re.fullmatch(r'\d{6,10}', digits) else None
    today = (now or datetime.now(timezone.utc)).astimezone(ART).date()
    if booking is None or booking.fecha < today or not hmac.compare_digest(booking.documento_hash, _document_digest(tenant.id, digits)):
        raise ContentError('appointments_booking_unknown', 404)
    booking.estado, booking.clave, booking.persona = 'cancelado', None, None
    db.session.commit()
    return True


def staff_day(tenant, agenda_id, day):
    """Who comes on a day, for the desk: time, name, end of the document and code. Standing bookings only."""
    from models_turnos import MunicipalTurno
    agenda = _agenda(read(tenant), agenda_id)
    try:
        wanted = date.fromisoformat(day) if isinstance(day, str) and len(day) == 10 else None
    except ValueError:
        wanted = None
    if wanted is None:
        raise ContentError('appointments_slot_unknown', 400)
    rows = (MunicipalTurno.query.filter_by(tenant_id=tenant.id, agenda=agenda['id'], fecha=wanted, estado='confirmado')
            .order_by(MunicipalTurno.hora, MunicipalTurno.id).limit(500).all())
    return {'agenda': agenda['name'], 'date': wanted.isoformat(), 'label': day_label(wanted),
            'bookings': [{'id': row.id, 'time': row.hora, 'name': row.nombre, 'document_end': row.documento_fin, 'code': row.codigo} for row in rows]}


def staff_counts(tenant, *, now=None, days=14):
    """How many people are booked per agenda and day from today on, for the panel: {agenda: [{date, label, count}]}."""
    from sqlalchemy import func
    from models_turnos import MunicipalTurno
    today = (now or datetime.now(timezone.utc)).astimezone(ART).date()
    rows = (MunicipalTurno.query.with_entities(MunicipalTurno.agenda, MunicipalTurno.fecha, func.count(MunicipalTurno.id))
            .filter(MunicipalTurno.tenant_id == tenant.id, MunicipalTurno.estado == 'confirmado', MunicipalTurno.fecha >= today, MunicipalTurno.fecha <= today + timedelta(days=days))
            .group_by(MunicipalTurno.agenda, MunicipalTurno.fecha).order_by(MunicipalTurno.fecha).all())
    counts = {}
    for agenda, day, count in rows:
        counts.setdefault(agenda, []).append({'date': day.isoformat(), 'label': day_label(day), 'count': int(count)})
    return counts


def staff_cancel(tenant, booking_id):
    """The desk cancels a booking (the office closes that day, the person called). Frees the slot."""
    from models import db
    from models_turnos import MunicipalTurno
    booking = MunicipalTurno.query.filter_by(tenant_id=tenant.id, id=booking_id, estado='confirmado').first() if type(booking_id) is int else None
    if booking is None:
        raise ContentError('appointments_booking_unknown', 404)
    booking.estado, booking.clave, booking.persona = 'cancelado', None, None
    db.session.commit()
    return True


def asked(question):
    """True when a short message is, whole, a request for an appointment («turno», «quiero sacar un turno»)."""
    return isinstance(question, str) and len(question) <= 40 and _plain(question) in _ASKS


def public_link(tenant, *, whatsapp=False):
    """Where the person books: the organization's public appointments page.

    A link handed on WhatsApp says so (`?via=wa`), only so the organization can count how many bookings began there.
    """
    from flask import current_app
    base = str(current_app.config.get('PUBLIC_FRONTEND_URL') or current_app.config.get('FRONTEND_URL') or '').split(',')[0].strip().rstrip('/')
    if not base.startswith('https://'):
        base = 'https://www.chatboc.ar'
    return f'{base}/t/{tenant.slug}/turnos' + ('?via=wa' if whatsapp else '')


def describe(agendas, link):
    """The chat answer: what can be booked and where. Booking itself happens on the page, not in the chat."""
    names = [agenda['name'] for agenda in agendas]
    listed = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' y ' + names[-1]
    return '\n'.join([UI['chat_title'], UI['chat_for'].format(names=listed), UI['chat_link'].format(link=link), UI['menu']])


def answer_text(tenant, question, *, whatsapp=False):
    """The reply to «turno» for an organization with agendas, or None so the message keeps its usual path."""
    if not asked(question):
        return None
    agendas = read(tenant)['agendas']
    return describe(agendas, public_link(tenant, whatsapp=whatsapp)) if agendas else None


def staff_month(tenant, *, now=None):
    """This month's bookings for the panel: how many were made, how many of those began on WhatsApp, how many were cancelled.

    Counts only. A booking is deleted 30 days after its date, so every booking made this month is still there.
    """
    from sqlalchemy import func
    from models_turnos import MunicipalTurno
    local = (now or datetime.now(timezone.utc)).astimezone(ART)
    start = datetime(local.year, local.month, 1, tzinfo=ART)
    rows = (MunicipalTurno.query.with_entities(MunicipalTurno.estado, MunicipalTurno.origen, func.count(MunicipalTurno.id))
            .filter(MunicipalTurno.tenant_id == tenant.id, MunicipalTurno.created_at >= start).group_by(MunicipalTurno.estado, MunicipalTurno.origen).all())
    return {'booked': sum(int(count) for _, _, count in rows), 'whatsapp': sum(int(count) for _, origin, count in rows if origin == 'whatsapp'),
            'cancelled': sum(int(count) for state, _, count in rows if state == 'cancelado')}


def maybe_handle_turnos(question, owner, *, whatsapp=False):
    """Answer «turno» in the chat (web and WhatsApp), where the organization offers appointments."""
    if not asked(question) or not getattr(owner, 'id', None):
        return None
    from services.transit_arrivals import tenant_of_owner
    tenant = tenant_of_owner(owner)
    text = answer_text(tenant, question, whatsapp=whatsapp) if tenant is not None else None
    return {'message_body': text, 'message_type': 'text', 'botones': [], 'fuente': 'appointments'} if text else None
