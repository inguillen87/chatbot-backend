"""Public night voice: talk to the organization's assistant by voice (OpenAI Realtime, WebRTC).

Anonymous people on the organization's page. Only when the tenant enabled the
trial, only while the human desk is closed (by default), with server-side
hourly/daily/concurrency budgets, explicit consent, per-network rate limits and
a hard stop of every call after 3 minutes (see sweep_overdue_public_voice_calls).
The answer is limited to the published corpus; no tools, no data collection.
"""
import hashlib
import re

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from extensions import limiter
from models import AuditEvent, TenantProfile, db
from services.browser_realtime import (
    PUBLIC_UI, AcceptedCallError, PublicVoiceLedger, VoiceError, provider_request,
    PRESENTATION_SECONDS, PUBLIC_CONTRACT, PUBLIC_EVENT, presentation_active, PUBLIC_MAX_SECONDS, public_limits, public_safety_identifier,
    public_session_config, require_trial_current, resolve_provider_key, search_published_knowledge,
    validate_offer,
)
from services.institutional_assistant import read_state
from services.institutional_assistant_content import ContentError

public_realtime_voice_bp = Blueprint('public_realtime_voice', __name__)
PREFIX = '/api/public/tenants/<slug>/realtime/voice'
CONTRACT = 'public.realtime_voice.v1'


def _response(value, status=200):
    response = jsonify(value)
    response.status_code = status
    response.headers['Cache-Control'] = 'no-store'
    return response


def _tenant(slug):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', slug or ''):
        raise VoiceError('browser_voice_tenant_missing', 404)
    tenant = db.session.execute(select(TenantProfile).where(TenantProfile.slug == slug)).scalar_one_or_none()
    if tenant is None or tenant.is_active is not True:
        raise VoiceError('browser_voice_tenant_missing', 404)
    return tenant


def _owner_id(tenant):
    owner = tenant.municipio_id if tenant.tipo == 'municipio' else tenant.pyme_id
    if not owner:
        raise VoiceError('browser_voice_tenant_missing', 404)
    return owner


