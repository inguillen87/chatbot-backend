"""The meter of language-model calls: counts noted where a call is made, read by whoever asked for it."""
from services import institutional_assistant_metrics as metrics
from services.llm_usage_meter import measure_llm_usage, note_llm_usage, summarize


def test_nothing_is_noted_when_nobody_is_measuring_and_notes_never_raise():
    note_llm_usage('openai', 'modelo-demo', {'input_tokens': 10, 'output_tokens': 2})
    with measure_llm_usage() as notes:
        note_llm_usage('openai', 'modelo-demo', {'input_tokens': 1200, 'output_tokens': 40})
        note_llm_usage('reserva', None, {'prompt_tokens': 300, 'completion_tokens': 12})
        note_llm_usage('reserva', 'x' * 200, 'no es un conteo')
        note_llm_usage(None, None, {'input_tokens': -5, 'output_tokens': True})
    assert [(n['provider'], n['input_tokens'], n['output_tokens']) for n in notes] == [
        ('openai', 1200, 40), ('reserva', 300, 12), ('reserva', None, None), ('', None, None)]
    assert len(notes[2]['model']) == 60
    # Outside the block again: silent.
    note_llm_usage('openai', 'modelo-demo', {'input_tokens': 1})
    assert len(notes) == 4


def test_one_answer_is_summed_into_one_record():
    assert summarize([]) is None
    with measure_llm_usage() as notes:
        note_llm_usage('reserva', 'modelo-chico', None)
        note_llm_usage('openai', 'modelo-demo', {'input_tokens': 1200, 'output_tokens': 40})
    assert summarize(notes) == {'calls': 2, 'provider': 'openai', 'model': 'modelo-demo', 'input_tokens': 1200, 'output_tokens': 40}
    with measure_llm_usage() as blind:
        note_llm_usage('reserva', 'modelo-chico', None)
    assert summarize(blind) == {'calls': 1, 'provider': 'reserva', 'model': 'modelo-chico', 'input_tokens': None, 'output_tokens': None}


def test_measures_do_not_leak_between_nested_blocks_or_many_calls():
    with measure_llm_usage() as outer:
        note_llm_usage('openai', 'a', {'input_tokens': 1, 'output_tokens': 1})
        with measure_llm_usage() as inner:
            for _ in range(30):
                note_llm_usage('openai', 'b', {'input_tokens': 1, 'output_tokens': 1})
        note_llm_usage('openai', 'a', {'input_tokens': 1, 'output_tokens': 1})
    assert len(outer) == 2 and len(inner) == 20


def test_the_stored_record_is_rebuilt_field_by_field():
    good = {'calls': 2, 'provider': 'openai', 'model': 'modelo-demo', 'input_tokens': 1200, 'output_tokens': 40}
    with metrics.observe_question_outcomes() as seen:
        metrics.note_question_outcome('a' * 64, 'requisitos', 'answered', ['requisitos'], usage={**good, 'pregunta': 'texto que no debe guardarse'})
        metrics.note_question_outcome('a' * 64, 'requisitos', 'uncovered')
    stored = metrics._payload(seen[0])
    assert stored['llm'] == good and 'pregunta' not in str(stored)
    assert 'llm' not in metrics._payload(seen[1])
    for bad in ({'calls': 0}, {'calls': 99}, {'calls': '2'}, 'texto', None):
        assert metrics._llm(bad) is None
    assert metrics._llm({'calls': 1, 'provider': 'con espacios', 'model': '<b>', 'input_tokens': 'muchos', 'output_tokens': -1}) == {
        'calls': 1, 'provider': '', 'model': '', 'input_tokens': None, 'output_tokens': None}


def test_the_bridge_notes_what_the_provider_reports(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch
    from services.llm_bridge import llamar_llm_para_generacion_texto
    monkeypatch.delenv('LLM_ECONOMY_FIRST', raising=False)
    usage = SimpleNamespace(input_tokens=1500, output_tokens=30, total_tokens=1530)
    responses = SimpleNamespace(create=lambda **kwargs: SimpleNamespace(output_text='{"ok":true}', output=[], status='completed', incomplete_details=None, usage=usage))
    with patch('services.openai_bridge._get_openai_responses_client', return_value=SimpleNamespace(responses=responses)):
        with measure_llm_usage() as notes:
            assert llamar_llm_para_generacion_texto('Devolve JSON.', 'hola', json_output=True) == '{"ok":true}'
        # Unmeasured, the same call works exactly the same.
        assert llamar_llm_para_generacion_texto('Devolve JSON.', 'hola', json_output=True) == '{"ok":true}'
    assert len(notes) == 1 and notes[0]['provider'] == 'openai' and notes[0]['model']
    assert (notes[0]['input_tokens'], notes[0]['output_tokens']) == (1500, 30)
    # A provider that reports nothing still counts as one call.
    silent = SimpleNamespace(create=lambda **kwargs: SimpleNamespace(output_text='ok', output=[], status='completed', incomplete_details=None))
    with patch('services.openai_bridge._get_openai_responses_client', return_value=SimpleNamespace(responses=silent)):
        with measure_llm_usage() as blind:
            assert llamar_llm_para_generacion_texto('Hola.', 'hola') == 'ok'
    assert summarize(blind)['calls'] == 1 and summarize(blind)['input_tokens'] is None


def test_the_whatsapp_flow_measures_the_voice_note_and_saves_it_with_the_counts():
    """A guard on the wiring: transcription is measured where it happens and travels with the outcomes."""
    import inspect
    from services import audio_transcription_service, tdf_meta_sandbox
    assert 'note_llm_usage("openai", model, document.get("usage"))' in inspect.getsource(audio_transcription_service.transcribe_private_audio_bytes)
    flow = inspect.getsource(tdf_meta_sandbox)
    assert 'g.tdf_voice_usage = summarize(voice_calls)' in flow
    counted = inspect.getsource(tdf_meta_sandbox._counted_answer)
    assert 'outcomes.model_uses.append(("voice_note", voice))' in counted and counted.index('_on_live_number') < counted.index('voice_note')
