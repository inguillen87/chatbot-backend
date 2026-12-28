"""A correction asked by the organization says where it comes from and takes back what no longer applies."""
import hashlib
import unittest
from copy import deepcopy

from services.institutional_assistant_content import ContentError, materialize_node, normalize_bundle, overview, revise_bundle
from tests.test_institutional_assistant_content import sample

NOTE = 'Indicaciones del equipo: el registro es provincial y el trámite es presencial.'


def pack():
    data = sample()
    data['sources']['old'] = {'id': 'old', 'title': 'Página de otro organismo', 'sha256': 'b' * 64, 'page_count': 1}
    data['node_evidence']['requirements'].append({'source_id': 'old', 'page': 1, 'quote': 'El registro es nacional.'})
    data['reference_links'] = {'tenant': data['tenant'], 'entries': [
        {'id': 'other-site', 'label': 'Sitio de otro organismo', 'url': 'https://example.org/registro', 'status': 'verified_reference',
         'review_after': '2099-01-01T00:00:00Z', 'node_ids': ['requirements']},
        {'id': 'own-site', 'label': 'Sitio propio', 'url': 'https://example.org/propio', 'status': 'verified_reference',
         'review_after': '2099-01-01T00:00:00Z', 'node_ids': ['requirements', 'start']}]}
    return normalize_bundle(data, 701, 'qa-knowledge')


def note(**extra):
    raw = NOTE.encode()
    return {'title': 'Indicaciones del equipo (24/12)', 'sha256': hashlib.sha256(raw).hexdigest(), 'page_count': 1, 'byte_size': len(raw),
            'format': 'text', 'document_visibility': 'private', 'source_authority': 'user_supplied_note', 'review_status': 'reviewed',
            'current_validity': 'not_verified', 'provenance': 'Correo del equipo, recibido el 24/12.', **extra}


class RevisionWithSourcesTests(unittest.TestCase):
    def test_a_correction_cites_the_organizations_note_and_withdraws_the_other_registry(self):
        bundle = pack()
        before = deepcopy(bundle)
        revised, changed = revise_bundle(bundle, {'version': '1.1', 'sources': {'team-note': note()}, 'drop_sources': ['old'],
            'nodes': {'requirements': {'text': 'El registro es provincial. El trámite es presencial.',
                'cite': [{'source_id': 'team-note', 'page': 1, 'quote': 'el registro es provincial y el trámite es presencial'}],
                'uncite': ['old'], 'unlink': ['other-site']}}})
        self.assertEqual(bundle, before)                                   # the stored pack is never edited in place
        self.assertEqual(changed, ['requirements'])
        node = revised['nodes']['requirements']
        self.assertEqual([s['id'] for s in node['sources']], ['a', 'team-note'])
        self.assertEqual(node['sources'][1]['excerpts'], [{'page': 1, 'text': 'el registro es provincial y el trámite es presencial'}])
        self.assertEqual([l['id'] for l in node['links']], ['own-site'])
        self.assertEqual(sorted(revised['sources']), ['a', 'team-note'])
        self.assertEqual(revised['nodes']['start'], before['nodes']['start'])   # every other topic stays as it was
        # What people see: the note by its title, never its private document; the withdrawn registry nowhere.
        public = materialize_node(node, public=True)
        self.assertEqual([s['title'] for s in public['sources']], ['Documento de prueba', 'Indicaciones del equipo (24/12)'])
        self.assertNotIn('otro organismo', str(public) + str(overview(revised, public=True)))
        self.assertEqual(public['sources'][1]['delivery']['publicly_accessible'], False)

    def test_an_answer_always_keeps_a_source_and_a_source_leaves_only_when_nobody_cites_it(self):
        bundle = pack()
        refused = (
            ({'nodes': {'start': {'uncite': ['a']}}}, 'knowledge_node_without_source'),
            ({'nodes': {'requirements': {'uncite': ['nope']}}}, 'knowledge_source_unknown'),
            ({'nodes': {'requirements': {'unlink': ['nope']}}}, 'knowledge_link_unknown'),
            ({'nodes': {'requirements': {'cite': [{'source_id': 'nope', 'page': 1}]}}}, 'knowledge_source_unknown'),
            ({'nodes': {'requirements': {'cite': [{'source_id': 'a', 'page': 9}]}}}, 'knowledge_bundle_invalid'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'drop_sources': ['old']}, 'knowledge_source_in_use'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'drop_sources': ['nope']}, 'knowledge_source_unknown'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'sources': {'a': note()}}, 'knowledge_source_exists'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'sources': {'n': note(sha256='xyz')}}, 'knowledge_bundle_invalid'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'sources': {'n': note(source_authority='oficial')}}, 'knowledge_source_metadata_invalid'),
            ({'nodes': {'requirements': {'text': 'Otro.', 'links': []}}}, 'knowledge_bundle_invalid'),
            ({'nodes': {'requirements': {'text': 'Otro.'}}, 'reference_links': {}}, 'knowledge_bundle_invalid'),
        )
        for changes, code in refused:
            with self.assertRaises(ContentError, msg=changes) as caught:
                revise_bundle(bundle, changes)
            self.assertEqual(caught.exception.code, code, changes)
        # A wording-only correction still leaves sources, evidence and links exactly as they were.
        revised, _ = revise_bundle(bundle, {'nodes': {'requirements': {'text': 'Otro.'}}})
        self.assertEqual(revised['sources'], bundle['sources'])
        self.assertEqual(revised['nodes']['requirements']['sources'], bundle['nodes']['requirements']['sources'])
        self.assertEqual(revised['nodes']['requirements']['links'], bundle['nodes']['requirements']['links'])


if __name__ == '__main__':
    unittest.main()
