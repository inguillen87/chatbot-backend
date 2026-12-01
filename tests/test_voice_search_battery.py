"""Lab: voice-style questions must find the right published topic (offline, free)."""
import json
from pathlib import Path

import pytest

import services.institutional_assistant_content as content
from services import browser_realtime as voice

FIXTURE = Path(__file__).parent / 'fixtures' / 'voice_search_public_topics.json'
CASES = [
    ('perdí el dni dónde lo saco', 'rc-dni'), ('me robaron el documento', 'rc-dni'),
    ('mi nena cumple 14 tiene que renovar el documento', 'rc-dni'), ('se me rompió el dni qué hago', 'rc-dni'),
    ('cómo pido una partida de nacimiento', 'rc-actas'), ('necesito el acta de matrimonio y vivo en córdoba', 'rc-actas'),
    ('necesito copia del acta de defunción de mi papá', 'rc-actas'),
    ('dónde queda el registro civil en río grande', 'rc-oficinas'), ('quiero inscribir a mi bebé recién nacido', 'rc-oficinas'),
    ('registro civil en el shopping', 'rc-oficinas'), ('quiero adoptar un niño', 'bcj-sedes'),
    ('dónde se hacen las sociedades y asociaciones', 'bcj-sedes'),
    ('tengo un problema con mi vecino quiero una mediación', 'mediacion'),
    ('me quiero separar y no nos ponemos de acuerdo', 'mediacion'), ('necesito un abogado gratis', 'defensoria'),
    ('defensor oficial en río grande', 'defensoria'), ('cómo pago una tasa de rentas', 'aref'),
    ('ingresos brutos vencimientos', 'aref'), ('quiero consultar un expediente de rentas', 'aref'),
    ('guardia de la obra social en río grande', 'osef'), ('verificar si estoy afiliado a la obra social', 'osef'),
    ('me vendieron algo fallado quiero reclamar', 'consumidor'),
    ('la empresa de internet no me responde quiero hacer una denuncia', 'consumidor'),
    ('urgencia en tolhuin hospital', 'salud-caps'), ('hay psicólogo en el centro de salud', 'salud-caps'),
]


@pytest.fixture(scope='module')
def state():
    raw = json.loads(FIXTURE.read_text(encoding='utf-8'))
    return {'revision': 'lab', 'bundle': {'nodes': raw['nodes']}}


@pytest.mark.parametrize('question,node_id', CASES)
def test_voice_question_finds_the_topic_first(state, question, node_id, monkeypatch):
    monkeypatch.setattr(content, 'materialize_node', lambda node, public=True: node)
    expected = state['bundle']['nodes'][node_id]['title']
    found = voice.search_published_knowledge(state, question)
    assert found and found[0]['titulo'] == expected, [f['titulo'] for f in found]
