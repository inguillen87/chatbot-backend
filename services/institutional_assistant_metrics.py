"""Anonymous outcome counts for typed questions to the institutional assistant.

Only canonical identifiers are kept: the outcome, the displayed node, the
selected nodes and the knowledge revision prefix. The question, any transcript
and every caller identity (user, session, address, phone) are never recorded.
"""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import logging
import re

logger = logging.getLogger(__name__)

CONTRACT = 'chatboc.institutional_assistant_metrics.v1'
EVENT_NAME = 'institutional_assistant.question'
FEEDBACK_EVENT = 'institutional_assistant.feedback'
VISIT_EVENT = 'institutional_assistant.visit'
FEEDBACK_REASON_EVENT = 'institutional_assistant.feedback_reason'
FEEDBACK_REASONS = ('unclear', 'incomplete', 'off_topic')
OUTCOMES = ('answered', 'uncovered', 'typed_navigation', 'sources', 'unavailable')
CHANNELS = ('web_reader', 'whatsapp')
FEEDBACK_CHANNELS = ('web_reader', 'whatsapp')
DEFAULT_DAYS, MAX_DAYS, MAX_EVENTS, MAX_RANKING = 30, 90, 20000, 20
MAX_UTC_OFFSET_MINUTES = 14 * 60
# Wording of the administration panel. The client renders it as received.
UI = {
    'title': 'Tablero de consultas',
    'description': 'Qué busca la gente en el asistente y qué conviene mejorar.',
    'period': 'Últimos {days} días',
    'answered': 'Con respuesta', 'uncovered': 'Sin respuesta en las fuentes',
    'typed_navigation': 'Navegación escrita', 'sources': 'Pedidos de fuentes',
    'unavailable': 'No se pudieron interpretar',
    'uncovered_rate': 'Consultas sin respuesta',
    'resolution_rate': 'Tasa de resolución',
    'resolution_detail': '{answered} de {interpreted} consultas tuvieron respuesta en las fuentes.',
    'uncovered_by_node': 'Temas donde faltó información',
    'answered_by_node': 'Temas más consultados',
    'node': 'Tema', 'count': 'Consultas',
    'retired_node': 'Tema de una versión anterior',
    'empty': 'Todavía no hay consultas escritas en este período.',
    'privacy': ('Se registra el resultado y el tema de cada consulta. '
                'No se guarda el texto ni datos de quien consulta.'),
    'truncated': 'Hay más consultas de las que se muestran; se usaron las más recientes.',
    'feedback_title': 'Valoración de las respuestas',
    'feedback_description': 'Lo que marcaron las personas al leer una respuesta en el lector público.',
    'feedback_helpful': 'Les sirvió', 'feedback_unhelpful': 'No les sirvió',
    'feedback_rate': 'Respuestas que sirvieron',
    'feedback_by_node': 'Temas con más respuestas que no sirvieron',
    'feedback_empty': 'Todavía nadie valoró una respuesta en este período.',
    'feedback_reasons': 'Por qué no sirvió', 'reason_unclear': 'No la entendieron', 'reason_incomplete': 'Faltaba información',
    'reason_off_topic': 'Buscaban otra cosa',
    'activity': 'Consultas en total', 'activity_detail': '{visits} temas abiertos y {questions} preguntas escritas o dictadas.',
    'activity_empty': 'Todavía no hubo consultas en este período.',
    'channels': 'Por dónde consultaron', 'channel_web_reader': 'Página web', 'channel_whatsapp': 'WhatsApp',
    'by_day': 'Consultas por día', 'day': 'Día', 'by_week': 'Consultas por semana', 'week': 'Semana del {date}',
    'visited_by_node': 'Temas más abiertos',
    'improve': 'Qué conviene mejorar',
    'improve_description': 'Los temas donde faltó una respuesta o la respuesta no sirvió, primero los más repetidos.',
    'improve_empty': 'No hay nada marcado para mejorar en este período.',
    'improve_uncovered': 'Preguntas sin respuesta: {count}', 'improve_unhelpful': 'Respuestas que no sirvieron: {count}',
    'improve_start': 'Preguntas que no coincidieron con ningún tema',
    'improve_open': 'Abrir y corregir',
    'details': 'Ver el detalle en tablas', 'download': 'Descargar para Excel', 'print': 'Imprimir',
    'period_choice': 'Período', 'period_option': '{days} días',
}
_NODE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}')
_REVISION_PREFIX = re.compile(r'[a-f0-9]{16}')
_observed = ContextVar('institutional_question_outcomes', default=None)


