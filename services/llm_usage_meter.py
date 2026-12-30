"""What a language-model call consumed, noted where the call is made and read by whoever asked for it.

Counts only: the provider, the model and the tokens. Never a prompt, an answer or anything about
the person. Noting performs no I/O and never raises, so a call can never fail because of its meter.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_bucket = ContextVar('llm_usage_bucket', default=None)
MAX_NOTES = 20


@contextmanager
def measure_llm_usage():
    """Collect, in memory only, the usage of the model calls made inside this block."""
    notes = []
    token = _bucket.set(notes)
    try:
        yield notes
    finally:
        _bucket.reset(token)


def _count(value):
    return value if type(value) is int and 0 <= value < 10_000_000 else None


def note_llm_usage(provider, model, usage=None):
    """Remember one completed call for the enclosing measurer. `usage` is the provider's own count, when it gave one."""
    notes = _bucket.get()
    if notes is None or len(notes) >= MAX_NOTES:
        return
    try:
        usage = usage if isinstance(usage, dict) else {}
        notes.append({'provider': str(provider or '')[:20], 'model': str(model or '')[:60],
                      'input_tokens': _count(usage.get('input_tokens', usage.get('prompt_tokens'))),
                      'output_tokens': _count(usage.get('output_tokens', usage.get('completion_tokens')))})
    except Exception:  # pragma: no cover - defensive, see docstring
        pass


def summarize(notes):
    """One compact record of the calls behind a single answer, or None when no model was called."""
    if not notes:
        return None
    last = notes[-1]
    known_in = [note['input_tokens'] for note in notes if note['input_tokens'] is not None]
    known_out = [note['output_tokens'] for note in notes if note['output_tokens'] is not None]
    return {'calls': len(notes), 'provider': last['provider'], 'model': last['model'],
            'input_tokens': sum(known_in) if known_in else None, 'output_tokens': sum(known_out) if known_out else None}
