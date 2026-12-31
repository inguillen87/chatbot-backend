"""Institution knowledge management and a separately published read-only surface."""
import json
import os
import re
from flask import Blueprint, request, jsonify, current_app, Response
from models import TenantProfile
from extensions import limiter
from utils.auth_helpers import token_requerido, auth_sin_escrituras_implicitas
from utils.tenant_admin_access import can_attend_tenant_desk, can_manage_tenant_control_plane
from utils.admin_decorators import super_admin_required
from services.institutional_assistant import workspace, read_state, save_state, answer
from services.institutional_assistant_content import ContentError, MAX_BYTES
from services.institutional_assistant_metrics import (
    DEFAULT_DAYS, MAX_DAYS, MAX_UTC_OFFSET_MINUTES, observe_question_outcomes,
    question_metrics, record_answer_feedback, record_question_outcomes, record_topic_visit,
)
institutional_assistant_bp = Blueprint('institutional_assistant', __name__)

def _reply(data, status=200): return jsonify(data), status

@institutional_assistant_bp.after_request
def _private(response):
    if response.status_code == 200 and request.endpoint in {
            'institutional_assistant.public_whatsapp_audio', 'institutional_assistant.public_whatsapp_pictograms'}:
        # A signed link to published words of a fixed revision: the same for everyone.
        response.headers['Cache-Control'] = 'public, max-age=3600, s-maxage=86400'
        return response
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Vary'] = 'Cookie, Authorization, Origin'
    return response

def _tenant(slug, actor=None, *, canonical_revision=None, optional=()):
    tenant = TenantProfile.query.filter_by(slug=slug).first()
    if tenant is None or not tenant.is_active: raise ContentError('knowledge_not_available', 404)
    if actor is not None and not can_manage_tenant_control_plane(actor, tenant):
        raise ContentError('knowledge_forbidden', 403)
    expected = {'tenant': slug, 'tenant_slug': slug, 'tenant_id': str(tenant.id)}
    if canonical_revision is not None:
        expected['revision'] = canonical_revision
    for key in request.args:
        if key in optional:
            continue
        if key not in expected or request.args.getlist(key) != [expected[key]]:
            raise ContentError('knowledge_scope_mismatch', 400)
    for header, target in [('X-Tenant', slug), ('X-Tenant-Slug', slug), ('X-Tenant-ID', str(tenant.id))]:
        if header in request.headers and request.headers[header] != target:
            raise ContentError('knowledge_scope_mismatch', 400)
    return tenant

def _origin():
    allowed = {s.strip() for s in os.environ.get('CORS_ALLOWED_ORIGINS', '').split(',') if s.strip() and s.strip() != '*'}
    allowed.add(request.host_url.rstrip('/'))
    if request.headers.get('Origin') is not None and request.headers['Origin'] not in allowed:
        raise ContentError('knowledge_origin_forbidden', 403)

def _json():
    if not request.is_json or not request.content_length or request.content_length > MAX_BYTES + 8192:
        raise ContentError('knowledge_json_required', 413)
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result: raise ContentError('knowledge_duplicate_key', 400)
            result[k] = v
        return result
    try:
        value = json.loads(request.get_data(), object_pairs_hook=unique)
    except (ValueError, UnicodeError) as error:
        raise ContentError('knowledge_json_invalid', 400) from error
    if not isinstance(value, dict): raise ContentError('knowledge_command_invalid', 400)
    return value

def _canonical_revision():
    revisions = request.args.getlist('revision')
    if (request.content_length or len(revisions) != 1
        or not re.fullmatch(r'[a-f0-9]{64}', revisions[0])):
        raise ContentError('knowledge_command_invalid', 400)
    return revisions[0]