def _client_key():
    forwarded = (request.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
    return hashlib.sha256((forwarded or request.remote_addr or 'unknown').encode()).hexdigest()[:32]


def _attention(tenant):
    """(staffed_now, hours_text) from the organization's live attention schedule."""
    try:
        from services.live_chat_schedule import build_tenant_live_chat_status
        status = build_tenant_live_chat_status(tenant)
        return bool(status.get('available')), str(status.get('description') or '')
    except Exception:
        return False, ''


def _admission(tenant, quota, ledger):
    staffed, hours = _attention(tenant)
    if quota['only_outside_attention_hours'] and staffed:
        raise VoiceError('browser_voice_public_staffed_now', 409)
    ledger.require_admission(tenant.id, quota)
    return hours


def _message(code):
    return {'browser_voice_public_busy': PUBLIC_UI['busy'],
            'browser_voice_public_staffed_now': PUBLIC_UI['staffed']}.get(code, PUBLIC_UI['disabled'])


@public_realtime_voice_bp.get(PREFIX + '/capabilities')
@limiter.limit('60 per minute')
def capabilities(slug):
    try:
        tenant = _tenant(slug)
        payload = {'contract_version': CONTRACT, 'enabled': False, 'ui': dict(PUBLIC_UI),
                   'tenant': {'slug': tenant.slug}, 'generated_video': False}
        try:
            quota = public_limits(tenant.configuracion)
            payload['limits'] = {'client_duration_seconds': quota['client_duration_seconds']}
            ledger = PublicVoiceLedger(db.session, TenantProfile, AuditEvent)
            _admission(tenant, quota, ledger)
            if not resolve_provider_key(current_app.config):
                raise VoiceError('browser_voice_provider_not_configured')
            state = read_state(tenant, public=True)
            public_session_config(tenant, current_app.config, state)
            payload.update(enabled=True, revision=state['revision'])
        except (VoiceError, ContentError) as error:
            payload['reason_code'] = error.code
            payload['ui']['disabled'] = _message(error.code)
        db.session.rollback()
        return _response(payload)
    except VoiceError as error:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': error.code}, error.status)
    except SQLAlchemyError:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': 'browser_voice_ledger_unavailable'}, 503)


@public_realtime_voice_bp.post(PREFIX + '/sessions')
@limiter.limit('4 per hour;2 per minute', deduct_when=lambda response: response.status_code == 200)
def start(slug):
    ledger = PublicVoiceLedger(db.session, TenantProfile, AuditEvent)
    try:
        tenant = _tenant(slug)
        if len(request.get_data(cache=True)) > 55 * 1024:
            raise VoiceError('browser_voice_request_too_large', 413)
        command = request.get_json(silent=True)
        if not isinstance(command, dict) or set(command) != {'sdp', 'revision', 'consent'} or command['consent'] is not True:
            raise VoiceError('browser_voice_explicit_consent_required', 400)
        offer = validate_offer(command['sdp'])
        key = resolve_provider_key(current_app.config)
        if not key:
            raise VoiceError('browser_voice_provider_not_configured')
        tenant_id, owner_id = tenant.id, _owner_id(tenant)
        tenant = ledger.lock(tenant_id)
        quota = public_limits(tenant.configuracion)
        hours = _admission(tenant, quota, ledger)
        state = read_state(tenant, public=True)
        if command['revision'] != state['revision']:
            raise VoiceError('browser_voice_revision_conflict', 412)
        config = public_session_config(tenant, current_app.config, state, hours_text=hours)
        identifier = ledger.reserve(tenant_id, owner_id, state['revision'], quota)
        safety = public_safety_identifier(tenant_id, _client_key())
        try:
            result = provider_request(key, safety, sdp=offer, config=config)
        except AcceptedCallError as error:
            ledger.append(tenant_id, owner_id, identifier, 'accepted', {'call_id': error.call_id})
            ledger.stop(tenant_id, owner_id, identifier, key, provider=lambda k, _a, **kw: provider_request(k, safety, **kw))
            raise VoiceError(error.code) from None
        except VoiceError as error:
            ledger.append(tenant_id, owner_id, identifier, 'failed', {'reason_code': error.code})
            raise
        ledger.append(tenant_id, owner_id, identifier, 'accepted', {'call_id': result['call_id']})
        return _response({'contract_version': CONTRACT, 'session_id': identifier, 'sdp': result['sdp'],
                          'revision': state['revision'],
                          'limits': {'client_duration_seconds': quota['client_duration_seconds']}})
    except (VoiceError, ContentError) as error:
        db.session.rollback()
        current_app.logger.info('public voice start refused tenant=%s reason=%s', slug, error.code)
        status = getattr(error, 'status', 503)
        return _response({'contract_version': CONTRACT, 'reason_code': error.code,
                          'message': _message(error.code)}, status)
    except SQLAlchemyError:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': 'browser_voice_ledger_unavailable',
                          'message': PUBLIC_UI['error']}, 503)


@public_realtime_voice_bp.post(PREFIX + '/sessions/<identifier>/stop')
@limiter.limit('30 per minute')
def stop(slug, identifier):
    ledger = PublicVoiceLedger(db.session, TenantProfile, AuditEvent)
    try:
        if not re.fullmatch(r'[0-9a-f]{32}', identifier or ''):
            raise VoiceError('browser_voice_session_not_found', 404)
        tenant = _tenant(slug)
        key = resolve_provider_key(current_app.config)
        if not key:
            raise VoiceError('browser_voice_provider_not_configured')
        body = request.get_json(silent=True)
        reason = body.get('reason') if isinstance(body, dict) else None
        if isinstance(reason, str) and re.fullmatch(r'[a-z0-9_.:-]{1,80}', reason):
            # Technical code only (who/what ended the call); never conversation content.
            current_app.logger.info('public voice stop tenant=%s reason=%s', tenant.slug, reason)
        result = ledger.stop(tenant.id, _owner_id(tenant), identifier, key,
                             provider=lambda k, a, **kw: provider_request(k, a, **kw))
        return _response({'contract_version': CONTRACT, **result})
    except VoiceError as error:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': error.code}, error.status)
    except SQLAlchemyError:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': 'browser_voice_ledger_unavailable'}, 503)


