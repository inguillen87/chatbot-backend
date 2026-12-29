"""The list of things to bring, taken word for word from the answer. Every text here is invented."""
from services.institutional_assistant_content import materialize_node, node_checklist


def _node(text, title='Pensión para menores'):
    return {'id': 'n', 'title': title, 'text': text, 'actions': [], 'sources': [], 'links': []}


def test_requirements_become_a_list_to_tick_off():
    text = ('Requisitos de la hoja (edición 2025). Confirmalos para el trámite actual:\n\n'
            '1. Solicitud escrita de padre, madre o tutor.\n2. Copias de DNI certificadas.\n3. Partida de nacimiento.\n4. CUIL de ambos padres.\n\n'
            'Confirmá con la oficina antes de ir.')
    assert node_checklist(_node(text)) == ['Solicitud escrita de padre, madre o tutor.', 'Copias de DNI certificadas.', 'Partida de nacimiento.', 'CUIL de ambos padres.']
    assert materialize_node(_node(text))['checklist'][0] == 'Solicitud escrita de padre, madre o tutor.'


def test_bullets_and_continuation_lines_count_too():
    text = 'Para iniciar el trámite tenés que presentar:\n• Formulario completo,\n  firmado en todas las hojas.\n• DNI.\n• Certificado de domicilio.'
    assert node_checklist(_node(text, 'Inicio del trámite')) == ['Formulario completo, firmado en todas las hojas.', 'DNI.', 'Certificado de domicilio.']


def test_offices_contacts_rights_and_short_lists_are_not_a_checklist():
    offices = 'La documentación se presenta en:\n• Ushuaia: Mitre 123. Teléfono: 2901-441100.\n• Río Grande: Roca 456.\n• Tolhuin: Campos 246.'
    assert node_checklist(_node(offices, 'Dónde se presenta')) is None
    card = '• Dirección: Mitre 123.\n• Teléfono: 2901-441100.\n• Correo: mesa@ejemplo.gob.ar.\n• Horario: de 8 a 16 h.'
    assert node_checklist(_node(card, 'Oficina en Ushuaia')) is None
    rights = 'La ley reconoce estos derechos:\n• Salud: rehabilitación integral.\n• Educación: escuela común con apoyos.\n• Trabajo: cupo del 4 %.'
    assert node_checklist(_node(rights, 'Derechos')) is None
    assert node_checklist(_node('Llevá:\n• DNI.\n• Certificado.', 'Qué llevar')) is None
    assert 'checklist' not in materialize_node(_node(rights, 'Derechos'))


def test_the_second_list_is_used_when_the_first_is_not_about_documents():
    text = ('Se atiende en:\n• Ushuaia: Mitre 123.\n• Río Grande: Roca 456.\n• Tolhuin: Campos 246.\n\n'
            'Documentación necesaria:\n• DNI.\n• Certificado médico.\n• Planilla firmada.')
    assert node_checklist(_node(text, 'Certificado')) == ['DNI.', 'Certificado médico.', 'Planilla firmada.']
