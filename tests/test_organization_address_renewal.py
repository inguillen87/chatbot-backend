"""An active address is renewed only by proving again what activation proved. Synthetic hosts."""
import unittest

from tests import test_organization_addresses as base
from services import organization_addresses as addresses
from services import organization_address_renewal as renewal

DAY = 86400


class RenewalTests(unittest.TestCase):
    setUpClass = classmethod(base.AddressLifecycleTests.setUpClass.__func__)
    tearDownClass = classmethod(base.AddressLifecycleTests.tearDownClass.__func__)
    for _name in ('setUp', 'tearDown', 'tenant', 'login', 'descriptor', 'save', 'ready_custom', 'plan', 'activate', 'resolve'):
        locals()[_name] = getattr(base.AddressLifecycleTests, _name)
    del _name

    def activate_custom(self):
        self.ready_custom()
        plan = self.plan('custom')
        from services.organization_address_vercel import AddressObservation, plan_digest
        self.activate('custom', observation=AddressObservation(plan_digest(plan), plan.host, plan.kind,
            plan.project_id, self.now, plan.valid_until))

    def served(self, host, tenant_id=None):
        return {'host': host, 'tenant': {'id': tenant_id or self.tenant_id, 'slug': 'acceptance-a'}}

    def run_at(self, moment, txt=None, https=None):
        challenge = addresses.slots(self.tenant())['custom'][0]
        proof = ['chatboc-domain-verification=' + challenge['challenge']] if challenge and challenge['challenge'] else []
        return renewal.run_renewal(self.db.session, self.Tenant, self.Audit, config=self.app.config,
            clock=lambda: moment, txt_reader=txt or (lambda _h: proof), https_reader=https or self.served)

    def test_a_custom_domain_stays_published_week_after_week(self):
        self.activate_custom()
        start = self.now
        self.assertEqual(self.run_at(start + 3600), [])          # freshly proven: nothing to do
        for day in range(1, 30):
            report = self.run_at(start + day * DAY)
            self.assertEqual([r['state'] for r in report], ['renewed'], (day, report))
            self.now = start + day * DAY + 60
            self.assertEqual(self.resolve('civic.gob.ar')['host'], 'civic.gob.ar')
        audit = self.Audit.query.order_by(self.Audit.id.desc()).first()
        self.assertEqual((audit.event_type, audit.actor_user_id), ('organization.address.renew', None))
        # The stored record is still valid and can still be revoked.
        self.save('custom', 'revoke')
        self.assertIsNone(self.resolve('civic.gob.ar'))

    def test_without_proof_nothing_changes_and_the_term_ends(self):
        self.activate_custom()
        before, start = self.descriptor()['revision'], self.now
        cases = (
            (dict(txt=lambda _h: []), 'txt_missing'),
            (dict(https=lambda h: self.served(h, 999999)), 'https_other_identity'),
            (dict(https=lambda _h: []), 'https_other_identity'),
        )
        for readers, reason in cases:
            report = self.run_at(start + 2 * DAY, **readers)
            self.assertEqual((report[0]['state'], report[0]['reason']), ('not_renewed', reason))
            self.assertEqual(self.descriptor()['revision'], before)
        self.now = start + 8 * DAY
        self.assertIsNone(self.resolve('civic.gob.ar'))
        self.assertEqual(self.run_at(self.now), [])              # an expired address is never revived

    def test_a_revocation_during_the_checks_wins(self):
        self.activate_custom()
        def revoke_meanwhile(host):
            self.save('custom', 'revoke')
            return self.served(host)
        report = self.run_at(self.now + 2 * DAY, https=revoke_meanwhile)
        self.assertEqual(report[0]['reason'], 'changed_meanwhile')
        self.assertEqual(self.descriptor()['custom']['status'], 'revoked')

    def test_a_platform_subdomain_needs_no_txt_and_only_renews_near_its_end(self):
        self.save()
        plan = self.plan()
        from services.organization_address_vercel import AddressObservation, plan_digest
        self.activate(observation=AddressObservation(plan_digest(plan), plan.host, plan.kind,
            plan.project_id, self.now, plan.valid_until))
        start = self.now
        self.assertEqual(self.run_at(start + 50 * DAY), [])
        self.assertEqual(self.run_at(start + 70 * DAY)[0]['state'], 'renewed')
        self.now = start + 150 * DAY
        self.assertEqual(self.resolve()['host'], 'northside.chatboc.ar')

    def test_links_sent_to_people_use_the_organizations_own_domain_while_it_is_active(self):
        from services.organization_domain_binding import tenant_public_base_url
        fallback = 'https://www.chatboc.ar/chat'
        self.assertEqual(tenant_public_base_url(self.tenant(), fallback, now=self.now), fallback)
        self.activate_custom()
        self.assertEqual(tenant_public_base_url(self.tenant(), fallback, now=self.now), 'https://civic.gob.ar')
        self.assertEqual(tenant_public_base_url(self.tenant(), fallback, now=self.now + 8 * DAY), fallback)