class _Outcomes(list):
    """The outcomes of one exchange, plus the other model work it needed (never more than a few)."""

    def __init__(self):
        super().__init__()
        self.model_uses = []


@contextmanager
def observe_question_outcomes():
    """Collect, in memory only, the outcomes produced inside this block."""
    outcomes = _Outcomes()
    token = _observed.set(outcomes)
    try:
        yield outcomes
    finally:
        _observed.reset(token)


def note_question_outcome(revision, node_id, outcome, selected=(), usage=None):
    """Remember one typed-question outcome for the enclosing observer.

    Performs no I/O and never raises: an answer must not depend on a metric.
    """
    outcomes = _observed.get()
    if outcomes is None:
        return
    try:
        outcomes.append({'outcome': outcome, 'node': node_id,
                         'selected': list(selected)[:3], 'revision': revision[:16],
                         **({'llm': usage} if isinstance(usage, dict) else {})})
    except Exception:  # pragma: no cover - defensive, see docstring
        pass


def note_model_use(purpose, usage):
    """Remember model work that is not a question (a plain-language version) for the enclosing observer. No I/O, never raises."""
    outcomes = _observed.get()
    try:
        if outcomes is not None and isinstance(usage, dict) and len(outcomes.model_uses) < 5:
            outcomes.model_uses.append((purpose, usage))
    except Exception:  # pragma: no cover - defensive, see docstring
        pass


def _payload(item):
    """Rebuild the stored payload from validated canonical identifiers only."""
    if not isinstance(item, dict) or item.get('outcome') not in OUTCOMES:
        return None
    node, selected, revision = item.get('node'), item.get('selected'), item.get('revision')
    if (not isinstance(node, str) or not _NODE_ID.fullmatch(node)
            or not isinstance(revision, str) or not _REVISION_PREFIX.fullmatch(revision)
            or not isinstance(selected, list) or len(selected) > 3
            or not all(isinstance(value, str) and _NODE_ID.fullmatch(value) for value in selected)):
        return None
    return {'outcome': item['outcome'], 'node': node, 'selected': list(selected), 'revision': revision,
            'selection_performed': item['outcome'] in ('answered', 'uncovered', 'unavailable'),
            **({'llm': _llm(item['llm'])} if _llm(item.get('llm')) else {})}


def _llm(value):
    """The model usage behind an answer, rebuilt field by field: counts and names, nothing else."""
    if not isinstance(value, dict) or type(value.get('calls')) is not int or not 1 <= value['calls'] <= 20:
        return None
    tokens = lambda key: value[key] if type(value.get(key)) is int and 0 <= value[key] < 200_000_000 else None
    name = lambda key, limit: value[key][:limit] if isinstance(value.get(key), str) and re.fullmatch(r'[A-Za-z0-9._:/-]{0,80}', value[key]) else ''
    return {'calls': value['calls'], 'provider': name('provider', 20), 'model': name('model', 60),
            'input_tokens': tokens('input_tokens'), 'output_tokens': tokens('output_tokens')}


MODEL_USE_EVENT = 'institutional_assistant.model_use'
MODEL_USE_PURPOSES = ('easy_read', 'voice_note')


