"""The month of an institutional assistant on one page, for the organization that runs it.

What people looked for, how much of it the published content answered, where information was
missing and what the team corrected. Everything is a count: no question, name or phone is read.
The same figures the board shows, cut by calendar month and put in words so the page can go
straight into a file or a meeting.
"""
import calendar
from copy import deepcopy
from datetime import datetime, timedelta, timezone

CONTRACT = 'chatboc.institutional_report.v1'
ART = timezone(timedelta(hours=-3))
MONTHS_OFFERED = 6
TOP = 8
_MONTHS = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre',
           'octubre', 'noviembre', 'diciembre')

UI = {
    'title': 'Informe mensual',
    'intro': 'El mes del asistente en una página: cuánta gente lo usó, qué buscó, qué quedó sin respuesta y qué corrigió el equipo.',
    'show': 'Ver el informe', 'hide': 'Cerrar', 'month': 'Mes', 'print': 'Imprimir o guardar en PDF',
    'period_title': 'Otro período', 'period_help': 'Para que el informe coincida con el período de una factura.',
    'period_from': 'Desde', 'period_to': 'Hasta', 'period_apply': 'Ver ese período', 'period_chosen': 'Período elegido',
    'period_invalid': 'Elegí dos fechas, la primera anterior a la segunda, con 62 días como máximo entre ambas.',
    'previous_period': 'Período anterior: {n}', 'partial_period': 'Período en curso: datos hasta hoy.',
    'unavailable': 'No se pudo armar el informe. Probá de nuevo en un momento.',
    'partial': 'Mes en curso: datos hasta hoy.',
    'heading': 'Informe de {month}', 'generated': 'Generado el {date}.',
    'summary': 'En pocas palabras',
    'activity': 'Uso del asistente', 'activity_total': 'Consultas en total', 'activity_visits': 'Temas abiertos con un toque',
    'activity_questions': 'Preguntas escritas o dictadas', 'channel_web': 'Por la web', 'channel_whatsapp': 'Por WhatsApp',
    'previous': 'Mes anterior: {n}', 'by_day': 'Consultas por día', 'day': 'Día', 'count': 'Consultas',
    'answers': 'Respuestas', 'answered': 'Preguntas con respuesta', 'uncovered': 'Preguntas sin respuesta en el contenido',
    'resolution': 'Preguntas resueltas con el contenido publicado',
    'top_topics': 'Lo más consultado', 'missing_topics': 'Dónde faltó información', 'topic': 'Tema',
    'retired_topic': 'Tema de una versión anterior',
    'feedback': 'Opinión de la gente', 'helpful': 'Dijeron que les sirvió', 'unhelpful': 'Dijeron que no les sirvió',
    'no_feedback': 'Nadie dejó su opinión este mes.', 'reasons': 'Por qué no sirvió',
    'reason_unclear': 'No la entendieron', 'reason_incomplete': 'Faltaba información', 'reason_off_topic': 'Buscaban otra cosa',
    'changes': 'Trabajo del equipo sobre el contenido', 'changes_none': 'No hubo cambios en el contenido este mes.',
    'content': 'Estado del contenido hoy', 'content_topics': 'Temas publicados', 'content_sources': 'Documentos y fuentes',
    'content_pending': 'Puntos para revisar',
    'by_day_table': 'Ver los números de cada día', 'peak': 'Día con más consultas: {day}, con {n}.', 'day_value': 'Día {day}: {n}',
    'empty': 'Este mes no hubo consultas registradas.',
    'privacy': 'Este informe solo cuenta consultas. No guarda ni muestra lo que escribió cada persona.',
}


def _month(value):
    year, month = value
    return f'{_MONTHS[month - 1]} de {year}'


def _shift(year, month, delta):
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _n(value):
    return f'{value:,}'.replace(',', '.')


def _plural(count, one, many):
    return one if count == 1 else many.replace('{n}', _n(count))


def _percent(rate):
    return None if rate is None else round(rate * 100)


def _period(metrics, tenant, state, year, month, today):
    """The board's figures for one calendar month, up to today when the month is running."""
    last = calendar.monthrange(year, month)[1]
    if (year, month) == (today.year, today.month):
        last = today.day
    end = datetime(year, month, last, 23, 59, 59, tzinfo=ART)
    return metrics(tenant, state, days=last, utc_offset_minutes=-180, now=end)


def _month_bounds(year, month):
    next_year, next_month = _shift(year, month, 1)
    return datetime(year, month, 1, tzinfo=ART), datetime(next_year, next_month, 1, tzinfo=ART)


