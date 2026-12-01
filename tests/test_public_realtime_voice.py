"""Public night voice: budgets, concurrency, hard stop sweep and attention-hours gate."""
from datetime import timedelta
from types import SimpleNamespace

import json
import pytest

from services import browser_realtime as voice
from tests.test_browser_realtime import Audit, DEADLINE, NOW, Tenant, store  # noqa: F401


def public_config(**overrides):
    value = {'enabled': True, 'max_sessions_per_hour': 2, 'max_sessions_per_day': 3,
             'max_concurrent': 1, 'trial_expires_at': DEADLINE}
    value.update(overrides)
    return {'public_realtime_voice': value}


def ledger_at(session, clock):
    return voice.PublicVoiceLedger(session, Tenant, Audit, clock=lambda: clock)


def test_public_voice_is_disabled_by_default_and_bounded():
    with pytest.raises(voice.VoiceError) as error:
        voice.public_limits({})
    assert error.value.code == 'browser_voice_disabled'
    for field, value in [('max_sessions_per_hour', 21), ('max_sessions_per_day', 0),
                         ('max_concurrent', 4), ('trial_expires_at', None)]:
        with pytest.raises(voice.VoiceError):
            voice.public_limits(public_config(**{field: value}))
    quota = voice.public_limits(public_config())
    assert quota['client_duration_seconds'] == 180 and quota['hard_duration_limit'] is True
    assert quota['only_outside_attention_hours'] is True


def test_concurrency_hourly_and_daily_budgets(store):
    quota = voice.public_limits(public_config())
    with store() as session:
        ledger = ledger_at(session, NOW)
        first = ledger.reserve(1, 1, 'r', quota)
        with pytest.raises(voice.VoiceError) as busy:
            ledger.reserve(1, 1, 'r', quota)
        assert busy.value.code == 'browser_voice_public_busy'
        ledger.append(1, 1, first, 'failed', {})
        second = ledger.reserve(1, 1, 'r', quota)
        ledger.append(1, 1, second, 'failed', {})
        with pytest.raises(voice.VoiceError) as hourly:
            ledger.reserve(1, 1, 'r', quota)
        assert hourly.value.code == 'browser_voice_hourly_cap'
        later = ledger_at(session, NOW + timedelta(hours=2))
        third = later.reserve(1, 1, 'r', quota)
        later.append(1, 1, third, 'failed', {})
        with pytest.raises(voice.VoiceError) as daily:
            ledger_at(session, NOW + timedelta(hours=4)).reserve(1, 1, 'r', quota)
        assert daily.value.code == 'browser_voice_daily_cap'
        # Owner trial quota is untouched by the public contract.
        assert voice.VoiceLedger(session, Tenant, Audit, clock=lambda: NOW).admission_snapshot(
            1, {'max_total_sessions': 3})['total_sessions_reserved'] == 0


def test_stale_unresolved_reservation_does_not_block_forever(store):
    quota = voice.public_limits(public_config(max_sessions_per_hour=5, max_sessions_per_day=10))
    with store() as session:
        ledger_at(session, NOW).reserve(1, 1, 'r', quota)
        assert ledger_at(session, NOW + timedelta(minutes=10)).reserve(1, 1, 'r', quota)


def test_overdue_sweep_closes_only_calls_past_the_limit(store):
    quota = voice.public_limits(public_config(max_concurrent=3))
    calls = []
    with store() as session:
        ledger = ledger_at(session, NOW)
        old = ledger.reserve(1, 1, 'r', quota)
        ledger.append(1, 1, old, 'accepted', {'call_id': 'rtc_old'})
        later = ledger_at(session, NOW + timedelta(seconds=200))
        fresh = later.reserve(1, 1, 'r', quota)
        later.append(1, 1, fresh, 'accepted', {'call_id': 'rtc_new'})
        sweeper = ledger_at(session, NOW + timedelta(seconds=230))
        overdue = sweeper.overdue_calls()
        assert [row.resource_id for row in overdue] == [old]
        sweeper.stop(1, 1, old, 'k', provider=lambda key, actor, **kw: calls.append(kw['call_id']))
        assert calls == ['rtc_old'] and sweeper.overdue_calls() == []