def record_model_use(tenant_id, tenant_type, purpose, usage):
    """What a model call outside a question consumed (the plain-language version of a topic). Best effort, never raises.

    Its own record: the fixed purpose and the counts. Nothing about the person or the text."""
    try:
        used = _llm(usage)
        if used is None or purpose not in MODEL_USE_PURPOSES or type(tenant_id) is not int or tenant_id < 1:
            return False
        from flask import current_app
        from cutover_writer_fence import cutover_writer_fence_enabled
        if cutover_writer_fence_enabled(current_app.config):
            return False
        from services.analytics.ingestor import analytics_ingestor
        return analytics_ingestor.track(tenant_id, MODEL_USE_EVENT, {'purpose': purpose, 'llm': used}, tenant_type=tenant_type) is not None
    except Exception:
        logger.warning('institutional_model_use_not_recorded purpose=%s', purpose, exc_info=True)
        try:
            from models import db
            db.session.rollback()
        except Exception:  # pragma: no cover - defensive
            pass
        return False


def llm_usage(tenant_id, *, days=30, now=None):
    """How much the language models worked for one assistant: calls and tokens, by model. Read-only."""
    from models import db, AnalyticsEventV2
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rows = (db.session.query(AnalyticsEventV2.metadata_payload)
            .filter(AnalyticsEventV2.tenant_id == tenant_id, AnalyticsEventV2.event_name.in_((EVENT_NAME, MODEL_USE_EVENT)),
                    AnalyticsEventV2.ts >= current - timedelta(days=days))
            .order_by(AnalyticsEventV2.ts.desc()).limit(MAX_EVENTS).all())
    models, measured, unmeasured, rewrites, voices = {}, 0, 0, 0, 0
    for (stored,) in rows:
        used = _llm(stored.get('llm')) if isinstance(stored, dict) else None
        if used is None:
            unmeasured += 1 if isinstance(stored, dict) and stored.get('selection_performed') else 0
            continue
        if stored.get('purpose') == 'voice_note':
            voices += 1
        elif stored.get('purpose') in MODEL_USE_PURPOSES:
            rewrites += 1
        else:
            measured += 1
        entry = models.setdefault((used['provider'], used['model']), {'provider': used['provider'], 'model': used['model'],
                                                                         'calls': 0, 'input_tokens': 0, 'output_tokens': 0})
        entry['calls'] += used['calls']
        entry['input_tokens'] += used['input_tokens'] or 0
        entry['output_tokens'] += used['output_tokens'] or 0
    by_model = sorted(models.values(), key=lambda entry: -entry['calls'])
    return {'days': days, 'answers_measured': measured, 'answers_before_measuring': unmeasured, 'easy_reads': rewrites, 'voice_notes': voices,
            'calls': sum(entry['calls'] for entry in by_model), 'input_tokens': sum(entry['input_tokens'] for entry in by_model),
            'output_tokens': sum(entry['output_tokens'] for entry in by_model), 'by_model': by_model}


def record_question_outcomes(tenant_id, tenant_type, channel, outcomes):
    """Persist the collected outcomes. Best effort: failures are logged, never raised."""
    uses = getattr(outcomes, 'model_uses', None)
    while uses:
        record_model_use(tenant_id, tenant_type, *uses.pop())
    try:
        if not outcomes or channel not in CHANNELS or type(tenant_id) is not int or tenant_id < 1:
            return 0
        from flask import current_app
        from cutover_writer_fence import cutover_writer_fence_enabled
        if cutover_writer_fence_enabled(current_app.config):
            return 0
        from services.analytics.ingestor import analytics_ingestor
        stored, uncovered = 0, False
        for item in outcomes:
            payload = _payload(item)
            if payload is None:
                continue
            if analytics_ingestor.track(tenant_id, EVENT_NAME, payload, channel=channel,
                                        tenant_type=tenant_type) is not None:
                stored += 1
                uncovered = uncovered or payload['outcome'] == 'uncovered'
        if uncovered:
            _ring_team(tenant_id)
        return stored
    except Exception:
        logger.warning('institutional_question_metric_not_recorded channel=%s', channel, exc_info=True)
        try:
            from models import db
            db.session.rollback()
        except Exception:  # pragma: no cover - defensive
            pass
        return 0


