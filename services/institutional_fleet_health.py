"""Every institutional assistant of the platform on one screen, for whoever operates the platform.

One line per organization: whether it is published, how much it was used this week, what it could
not answer, what its own content review found and when its content last changed, with the alerts
that deserve a look first. Counts only: nothing a person wrote is read.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

CONTRACT = 'chatboc.institutional_fleet.v1'
ART = timezone(timedelta(hours=-3))
WEEK = 7
QUIET_AFTER_DAYS = 180
UNANSWERED_ALERT = 3
MAX_ORGANIZATIONS = 200
_MONTHS = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre',
           'octubre', 'noviembre', 'diciembre')

UI = {
    'title': 'Salud de los asistentes',
    'intro': 'Cada asistente institucional de la plataforma, con lo que conviene mirar primero.',
    'empty': 'Todavía no hay asistentes institucionales cargados.',
    'unavailable': 'No se pudo consultar la salud de los asistentes.',
    'refresh': 'Actualizar', 'open_panel': 'Abrir su panel',
    'summary_ok': 'Sin alertas', 'summary_one': '1 con alertas', 'summary_many': '{n} con alertas',
    'state_public': 'Publicado', 'state_private': 'Sin publicar', 'state_inactive': 'Organización desactivada',
    'level_high': 'Atender ahora', 'level_medium': 'Para revisar', 'level_ok': 'Todo en orden',
    'activity': 'Consultas en 7 días', 'resolution': 'Resueltas', 'unanswered': 'Sin respuesta',
    'topics': 'Temas', 'changed': 'Último cambio', 'never': 'Sin registro', 'alerts': 'Alertas',
    'unreadable': 'No se pudo leer el contenido de este asistente.',
    'ai': 'IA en 30 días', 'ai_none': 'Todavía sin consumo medido.', 'ai_calls_one': '1 llamada al modelo', 'ai_calls_many': '{n} llamadas al modelo',
    'ai_tokens': '{input} tokens de entrada y {output} de salida', 'ai_cost': 'Costo estimado a precio de lista: USD {usd}',
    'ai_unpriced': 'Sin precio cargado para estimar el costo.',
}
AI_DAYS = 30


def _prices():
    """USD per million tokens, as the operator configured them: {"provider:model" or "model": [input, output]}. Empty when not set."""
    import json
    import os
    try:
        raw = json.loads(os.environ.get('LLM_PRICES_USD_PER_MTOK') or '{}')
        return {str(model): (float(pair[0]), float(pair[1])) for model, pair in raw.items()
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, (int, float)) and 0 <= v < 10_000 for v in pair)}
    except (ValueError, TypeError, AttributeError):
        return {}


def _ai(used, prices):
    """The model consumption of one assistant, with a cost only when every model used has a configured price."""
    # The same model costs differently at each provider: "provider:model" wins over the bare model name.
    price = lambda entry: prices.get(entry['provider'] + ':' + entry['model']) or prices.get(entry['model'])
    cost = None
    if used['by_model'] and all(price(entry) for entry in used['by_model']):
        cost = round(sum(entry['input_tokens'] * price(entry)[0] + entry['output_tokens'] * price(entry)[1]
                         for entry in used['by_model']) / 1_000_000, 4)
    named = [(entry['provider'] + ' · ' if entry['provider'] else '') + entry['model'] for entry in used['by_model'] if entry['model']]
    return {'days': used['days'], 'calls': used['calls'], 'input_tokens': used['input_tokens'], 'output_tokens': used['output_tokens'],
            'models': named[:4], 'cost_usd': cost}


def _plural(count, one, many):
    return one if count == 1 else many.replace('{n}', f'{count:,}'.replace(',', '.'))


def _alerts(item, review, days_quiet):
    """What deserves a look, most serious first. Each alert is one fact of this assistant."""
    alerts = []
    expired = sum(1 for link in review['links'] if link['state'] == 'expired')
    soon = len(review['links']) - expired
    if expired:
        alerts.append(('high', _plural(expired, '1 enlace dejó de mostrarse porque pasó su fecha de revisión.',
                                       '{n} enlaces dejaron de mostrarse porque pasó su fecha de revisión.')))
    if item['visibility'] != 'public':
        alerts.append(('medium', 'El contenido está cargado pero no está publicado.'))
    if item['unanswered'] >= UNANSWERED_ALERT:
        alerts.append(('medium', _plural(item['unanswered'], '1 pregunta sin respuesta esta semana.', '{n} preguntas sin respuesta esta semana.')))
    if review['findings']:
        alerts.append(('medium', _plural(len(review['findings']), '1 dato que no coincide entre temas.', '{n} datos que no coinciden entre temas.')))
    if soon:
        alerts.append(('medium', _plural(soon, '1 enlace deja de mostrarse en menos de 30 días.', '{n} enlaces dejan de mostrarse en menos de 30 días.')))
    if item['visibility'] == 'public' and item['activity'] == 0:
        alerts.append(('medium', 'Sin consultas en los últimos 7 días.'))
    if days_quiet is not None and days_quiet > QUIET_AFTER_DAYS:
        alerts.append(('medium', 'El contenido no cambia hace más de seis meses.'))
    return [{'level': level, 'text': text} for level, text in alerts]


def fleet(*, today=None, metrics=None, review=None, rows=None, last_change=None, usage=None, prices=None):
    """The health of every institutional assistant, the ones that need attention first."""
    from models import AuditEvent, TenantConfig, TenantProfile, db
    from services.institutional_assistant import CHANNEL, KEY
    if metrics is None:
        from services.institutional_assistant_metrics import question_metrics as metrics
    if review is None:
        from services.institutional_content_review import review
    today = (today or datetime.now(ART)).astimezone(ART)
    if usage is None:
        from services.institutional_assistant_metrics import llm_usage
        usage = lambda tenant: llm_usage(tenant.id, days=AI_DAYS, now=today)
    prices = _prices() if prices is None else prices
    if rows is None:
        rows = [(db.session.get(TenantProfile, row.tenant_id), row.json_value)
                for row in TenantConfig.query.filter_by(key=KEY, channel=CHANNEL).limit(MAX_ORGANIZATIONS).all()]
    if last_change is None:
        def last_change(tenant):
            row = (AuditEvent.query.filter(AuditEvent.tenant_id == tenant.id, AuditEvent.event_type.like('institutional_knowledge.%'))
                   .order_by(AuditEvent.created_at.desc()).first())
            return row.created_at if row else None
    items = []
    for tenant, state in rows:
        if tenant is None:
            continue
        base = {'slug': tenant.slug, 'name': str(getattr(tenant, 'nombre', '') or tenant.slug)[:120], 'active': getattr(tenant, 'is_active', False) is True}
        try:
            bundle = state['bundle']
            item = {**base, 'visibility': state['visibility'], 'version': str(bundle.get('version') or '')[:60],
                    'topics': max(0, len(bundle['nodes']) - 1)}
            board = metrics(tenant, state, days=WEEK, utc_offset_minutes=-180, now=today)
            item.update(activity=board['activity']['total'], unanswered=board['totals']['uncovered'],
                        resolution=None if board['resolution_rate'] is None else round(board['resolution_rate'] * 100))
            checked = review(tenant, state, today=today)
            stamp = last_change(tenant)
            days_quiet = None
            if stamp is not None:
                stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
                local = stamp.astimezone(ART)
                days_quiet = (today.date() - local.date()).days
                item['changed'] = f'{local.day} de {_MONTHS[local.month - 1]} de {local.year}'
            else:
                item['changed'] = None
            item['pending_review'] = checked['pending']
            item['ai'] = _ai(usage(tenant), prices)
            item['alerts'] = _alerts(item, checked, days_quiet) if base['active'] else []
        except Exception:
            # One assistant that cannot be read never hides the others.
            item = {**base, 'visibility': None, 'version': '', 'topics': 0, 'activity': 0, 'unanswered': 0, 'resolution': None,
                    'changed': None, 'pending_review': 0, 'ai': None, 'alerts': [{'level': 'high', 'text': UI['unreadable']}]}
        item['level'] = 'high' if any(a['level'] == 'high' for a in item['alerts']) else 'medium' if item['alerts'] else 'ok'
        items.append(item)
    order = {'high': 0, 'medium': 1, 'ok': 2}
    items.sort(key=lambda item: (not item['active'], order[item['level']], -len(item['alerts']), item['name'].casefold()))
    return {'contract_version': CONTRACT, 'generated': f'{today.day} de {_MONTHS[today.month - 1]} de {today.year}',
            'with_alerts': sum(1 for item in items if item['active'] and item['alerts']), 'items': items, 'ui': deepcopy(UI)}