def _live_session(tenant, identifier):
    """The call must be accepted, not stopped, and inside its time limit."""
    from datetime import datetime, timedelta, timezone
    rows = db.session.query(AuditEvent.event_type, AuditEvent.created_at).filter(
        AuditEvent.tenant_id == tenant.id, AuditEvent.resource_type == PUBLIC_CONTRACT,
        AuditEvent.resource_id == identifier).limit(8).all()
    kinds = {row.event_type for row in rows}
    accepted = next((row.created_at for row in rows if row.event_type == PUBLIC_EVENT + 'accepted'), None)
    if accepted is None or kinds & {PUBLIC_EVENT + 'stopped', PUBLIC_EVENT + 'stop_intent', PUBLIC_EVENT + 'failed'}:
        raise VoiceError('browser_voice_session_not_found', 404)
    if accepted.tzinfo is None:
        accepted = accepted.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - accepted > timedelta(seconds=PUBLIC_MAX_SECONDS + 30):
        raise VoiceError('browser_voice_session_not_found', 404)


@public_realtime_voice_bp.post(PREFIX + '/sessions/<identifier>/search')
@limiter.limit('40 per minute')
def search(slug, identifier):
    """Knowledge lookup for the voice tool. Only the query travels; nothing is stored."""
    try:
        if not re.fullmatch(r'[0-9a-f]{32}', identifier or ''):
            raise VoiceError('browser_voice_session_not_found', 404)
        body = request.get_json(silent=True)
        query = body.get('consulta') if isinstance(body, dict) else None
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise VoiceError('browser_voice_search_invalid', 400)
        tenant = _tenant(slug)
        _live_session(tenant, identifier)
        results = search_published_knowledge(read_state(tenant, public=True), query)
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'resultados': results,
                          'nota': '' if results else 'Sin resultados en la información publicada.'})
    except (VoiceError, ContentError) as error:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': error.code}, getattr(error, 'status', 503))
    except SQLAlchemyError:
        db.session.rollback()
        return _response({'contract_version': CONTRACT, 'reason_code': 'browser_voice_ledger_unavailable'}, 503)


def sweep_overdue_public_voice_calls(limit=20):
    """Hard stop: close every public call that outlived the 3-minute limit (cron)."""
    ledger = PublicVoiceLedger(db.session, TenantProfile, AuditEvent)
    key = resolve_provider_key(current_app.config)
    if not key:
        return 0
    closed = 0
    for row in ledger.overdue_calls(limit=limit):
        try:
            ledger.stop(row.tenant_id, row.actor_user_id, row.resource_id, key,
                        provider=lambda k, a, **kw: provider_request(k, a, **kw))
            closed += 1
        except VoiceError:
            db.session.rollback()
    return closed


# --- Owner/superadmin switch (panel). Bounded values only; the server sets the rest.
from datetime import datetime, timedelta, timezone  # noqa: E402

from sqlalchemy.orm.attributes import flag_modified  # noqa: E402

from utils.auth_helpers import token_requerido  # noqa: E402

SETTINGS_PATH = '/api/admin/tenants/<slug>/realtime/voice/public-settings'
TRIAL_DAYS = 30


def _settings_payload(tenant):
    value = (tenant.configuracion or {}).get('public_realtime_voice') or {}
    staffed, hours = _attention(tenant)
    expires = value.get('trial_expires_at') if isinstance(value.get('trial_expires_at'), int) else None
    active = value.get('enabled') is True and bool(expires) and expires > datetime.now(timezone.utc).timestamp()
    presentation = active and presentation_active(value)
    return {'contract_version': 'admin.public_realtime_voice.v1', 'tenant': {'slug': tenant.slug},
            'enabled': active, 'max_sessions_per_day': value.get('max_sessions_per_day', 15),
            'trial_expires_at': expires, 'staffed_now': staffed, 'attention_hours': hours,
            'presentation_until': value.get('presentation_until') if presentation else None,
            'provider_configured': bool(resolve_provider_key(current_app.config)),
            'session_seconds': 180,
            'ui': {'title': 'Asistente por voz fuera de horario',
                   'description': 'Cuando no hay personas atendiendo, quien entra a la página puede conversar por voz '
                                  'con el asistente (IA en tiempo real, con subtítulos). Responde solo con la información '
                                  'publicada. Cada conversación dura hasta 3 minutos.',
                   'enable': 'Activar prueba por 30 días', 'disable': 'Desactivar',
                   'daily': 'Conversaciones por día (máximo)',
                   'staffed': 'Ahora hay personas atendiendo: el asistente por voz no se ofrece.',
                   'closed': 'Ahora está fuera de horario: si está activo, se ofrece en la página.',
                   'presentation': 'Modo presentación: ofrecerlo también en horario de atención por 3 horas',
                   'presentation_on': 'Modo presentación activo: se ofrece a cualquier hora hasta las {hora}. '
                                      'Después vuelve solo a fuera de horario.',
                   'presentation_off': 'Terminar modo presentación',
                   'cost': 'Costo estimado: entre US$ 0,30 y 0,60 por conversación de 3 minutos. '
                           'Con el máximo diario, el tope de gasto queda acotado.'}}


