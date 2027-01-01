"""Descriptive labels for existing tenant types, independent of access policy."""
from utils.roles import normalize_tenant_type


CONTRACT = 'organization.type_label.v1'
LABELS = {'municipio': 'Gobierno', 'colegio': 'Educación', 'pyme': 'Empresa'}
SCHOOL_VERTICALS = {'educacion', 'educación', 'education', 'colegios', 'schools'}


def organization_type_descriptor(value, vertical=None):
    """Unknown types remain unknown; this descriptor never grants access.

    An organization of the communities line is presented as its own type even
    though it shares the claims engine of government organizations. The same goes
    for a school, which runs on the business engine or, when public, on the other.
    """
    line = str(vertical or '').strip().lower()
    if line in SCHOOL_VERTICALS:
        return {'organization_type_label_contract': CONTRACT, 'organization_type_label': 'Educación',
                'organization_line': 'educacion'}
    if line == 'comunidades':
        return {'organization_type_label_contract': CONTRACT, 'organization_type_label': 'Comunidades',
                'organization_line': 'comunidades'}
    kind = normalize_tenant_type(value, default='')
    return {'organization_type_label_contract': CONTRACT,
            'organization_type_label': LABELS.get(kind)}