def _changes(tenant, start, end):
    """What the team did to the content between two moments, from the trail every change leaves."""
    from models import AuditEvent
    rows = (AuditEvent.query.filter(AuditEvent.tenant_id == tenant.id, AuditEvent.event_type.like('institutional_knowledge.%'),
                                    AuditEvent.created_at >= start, AuditEvent.created_at < end)
            .order_by(AuditEvent.created_at.asc()).limit(500).all())
    corrections, topics, renewed, loads, publications = 0, set(), 0, 0, 0
    for row in rows:
        operation = row.event_type.split('.', 1)[1]
        details = row.details if isinstance(row.details, dict) else {}
        if operation == 'revise':
            revised = [key for key in (details.get('revised_nodes') or []) if isinstance(key, str)]
            links = details.get('renewed_links') if isinstance(details.get('renewed_links'), list) else []
            renewed += len(links)
            if revised:
                corrections += 1
                topics.update(revised)
        elif operation == 'import':
            loads += 1
        elif operation == 'publish':
            publications += 1
    return {'corrections': corrections, 'topics_corrected': len(topics), 'links_renewed': renewed, 'versions_loaded': loads, 'publications': publications}


def _first_publication(tenant):
    """The day the assistant was first opened to the public, or None."""
    from models import AuditEvent
    row = (AuditEvent.query.filter(AuditEvent.tenant_id == tenant.id, AuditEvent.event_type == 'institutional_knowledge.publish')
           .order_by(AuditEvent.created_at.asc()).first())
    if row is None or row.created_at is None:
        return None
    stamp = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    return stamp.astimezone(ART).date()


def _trial_note(published, by_day):
    """When the assistant opened to the public inside the period: how much of the activity came before, from trials."""
    if published is None or not by_day or not by_day[0]['date'] < published.isoformat() <= by_day[-1]['date']:
        return None
    before = sum(row['count'] for row in by_day if row['date'] < published.isoformat())
    if not before:
        return None
    return (f'El asistente se abrió al público el {published.day} de {_MONTHS[published.month - 1]}: '
            f'{_plural(before, "1 de las consultas es anterior", "{n} de las consultas son anteriores")} y corresponden a las pruebas de la puesta en marcha.')


def _work(changes):
    """What the team did to the content, one line per kind of change."""
    lines = []
    if changes['topics_corrected']:
        lines.append(_plural(changes['topics_corrected'], 'Se corrigió 1 tema.', 'Se corrigieron {n} temas.'))
    if changes['links_renewed']:
        lines.append(_plural(changes['links_renewed'], 'Se confirmó que 1 enlace sigue funcionando.', 'Se confirmó que {n} enlaces siguen funcionando.'))
    if changes['versions_loaded']:
        lines.append(_plural(changes['versions_loaded'], 'Se cargó 1 versión nueva del contenido.', 'Se cargaron {n} versiones nuevas del contenido.'))
    return lines


def _sentences(when, activity, previous_total, answers, top, missing, changes, partial, previous_name='el mes anterior'):
    """The period in words. Each sentence states one figure of the page; none interprets it."""
    total = activity['total']
    if not total:
        return [f'{when} no hubo consultas registradas.']
    lines = [f'{when} el asistente recibió {_plural(total, "1 consulta", "{n} consultas")}'
             + (f': {_n(activity["by_channel"]["web_reader"])} por la web y {_n(activity["by_channel"]["whatsapp"])} por WhatsApp.'
                if activity['by_channel']['whatsapp'] else ', todas por la web.')]
    if previous_total and not partial:
        change = round((total - previous_total) * 100 / previous_total)
        if change:
            lines.append(f'Son {abs(change)} % {"más" if change > 0 else "menos"} que {previous_name} ({_n(previous_total)}).')
        else:
            lines.append(f'Es la misma cantidad que {previous_name}.')
    if answers['resolution'] is not None:
        lines.append(f'De las {_n(answers["interpreted"])} preguntas escritas o dictadas, el contenido publicado respondió {answers["resolution"]} %.')
    if top:
        lines.append(f'Lo más consultado fue «{top[0]["title"]}».')
    if missing and missing[0]['title']:
        lines.append(f'Donde más faltó información fue en «{missing[0]["title"]}» ({_plural(missing[0]["count"], "1 pregunta sin respuesta", "{n} preguntas sin respuesta")}).')
    done = []
    if changes['topics_corrected']:
        done.append(_plural(changes['topics_corrected'], 'corrigió 1 tema', 'corrigió {n} temas'))
    if changes['links_renewed']:
        done.append(_plural(changes['links_renewed'], 'confirmó 1 enlace', 'confirmó {n} enlaces'))
    if done:
        lines.append(f'El equipo {" y ".join(done)}.')
    return lines


MAX_PERIOD_DAYS = 62
PERIOD_REACH_DAYS = 200


def _day(value):
    return f'{value.day} de {_MONTHS[value.month - 1]} de {value.year}'


