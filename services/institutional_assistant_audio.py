"""On-demand reading of published knowledge, bounded before any provider call."""
from collections import OrderedDict
from copy import deepcopy
import hashlib
import hmac
import os
import re
import threading

from flask import current_app
from flask_limiter.util import get_remote_address
from limits import parse
from limits.storage import MemoryStorage

from extensions import limiter
from services.institutional_assistant_content import ContentError


MAX_AUDIO_COMMAND_BYTES = 2048
MAX_AUDIO_TEXT_CHARS = 4000
MAX_AUDIO_BYTES = 4 * 1024 * 1024
AUDIO_TIMEOUT_SECONDS = 20.0
AUDIO_READING = {
    'contract_version': 'chatboc.institutional_audio.v1',
    'listen': 'Escuchar', 'pause': 'Pausar', 'resume': 'Continuar audio',
    'stop': 'Detener', 'loading': 'Preparando audio…',
    'error': 'No se pudo reproducir el audio. La información sigue disponible en texto.',
    'disclosure': 'Voz generada por IA. Se lee la información publicada de esta respuesta.',
    # Optional control: older clients ignore it and keep reading at 1×.
    'speed': 'Velocidad de lectura',
}
_NODE_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}')
_REVISION = re.compile(r'[a-f0-9]{64}')


def _shared_rate_storage_ready():
    """Vercel/production must never silently fall back to per-process budgets."""
    production = bool(os.getenv('VERCEL') or os.getenv('VERCEL_ENV')
        or str(current_app.config.get('ENV') or '').lower() in ('prod', 'production'))
    if not production:
        return True
    try:
        # The active strategy also identifies an in-memory outage fallback.
        return not isinstance(limiter.limiter.storage, MemoryStorage)
    except Exception:
        return False


def audio_reading_capability():
    if not os.getenv('OPENAI_API_KEY', '').strip() or not _shared_rate_storage_ready():
        return None
    return deepcopy(AUDIO_READING)


# Frequent answers ("¿cómo saco el CUD?", the menu) are read again and again.
# The key is the exact spoken text plus the voice settings, so a change in
# the published words always makes a new audio. Per server instance; the CDN
# keeps WhatsApp links too.
_AUDIO_CACHE = OrderedDict()
_AUDIO_CACHE_MAX_BYTES = 24 * 1024 * 1024
_AUDIO_CACHE_LOCK = threading.Lock()


def _audio_cache_key(text):
    settings = '|'.join((os.getenv('OPENAI_TTS_MODEL', ''), os.getenv('OPENAI_TTS_VOICE', ''),
                         os.getenv('OPENAI_TTS_INSTRUCTIONS', '')))
    return hashlib.sha256((settings + '\n' + text).encode()).hexdigest()


def _cached_audio(text):
    key = _audio_cache_key(text)
    with _AUDIO_CACHE_LOCK:
        audio = _AUDIO_CACHE.get(key)
        if audio is not None:
            _AUDIO_CACHE.move_to_end(key)
        return audio


def _remember_audio(text, audio):
    if not isinstance(audio, (bytes, bytearray)) or not audio or len(audio) > MAX_AUDIO_BYTES:
        return
    key = _audio_cache_key(text)
    with _AUDIO_CACHE_LOCK:
        _AUDIO_CACHE[key] = bytes(audio)
        _AUDIO_CACHE.move_to_end(key)
        while sum(len(value) for value in _AUDIO_CACHE.values()) > _AUDIO_CACHE_MAX_BYTES:
            _AUDIO_CACHE.popitem(last=False)


def _validate_audio_command(command):
    if not isinstance(command, dict) or set(command) != {'revision', 'node_ids'}:
        raise ContentError('knowledge_command_invalid', 400)
    revision, ids = command['revision'], command['node_ids']
    if (not isinstance(revision, str) or not _REVISION.fullmatch(revision)
        or not isinstance(ids, list) or not 1 <= len(ids) <= 3
        or any(not isinstance(node, str) or not _NODE_ID.fullmatch(node) for node in ids)
        or len(set(ids)) != len(ids)):
        raise ContentError('knowledge_command_invalid', 400)
    return revision, ids


def _consume_audio_budget(tenant_id):
    if not _shared_rate_storage_ready():
        raise ContentError('knowledge_audio_rate_limit_unavailable', 503)
    # The existing shared limiter supplies atomic cross-worker counters. Limits
    # include tenant and installation budgets, so rotating IPs cannot remove
    # the aggregate ceiling. Invalid/private/stale requests never consume TTS.
    budgets = (
        ('6 per minute', 'ip-minute', get_remote_address()),
        ('30 per hour', 'ip-hour', get_remote_address()),
        ('60 per hour', 'tenant-hour', str(tenant_id)),
        ('180 per hour', 'installation-hour', 'all'),
    )
    for limit, scope, key in budgets:
        try:
            strategy = limiter.limiter
            allowed = strategy.hit(parse(limit), 'institutional-audio-v1', scope, key)
        except Exception as error:
            # No exception body, key, text or URL enters the response or log.
            current_app.logger.warning('Institutional audio capacity unavailable')
            raise ContentError('knowledge_audio_rate_limit_unavailable', 503) from error
        if not allowed:
            raise ContentError('knowledge_audio_rate_limited', 429)