def test_public_persona_adds_warmth_hours_and_emergency_numbers(monkeypatch):
    monkeypatch.setattr(voice, 'session_config', lambda *a, **k: {'instructions': k['instructions']})
    monkeypatch.setattr(voice, '_published_nodes', lambda state: [{'title': 'Tema'}])
    tenant = SimpleNamespace(nombre='Conversa TDF', configuracion={})
    config = voice.public_session_config(tenant, {}, {}, hours_text='de lunes a viernes de 8 a 14')
    assert config['instructions'].startswith('Sos el asistente virtual de Conversa TDF')
    assert 'de lunes a viernes de 8 a 14' in config['instructions'] and '911' in config['instructions']
    assert config['instructions'].endswith('Temas publicados (índice): Tema.')


def test_http_flow_outside_hours_consent_session_and_stop(client, owner_user, monkeypatch):
    from models import TenantProfile, db
    from routes import public_realtime_voice as route
    tenant = TenantProfile(slug='voz-noche', nombre='Voz Noche', tipo='municipio',
                           municipio_id=owner_user.id, is_active=True,
                           configuracion={'public_realtime_voice': {**public_config()['public_realtime_voice'],
                                                                    'trial_expires_at': 4102444800}})
    db.session.add(tenant)
    db.session.commit()
    staffed = {'now': True}
    calls = []
    monkeypatch.setattr(route, '_attention', lambda t: (staffed['now'], 'de 8 a 14'))
    monkeypatch.setattr(route, 'resolve_provider_key', lambda cfg: 'k')
    monkeypatch.setattr(route, 'read_state', lambda t, public=True: {'revision': 'rev1'})
    monkeypatch.setattr(route, 'public_session_config', lambda *a, **k: {'instructions': 'x'})

    def provider(key, actor, *, sdp=None, config=None, call_id=None):
        calls.append(call_id or 'create')
        return {'call_id': 'rtc_1', 'sdp': 'v=0 answer'}
    monkeypatch.setattr(route, 'provider_request', provider)
    monkeypatch.setattr(voice, 'provider_request', provider)
    base = '/api/public/tenants/voz-noche/realtime/voice'

    body = client.get(base + '/capabilities').get_json()
    assert body['enabled'] is False and body['reason_code'] == 'browser_voice_public_staffed_now'
    staffed['now'] = False
    body = client.get(base + '/capabilities').get_json()
    assert body['enabled'] is True and body['revision'] == 'rev1'
    offer = 'v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n'
    assert client.post(base + '/sessions', json={'sdp': offer, 'revision': 'rev1', 'consent': False}).status_code == 400
    started = client.post(base + '/sessions', json={'sdp': offer, 'revision': 'rev1', 'consent': True})
    assert started.status_code == 200, started.get_json()
    session_id = started.get_json()['session_id']
    assert started.get_json()['limits'] == {'client_duration_seconds': 180}
    stopped = client.post(f'{base}/sessions/{session_id}/stop', json={})
    assert stopped.status_code == 200 and stopped.get_json()['stopped'] is True
    assert calls == ['create', 'rtc_1']
    assert client.get('/api/public/tenants/no-existe/realtime/voice/capabilities').status_code == 404


