"""Every assistant on one screen: which ones need attention and why. Every organization here is invented."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from services import institutional_fleet_health as fleet_health

TODAY = datetime(2026, 12, 29, 12, 0, tzinfo=fleet_health.ART)


def _tenant(slug, name, active=True):
    return SimpleNamespace(id=abs(hash(slug)) % 1000 + 1, slug=slug, nombre=name, is_active=active, configuracion=None)


def _state(visibility='public', topics=4):
    return {'revision': 'r', 'visibility': visibility,
            'bundle': {'version': 'demo-1.0', 'start': 'inicio', 'nodes': {f'n{i}': {} for i in range(topics + 1)}}}


def _board(total=40, uncovered=0, rate=0.9):
    return {'activity': {'total': total}, 'totals': {'uncovered': uncovered}, 'resolution_rate': rate}


def _review(findings=0, expired=0, soon=0):
    links = [{'state': 'expired'}] * expired + [{'state': 'soon'}] * soon
    return {'findings': [{}] * findings, 'links': links, 'pending': findings + len(links)}


def _fleet(rows, boards, reviews, changes):
    return fleet_health.fleet(today=TODAY, rows=rows, prices={'modelo-demo': (2.0, 8.0)},
                              usage=lambda tenant: USAGE.get(tenant.slug, {'days': 30, 'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'by_model': []}),
                              metrics=lambda tenant, state, **kw: boards[tenant.slug],
                              review=lambda tenant, state, **kw: reviews[tenant.slug],
                              last_change=lambda tenant: changes.get(tenant.slug))


USAGE = {
    'sano': {'days': 30, 'calls': 400, 'input_tokens': 600_000, 'output_tokens': 20_000,
             'by_model': [{'provider': 'openai', 'model': 'modelo-demo', 'calls': 400, 'input_tokens': 600_000, 'output_tokens': 20_000}]},
    'urgente': {'days': 30, 'calls': 10, 'input_tokens': 9_000, 'output_tokens': 300,
                'by_model': [{'provider': 'openai', 'model': 'modelo-demo', 'calls': 8, 'input_tokens': 9_000, 'output_tokens': 300},
                             {'provider': 'reserva', 'model': 'modelo-sin-precio', 'calls': 2, 'input_tokens': 0, 'output_tokens': 0}]},
}


def test_the_ones_that_need_attention_come_first_with_what_to_look_at():
    sano, urgente, flojo, privado = _tenant('sano', 'Organismo Sano'), _tenant('urgente', 'Organismo Urgente'), _tenant('flojo', 'Organismo Flojo'), _tenant('privado', 'Organismo Privado')
    recent = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
    data = _fleet([(sano, _state()), (urgente, _state()), (flojo, _state()), (privado, _state('private'))],
                  {'sano': _board(), 'urgente': _board(120, 5, 0.7), 'flojo': _board(0, 0, None), 'privado': _board(0, 0, None)},
                  {'sano': _review(), 'urgente': _review(findings=2, expired=3, soon=1), 'flojo': _review(), 'privado': _review()},
                  {'sano': recent, 'urgente': recent, 'flojo': recent - timedelta(days=400), 'privado': recent})
    assert [item['slug'] for item in data['items']] == ['urgente', 'flojo', 'privado', 'sano']
    urgent = data['items'][0]
    assert urgent['level'] == 'high' and urgent['activity'] == 120 and urgent['unanswered'] == 5 and urgent['resolution'] == 70
    assert [alert['text'] for alert in urgent['alerts']] == [
        '3 enlaces dejaron de mostrarse porque pasó su fecha de revisión.', '5 preguntas sin respuesta esta semana.',
        '2 datos que no coinciden entre temas.', '1 enlace deja de mostrarse en menos de 30 días.']
    assert [alert['text'] for alert in data['items'][1]['alerts']] == ['Sin consultas en los últimos 7 días.', 'El contenido no cambia hace más de seis meses.']
    assert data['items'][2]['alerts'] == [{'level': 'medium', 'text': 'El contenido está cargado pero no está publicado.'}]
    healthy = data['items'][3]
    assert healthy['level'] == 'ok' and healthy['alerts'] == [] and healthy['changed'] == '20 de diciembre de 2026' and healthy['topics'] == 4
    assert data['with_alerts'] == 3 and data['generated'] == '29 de diciembre de 2026' and data['ui']['title'] == 'Salud de los asistentes'
    # 600.000 input tokens at USD 2 per million plus 20.000 output at USD 8: 1,20 + 0,16.
    assert healthy['ai'] == {'days': 30, 'calls': 400, 'input_tokens': 600_000, 'output_tokens': 20_000, 'models': ['openai · modelo-demo'], 'cost_usd': 1.36}
    # One model without a configured price: the tokens are shown, a cost is not invented.
    assert urgent['ai']['cost_usd'] is None and urgent['ai']['calls'] == 10
    assert data['items'][1]['ai'] == {'days': 30, 'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'models': [], 'cost_usd': None}


def test_the_price_of_a_provider_wins_over_the_bare_model_and_small_costs_are_not_rounded_away():
    used = {'days': 30, 'calls': 1, 'input_tokens': 6173, 'output_tokens': 331,
            'by_model': [{'provider': 'reserva', 'model': 'modelo-demo', 'calls': 1, 'input_tokens': 6173, 'output_tokens': 331}]}
    assert fleet_health._ai(used, {'modelo-demo': (2.0, 8.0), 'reserva:modelo-demo': (0.15, 0.6)})['cost_usd'] == 0.0011
    assert fleet_health._ai(used, {'otro:modelo-demo': (0.15, 0.6)})['cost_usd'] is None


def test_prices_come_from_the_operators_configuration_and_bad_ones_are_ignored(monkeypatch):
    monkeypatch.setenv('LLM_PRICES_USD_PER_MTOK', '{"modelo-demo": [2, 8], "roto": ["x", 1], "negativo": [-1, 2], "corto": [1]}')
    assert fleet_health._prices() == {'modelo-demo': (2.0, 8.0)}
    monkeypatch.setenv('LLM_PRICES_USD_PER_MTOK', 'no es json')
    assert fleet_health._prices() == {}
    monkeypatch.delenv('LLM_PRICES_USD_PER_MTOK')
    assert fleet_health._prices() == {}


def test_one_unreadable_assistant_never_hides_the_others_and_inactive_ones_go_last():
    bien, roto, baja = _tenant('bien', 'Bien'), _tenant('roto', 'Roto'), _tenant('baja', 'Dada de baja', active=False)
    data = _fleet([(baja, _state()), (roto, {'bundle': None}), (bien, _state()), (None, _state())],
                  {'bien': _board(), 'baja': _board(0, 0, None)}, {'bien': _review(), 'baja': _review(expired=2)}, {})
    assert [item['slug'] for item in data['items']] == ['roto', 'bien', 'baja']
    assert data['items'][0]['alerts'] == [{'level': 'high', 'text': 'No se pudo leer el contenido de este asistente.'}]
    assert data['items'][1]['changed'] is None
    # An organization that was switched off raises no alerts.
    assert data['items'][2]['alerts'] == [] and data['items'][2]['active'] is False and data['with_alerts'] == 1


def test_nothing_loaded_is_an_empty_list():
    assert _fleet([], {}, {}, {})['items'] == []