@public_realtime_voice_bp.route(SETTINGS_PATH, methods=['GET', 'PUT'])
@token_requerido
def public_voice_settings(current_user, slug):
    from routes.browser_realtime import _actor, _authorize, _tenant as owner_tenant
    try:
        actor, tenant = _actor(), owner_tenant(slug)
        _authorize(actor, tenant)
    except VoiceError as error:
        return _response({'reason_code': error.code}, error.status)
    if request.method == 'PUT':
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get('enabled'), bool):
            return _response({'reason_code': 'invalid_settings'}, 400)
        day = body.get('max_sessions_per_day', 15)
        presentation = body.get('presentation')
        if type(day) is not int or not 1 <= day <= 60 or presentation not in (None, True, False):
            return _response({'reason_code': 'invalid_settings'}, 400)
        config = dict(tenant.configuracion or {})
        current = dict(config.get('public_realtime_voice') or {})
        if presentation is not None and body['enabled'] and current.get('enabled') is True:
            # Only the presentation window changes; the trial and budgets stay as they are.
            if presentation:
                current['presentation_until'] = int(datetime.now(timezone.utc).timestamp()) + PRESENTATION_SECONDS
            else:
                current.pop('presentation_until', None)
            config['public_realtime_voice'] = current
        elif body['enabled']:
            config['public_realtime_voice'] = {
                'enabled': True, 'max_sessions_per_day': day, 'max_sessions_per_hour': min(6, day),
                'max_concurrent': 1, 'only_outside_attention_hours': True,
                'trial_expires_at': int((datetime.now(timezone.utc) + timedelta(days=TRIAL_DAYS)).timestamp())}
            if presentation:
                config['public_realtime_voice']['presentation_until'] = (
                    int(datetime.now(timezone.utc).timestamp()) + PRESENTATION_SECONDS)
        else:
            previous = dict(config.get('public_realtime_voice') or {})
            previous['enabled'] = False
            previous.pop('presentation_until', None)
            config['public_realtime_voice'] = previous
        tenant.configuracion = config
        flag_modified(tenant, 'configuracion')
        db.session.add(AuditEvent(tenant_id=tenant.id, actor_user_id=actor.id, resource_id=tenant.slug,
                                  resource_type='admin.public_realtime_voice.v1',
                                  event_type='public_realtime.settings_changed',
                                  details={'enabled': body['enabled'], 'max_sessions_per_day': day,
                                           'presentation': presentation}))
        db.session.commit()
    return _response(_settings_payload(tenant))


CANARY_VIEW_PATH = '/api/admin/whatsapp/canary-recipients'


def _mask_contact(contact):
    text = str(contact or '')
    return text[:5] + '*' * max(0, len(text) - 7) + text[-2:] if len(text) > 7 else '***'


@public_realtime_voice_bp.get(CANARY_VIEW_PATH)
@token_requerido
def canary_recipients_view(current_user):
    """Superadmin, read-only: the WhatsApp test allowlist with masked numbers, so
    an update can keep what is there (the production variable can't be read back)."""
    from utils.roles import is_authorized_superadmin_user
    if not is_authorized_superadmin_user(current_user):
        return _response({'reason_code': 'superadmin_required'}, 403)
    import json as _json
    raw = current_app.config.get('META_WHATSAPP_CALLBACK_CANARY_RECIPIENTS_JSON')
    try:
        rows = _json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        return _response({'contract_version': 'admin.whatsapp_canary_view.v1', 'configured': False, 'rows': []})
    view = [{'app_id': str(row.get('app_id', '')), 'waba_id': str(row.get('waba_id', '')),
             'phone_number_id': str(row.get('phone_number_id', '')), 'tenant_id': row.get('tenant_id'),
             'contact': _mask_contact(row.get('contact'))}
            for row in rows if isinstance(row, dict)]
    return _response({'contract_version': 'admin.whatsapp_canary_view.v1', 'configured': True, 'rows': view})