@institutional_assistant_bp.errorhandler(ContentError)
def _error(error): return _reply({'reason_code': error.code}, error.status)

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant', methods=['GET', 'PUT'])
@token_requerido
@auth_sin_escrituras_implicitas
def manage(actor, slug):
    _origin()
    tenant = _tenant(slug, actor)
    if request.method == 'GET': return _reply(workspace(tenant, read_state(tenant), editable=True))
    from cutover_writer_fence import cutover_writer_fence_enabled
    if cutover_writer_fence_enabled(current_app.config): raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1': raise ContentError('knowledge_confirmation_required', 400)
    return _reply(save_state(tenant, actor, _json()))

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/answer', methods=['POST'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_answer(actor, slug):
    _origin()
    return _reply(answer(_tenant(slug, actor), _json(), actor=actor))

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/nodes/<node_id>', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_canonical_node(actor, slug, node_id):
    _origin()
    revision = _canonical_revision()
    tenant = _tenant(slug, actor, canonical_revision=revision)
    return _reply(answer(tenant, {'revision': revision, 'node_id': node_id}, actor=actor))

def _bounded_integer(name, default, minimum, maximum):
    values = request.args.getlist(name)
    if not values:
        return default
    if len(values) != 1 or not re.fullmatch(r'-?[0-9]{1,4}', values[0]) or not minimum <= int(values[0]) <= maximum:
        raise ContentError('knowledge_command_invalid', 400)
    return int(values[0])

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/metrics', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_question_metrics(actor, slug):
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    tenant = _tenant(slug, actor, optional=('days', 'utc_offset_minutes'))
    days = _bounded_integer('days', DEFAULT_DAYS, 1, MAX_DAYS)
    offset = _bounded_integer('utc_offset_minutes', 0, -MAX_UTC_OFFSET_MINUTES, MAX_UTC_OFFSET_MINUTES)
    return _reply(question_metrics(tenant, read_state(tenant), days=days, utc_offset_minutes=offset))

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/history', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_knowledge_history(actor, slug):
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    tenant = _tenant(slug, actor, optional=('limit',))
    from services.institutional_assistant import knowledge_history
    return _reply(knowledge_history(tenant, read_state(tenant), limit=_bounded_integer('limit', 20, 1, 50)))