def report(tenant, state, *, month=None, start=None, end=None, today=None, metrics=None, pending_review=None,
           first_publication=_first_publication):
    """The report of one calendar month ('YYYY-MM'; the current one by default) or of the days between
    two dates (start and end as dates, both included): the period an invoice covers, for instance."""
    if metrics is None:
        from services.institutional_assistant_metrics import question_metrics as metrics
    today = (today or datetime.now(ART)).astimezone(ART)
    offered = [_shift(today.year, today.month, -index) for index in range(MONTHS_OFFERED)]
    if start is not None or end is not None:
        if (start is None or end is None or start > end or (end - start).days + 1 > MAX_PERIOD_DAYS
                or start > today.date() or (today.date() - start).days > PERIOD_REACH_DAYS):
            return None
        partial = end >= today.date()
        last = min(end, today.date())
        days = (last - start).days + 1
        current = metrics(tenant, state, days=days, utc_offset_minutes=-180, now=datetime(last.year, last.month, last.day, 23, 59, 59, tzinfo=ART))
        before = start - timedelta(days=1)
        previous = metrics(tenant, state, days=days, utc_offset_minutes=-180, now=datetime(before.year, before.month, before.day, 23, 59, 59, tzinfo=ART))
        bounds = (datetime(start.year, start.month, start.day, tzinfo=ART), datetime(last.year, last.month, last.day, tzinfo=ART) + timedelta(days=1))
        same_year = start.year == end.year
        label = f'{start.day} de {_MONTHS[start.month - 1]}{"" if same_year else f" de {start.year}"} al {_day(end)}'
        title, when, previous_name = f'Informe del {label}', f'Entre el {label.replace(" al ", " y el ")}', 'el período anterior'
        code, period = f'{end.year:04d}-{end.month:02d}', {'from': start.isoformat(), 'to': end.isoformat()}
    else:
        year, mon = (int(month[:4]), int(month[5:7])) if month else (today.year, today.month)
        if (year, mon) not in offered:
            return None
        partial = (year, mon) == (today.year, today.month)
        current = _period(metrics, tenant, state, year, mon, today)
        previous = _period(metrics, tenant, state, *_shift(year, mon, -1), today)
        bounds = _month_bounds(year, mon)
        label = _month((year, mon))
        title, when, previous_name = f'Informe de {label}', f'En {label}', 'el mes anterior'
        code, period = f'{year:04d}-{mon:02d}', None
    nodes = state['bundle']['nodes'] if state else {}
    activity = {'total': current['activity']['total'], 'visits': current['activity']['visits'], 'questions': current['activity']['questions'],
                'by_channel': dict(current['activity']['by_channel']), 'previous_total': previous['activity']['total'],
                'by_day': [{'date': row['date'], 'count': row['count']} for row in current['activity']['by_day']]}
    answers = {'answered': current['totals']['answered'], 'uncovered': current['totals']['uncovered'], 'interpreted': current['interpreted'],
               'resolution': _percent(current['resolution_rate']), 'previous_resolution': _percent(previous['resolution_rate'])}
    # What people looked for, by tap or by question: one list.
    looked = {}
    for row in current['activity']['by_node'] + current['answered_by_node']:
        if row.get('is_start') or not row.get('title'):
            continue
        looked[row['node_id']] = looked.get(row['node_id'], 0) + row['count']
    top = [{'title': nodes[key]['title'] if key in nodes else None, 'count': count}
           for key, count in sorted(looked.items(), key=lambda item: (-item[1], item[0]))[:TOP]]
    missing = [{'title': row['title'], 'count': row['count']} for row in current['uncovered_by_node'] if not row.get('is_start')][:5]
    changes = _changes(tenant, *bounds)
    summary = _sentences(when, activity, activity['previous_total'], answers, top, missing, changes, partial, previous_name)
    trial = _trial_note(first_publication(tenant) if first_publication else None, activity['by_day'])
    if trial:
        summary.insert(1, trial)
    return {
        'contract_version': CONTRACT, 'tenant': {'id': tenant.id, 'slug': tenant.slug},
        'organization': str(getattr(tenant, 'nombre', '') or tenant.slug)[:120],
        'month': code, 'month_label': label, 'title': title, 'period': period, 'partial': partial,
        'generated': f'{today.day} de {_MONTHS[today.month - 1]} de {today.year}',
        'months': [{'value': f'{y:04d}-{m:02d}', 'label': _month((y, m))} for y, m in offered],
        'summary': summary,
        'activity': activity, 'answers': answers, 'top_topics': top, 'missing_topics': missing,
        'feedback': {'helpful': current['feedback']['helpful'], 'unhelpful': current['feedback']['unhelpful'],
                     'reasons': [{'label': UI['reason_' + key], 'count': count}
                                 for key, count in (current['feedback'].get('reasons') or {}).items() if count and 'reason_' + key in UI]},
        'changes': changes, 'work': _work(changes),
        'content': {'topics': max(0, len(nodes) - 1) if nodes else 0, 'sources': len(state['bundle']['sources']) if state else 0,
                    'pending_review': pending_review},
        'truncated': bool(current['truncated']),
        # The same page serves a month or a chosen period: its labels follow.
        'ui': {**deepcopy(UI), **({'partial': UI['partial_period'], 'previous': UI['previous_period']} if period else {})},
    }