_WHATSAPP_AUDIO_LINK = ('https://api.chatboc.ar/api/public/tenants/{slug}/institutional-assistant/audio/'
                        'whatsapp/{revision}/{nodes}.mp3?sig={sig}')
_DEVELOPMENT_SECRET = 'una-llave-secreta-muy-segura-para-desarrollo-local'


def _audio_link_key():
    secret = str(current_app.config.get('SECRET_KEY') or '')
    if len(secret) < 16 or secret == _DEVELOPMENT_SECRET:
        raise ContentError('knowledge_audio_unavailable', 503)
    return hmac.new(secret.encode(), b'institutional-audio-link-v1', hashlib.sha256).digest()


def _audio_link_signature(slug, revision, node_ids):
    message = '|'.join(('whatsapp', slug, revision, ','.join(node_ids))).encode()
    return hmac.new(_audio_link_key(), message, hashlib.sha256).hexdigest()


def signed_whatsapp_audio_link(slug, revision, node_ids):
    """A link only Chatboc can make, for the spoken version of published nodes.

    WhatsApp downloads audio by link; the signature keeps that public route
    from becoming a free speech service. It reads the same published nodes
    and spends the same budget as the web reading."""
    _validate_audio_command({'revision': revision, 'node_ids': list(node_ids)})
    return _WHATSAPP_AUDIO_LINK.format(slug=slug, revision=revision, nodes=','.join(node_ids),
                                       sig=_audio_link_signature(slug, revision, list(node_ids)))


def verify_whatsapp_audio_link(slug, revision, node_ids, signature):
    if not isinstance(signature, str) or not re.fullmatch(r'[0-9a-f]{64}', signature):
        return False
    _validate_audio_command({'revision': revision, 'node_ids': list(node_ids)})
    return hmac.compare_digest(signature, _audio_link_signature(slug, revision, list(node_ids)))


def synthesize_public_nodes(tenant, command, channel='web'):
    from services.spoken_lexicon import spoken_text
    from models import db
    from services.institutional_assistant import read_state

    revision, ids = _validate_audio_command(command)
    state = read_state(tenant, public=True)
    if state['revision'] != revision:
        raise ContentError('knowledge_revision_conflict', 412)
    nodes = state['bundle']['nodes']
    if any(node_id not in nodes for node_id in ids):
        raise ContentError('knowledge_node_not_found', 400)
    # Read only the canonical public answer and its menu. Never send source
    # excerpts, private originals, provenance links, questions or caller text.
    lines = []
    for node_id in ids:
        node = nodes[node_id]
        lines.extend((node['title'], node['text']))
        if node['actions'] and channel == 'whatsapp':
            # In WhatsApp the number is how people answer.
            lines.append('Para seguir, respondé con el número de la opción:')
            lines.extend(f"{choice['code']}: {choice['label']}." for choice in node['actions'])
        elif node['actions']:
            # Say where the options are, without numbers: on the page they are
            # buttons, and pressing a number key does nothing (accessibility review).
            lines.append('Debajo de esta respuesta hay botones con estas opciones:')
            lines.extend(f"{choice['label']}." for choice in node['actions'])
    text = spoken_text('\n\n'.join(lines))
    if len(text) > MAX_AUDIO_TEXT_CHARS:
        raise ContentError('knowledge_audio_text_too_large', 413)
    cached = _cached_audio(text)
    if cached is not None:
        # Same words, same voice: no new synthesis and no budget spent.
        return cached, revision
    if not os.getenv('OPENAI_API_KEY', '').strip():
        raise ContentError('knowledge_audio_unavailable', 503)
    _consume_audio_budget(tenant.id)
    from services.openai_tts_bridge import synthesize_mp3_bytes
    audio = synthesize_mp3_bytes(text, max_bytes=MAX_AUDIO_BYTES,
        timeout_seconds=AUDIO_TIMEOUT_SECONDS)
    # Retiring/replacing the version or disabling the tenant while the remote
    # provider runs prevents release of all bytes, including a partial stream.
    db.session.expire_all()
    latest = read_state(tenant, public=True)
    if latest['revision'] != revision:
        raise ContentError('knowledge_revision_conflict', 412)
    _remember_audio(text, audio)
    return audio, revision