@institutional_assistant_bp.route('/api/admin/institutional-assistants/health', methods=['GET'])
@limiter.limit('20 per minute')
@token_requerido
@super_admin_required
def platform_assistants_health(current_user):
    """Every institutional assistant on one screen, for whoever operates the platform. Counts only."""
    _origin()
    if request.content_length or request.args:
        raise ContentError('knowledge_command_invalid', 400)
    from services import institutional_fleet_health
    return _reply(institutional_fleet_health.fleet())


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/report', methods=['GET'])
@limiter.limit('20 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_monthly_report(actor, slug):
    """The month of the assistant on one page. Counts only: nothing a person wrote is read."""
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    from services import institutional_content_review, institutional_monthly_report
    tenant = _tenant(slug, actor, optional=('month', 'from', 'to'))
    months, starts, ends = request.args.getlist('month'), request.args.getlist('from'), request.args.getlist('to')
    if len(months) > 1 or (months and not re.fullmatch(r'20[0-9]{2}-(0[1-9]|1[0-2])', months[0])) \
            or len(starts) != len(ends) or len(starts) > 1 or (starts and months):
        raise ContentError('knowledge_command_invalid', 400)
    start = end = None
    if starts:
        from datetime import date
        try:
            start, end = date.fromisoformat(starts[0]), date.fromisoformat(ends[0])
        except ValueError as error:
            raise ContentError('knowledge_command_invalid', 400) from error
    state = read_state(tenant)
    pending = institutional_content_review.review(tenant, state)['pending'] if state else None
    result = institutional_monthly_report.report(tenant, state, month=months[0] if months else None, start=start, end=end,
                                                 pending_review=pending)
    if result is None:
        raise ContentError('knowledge_report_month_unavailable', 404)
    return _reply(result)


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/review', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_content_review(actor, slug):
    """Data that disagree between topics and links due for a review. It reads the answers; it changes none."""
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    from services import institutional_content_review
    from services.institutional_assistant import node_dates
    tenant = _tenant(slug, actor)
    state = read_state(tenant)
    return _reply(institutional_content_review.review(tenant, state, dates=node_dates(tenant.id, state) if state else None))


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/review/<action>', methods=['POST'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_content_review_mark(actor, slug, action):
    """The team says a difference is right as it is («accept») or wants to hear about it again («restore»)."""
    _origin()
    from cutover_writer_fence import cutover_writer_fence_enabled
    from models import db
    from services import institutional_content_review
    from services.institutional_assistant import node_dates
    tenant = _tenant(slug, actor)
    if action not in ('accept', 'restore'):
        raise ContentError('knowledge_command_invalid', 400)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    command = _json()
    if set(command) != {'finding'} or not isinstance(command['finding'], str) or not re.fullmatch(r'[0-9a-f]{24}', command['finding']):
        raise ContentError('knowledge_command_invalid', 400)
    state = read_state(tenant)
    try:
        if institutional_content_review.mark(db.session, tenant, state, command['finding'], action == 'accept') is None:
            raise ContentError('knowledge_review_finding_unknown', 404)
    except ContentError:
        db.session.rollback()
        raise
    except Exception:
        db.session.rollback()
        raise
    return _reply(institutional_content_review.review(tenant, state, dates=node_dates(tenant.id, state) if state else None))


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/announcements', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_announcements(actor, slug):
    """How many people asked for notices by WhatsApp and what is still missing to send one. It sends nothing."""
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    from services import institutional_announcements
    return _reply(institutional_announcements.overview(_tenant(slug, actor), current_app.config))


def _published_or_none(tenant):
    """The published knowledge, or None while the organization has nothing public yet."""
    try:
        return read_state(tenant, public=True)
    except ContentError as error:
        if error.status == 404:
            return None
        raise


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/whatsapp-flow/status', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_whatsapp_flow_status(actor, slug):
    """Where the «Encontrá tu trámite» form stands in each WhatsApp account of the organization."""
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    from services import institutional_flow_publish
    tenant = _tenant(slug, actor)
    return _reply(institutional_flow_publish.status(tenant, current_app.config, _published_or_none(tenant)))


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/whatsapp-flow/publish', methods=['POST'])
@limiter.limit('12 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_whatsapp_flow_publish(actor, slug):
    """Publish the form in one account. Publishing in Meta cannot be undone: only on an explicit, confirmed request."""
    _origin()
    from cutover_writer_fence import cutover_writer_fence_enabled
    from models import db
    from services import institutional_flow_publish
    tenant = _tenant(slug, actor)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    command = _json()
    if not isinstance(command, dict) or set(command) != {'account'} or not isinstance(command['account'], str) \
            or not re.fullmatch(r'[0-9a-f]{16}', command['account']):
        raise ContentError('knowledge_command_invalid', 400)
    try:
        return _reply(institutional_flow_publish.publish(db.session, tenant, current_app.config,
                                                         _published_or_none(tenant), command['account']))
    except ContentError:
        db.session.rollback()
        raise


def _team_notices(action):
    from models import db
    from services import plataforma_push
    try:
        result = action(db.session)
        db.session.commit()
        return _reply(result)
    except plataforma_push.PushError as error:
        db.session.rollback()
        return _reply({'reason_code': error.code}, error.status)

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/notices', methods=['GET', 'POST'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_team_notices(actor, slug):
    """This device rings when unanswered questions pile up: read the state or switch it on."""
    from services import equipo_push
    _origin()
    tenant = _tenant(slug, actor)
    if request.method == 'GET':
        if request.content_length: raise ContentError('knowledge_command_invalid', 400)
        return _team_notices(lambda session: equipo_push.estado(session, tenant.id))
    command = _json()
    return _team_notices(lambda session: equipo_push.suscribir(session, tenant.id, command, user_id=getattr(actor, 'id', None)))

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/notices/<action>', methods=['POST'])
@limiter.limit('12 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_team_notices_action(actor, slug, action):
    from services import equipo_push
    _origin()
    tenant = _tenant(slug, actor)
    if action in ('off', 'state'):
        command = _json()
        return _team_notices(lambda session: (equipo_push.desuscribir if action == 'off' else equipo_push.activo)(session, tenant.id, command))
    if action == 'test':
        return _team_notices(lambda session: equipo_push.probar(session, tenant))
    raise ContentError('knowledge_command_invalid', 400)

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/whatsapp-flow', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_whatsapp_flow(actor, slug):
    """The «Encontrá tu trámite» WhatsApp Flow built from the published pack."""
    _origin()
    if request.content_length:
        raise ContentError('knowledge_command_invalid', 400)
    from services.institutional_consult_flow import build_consult_flow, consult_flow_summary, consult_options

    tenant = _tenant(slug, actor)
    published = workspace(tenant, read_state(tenant, public=True), public=True)
    knowledge = published.get('knowledge') if isinstance(published, dict) else None
    if not isinstance(knowledge, dict):
        raise ContentError('knowledge_not_published', 409)
    organization = str((published.get('tenant') or {}).get('name') or getattr(tenant, 'nombre', '') or tenant.slug)
    try:
        artifact = build_consult_flow(organization=organization, knowledge=knowledge)
    except ValueError:
        raise ContentError('knowledge_pack_without_topics', 409)
    import json as _json_module
    topics, localities = consult_options(knowledge)
    return _reply({
        'contract_version': 'chatboc.institutional_whatsapp_flow.v1',
        'revision': published.get('revision'),
        'name': f'{organization[:40]} - Encontrá tu trámite',
        'flow_json': _json_module.loads(artifact.as_bytes()),
        'summary': consult_flow_summary(topics, localities),
    })

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant', methods=['GET'])
def public_workspace(slug):
    tenant = _tenant(slug)
    return _reply(workspace(tenant, read_state(tenant, public=True), public=True))

@institutional_assistant_bp.route('/api/public/tenants/<slug>/transit/stops/<stop>', methods=['GET'])
@limiter.limit('20 per minute')
def public_transit_stop(slug, stop):
    # «¿Cuándo pasa el colectivo?» Public and anonymous: a stop number in, the next arrivals out.
    # Answers only when the organization configured a transit source it is authorized to use.
    from services.transit_arrivals import arrivals_for_stop
    result = arrivals_for_stop(_tenant(slug), stop)
    return _reply(result, {None: 200, 'invalid_stop': 400, 'not_configured': 404, 'unavailable': 503}[result.get('reason')])

@institutional_assistant_bp.route('/api/public/tenants/<slug>/help-lines', methods=['GET'])
@limiter.limit('60 per minute')
def public_help_lines(slug):
    # The emergency and assistance phones this organization loaded. Public, anonymous, nothing recorded.
    from services import help_lines
    return _reply({'lines': help_lines.read(_tenant(slug)), 'ui': help_lines.UI})


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/help-lines', methods=['PUT'])
@limiter.limit('20 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_help_lines_save(actor, slug):
    """The team replaces its list of help phones. An empty list removes them."""
    _origin()
    from cutover_writer_fence import cutover_writer_fence_enabled
    from models import db
    from services import help_lines
    tenant = _tenant(slug, actor)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    command = _json()
    stored = help_lines.save(tenant, command.get('lines')) if set(command) == {'lines'} else None
    if stored is None:
        db.session.rollback()
        raise ContentError('knowledge_command_invalid', 400)
    db.session.commit()
    return _reply({'lines': stored, 'ui': help_lines.UI})

def _appointments_desk(slug, actor, *, optional=()):
    """The organization, for its staff: the people at the desk see who comes and cancel, without being administrators."""
    tenant = _tenant(slug, optional=optional)
    if not can_attend_tenant_desk(actor, tenant):
        raise ContentError('knowledge_forbidden', 403)
    return tenant


def _appointments_write(slug, actor=None):
    """Common gate of every appointments write: tenant and maintenance fence; the team's writes also their origin.

    A person's booking uses no session or caller identity, like the rest of the public surface, so it may come
    from the organization's own address.
    """
    if actor is not None:
        _origin()
    from cutover_writer_fence import cutover_writer_fence_enabled
    tenant = _tenant(slug, actor)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    return tenant


@institutional_assistant_bp.route('/api/public/tenants/<slug>/appointments', methods=['GET'])
@limiter.limit('60 per minute')
def public_appointments(slug):
    # What can be booked: what for, where, what to bring. Public, anonymous, nothing recorded.
    from services import municipal_turnos
    return _reply({'agendas': municipal_turnos.public_agendas(municipal_turnos.read(_tenant(slug))), 'ui': municipal_turnos.UI})


@institutional_assistant_bp.route('/api/public/tenants/<slug>/appointments/slots', methods=['GET'])
@limiter.limit('60 per minute')
def public_appointment_slots(slug):
    # The next days with free slots for one agenda. Only how many seats are left: never who booked.
    from services import municipal_turnos
    tenant = _tenant(slug, optional=('agenda',))
    return _reply({'days': municipal_turnos.availability(tenant, request.args.get('agenda', ''))})


@institutional_assistant_bp.route('/api/public/tenants/<slug>/appointments', methods=['POST'])
@limiter.limit('6 per minute; 30 per hour')
def public_appointment_book(slug):
    """A person books one slot. Keeps their name and the last three digits of their document, nothing else."""
    from services import municipal_turnos
    tenant = _appointments_write(slug)
    command = _json()
    if set(command) - {'via'} != {'agenda', 'date', 'time', 'name', 'document'} or command.get('via') not in (None, 'wa'):
        raise ContentError('knowledge_command_invalid', 400)
    # «via» only says the person came from a link handed on WhatsApp, so the organization can count it. Nothing about the person.
    booked = municipal_turnos.book(tenant, command['agenda'], command['date'], command['time'], command['name'], command['document'],
                                   origin='whatsapp' if command.get('via') == 'wa' else 'web')
    return _reply({'booking': booked}, 201)


@institutional_assistant_bp.route('/api/public/tenants/<slug>/appointments/cancel', methods=['POST'])
@limiter.limit('6 per minute; 30 per hour')
def public_appointment_cancel(slug):
    """A person cancels with the code they were given and their document."""
    from services import municipal_turnos
    tenant = _appointments_write(slug)
    command = _json()
    if set(command) != {'code', 'document'}:
        raise ContentError('knowledge_command_invalid', 400)
    municipal_turnos.cancel(tenant, command['code'], command['document'])
    return _reply({'cancelled': True})


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/appointments', methods=['GET', 'PUT'])
@limiter.limit('60 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_appointments(actor, slug):
    """The staff reads the agendas and how many people come each day; only administrators replace the agendas."""
    from models import db
    from services import municipal_turnos
    if request.method == 'GET':
        _origin()
        tenant = _appointments_desk(slug, actor)
        return _reply({**municipal_turnos.read(tenant), 'counts': municipal_turnos.staff_counts(tenant), 'month': municipal_turnos.staff_month(tenant),
                       'ui': municipal_turnos.UI, 'can_edit': can_manage_tenant_control_plane(actor, tenant)})
    tenant = _appointments_write(slug, actor)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    command = _json()
    stored = municipal_turnos.save(tenant, command) if set(command) <= {'agendas', 'closed'} and 'agendas' in command else None
    if stored is None:
        db.session.rollback()
        raise ContentError('knowledge_command_invalid', 400)
    db.session.commit()
    return _reply({**stored, 'counts': municipal_turnos.staff_counts(tenant), 'month': municipal_turnos.staff_month(tenant), 'ui': municipal_turnos.UI, 'can_edit': True})


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/appointments/day', methods=['GET'])
@limiter.limit('60 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_appointments_day(actor, slug):
    """Who comes on a day, for the desk: time, name, end of the document and code."""
    _origin()
    from services import municipal_turnos
    tenant = _appointments_desk(slug, actor, optional=('agenda', 'date'))
    return _reply(municipal_turnos.staff_day(tenant, request.args.get('agenda', ''), request.args.get('date', '')))


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/appointments/<int:booking_id>/cancel', methods=['POST'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_appointment_cancel(actor, slug, booking_id):
    """The desk cancels one booking and frees its slot."""
    from cutover_writer_fence import cutover_writer_fence_enabled
    from services import municipal_turnos
    _origin()
    tenant = _appointments_desk(slug, actor)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    municipal_turnos.staff_cancel(tenant, booking_id)
    return _reply({'cancelled': True})


@institutional_assistant_bp.route('/api/public/tenants/<slug>/zone-calendar', methods=['GET'])
@limiter.limit('60 per minute')
def public_zone_calendar(slug):
    # What the organization does in each zone and when. Public, anonymous, nothing recorded.
    from services import zone_calendar
    return _reply({'zones': zone_calendar.read(_tenant(slug)), 'ui': zone_calendar.UI})


@institutional_assistant_bp.route('/api/admin/tenants/<slug>/zone-calendar', methods=['PUT'])
@limiter.limit('20 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_zone_calendar_save(actor, slug):
    """The team replaces its zones and what happens in each. An empty list removes them."""
    _origin()
    from cutover_writer_fence import cutover_writer_fence_enabled
    from models import db
    from services import zone_calendar
    tenant = _tenant(slug, actor)
    if cutover_writer_fence_enabled(current_app.config):
        raise ContentError('knowledge_maintenance', 503)
    if request.headers.get('X-Chatboc-Knowledge') != '1':
        raise ContentError('knowledge_confirmation_required', 400)
    command = _json()
    stored = zone_calendar.save(tenant, command.get('zones')) if set(command) == {'zones'} else None
    if stored is None:
        db.session.rollback()
        raise ContentError('knowledge_command_invalid', 400)
    db.session.commit()
    return _reply({'zones': stored, 'ui': zone_calendar.UI})

@institutional_assistant_bp.route('/api/public/tenants/<slug>/transit/nearby', methods=['GET'])
@limiter.limit('20 per minute')
def public_transit_nearby(slug):
    # «¿Qué parada tengo cerca?» A shared location in, the closest stops out. The location is used and forgotten.
    from services.transit_arrivals import nearby_stops
    result = nearby_stops(_tenant(slug, optional=('lat', 'lng')), request.args.get('lat'), request.args.get('lng'))
    return _reply(result, {None: 200, 'invalid_location': 400, 'not_configured': 404, 'unavailable': 503}[result.get('reason')])

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/answer', methods=['POST'])
@limiter.limit('20 per minute')
def public_answer(slug):
    # Same non-credentialed CORS surface as the public workspace. No session or
    # caller identity is used; only explicitly published tenant content is read.
    tenant, command = _tenant(slug), _json()
    tenant_id, tenant_type = tenant.id, tenant.tipo
    with observe_question_outcomes() as outcomes:
        try:
            result = answer(tenant, command, public=True)
        finally:
            # Anonymous count of the typed-question outcome (canonical node ids
            # only). Best effort: it never changes the response or its status.
            record_question_outcomes(tenant_id, tenant_type, 'web_reader', outcomes)
    return _reply(result)

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/feedback', methods=['POST'])
@limiter.limit('20 per minute')
def public_answer_feedback(slug):
    # «¿Te sirvió esta respuesta?»: a yes/no about one published topic. No
    # comment field exists, and no session or caller identity is read.
    tenant, command = _tenant(slug), _json()
    state = read_state(tenant, public=True)
    if (set(command) != {'revision', 'node_id', 'helpful'} or command['revision'] != state['revision']
            or not isinstance(command['node_id'], str) or command['node_id'] not in state['bundle']['nodes']
            or type(command['helpful']) is not bool):
        raise ContentError('knowledge_command_invalid', 400)
    record_answer_feedback(tenant.id, tenant.tipo, 'web_reader', state['revision'], command['node_id'], command['helpful'])
    return _reply({'received': True})

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/nodes/<node_id>', methods=['GET'])
@limiter.limit('20 per minute')
def public_canonical_node(slug, node_id):
    revision = _canonical_revision()
    tenant = _tenant(slug, canonical_revision=revision)
    tenant_id, tenant_type = tenant.id, tenant.tipo
    result = answer(tenant, {'revision': revision, 'node_id': node_id}, public=True)
    state = read_state(tenant, public=True)
    if state and node_id != state['bundle']['start']:
        # An anonymous count of the topic opened. Best effort: it never changes the response.
        record_topic_visit(tenant_id, tenant_type, 'web_reader', revision, node_id)
    return _reply(result)

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/audio', methods=['POST'])
def public_audio(slug):
    from services.institutional_assistant_audio import MAX_AUDIO_COMMAND_BYTES, synthesize_public_nodes
    if not request.content_length or request.content_length > MAX_AUDIO_COMMAND_BYTES:
        raise ContentError('knowledge_command_invalid', 400)
    tenant = _tenant(slug)
    audio, revision = synthesize_public_nodes(tenant, _json())
    response = Response(audio, content_type='audio/mpeg')
    response.headers['Content-Length'] = str(len(audio))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Chatboc-Knowledge-Revision'] = revision
    response.headers['X-Chatboc-Tenant-ID'] = str(tenant.id)
    return response

@institutional_assistant_bp.route(
    '/api/public/tenants/<slug>/institutional-assistant/audio/whatsapp/<revision>/<nodes>.mp3', methods=['GET'])
def public_whatsapp_audio(slug, revision, nodes):
    """Spoken answer that WhatsApp downloads by link (accessible mode with AUDIO).
    Only Chatboc's signed links play; published content and the same budget only."""
    from services.institutional_assistant_audio import synthesize_public_nodes, verify_whatsapp_audio_link
    node_ids = nodes.split(',')
    if not verify_whatsapp_audio_link(slug, revision, node_ids, request.args.get('sig')):
        raise ContentError('knowledge_audio_link_invalid', 403)
    # The signature is part of the link, not a scope parameter (it used to be
    # refused with 400, so WhatsApp never received the voice note).
    tenant = _tenant(slug, optional=('sig',))
    audio, current = synthesize_public_nodes(tenant, {'revision': revision, 'node_ids': node_ids}, channel='whatsapp')
    response = Response(audio, content_type='audio/mpeg')
    response.headers['Content-Length'] = str(len(audio))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    # Published content of a fixed revision: the CDN may keep it for a day (see
    # _private), so a frequent answer is synthesized once, not on every request.
    response.headers['X-Chatboc-Knowledge-Revision'] = current
    return response

@institutional_assistant_bp.route(
    '/api/public/tenants/<slug>/institutional-assistant/pictograms/whatsapp/<revision>/<node_id>.png', methods=['GET'])
def public_whatsapp_pictograms(slug, revision, node_id):
    """Pictogram board of a published answer's options (WhatsApp PICTOGRAMAS).
    Only Chatboc's signed links; published content only."""
    from services.whatsapp_pictogram_board import public_board, verify_board_link
    if not verify_board_link(slug, revision, node_id, request.args.get('sig')):
        raise ContentError('knowledge_pictograms_link_invalid', 403)
    tenant = _tenant(slug, optional=('sig',))
    image = public_board(tenant, revision, node_id)
    response = Response(image, content_type='image/png')
    response.headers['Content-Length'] = str(len(image))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/easy-read', methods=['POST'])
@limiter.limit('20 per minute')
def public_easy_read(slug):
    from services.institutional_assistant_easy_read import MAX_EASY_READ_COMMAND_BYTES, easy_read_public_node
    if not request.content_length or request.content_length > MAX_EASY_READ_COMMAND_BYTES:
        raise ContentError('knowledge_command_invalid', 400)
    tenant = _tenant(slug)
    tenant_id, tenant_type = tenant.id, tenant.tipo
    with observe_question_outcomes() as noted:
        try:
            result = easy_read_public_node(tenant, _json())
        finally:
            # No outcome is counted here: only what the rewrite consumed, when the model was called.
            record_question_outcomes(tenant_id, tenant_type, 'web_reader', noted)
    return _reply(result)

def _source_reply(tenant, source_id, revision, *, public=False, actor=None):
    from services.institutional_assistant_sources import source_document
    data, filename, mime = source_document(tenant, source_id, revision, public=public, actor=actor)
    # The bounded buffer is completely verified before the first response byte.
    response = Response((data[offset:offset + 65536] for offset in range(0, len(data), 65536)),
                        content_type='text/plain; charset=utf-8' if mime == 'text/plain' else mime)
    response.headers['Content-Length'] = str(len(data))
    disposition = 'attachment' if mime == 'text/plain' else 'inline'
    response.headers['Content-Disposition'] = f'{disposition}; filename="{filename}"'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@institutional_assistant_bp.route('/api/admin/tenants/<slug>/institutional-assistant/sources/<source_id>', methods=['GET'])
@limiter.limit('30 per minute')
@token_requerido
@auth_sin_escrituras_implicitas
def private_source_pdf(actor, slug, source_id):
    _origin()
    revision = _canonical_revision()
    tenant = _tenant(slug, actor, canonical_revision=revision)
    return _source_reply(tenant, source_id, revision, actor=actor)

@institutional_assistant_bp.route('/api/public/tenants/<slug>/institutional-assistant/sources/<source_id>', methods=['GET'])
@limiter.limit('20 per minute')
def public_source_pdf(slug, source_id):
    revision = _canonical_revision()
    tenant = _tenant(slug, canonical_revision=revision)
    return _source_reply(tenant, source_id, revision, public=True)