def _ring_team(tenant_id):
    """Tell the team's devices when unanswered questions piled up. The count is already saved: this changes nothing else."""
    from models import db
    try:
        from services import equipo_push
        equipo_push.avisar_preguntas(db.session, tenant_id)
        db.session.commit()
    except Exception:
        logger.warning('institutional_team_notice_failed', exc_info=True)
        db.session.rollback()


def record_answer_feedback(tenant_id, tenant_type, channel, revision, node_id, helpful):
    """Persist one anonymous «did this help» mark. Best effort, never raises.

    Only the topic, the knowledge revision prefix and yes/no are kept: no
    comment, no text and no caller identity exist in this record."""
    try:
        if (channel not in FEEDBACK_CHANNELS or type(tenant_id) is not int or tenant_id < 1 or type(helpful) is not bool
                or not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id)
                or not isinstance(revision, str) or not _REVISION_PREFIX.fullmatch(revision[:16])):
            return False
        from flask import current_app
        from cutover_writer_fence import cutover_writer_fence_enabled
        if cutover_writer_fence_enabled(current_app.config):
            return False
        from services.analytics.ingestor import analytics_ingestor
        return analytics_ingestor.track(tenant_id, FEEDBACK_EVENT, {
            'node': node_id, 'revision': revision[:16], 'helpful': helpful},
            channel=channel, tenant_type=tenant_type) is not None
    except Exception:
        logger.warning('institutional_answer_feedback_not_recorded channel=%s', channel, exc_info=True)
        try:
            from models import db
            db.session.rollback()
        except Exception:  # pragma: no cover - defensive
            pass
        return False


def record_feedback_reason(tenant_id, tenant_type, channel, revision, node_id, reason):
    """Why an answer did not help, as one of three fixed words. Best effort, never raises.

    Its own record, apart from the yes/no mark: the topic, the revision prefix and the reason.
    No text of the person exists in it."""
    try:
        if (channel not in FEEDBACK_CHANNELS or type(tenant_id) is not int or tenant_id < 1 or reason not in FEEDBACK_REASONS
                or not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id)
                or not isinstance(revision, str) or not _REVISION_PREFIX.fullmatch(revision[:16])):
            return False
        from flask import current_app
        from cutover_writer_fence import cutover_writer_fence_enabled
        if cutover_writer_fence_enabled(current_app.config):
            return False
        from services.analytics.ingestor import analytics_ingestor
        return analytics_ingestor.track(tenant_id, FEEDBACK_REASON_EVENT, {
            'node': node_id, 'revision': revision[:16], 'reason': reason},
            channel=channel, tenant_type=tenant_type) is not None
    except Exception:
        logger.warning('institutional_feedback_reason_not_recorded channel=%s', channel, exc_info=True)
        try:
            from models import db
            db.session.rollback()
        except Exception:  # pragma: no cover - defensive
            pass
        return False


def record_topic_visit(tenant_id, tenant_type, channel, revision, node_id):
    """One anonymous «this topic was opened» count: the topic and nothing about who opened it."""
    try:
        if (channel not in CHANNELS or type(tenant_id) is not int or tenant_id < 1
                or not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id)
                or not isinstance(revision, str) or not _REVISION_PREFIX.fullmatch(revision[:16])):
            return False
        from flask import current_app
        from cutover_writer_fence import cutover_writer_fence_enabled
        if cutover_writer_fence_enabled(current_app.config):
            return False
        from services.analytics.ingestor import analytics_ingestor
        return analytics_ingestor.track(tenant_id, VISIT_EVENT, {'node': node_id, 'revision': revision[:16]},
                                        channel=channel, tenant_type=tenant_type) is not None
    except Exception:
        logger.warning('institutional_topic_visit_not_recorded channel=%s', channel, exc_info=True)
        try:
            from models import db
            db.session.rollback()
        except Exception:  # pragma: no cover - defensive
            pass
        return False