def test_settings_switch_is_bounded_and_owner_only(client, owner_user, monkeypatch):
    from models import TenantProfile, db
    from routes import browser_realtime as owner_routes
    from routes import public_realtime_voice as route
    tenant = TenantProfile(slug='voz-panel', nombre='Voz Panel', tipo='municipio',
                           municipio_id=owner_user.id, is_active=True, configuracion={'x': 1})
    db.session.add(tenant)
    db.session.commit()
    allowed = {'ok': True}

    def authorize(actor, t, **kw):
        if not allowed['ok']:
            raise voice.VoiceError('browser_voice_authenticated_owner_required', 403)
    monkeypatch.setattr(owner_routes, '_actor', lambda: owner_user)
    monkeypatch.setattr(owner_routes, '_authorize', authorize)
    monkeypatch.setattr(route, 'token_requerido', lambda f: f)
    monkeypatch.setattr(route, '_attention', lambda t: (False, ''))
    view = route.public_voice_settings.__wrapped__ if hasattr(route.public_voice_settings, '__wrapped__') else None
    assert view is not None
    path = '/api/admin/tenants/voz-panel/realtime/voice/public-settings'
    with client.application.test_request_context(path, method='PUT', json={'enabled': True, 'max_sessions_per_day': 999}):
        assert view(owner_user, 'voz-panel').status_code == 400
    with client.application.test_request_context(path, method='PUT', json={'enabled': True, 'max_sessions_per_day': 10}):
        body = view(owner_user, 'voz-panel').get_json()
    assert body['enabled'] is True and body['max_sessions_per_day'] == 10
    stored = db.session.get(TenantProfile, tenant.id).configuracion
    assert stored['x'] == 1 and voice.public_limits(stored)['max_sessions_per_hour'] == 6
    # Presentation mode: offered at any hour for a few hours, same budgets, then back to normal.
    with client.application.test_request_context(path, method='PUT', json={'enabled': True, 'presentation': 'si'}):
        assert view(owner_user, 'voz-panel').status_code == 400
    with client.application.test_request_context(path, method='PUT', json={'enabled': True, 'presentation': True}):
        body = view(owner_user, 'voz-panel').get_json()
    assert body['presentation_until'] and body['max_sessions_per_day'] == 10
    stored = db.session.get(TenantProfile, tenant.id).configuracion
    assert voice.public_limits(stored)['only_outside_attention_hours'] is False
    assert voice.public_limits(stored)['max_sessions_per_day'] == 10
    later = stored['public_realtime_voice']['presentation_until'] + 1
    assert voice.presentation_active(stored['public_realtime_voice'], now=later) is False
    with client.application.test_request_context(path, method='PUT', json={'enabled': True, 'presentation': False}):
        assert view(owner_user, 'voz-panel').get_json()['presentation_until'] is None
    stored = db.session.get(TenantProfile, tenant.id).configuracion
    assert voice.public_limits(stored)['only_outside_attention_hours'] is True
    with client.application.test_request_context(path, method='PUT', json={'enabled': False}):
        assert view(owner_user, 'voz-panel').get_json()['enabled'] is False
    allowed['ok'] = False
    with client.application.test_request_context(path, method='GET'):
        assert view(owner_user, 'voz-panel').status_code == 403


def test_compact_corpus_keeps_every_fact_without_menu_options(monkeypatch):
    from services import institutional_assistant_content as content
    monkeypatch.setattr(content, 'materialize_node', lambda node, public=True: node)
    nodes = {str(i): {'id': f'n{i}', 'title': f'Tema {i}', 'text': f'Dato completo {i} ' * 20,
                      'actions': [{'label': 'Botón largo de menú ' * 10}] * 6} for i in range(60)}
    state = {'revision': 'r', 'bundle': {'nodes': nodes}}
    compact = voice.public_instructions(state, model='gpt-realtime-2.1', compact=True)
    assert all(f'## Tema {i}\n' in compact and f'Dato completo {i}' in compact for i in range(60))
    assert 'Botón largo de menú' not in compact and '"options"' not in compact
    with pytest.raises(voice.VoiceError):
        voice.public_instructions(state, model='gpt-realtime-2.1')


def _nodes_state():
    return {'revision': 'r', 'bundle': {'nodes': {
        'a': {'id': 'a', 'title': 'DNI: nuevo ejemplar', 'text': 'Por pérdida o robo, en el Registro Civil, sin turno.', 'actions': []},
        'b': {'id': 'b', 'title': 'Pensión RUPE', 'text': 'Requisitos de la pensión RUPE.', 'actions': []},
        'c': {'id': 'c', 'title': 'Menú', 'text': '', 'actions': []}}}}


def test_search_finds_topics_by_keywords_without_accents(monkeypatch):
    from services import institutional_assistant_content as content
    monkeypatch.setattr(content, 'materialize_node', lambda node, public=True: node)
    found = voice.search_published_knowledge(_nodes_state(), 'perdí el DNI, ¿qué hago?')
    assert found[0]['titulo'] == 'DNI: nuevo ejemplar' and 'Registro Civil' in found[0]['informacion']
    assert voice.search_published_knowledge(_nodes_state(), 'pension') [0]['titulo'] == 'Pensión RUPE'
    assert voice.search_published_knowledge(_nodes_state(), 'de la') == []