def _visits(tenant, since, by_day_keys, offset, until=None):
    from models import db, AnalyticsEventV2
    rows = (db.session.query(AnalyticsEventV2.ts, AnalyticsEventV2.channel, AnalyticsEventV2.metadata_payload)
            .filter(AnalyticsEventV2.tenant_id == tenant.id, AnalyticsEventV2.event_name == VISIT_EVENT,
                    AnalyticsEventV2.ts >= since, *([AnalyticsEventV2.ts < until] if until else []))
            .order_by(AnalyticsEventV2.ts.desc()).limit(MAX_EVENTS + 1).all())
    by_node, by_day, by_channel = Counter(), Counter(), Counter()
    for ts, channel, stored in rows[:MAX_EVENTS]:
        node = stored.get('node') if isinstance(stored, dict) else None
        if channel not in CHANNELS or ts is None or not isinstance(node, str) or not _NODE_ID.fullmatch(node):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        day = (ts.astimezone(timezone.utc) + offset).date()
        if day not in by_day_keys:
            continue
        by_node[node] += 1
        by_day[day] += 1
        by_channel[channel] += 1
    return by_node, by_day, by_channel, len(rows) > MAX_EVENTS


def _feedback(tenant, since, by_day_keys, offset, ranking, until=None):
    from models import db, AnalyticsEventV2
    rows = (db.session.query(AnalyticsEventV2.ts, AnalyticsEventV2.channel, AnalyticsEventV2.metadata_payload)
            .filter(AnalyticsEventV2.tenant_id == tenant.id, AnalyticsEventV2.event_name == FEEDBACK_EVENT,
                    AnalyticsEventV2.ts >= since, *([AnalyticsEventV2.ts < until] if until else []))
            .order_by(AnalyticsEventV2.ts.desc()).limit(MAX_EVENTS).all())
    helpful, unhelpful, by_node = 0, 0, Counter()
    for ts, channel, stored in rows:
        if (channel not in FEEDBACK_CHANNELS or ts is None or not isinstance(stored, dict)
                or type(stored.get('helpful')) is not bool or not isinstance(stored.get('node'), str)
                or not _NODE_ID.fullmatch(stored['node'])):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if (ts.astimezone(timezone.utc) + offset).date() not in by_day_keys:
            continue
        if stored['helpful']:
            helpful += 1
        else:
            unhelpful += 1
            by_node[stored['node']] += 1
    total = helpful + unhelpful
    reasons = Counter()
    why = (db.session.query(AnalyticsEventV2.ts, AnalyticsEventV2.channel, AnalyticsEventV2.metadata_payload)
           .filter(AnalyticsEventV2.tenant_id == tenant.id, AnalyticsEventV2.event_name == FEEDBACK_REASON_EVENT,
                   AnalyticsEventV2.ts >= since, *([AnalyticsEventV2.ts < until] if until else []))
           .order_by(AnalyticsEventV2.ts.desc()).limit(MAX_EVENTS).all())
    for ts, channel, stored in why:
        if channel not in FEEDBACK_CHANNELS or ts is None or not isinstance(stored, dict) or stored.get('reason') not in FEEDBACK_REASONS:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if (ts.astimezone(timezone.utc) + offset).date() in by_day_keys:
            reasons[stored['reason']] += 1
    return {'helpful': helpful, 'unhelpful': unhelpful,
            'helpful_rate': round(helpful / total, 4) if total else None,
            'unhelpful_by_node': ranking(by_node),
            # Why it did not help, when the person said so with one more tap.
            'reasons': {reason: reasons.get(reason, 0) for reason in FEEDBACK_REASONS}}


def question_metrics(tenant, state, *, days=DEFAULT_DAYS, utc_offset_minutes=0, now=None):
    """Read-only aggregates of the recorded outcomes for one tenant."""
    from models import db, AnalyticsEventV2
    offset = timedelta(minutes=utc_offset_minutes)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    last_day = (current + offset).date()
    first_day = last_day - timedelta(days=days - 1)
    since = datetime(first_day.year, first_day.month, first_day.day, tzinfo=timezone.utc) - offset
    # The period ends with its last day: a past month is read without everything that came after it.
    until = since + timedelta(days=days)
    rows = (db.session.query(AnalyticsEventV2.ts, AnalyticsEventV2.channel, AnalyticsEventV2.metadata_payload)
            .filter(AnalyticsEventV2.tenant_id == tenant.id, AnalyticsEventV2.event_name == EVENT_NAME,
                    AnalyticsEventV2.ts >= since, AnalyticsEventV2.ts < until)
            .order_by(AnalyticsEventV2.ts.desc()).limit(MAX_EVENTS + 1).all())
    truncated = len(rows) > MAX_EVENTS
    by_day = {first_day + timedelta(days=index): Counter() for index in range(days)}
    totals, by_channel = Counter(), {channel: Counter() for channel in CHANNELS}
    uncovered, asked = Counter(), Counter()
    for ts, channel, stored in rows[:MAX_EVENTS]:
        payload = _payload(stored)
        if payload is None or channel not in by_channel or ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        day = (ts.astimezone(timezone.utc) + offset).date()
        if day not in by_day:
            continue
        outcome = payload['outcome']
        totals[outcome] += 1
        by_day[day][outcome] += 1
        by_channel[channel][outcome] += 1
        if outcome == 'uncovered':
            uncovered[payload['node']] += 1
        elif outcome == 'answered':
            asked.update(set(payload['selected']))
    nodes = state['bundle']['nodes'] if state else {}
    start = state['bundle']['start'] if state else None

    def counts(counter):
        return {outcome: counter.get(outcome, 0) for outcome in OUTCOMES}

    def ranking(counter):
        ordered = sorted(counter.items(), key=lambda entry: (-entry[1], entry[0]))[:MAX_RANKING]
        return [{'node_id': node_id, 'count': count,
                 'title': nodes[node_id]['title'] if node_id in nodes else None,
                 'is_start': node_id == start} for node_id, count in ordered]

    interpreted = totals['answered'] + totals['uncovered']
    visited, visited_by_day, visited_by_channel, visits_cut = _visits(tenant, since, by_day, offset, until)
    feedback = _feedback(tenant, since, by_day, offset, ranking, until)
    unhelpful = {row['node_id']: row['count'] for row in feedback['unhelpful_by_node']}
    weak = sorted(set(uncovered) | set(unhelpful), key=lambda key: (-(uncovered[key] + unhelpful.get(key, 0)), key))[:8]
    questions = sum(totals.values())
    return {
        'contract_version': CONTRACT, 'tenant': {'id': tenant.id, 'slug': tenant.slug},
        'revision': state['revision'] if state else None,
        'days': days, 'utc_offset_minutes': utc_offset_minutes,
        'from': first_day.isoformat(), 'to': last_day.isoformat(), 'truncated': truncated or visits_cut,
        'totals': counts(totals),
        'uncovered_rate': round(totals['uncovered'] / interpreted, 4) if interpreted else None,
        # Share of the interpreted questions that the published sources answered.
        'resolution_rate': round(totals['answered'] / interpreted, 4) if interpreted else None,
        'interpreted': interpreted,
        'by_channel': {channel: counts(counter) for channel, counter in by_channel.items()},
        'by_day': [{'date': day.isoformat(), **counts(counter)} for day, counter in sorted(by_day.items())],
        'uncovered_by_node': ranking(uncovered), 'answered_by_node': ranking(asked),
        'feedback': feedback,
        # Everything people did: topics opened with a tap plus questions written or dictated.
        'activity': {
            'total': sum(visited.values()) + questions, 'visits': sum(visited.values()), 'questions': questions,
            'by_channel': {channel: visited_by_channel[channel] + sum(by_channel[channel].values()) for channel in CHANNELS},
            'by_day': [{'date': day.isoformat(), 'count': visited_by_day[day] + sum(counter.values())}
                       for day, counter in sorted(by_day.items())],
            'by_node': ranking(visited),
        },
        'improve': [{'node_id': key, 'title': nodes[key]['title'] if key in nodes else None, 'is_start': key == start,
                     'uncovered': uncovered[key], 'unhelpful': unhelpful.get(key, 0)} for key in weak],
        'ui': dict(UI),
    }