def test_public_config_uses_search_tool_and_small_index(monkeypatch):
    from services import institutional_assistant_content as content
    monkeypatch.setattr(content, 'materialize_node', lambda node, public=True: node)
    monkeypatch.setattr(voice, 'resolve_realtime_model', lambda *a: 'gpt-realtime-2.1')
    monkeypatch.setattr(voice, 'resolve_realtime_voice', lambda *a: 'marin')
    tenant = SimpleNamespace(nombre='Conversa TDF', configuracion={})
    config = voice.public_session_config(tenant, {}, _nodes_state(), hours_text='de 9 a 13')
    assert config['tool_choice'] == 'auto' and config['tools'][0]['name'] == 'buscar_informacion'
    assert 'DNI: nuevo ejemplar' in config['instructions'] and 'Por pérdida o robo' not in config['instructions']
    assert '911' in config['instructions'] and 'de 9 a 13' in config['instructions']


def test_search_endpoint_requires_a_live_accepted_session(client, owner_user, monkeypatch):
    from models import AuditEvent, TenantProfile, db
    from routes import public_realtime_voice as route
    tenant = TenantProfile(slug='voz-busca', nombre='Voz Busca', tipo='municipio',
                           municipio_id=owner_user.id, is_active=True, configuracion={})
    db.session.add(tenant)
    db.session.commit()
    monkeypatch.setattr(route, 'read_state', lambda t, public=True: _nodes_state())
    from services import institutional_assistant_content as content
    monkeypatch.setattr(content, 'materialize_node', lambda node, public=True: node)
    sid = 'a' * 32
    base = f'/api/public/tenants/voz-busca/realtime/voice/sessions/{sid}/search'
    assert client.post(base, json={'consulta': 'dni'}).status_code == 404
    db.session.add(AuditEvent(tenant_id=tenant.id, actor_user_id=owner_user.id, resource_id=sid,
                              resource_type=voice.PUBLIC_CONTRACT, event_type=voice.PUBLIC_EVENT + 'accepted',
                              details={'call_id': 'rtc_x'}))
    db.session.commit()
    ok = client.post(base, json={'consulta': 'perdí el dni'})
    assert ok.status_code == 200 and ok.get_json()['resultados'][0]['titulo'] == 'DNI: nuevo ejemplar'
    assert client.post(base, json={'consulta': ''}).status_code == 400
    db.session.add(AuditEvent(tenant_id=tenant.id, actor_user_id=owner_user.id, resource_id=sid,
                              resource_type=voice.PUBLIC_CONTRACT, event_type=voice.PUBLIC_EVENT + 'stopped',
                              details={}))
    db.session.commit()
    assert client.post(base, json={'consulta': 'dni'}).status_code == 404


def test_hangup_of_an_already_closed_call_counts_as_stopped(monkeypatch):
    class Response:
        status = 404
        def getheader(self, *a, **k): return None
    class Connection:
        def __init__(self, *a, **k): pass
        def request(self, *a, **k): pass
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(voice, 'llm_provider_network_allowed', lambda name: True)
    monkeypatch.setattr(voice.http.client, 'HTTPSConnection', Connection)
    assert voice.provider_request('k', 1, call_id='rtc_abc')['stopped'] is True


def test_canary_recipients_view_is_superadmin_only_and_masked(client, owner_user, monkeypatch):
    from routes import public_realtime_voice as route
    import utils.roles as roles
    view = route.canary_recipients_view.__wrapped__
    rows = [{'app_id': '111', 'waba_id': '222', 'phone_number_id': '333', 'tenant_id': 7, 'contact': '5492901000001'}]
    client.application.config['META_WHATSAPP_CALLBACK_CANARY_RECIPIENTS_JSON'] = json.dumps(rows)
    monkeypatch.setattr(roles, 'is_authorized_superadmin_user', lambda user: False)
    with client.application.test_request_context(route.CANARY_VIEW_PATH):
        assert view(owner_user).status_code == 403
    monkeypatch.setattr(roles, 'is_authorized_superadmin_user', lambda user: True)
    with client.application.test_request_context(route.CANARY_VIEW_PATH):
        body = view(owner_user).get_json()
    assert body['rows'][0]['contact'] == '54929******01' and body['rows'][0]['tenant_id'] == 7
    assert '5492901000001' not in json.dumps(body)
