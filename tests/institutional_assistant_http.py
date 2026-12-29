"""Real application routes/models on a disposable database; no customer credentials."""
from tests.profile_acceptance_runtime import prepare_process
if __name__ == '__main__':
    prepare_process()
    import os
    # load_tests may import config before setUpClass; prepare its synthetic origin first.
    os.environ['CORS_ALLOWED_ORIGINS']='https://panel.example.invalid'
from copy import deepcopy
import tempfile
import unittest
from unittest.mock import patch
from tests.test_institutional_assistant_content import sample
from tests.institutional_assistant_routing_cases import ExistingResponderCases
from tests.institutional_assistant_metrics_cases import QuestionMetricsCases

class KnowledgeHTTPTests(ExistingResponderCases, QuestionMetricsCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.profile_acceptance_runtime import create_disposable_app
        cls.temp=tempfile.TemporaryDirectory(prefix='chatboc-knowledge-')
        import os
        os.environ['CORS_ALLOWED_ORIGINS']='https://panel.example.invalid'
        cls.app,cls.accounts,cls.password=create_disposable_app(cls.temp.name)
    @classmethod
    def tearDownClass(cls):
        from database import db
        with cls.app.app_context():db.session.remove();db.engine.dispose()
        cls.temp.cleanup()
    def setUp(self):
        from database import db
        from models import TenantConfig,AuditEvent,TenantProfile
        self.app.config['CUTOVER_WRITER_FENCE_ENABLED']=False
        with self.app.app_context():
            TenantConfig.query.filter_by(key='institutional_assistant').delete()
            AuditEvent.query.filter(AuditEvent.event_type.like('institutional_knowledge.%')).delete()
            for key in ('acceptance-a','acceptance-b'):
                tenant=db.session.get(TenantProfile,self.accounts[key]['tenant_id']);tenant.is_active=True
            db.session.commit()
    def login(self,key='acceptance-a'):
        client=self.app.test_client()
        response=client.post('/auth/login',json={'email':self.accounts[key]['email'],'password':self.password})
        self.assertEqual(response.status_code,200,response.get_json());return client
    def url(self,public=False):return '/api/'+('public' if public else 'admin')+'/tenants/acceptance-a/institutional-assistant'
    def get(self,client):
        response=client.get(self.url());self.assertEqual(response.status_code,200,response.get_json());return response.get_json()
    def put(self,client,operation,revision,bundle=None):
        data={'operation':operation,'expected_revision':revision}
        if bundle is not None:data['bundle']=bundle
        return client.put(self.url(),json=data,headers={'X-Chatboc-Knowledge':'1'})
    def seed(self,client):
        response=self.put(client,'import',None,sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a'))
        self.assertEqual(response.status_code,200,response.get_json());return response.get_json()
    def node_url(self,revision,node='requirements',public=False):
        return self.url(public)+'/nodes/'+node+'?revision='+revision
    def test_canonical_get_matches_menu_post_without_model_or_database_commit(self):
        from database import db
        from models import TenantConfig,AuditEvent
        client=self.login();state=self.seed(client)
        with self.app.app_context():
            before=deepcopy(TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one().json_value)
            audit_before=AuditEvent.query.count()
        with patch('services.institutional_assistant.select_nodes',side_effect=AssertionError('canonical GET must not call selection')),patch.object(db.session,'commit',side_effect=AssertionError('canonical GET must not commit')):
            response=client.get(self.node_url(state['revision']))
        self.assertEqual(response.status_code,200,response.get_json())
        payload=response.get_json()
        self.assertFalse(payload['selection_performed']);self.assertFalse(payload['business_writes_performed'])
        self.assertEqual(payload['text'],'Respuesta institucional de prueba.')
        self.assertEqual(payload['nodes'][0]['sources'][0]['pages'],[2])
        self.assertNotIn('PRIVATE',str(payload))
        self.assertEqual(response.headers['Cache-Control'],'private, no-store')
        old=client.post(self.url()+'/answer',json={'revision':state['revision'],'node_id':'requirements'})
        self.assertEqual(old.status_code,200,old.get_json());self.assertEqual(payload,old.get_json())
        with self.app.app_context():
            self.assertEqual(TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one().json_value,before)
            self.assertEqual(AuditEvent.query.count(),audit_before)
    def revise(self,client,revision,changes):
        return client.put(self.url(),json={'operation':'revise','expected_revision':revision,'changes':changes},headers={'X-Chatboc-Knowledge':'1'})
    def test_revise_corrects_wording_in_place_and_keeps_sources_and_visibility(self):
        from models import TenantConfig,AuditEvent
        client=self.login();state=self.seed(client)
        state=self.put(client,'publish',state['revision']).get_json()
        with self.app.app_context():
            before=deepcopy(TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one().json_value)
        # Refused, and nothing changes: an unknown topic, an option to nowhere, a topic left unreachable, no change, a stale revision.
        for changes in ({'nodes':{'nope':{'text':'x'}}},{'nodes':{'start':{'actions':[{'code':'1','label':'A','target':'nope'}]}}},
                        {'nodes':{'start':{'actions':[]}}},{'nodes':{'requirements':{'text':'Respuesta institucional de prueba.'}}},
                        {'nodes':{'requirements':{'sources':[]}}},{'nodes':{}}):
            self.assertEqual(self.revise(client,state['revision'],changes).status_code,422,changes)
        self.assertEqual(self.revise(client,'0'*64,{'nodes':{'requirements':{'text':'Otro texto.'}}}).status_code,412)
        self.assertEqual(client.put(self.url(),json={'operation':'publish','expected_revision':state['revision'],'changes':{}},headers={'X-Chatboc-Knowledge':'1'}).status_code,400)
        with self.app.app_context():
            self.assertEqual(TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one().json_value,before)
        done=self.revise(client,state['revision'],{'version':'acceptance-2','nodes':{'requirements':{'text':'La fecha de vencimiento está impresa en el certificado.',
            'actions':[{'code':'9','label':'Menú principal','target':'start'}]}}})
        self.assertEqual(done.status_code,200,done.get_json())
        revised=done.get_json()
        # Still public, with a new revision: the published assistant was never offline.
        self.assertEqual(revised['visibility'],'public');self.assertNotEqual(revised['revision'],state['revision'])
        self.assertEqual(revised['knowledge']['version'],'acceptance-2')
        public=client.get(self.node_url(revised['revision'],public=True)).get_json()
        self.assertEqual(public['text'],'La fecha de vencimiento está impresa en el certificado.')
        self.assertEqual(public['nodes'][0]['actions'][0]['label'],'Menú principal')
        with self.app.app_context():
            after=TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one().json_value
            # Sources and evidence are exactly the ones that were stored.
            self.assertEqual(after['bundle']['sources'],before['bundle']['sources'])
            self.assertEqual(after['bundle']['nodes']['requirements']['sources'],before['bundle']['nodes']['requirements']['sources'])
            self.assertEqual(after['bundle']['nodes']['start'],before['bundle']['nodes']['start'])
            self.assertEqual(after['generation'],before['generation']+1)
            event=AuditEvent.query.filter_by(event_type='institutional_knowledge.revise').one()
            self.assertEqual(event.details['revised_nodes'],['requirements']);self.assertEqual(event.details['version'],'acceptance-2')
    def test_each_answer_says_how_fresh_it_is_and_the_menu_carries_no_date(self):
        from datetime import datetime,timezone,timedelta
        client=self.login();state=self.seed(client)
        state=self.put(client,'publish',state['revision']).get_json()
        today=(datetime.now(timezone.utc)-timedelta(hours=3)).date().isoformat()
        loaded=client.get(self.node_url(state['revision'],public=True)).get_json()['nodes'][0]
        self.assertEqual((loaded['updated_at'],loaded['updated_by']),(today,'publication'))
        self.assertEqual(self.get(client)['ui']['updated'],'Actualizado el {date}')
        done=self.revise(client,state['revision'],{'version':'acceptance-2','nodes':{'requirements':{'text':'Texto corregido por el equipo.'}}}).get_json()
        for public in (True,False):
            node=client.get(self.node_url(done['revision'],public=public)).get_json()['nodes'][0]
            self.assertEqual((node['updated_at'],node['updated_by']),(today,'correction'))
        start=client.get(self.node_url(done['revision'],node='start',public=True)).get_json()['nodes'][0]
        self.assertNotIn('updated_at',start);self.assertNotIn('updated_at',self.get(client)['knowledge']['initial'])
        # A new load starts the count again: what was corrected before belongs to the version it replaced.
        again=self.put(client,'import',done['revision'],sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')).get_json()
        node=client.get(self.node_url(again['revision'])).get_json()['nodes'][0]
        self.assertEqual(node['updated_by'],'publication')
    def test_the_whatsapp_form_is_published_from_the_panel_once_and_only_on_a_confirmed_request(self):
        from database import db
        from models import ProviderSender,TenantProfile
        from services import institutional_flow_publish as flows
        from services.meta_flow_management import MetaFlowManagementError
        tenant_id=self.accounts['acceptance-a']['tenant_id']
        client=self.login();state=self.seed(client)
        base=self.url()+'/whatsapp-flow/'
        post=lambda body,confirmed=True:client.post(base+'publish',json=body,headers={'X-Chatboc-Knowledge':'1'} if confirmed else {})
        # Nothing to publish before the knowledge is public; nowhere to publish without a WhatsApp account.
        self.assertEqual(client.get(base+'status').get_json()['blocked'],'not_published')
        state=self.put(client,'publish',state['revision']).get_json()
        self.assertEqual(client.get(base+'status').get_json()['blocked'],'no_accounts')
        with self.app.app_context():
            db.session.add(ProviderSender(tenant_id=tenant_id,channel='whatsapp',phone_number='5492901000000',waba_id='123456789012345',phone_number_id='55555'))
            db.session.commit()
        try:
            listed=client.get(base+'status').get_json()
            account=listed['accounts'][0]
            self.assertEqual((account['tail'],account['state'],account['can_publish'],account['blocked']),('2345','none',False,'permission'))
            self.assertEqual(listed['form']['topics'],[t['title'] for t in client.get(self.url()+'/whatsapp-flow').get_json()['summary']['topics']])
            self.assertTrue(listed['form']['topics'])
            self.assertNotIn('123456789012345',str(listed))            # never the whole account number
            self.assertEqual(post({'account':account['ref']}).status_code,409)       # no permission from Meta yet
            self.app.config['META_GRAPH_ACCESS_TOKEN']='token-de-prueba'
            self.assertTrue(client.get(base+'status').get_json()['accounts'][0]['can_publish'])
            self.assertNotIn('token-de-prueba',str(client.get(base+'status').get_json()))
            # Refused without the confirmation, for an unknown account, for another organization and for a visitor.
            self.assertEqual(post({'account':account['ref']},confirmed=False).status_code,400)
            self.assertEqual(post({'account':'0'*16}).status_code,404)
            self.assertEqual(post({'account':account['ref'],'extra':1}).status_code,400)
            self.assertEqual(self.login('acceptance-b').get(base+'status').status_code,403)
            self.assertIn(self.app.test_client().post(base+'publish',json={'account':account['ref']}).status_code,(401,403))
            calls=[]
            def provision(self_,**kwargs):
                calls.append(kwargs);return {'verification':{'meta_flow_id':'900000000000001'},'created':True,'published_now':True}
            with patch('services.meta_flow_management.MetaFlowGraphClient.provision_and_publish',provision):
                done=post({'account':account['ref']})
                self.assertEqual(done.status_code,200,done.get_json());self.assertEqual(done.get_json(),{'published':True,'created':True,'published_now':True})
            self.assertEqual(len(calls),1)
            self.assertTrue(calls[0]['publish']);self.assertIsNone(calls[0]['meta_flow_id']);self.assertIsNone(calls[0]['endpoint_uri'])
            self.assertRegex(calls[0]['flow_name'],r'^consulta_[a-z0-9-]+_[0-9a-f]{8}$')
            now=client.get(base+'status').get_json()['accounts'][0]
            self.assertEqual((now['state'],now['can_publish']),('published',False))
            with self.app.app_context():
                tenant=db.session.get(TenantProfile,tenant_id)
                self.assertEqual(flows.published_flow_id(tenant,'123456789012345'),'900000000000001')
                self.assertEqual(flows.published_flow_id(tenant,'999'),'')           # a form belongs to one account
            # The topics change: the menu keeps the published form until a new one is really published.
            topic=client.get(self.url()+'/whatsapp-flow').get_json()['summary']['topics'][0]['id']
            owner='start' if topic!='start' else 'requirements'
            changed=self.revise(client,state['revision'],{'nodes':{owner:{'actions':[{'code':'7','label':'Tema renombrado','target':topic}]}}})
            self.assertEqual(changed.status_code,200,changed.get_json())
            self.assertEqual(client.get(base+'status').get_json()['accounts'][0]['state'],'outdated')
            def refuse(self_,**kwargs):
                raise MetaFlowManagementError('meta_flow_validation_failed','x',status_code=422,details={'meta_flow_id':'900000000000002','validation_errors':[{'message':'Título demasiado largo'}]})
            with patch('services.meta_flow_management.MetaFlowGraphClient.provision_and_publish',refuse):
                self.assertEqual(post({'account':account['ref']}).status_code,502)
            failed=client.get(base+'status').get_json()['accounts'][0]
            self.assertEqual((failed['state'],failed['problem']),('failed','Título demasiado largo'))
            with self.app.app_context():
                self.assertEqual(flows.published_flow_id(db.session.get(TenantProfile,tenant_id),'123456789012345'),'900000000000001')
            again=[]
            def retry(self_,**kwargs):
                again.append(kwargs);return {'verification':{'meta_flow_id':'900000000000002'},'created':False,'published_now':True}
            with patch('services.meta_flow_management.MetaFlowGraphClient.provision_and_publish',retry):
                self.assertEqual(post({'account':account['ref']}).status_code,200)
            self.assertEqual(again[0]['meta_flow_id'],'900000000000002')     # the half-made draft is continued, not duplicated
            with self.app.app_context():
                self.assertEqual(flows.published_flow_id(db.session.get(TenantProfile,tenant_id),'123456789012345'),'900000000000002')
        finally:
            self.app.config.pop('META_GRAPH_ACCESS_TOKEN',None)
            with self.app.app_context():
                ProviderSender.query.filter_by(tenant_id=tenant_id).delete()
                tenant=db.session.get(TenantProfile,tenant_id)
                config=dict(tenant.configuracion or {});config.pop('institutional_consult_flow',None);tenant.configuracion=config
                db.session.commit()
    def test_notices_by_whatsapp_count_who_asked_and_send_nothing(self):
        from database import db
        from models import ConsentLedger
        from services.institutional_announcements import check_notice,MAX_NOTICE
        tenant_id=self.accounts['acceptance-a']['tenant_id'];other=self.accounts['acceptance-b']['tenant_id']
        client=self.login();url=self.url()+'/announcements'
        try:
            self.assertEqual(client.get(url).get_json()['audience'],0)
            with self.app.app_context():
                choices=[(tenant_id,'5492901000001','opt_in'),(tenant_id,'5492901000002','opt_in'),(tenant_id,'5492901000002','opt_out'),
                         (tenant_id,'5492901000003','opt_out'),(tenant_id,'5492901000003','opt_in'),(other,'5492901000009','opt_in')]
                for owner,contact,status in choices:
                    db.session.add(ConsentLedger(tenant_id=owner,contact_key=contact,channel='whatsapp',status=status,source='tdf_whatsapp_assistant'));db.session.flush()
                db.session.commit()
            data=client.get(url).get_json()
            # The latest choice of each person counts: one stayed in, one left, one came back. Never another organization's people.
            self.assertEqual(data['audience'],2);self.assertNotIn('549290',str(data))
            self.assertEqual(data['sending'],{'available':False,'blocked':'template_not_approved'})
            self.assertEqual(data['template']['quick_reply'],'BAJA');self.assertIn('{{2}}',data['template']['body'])
            self.assertFalse(data['signup_offered'])
            self.assertEqual(self.login('acceptance-b').get(url).status_code,403)
            self.assertIn(self.app.test_client().get(url).status_code,(401,403))
            self.assertEqual(client.post(url,json={}).status_code,405)
        finally:
            with self.app.app_context():
                ConsentLedger.query.filter(ConsentLedger.tenant_id.in_((tenant_id,other))).delete(synchronize_session=False);db.session.commit()
        self.assertEqual(check_notice('El lunes la oficina atiende de 9 a 13.'),[])
        self.assertEqual(check_notice('x'*(MAX_NOTICE+1)+'\nOtra línea'+' '*5+'.'),['too_long','line_breaks','spaces'])
    def test_history_tells_the_team_what_changed_newest_first_without_an_email(self):
        client=self.login();state=self.seed(client)
        state=self.put(client,'publish',state['revision']).get_json()
        done=self.revise(client,state['revision'],{'version':'acceptance-2','nodes':{'requirements':{'text':'Texto corregido por el equipo.'}}}).get_json()
        response=client.get(self.url()+'/history')
        self.assertEqual(response.status_code,200,response.get_json())
        data=response.get_json();entries=data['entries']
        self.assertEqual([e['operation'] for e in entries],['revise','publish','import'])
        self.assertEqual(entries[0]['label'],'Se corrigieron respuestas');self.assertEqual(entries[0]['version'],'acceptance-2')
        self.assertEqual(entries[0]['topics'],[{'id':'requirements','title':'Requisitos'}]);self.assertEqual(entries[0]['topic_count'],1)
        # Only the change that produced the version in use is marked as current.
        self.assertEqual([e['current'] for e in entries],[True,False,False])
        self.assertEqual(done['revision'],self.get(client)['revision'])
        self.assertNotIn('@',str(data));self.assertNotIn('source_hashes',str(data));self.assertEqual(data['ui']['title'],'Historial de cambios')
        self.assertEqual(len(client.get(self.url()+'/history?limit=1').get_json()['entries']),1)
        self.assertEqual(client.get(self.url()+'/history?limit=999').status_code,400)
        # Another organization's admin and a visitor get nothing.
        self.assertEqual(self.login('acceptance-b').get(self.url()+'/history').status_code,403)
        self.assertIn(self.app.test_client().get(self.url()+'/history').status_code,(401,403))
        self.assertEqual(self.app.test_client().get(self.url(public=True)+'/history').status_code,404)
    def test_review_points_at_data_that_disagree_and_the_team_can_settle_it(self):
        client=self.login();state=self.seed(client)
        clean=client.get(self.url()+'/review');self.assertEqual(clean.status_code,200,clean.get_json())
        self.assertEqual(clean.get_json()['pending'],0);self.assertEqual(clean.get_json()['contract_version'],'chatboc.institutional_review.v1')
        self.assertEqual(clean.headers['Cache-Control'],'private, no-store')
        done=self.revise(client,state['revision'],{'nodes':{'start':{'text':'Mesa de entrada: 2901-555010.'},'requirements':{'text':'Mesa de entrada: 2964-555010.'}}})
        self.assertEqual(done.status_code,200,done.get_json())
        data=client.get(self.url()+'/review').get_json()
        self.assertEqual(data['pending'],1);self.assertEqual(data['revision'],done.get_json()['revision'])
        finding=data['findings'][0];self.assertEqual(finding['kind'],'phone_area')
        self.assertEqual({v['value'] for v in finding['values']},{'2901-555010','2964-555010'})
        self.assertEqual(data['ui']['kind_phone_area'],'El mismo número figura con dos características distintas')
        mark=lambda action,body,headers={'X-Chatboc-Knowledge':'1'}:client.post(self.url()+'/review/'+action,json=body,headers=headers)
        self.assertEqual(mark('accept',{'finding':finding['id']},{}).status_code,400)
        self.assertEqual(mark('accept',{'finding':'0'*24}).status_code,404)
        self.assertEqual(mark('accept',{'finding':'nope'}).status_code,400)
        self.assertEqual(mark('erase',{'finding':finding['id']}).status_code,400)
        accepted=mark('accept',{'finding':finding['id']});self.assertEqual(accepted.status_code,200,accepted.get_json())
        self.assertEqual(accepted.get_json()['pending'],0);self.assertEqual([f['id'] for f in accepted.get_json()['accepted']],[finding['id']])
        self.assertEqual(client.get(self.url()+'/review').get_json()['pending'],0)
        # Marking it right does not touch the answers.
        self.assertEqual(self.get(client)['revision'],done.get_json()['revision'])
        restored=mark('restore',{'finding':finding['id']});self.assertEqual(restored.get_json()['pending'],1)
        # Another organization's admin and a visitor get nothing.
        self.assertEqual(self.login('acceptance-b').get(self.url()+'/review').status_code,403)
        self.assertEqual(self.login('acceptance-b').post(self.url()+'/review/accept',json={'finding':finding['id']},headers={'X-Chatboc-Knowledge':'1'}).status_code,403)
        self.assertIn(self.app.test_client().get(self.url()+'/review').status_code,(401,403))
        self.assertEqual(self.app.test_client().get(self.url(public=True)+'/review').status_code,404)
    def test_monthly_report_counts_the_month_and_the_work_of_the_team_for_its_own_admins_only(self):
        client=self.login();state=self.seed(client)
        state=self.put(client,'publish',state['revision']).get_json()
        self.revise(client,state['revision'],{'nodes':{'requirements':{'text':'Texto corregido por el equipo.'}}})
        response=client.get(self.url()+'/report');self.assertEqual(response.status_code,200,response.get_json())
        data=response.get_json()
        self.assertEqual(data['contract_version'],'chatboc.institutional_report.v1');self.assertTrue(data['partial'])
        self.assertEqual(data['changes']['topics_corrected'],1);self.assertEqual(data['changes']['corrections'],1)
        self.assertEqual(data['changes']['versions_loaded'],1);self.assertEqual(data['changes']['publications'],1)
        self.assertEqual(data['content']['topics'],1);self.assertEqual(data['content']['pending_review'],0)
        self.assertEqual(len(data['months']),6);self.assertEqual(data['months'][0]['value'],data['month'])
        self.assertIn('no hubo consultas registradas',data['summary'][0]);self.assertNotIn('@',str(data))
        self.assertEqual(response.headers['Cache-Control'],'private, no-store')
        older=client.get(self.url()+'/report?month='+data['months'][1]['value']).get_json()
        self.assertFalse(older['partial']);self.assertEqual(older['changes']['corrections'],0)
        self.assertEqual(client.get(self.url()+'/report?month=2019-01').status_code,404)
        from datetime import date,timedelta
        end=date.today();start=end-timedelta(days=29)
        period=client.get(self.url()+f'/report?from={start.isoformat()}&to={end.isoformat()}');self.assertEqual(period.status_code,200,period.get_json())
        self.assertEqual(period.get_json()['period'],{'from':start.isoformat(),'to':end.isoformat()});self.assertTrue(period.get_json()['title'].startswith('Informe del '))
        self.assertEqual(client.get(self.url()+f'/report?from={start.isoformat()}').status_code,400)
        self.assertEqual(client.get(self.url()+f'/report?from=ayer&to={end.isoformat()}').status_code,400)
        self.assertEqual(client.get(self.url()+f'/report?from={end.isoformat()}&to={start.isoformat()}').status_code,404)
        self.assertEqual(client.get(self.url()+f'/report?month={data["month"]}&from={start.isoformat()}&to={end.isoformat()}').status_code,400)
        self.assertEqual(client.get(self.url()+'/report?month=diciembre').status_code,400)
        self.assertEqual(self.login('acceptance-b').get(self.url()+'/report').status_code,403)
        self.assertIn(self.app.test_client().get(self.url()+'/report').status_code,(401,403))
        self.assertEqual(self.app.test_client().get(self.url(public=True)+'/report').status_code,404)
    def test_a_link_past_its_review_date_is_reported_and_the_team_can_keep_it_on_show(self):
        client=self.login();tenant_id=self.accounts['acceptance-a']['tenant_id']
        pack=sample(tenant_id,'acceptance-a')
        pack['reference_links']={'tenant':pack['tenant'],'entries':[{'id':'guia','label':'Guía de trámites','url':'https://example.org/guia',
            'status':'verified_reference','review_after':'2020-01-01T00:00:00Z','node_ids':['requirements']}]}
        state=self.put(client,'import',None,pack).get_json()
        data=client.get(self.url()+'/review').get_json()
        self.assertEqual(data['pending'],1);self.assertEqual(data['checked'],{'topics':2,'links':1})
        link=data['links'][0];self.assertEqual((link['id'],link['state'],link['url']),('guia','expired','https://example.org/guia'))
        self.assertEqual([t['id'] for t in link['topics']],['requirements'])
        node=lambda revision:client.get(self.node_url(revision)).get_json()['nodes'][0]
        self.assertEqual(node(state['revision']).get('links',[]),[])
        self.assertEqual(self.revise(client,state['revision'],{'renew_links':['nope']}).status_code,422)
        renewed=self.revise(client,state['revision'],{'renew_links':['guia']});self.assertEqual(renewed.status_code,200,renewed.get_json())
        fresh=renewed.get_json()['revision']
        self.assertEqual([l['id'] for l in node(fresh)['links']],['guia'])
        self.assertEqual(node(fresh)['text'],'Respuesta institucional de prueba.')
        self.assertEqual(client.get(self.url()+'/review').get_json()['pending'],0)
        entry=client.get(self.url()+'/history').get_json()['entries'][0]
        self.assertEqual(entry['label'],'Se confirmó que 1 enlace sigue funcionando');self.assertEqual(entry['topic_count'],0)
    def test_whatsapp_flow_is_built_from_the_published_pack_for_its_own_admins_only(self):
        client=self.login();state=self.seed(client)
        self.assertEqual(client.get(self.url()+'/whatsapp-flow').status_code,404)
        state=self.put(client,'publish',state['revision']).get_json()
        response=client.get(self.url()+'/whatsapp-flow')
        self.assertEqual(response.status_code,200,response.get_json())
        payload=response.get_json()
        self.assertEqual(payload['contract_version'],'chatboc.institutional_whatsapp_flow.v1')
        self.assertEqual(payload['revision'],state['revision'])
        screen=payload['flow_json']['screens'][0]
        names=[c.get('name') for c in screen['layout']['children'] if c['type']=='RadioButtonsGroup']
        self.assertIn('tema',names)
        self.assertEqual(response.headers['Cache-Control'],'private, no-store')
        self.assertEqual(self.app.test_client().get(self.url()+'/whatsapp-flow').status_code,401)
        self.assertEqual(client.get('/api/admin/tenants/acceptance-b/institutional-assistant/whatsapp-flow').status_code,403)
    def test_canonical_get_rejects_noncanonical_queries_and_foreign_private_access(self):
        client=self.login();state=self.seed(client);path=self.node_url(state['revision'])
        for suffix in ('&question=consulta','&revision='+state['revision'],'&node_id=start','&unknown=1','&tenant=acceptance-b'):
            with self.subTest(suffix=suffix):
                self.assertEqual(client.get(path+suffix).status_code,400)
        for revision in ('','not-a-revision','A'*64):
            self.assertEqual(client.get(self.node_url(revision)).status_code,400)
        self.assertEqual(client.get(self.url()+'/nodes/requirements').status_code,400)
        self.assertEqual(client.get(path,json={'question':'consulta'}).status_code,400)
        self.assertEqual(client.get(path,headers={'X-Tenant':'acceptance-b'}).status_code,400)
        self.assertEqual(client.get(self.node_url(state['revision'],'missing')).status_code,400)
        self.assertEqual(client.get(self.node_url('0'*64)).status_code,412)
        self.assertIn(self.app.test_client().get(path).status_code,(401,403))
        for account in ('acceptance-b','viewer'):
            self.assertEqual(self.login(account).get(path).status_code,403)
        self.assertEqual(client.get(path.replace('/acceptance-a/','/missing-tenant/')).status_code,404)
    def test_public_canonical_get_exposes_only_current_published_state(self):
        client=self.login();state=self.seed(client);public=self.app.test_client()
        self.assertEqual(public.get(self.node_url(state['revision'],public=True)).status_code,404)
        published=self.put(client,'publish',state['revision']).get_json()
        response=public.get(self.node_url(published['revision'],public=True))
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertFalse(response.get_json()['selection_performed'])
        self.assertFalse(response.get_json()['business_writes_performed'])
        self.assertEqual(public.get(self.node_url(state['revision'],public=True)).status_code,412)
        self.assertEqual(public.get(self.node_url(published['revision'],public=True)+'&question=consulta').status_code,400)
        self.assertEqual(self.put(client,'retire',published['revision']).status_code,200)
        self.assertEqual(public.get(self.node_url(published['revision'],public=True)).status_code,404)
    def test_canonical_get_real_http_login_isolation_and_publication(self):
        import requests
        from threading import Thread
        from werkzeug.serving import make_server
        client=self.login();state=self.seed(client)
        server=make_server('127.0.0.1',0,self.app,threaded=True)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_port)
        owner=requests.Session();foreign=requests.Session();anonymous=requests.Session()
        try:
            for session,account in ((owner,'acceptance-a'),(foreign,'acceptance-b')):
                login=session.post(base+'/auth/login',json={'email':self.accounts[account]['email'],'password':self.password},timeout=10)
                self.assertEqual(login.status_code,200)
            path=self.node_url(state['revision'])
            own=owner.get(base+path,timeout=10);self.assertEqual(own.status_code,200)
            self.assertEqual(own.json()['tenant']['slug'],'acceptance-a')
            self.assertEqual(foreign.get(base+path,timeout=10).status_code,403)
            self.assertIn(anonymous.get(base+path,timeout=10).status_code,(401,403))
            self.assertEqual(owner.get(base+self.node_url('0'*64),timeout=10).status_code,412)
            self.assertEqual(anonymous.get(base+self.node_url(state['revision'],public=True),timeout=10).status_code,404)
            published=self.put(client,'publish',state['revision']).get_json()
            self.assertEqual(anonymous.get(base+self.node_url(published['revision'],public=True),timeout=10).status_code,200)
        finally:
            owner.close();foreign.close();anonymous.close();server.shutdown();thread.join(timeout=5);server.server_close()
    def test_empty_workspace_is_truthful(self):
        state=self.get(self.login());self.assertIsNone(state['knowledge']);self.assertIsNone(state['revision'])
        self.assertEqual(self.app.test_client().get(self.url(True)).status_code,404)
    def test_normal_login_profile_capabilities_match_private_knowledge_authorization(self):
        for account in ('acceptance-a', 'acceptance-b', 'second', 'delegated'):
            with self.subTest(account=account):
                client=self.login(account)
                profile=client.get('/api/me')
                self.assertEqual(profile.status_code,200,profile.get_json())
                data=profile.get_json()
                slug='acceptance-b' if account=='acceptance-b' else 'acceptance-a'
                self.assertEqual(data['tenant_slug'],slug)
                self.assertEqual(data['organization_workspace']['tenant']['slug'],slug)
                for key in ('capabilities','permissions','scopes'):
                    self.assertIn('knowledge.read',data[key])
                    self.assertIn('knowledge.write',data[key])
                path='/api/admin/tenants/'+slug+'/institutional-assistant'
                self.assertEqual(client.get(path).status_code,200)
                other='acceptance-a' if slug=='acceptance-b' else 'acceptance-b'
                self.assertEqual(client.get('/api/admin/tenants/'+other+'/institutional-assistant').status_code,403)
                for path in ('/auth/session/bootstrap','/auth/me/dashboard'):
                    response=client.get(path)
                    self.assertEqual(response.status_code,200,response.get_json())
                    payload=response.get_json()
                    scopes=payload.get('user',payload)['capabilities']
                    self.assertIn('knowledge.read',scopes)
                    self.assertIn('knowledge.write',scopes)
    def test_profile_does_not_inherit_public_or_other_tenant_selectors(self):
        client=self.login()
        for path,headers in [('/api/me?tenant=acceptance-b',{}),('/api/me',{'X-Tenant-Slug':'acceptance-b'}),('/api/me',{'Referer':'https://panel.example.invalid/municipio/acceptance-b'})]:
            with self.subTest(path=path,headers=headers):
                response=client.get(path,headers=headers)
                self.assertEqual(response.status_code,200,response.get_json())
                data=response.get_json()
                self.assertEqual(data['tenant_slug'],'acceptance-a')
                self.assertEqual(data['organization_workspace']['tenant']['slug'],'acceptance-a')
    def test_employee_metadata_cannot_advertise_private_knowledge_access(self):
        from database import db
        from models import User
        with self.app.app_context():
            user=db.session.get(User,self.accounts['viewer']['id']);original=deepcopy(user.accesibilidad)
            user.accesibilidad={'capabilities':['knowledge.read','knowledge.write','settings.tenant.write']};db.session.commit()
        try:
            client=self.login('viewer');response=client.get('/api/me')
            self.assertEqual(response.status_code,200,response.get_json())
            for key in ('capabilities','permissions','scopes'):
                self.assertNotIn('knowledge.read',response.get_json()[key])
                self.assertNotIn('knowledge.write',response.get_json()[key])
                self.assertNotIn('settings.tenant.write',response.get_json()[key])
            self.assertEqual(client.get(self.url()).status_code,403)
            self.assertEqual(client.post(self.url()+'/answer',json={'revision':None,'node_id':'start'}).status_code,403)
            self.assertEqual(self.put(client,'publish',None).status_code,403)
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['viewer']['id']);user.accesibilidad=original;db.session.commit()
    def test_login_selector_cannot_rebind_existing_tenant_membership(self):
        from database import db
        from models import User
        with self.app.app_context():
            user=db.session.get(User,self.accounts['viewer']['id']);original=user.municipio_id
            user.municipio_id=None;db.session.commit()
        try:
            client=self.app.test_client()
            response=client.post('/auth/login',json={'email':self.accounts['viewer']['email'],'password':self.password,'tenant_slug':'acceptance-b'})
            self.assertEqual(response.status_code,200,response.get_json())
            self.assertEqual(response.get_json()['tenant_slug'],'acceptance-a')
            with self.app.app_context():
                user=db.session.get(User,self.accounts['viewer']['id'])
                self.assertEqual(user.tenant_id,self.accounts['acceptance-a']['tenant_id'])
                self.assertEqual(user.tenant_slug,'acceptance-a')
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['viewer']['id']);user.municipio_id=original;db.session.commit()
    def test_fleet_health_is_for_the_platform_operator_only(self):
        client=self.login();state=self.seed(client);self.put(client,'publish',state['revision'])
        url='/api/admin/institutional-assistants/health'
        # A tenant's own administrator and a visitor get nothing: this screen crosses organizations.
        self.assertEqual(client.get(url).status_code,403)
        self.assertIn(self.app.test_client().get(url).status_code,(401,403))
        # What the operator gets, read from the same stored data.
        from services.institutional_fleet_health import fleet
        with self.app.app_context():
            data=fleet()
        self.assertEqual(data['contract_version'],'chatboc.institutional_fleet.v1')
        mine=next(item for item in data['items'] if item['slug']=='acceptance-a')
        self.assertEqual((mine['visibility'],mine['topics'],mine['active']),('public',1,True))
        # Quiet for a week is said; with consultations recorded by this run, there is nothing to say.
        self.assertEqual([a['text'] for a in mine['alerts']],[] if mine['activity'] else ['Sin consultas en los últimos 7 días.'])
        self.assertEqual(mine['level'],'ok' if mine['activity'] else 'medium')
        self.assertTrue(mine['changed']);self.assertNotIn('@',str(data))
    def test_global_superadmin_capabilities_require_the_email_allowlist(self):
        from routes.auth import _profile_capabilities_for_user
        from models import User
        with self.app.test_request_context('/api/me'),patch.dict('os.environ',{'CLERK_SUPERADMIN_EMAILS':'allowed@example.invalid'}):
            for email,allowed in [('allowed@example.invalid',True),('outside@example.invalid',False)]:
                with self.subTest(email=email):
                    user=User(id=990001,name='Platform account',email=email,rol='super_admin')
                    capabilities=_profile_capabilities_for_user(user)
                    for capability in ('*','knowledge.read','knowledge.write','settings.tenant.write'):
                        self.assertEqual(capability in capabilities,allowed)
    def test_conflicting_membership_denies_direct_private_knowledge_routes(self):
        from database import db
        from models import User
        from utils.tenant_admin_access import can_manage_tenant_control_plane
        from models import TenantProfile
        cases=[('second',{'tenant_slug':'acceptance-b'}),
            ('acceptance-a',{'tenant_id':self.accounts['acceptance-b']['tenant_id'],'tenant_slug':'acceptance-b'}),
            ('second',{'municipio_id':self.accounts['acceptance-b']['id']}),
            ('delegated',{'empresa_id':self.accounts['acceptance-b']['id']})]
        for account,changes in cases:
            with self.subTest(account=account,changes=changes):
                client=self.login(account)
                with self.app.app_context():
                    user=db.session.get(User,self.accounts[account]['id'])
                    original={key:getattr(user,key) for key in changes}
                    for key,value in changes.items():setattr(user,key,value)
                    db.session.commit()
                try:
                    with self.app.app_context():
                        user=db.session.get(User,self.accounts[account]['id'])
                        for slug in ('acceptance-a','acceptance-b'):
                            tenant=db.session.get(TenantProfile,self.accounts[slug]['tenant_id'])
                            self.assertFalse(can_manage_tenant_control_plane(user,tenant))
                    for slug in ('acceptance-a','acceptance-b'):
                        path='/api/admin/tenants/'+slug+'/institutional-assistant'
                        self.assertEqual(client.get(path).status_code,403)
                        self.assertEqual(client.post(path+'/answer',json={'revision':None,'node_id':'start'}).status_code,403)
                        self.assertEqual(client.put(path,json={'operation':'publish','expected_revision':None},headers={'X-Chatboc-Knowledge':'1'}).status_code,403)
                    profile=client.get('/api/me')
                    self.assertEqual(profile.status_code,200,profile.get_json())
                    self.assertNotIn('tenant_slug',profile.get_json())
                    self.assertNotIn('organization_workspace',profile.get_json())
                    for capability in ('knowledge.read','knowledge.write','settings.tenant.write'):
                        self.assertNotIn(capability,profile.get_json()['capabilities'])
                finally:
                    with self.app.app_context():
                        user=db.session.get(User,self.accounts[account]['id'])
                        for key,value in original.items():setattr(user,key,value)
                        db.session.commit()
    def test_consistent_legacy_owner_membership_keeps_private_knowledge_access(self):
        from database import db
        from models import User,TenantProfile
        from utils.tenant_admin_access import can_manage_tenant_control_plane
        client=self.login('second')
        with self.app.app_context():
            user=db.session.get(User,self.accounts['second']['id'])
            original={key:getattr(user,key) for key in ('tenant_id','tenant_slug','empresa_id','municipio_id','pyme_id')}
        try:
            for legacy_field in ('municipio_id','pyme_id'):
                with self.subTest(legacy_field=legacy_field),self.app.app_context():
                    user=db.session.get(User,self.accounts['second']['id'])
                    for field in original:setattr(user,field,None)
                    setattr(user,legacy_field,self.accounts['acceptance-a']['id']);db.session.commit()
                    own=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
                    other=db.session.get(TenantProfile,self.accounts['acceptance-b']['tenant_id'])
                    self.assertTrue(can_manage_tenant_control_plane(user,own))
                    self.assertFalse(can_manage_tenant_control_plane(user,other))
                    self.assertEqual(client.get(self.url()).status_code,200)
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['second']['id'])
                for key,value in original.items():setattr(user,key,value)
                db.session.commit()
    def test_invalid_legacy_owner_reference_does_not_select_the_other_valid_owner(self):
        from database import db
        from models import User
        client=self.login('second')
        with self.app.app_context():
            user=db.session.get(User,self.accounts['second']['id'])
            original={key:getattr(user,key) for key in ('tenant_id','tenant_slug','empresa_id','municipio_id','pyme_id')}
        try:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['second']['id'])
                user.tenant_id=None;user.tenant_slug=None;user.empresa_id=None
                user.municipio_id=self.accounts['acceptance-a']['id'];user.pyme_id=99999999;db.session.commit()
            response=client.get('/api/me')
            self.assertEqual(response.status_code,200,response.get_json())
            self.assertNotIn('tenant_slug',response.get_json())
            self.assertNotIn('organization_workspace',response.get_json())
            self.assertNotIn('knowledge.read',response.get_json()['capabilities'])
            bootstrap=client.get('/auth/session/bootstrap')
            self.assertEqual(bootstrap.status_code,200,bootstrap.get_json())
            self.assertIsNone(bootstrap.get_json()['user']['tenant_slug'])
            self.assertEqual(client.get(self.url()).status_code,403)
            self.assertEqual(client.post(self.url()+'/answer',json={'revision':None,'node_id':'start'}).status_code,403)
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['second']['id'])
                for key,value in original.items():setattr(user,key,value)
                db.session.commit()
    def test_import_persists_and_publication_is_explicit(self):
        client=self.login();state=self.seed(client)
        self.assertEqual(state['visibility'],'private');self.assertEqual(self.get(client)['revision'],state['revision'])
        self.assertEqual(self.app.test_client().get(self.url(True)).status_code,404)
        published=self.put(client,'publish',state['revision']);self.assertEqual(published.status_code,200,published.get_json())
        response=self.app.test_client().get(self.url(True));self.assertEqual(response.status_code,200)
        self.assertFalse(response.get_json()['can_edit']);self.assertIn('no-store',response.headers['Cache-Control'])
    def test_menu_and_provider_selection_use_same_canonical_text(self):
        client=self.login();state=self.seed(client);body={'revision':state['revision'],'node_id':'requirements'}
        menu=client.post(self.url()+'/answer',json=body);self.assertEqual(menu.status_code,200,menu.get_json())
        with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':['requirements']}) as model:
            response=client.post(self.url()+'/answer',json={**body,'question':'¿Qué hace falta?'})
            self.assertEqual(response.status_code,200,response.get_json());self.assertEqual(response.get_json()['nodes'],menu.get_json()['nodes']);model.assert_called_once()
    def test_retired_source_and_old_revision_are_rejected(self):
        client=self.login();state=self.seed(client);published=self.put(client,'publish',state['revision']).get_json()
        self.assertEqual(self.put(client,'publish',state['revision']).status_code,412)
        retired=self.put(client,'retire',published['revision']);self.assertEqual(retired.status_code,200)
        self.assertEqual(self.app.test_client().post(self.url(True)+'/answer',json={'revision':published['revision'],'node_id':'start'}).status_code,404)
    def test_other_tenant_cannot_read_or_change_private_content(self):
        client=self.login();state=self.seed(client);other=self.login('acceptance-b')
        self.assertEqual(other.get(self.url()).status_code,403)
        self.assertEqual(self.put(other,'publish',state['revision']).status_code,403)
        wrong=sample(self.accounts['acceptance-b']['tenant_id'],'acceptance-b')
        self.assertEqual(self.put(client,'import',state['revision'],wrong).status_code,422)
        self.assertEqual(self.get(client)['revision'],state['revision'])
    def test_untrusted_origin_and_missing_confirmation_do_not_write(self):
        client=self.login();state=self.seed(client);body={'operation':'publish','expected_revision':state['revision']}
        self.assertEqual(client.put(self.url(),json=body).status_code,400)
        self.assertEqual(client.put(self.url(),json=body,headers={'X-Chatboc-Knowledge':'1','Origin':'https://foreign.example.invalid'}).status_code,403)
        self.assertEqual(self.get(client)['revision'],state['revision'])
    def test_read_scopes_and_strict_json(self):
        client=self.login();self.assertEqual(client.get(self.url()+'?tenant=acceptance-b').status_code,400)
        self.assertEqual(client.get(self.url(),headers={'X-Tenant':'acceptance-b'}).status_code,400)
        response=client.put(self.url(),data='{"operation":"import","operation":"publish"}',content_type='application/json',headers={'X-Chatboc-Knowledge':'1'})
        self.assertEqual(response.status_code,400)
    def test_existing_chat_handler_consumes_published_knowledge(self):
        from database import db
        from models import TenantProfile,User
        from services.logic import responder_chatboc
        client=self.login();state=self.seed(client);published=self.put(client,'publish',state['revision']).get_json()
        with self.app.app_context():
            tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=db.session.get(User,tenant.municipio_id or tenant.pyme_id)
            answer=responder_chatboc('knowledge:'+published['revision'][:16]+':requirements',owner_user=owner,tipo_chat='municipio',channel='web')
            self.assertEqual(answer['fuente'],'institutional_knowledge');self.assertIn('Respuesta institucional de prueba.',answer['message_body'])
    def test_real_widget_empty_bootstrap_uses_published_tenant_start_without_selector(self):
        from database import db
        from models import TenantProfile, User
        from routes.chat import _parse_request
        from services.logic import responder_chatboc
        client = self.login(); state = self.seed(client)
        published = self.put(client, 'publish', state['revision']).get_json()
        for payload in ({}, {'pregunta': ''}, {'pregunta': '   '}):
            with self.subTest(payload=payload), self.app.test_request_context('/api/ask/municipio', json=payload), \
                 patch('services.llm_utils.llamar_llm_para_json_estructurado',
                       side_effect=AssertionError('published bootstrap must not query selector')) as selector:
                parsed = _parse_request('municipio')
                self.assertIsNone(parsed[-1])
                self.assertEqual(parsed[0], '__INIT__')
                tenant = db.session.get(TenantProfile, self.accounts['acceptance-a']['tenant_id'])
                owner = db.session.get(User, tenant.municipio_id or tenant.pyme_id)
                response = responder_chatboc(parsed[0], owner_user=owner, tipo_chat='municipio', channel='web')
                self.assertEqual(response['fuente'], 'institutional_knowledge')
                self.assertIn('Elegí una consulta.', response['message_body'])
                self.assertEqual(response['context_revision'], published['revision'])
                self.assertEqual(response['knowledge_tenant'], {'id': tenant.id, 'slug': tenant.slug})
                self.assertEqual(response['knowledge_nodes'][0]['id'], 'start')
                self.assertEqual(response['knowledge_nodes'][0]['sources'], response['knowledge_sources'])
                self.assertEqual(response['messages'][0]['content'], response['message_body'])
                self.assertTrue(response['botones'][0]['action_id'].startswith('knowledge:' + published['revision'][:16] + ':'))
                selector.assert_not_called()

    def test_widget_bootstrap_does_not_use_private_or_foreign_tenant_bundle(self):
        from database import db
        from models import TenantProfile, User
        from services.institutional_assistant import maybe_handle_institutional_question
        client = self.login(); state = self.seed(client)
        with self.app.app_context():
            tenant = db.session.get(TenantProfile, self.accounts['acceptance-a']['tenant_id'])
            owner = db.session.get(User, tenant.municipio_id or tenant.pyme_id)
            self.assertIsNone(maybe_handle_institutional_question('__INIT__', owner))
        self.put(client, 'publish', state['revision'])
        with self.app.app_context():
            foreign = db.session.get(TenantProfile, self.accounts['acceptance-b']['tenant_id'])
            foreign_owner = db.session.get(User, foreign.municipio_id or foreign.pyme_id)
            self.assertIsNone(maybe_handle_institutional_question('__INIT__', foreign_owner))
    def test_answer_revoked_during_interpretation_is_not_returned(self):
        from database import db
        from models import TenantConfig
        from services.institutional_assistant_content import digest
        client=self.login();state=self.seed(client);published=self.put(client,'publish',state['revision']).get_json()
        def withdraw(*args):
            row=TenantConfig.query.filter_by(tenant_id=self.accounts['acceptance-a']['tenant_id'],key='institutional_assistant').one()
            value=deepcopy(row.json_value);value['visibility']='private';value['generation']+=1
            value['revision']=digest({key:value[key] for key in ('bundle_hash','visibility','generation')});row.json_value=value;db.session.commit()
            return {'node_ids':['requirements']}
        with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=withdraw):
            response=self.app.test_client().post(self.url(True)+'/answer',json={'revision':published['revision'],'question':'consulta'})
        self.assertEqual(response.status_code,404);self.assertNotIn('Respuesta institucional',response.get_data(as_text=True))
    def test_no_scope_bypass_for_disabled_tenant_or_cutover(self):
        client=self.login();state=self.seed(client)
        self.app.config['CUTOVER_WRITER_FENCE_ENABLED']=True
        self.assertEqual(self.put(client,'publish',state['revision']).status_code,503)
        self.assertEqual(self.get(client)['revision'],state['revision'])
    def test_source_payload_is_not_exposed_by_general_configuration(self):
        client=self.login();self.seed(client)
        response=client.get('/api/admin/tenants/acceptance-a/config')
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertNotIn('Respuesta institucional de prueba.',response.get_data(as_text=True))
    def test_model_failure_does_not_fabricate_answer(self):
        client=self.login();state=self.seed(client)
        with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value=None):
            response=client.post(self.url()+'/answer',json={'revision':state['revision'],'question':'consulta'})
        self.assertEqual(response.status_code,503);self.assertNotIn('nodes',response.get_json())

    def test_private_answer_rechecks_actor_after_model_selection(self):
        from database import db
        from models import User
        client=self.login();state=self.seed(client)
        with self.app.app_context(): original_role=db.session.get(User,self.accounts['acceptance-a']['id']).rol
        def lose_role(*args):
            user=db.session.get(User,self.accounts['acceptance-a']['id']);user.rol='ciudadano';db.session.commit()
            return {'node_ids':['requirements']}
        try:
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=lose_role):
                response=client.post(self.url()+'/answer',json={'revision':state['revision'],'question':'consulta'})
            self.assertEqual(response.status_code,403,response.get_json());self.assertNotIn('nodes',response.get_json())
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['acceptance-a']['id']);user.rol=original_role;db.session.commit()

    def test_private_answer_rejects_disable_during_selection_without_version_change(self):
        from copy import deepcopy
        from database import db
        from models import User
        from utils.auth_helpers import auth_session_version
        client=self.login();state=self.seed(client)
        with self.app.app_context():
            user=db.session.get(User,self.accounts['acceptance-a']['id'])
            original=deepcopy(user.accesibilidad)
            version=auth_session_version(user)
        def disable(*args):
            user=db.session.get(User,self.accounts['acceptance-a']['id'])
            metadata=deepcopy(user.accesibilidad or {})
            metadata['auth']={**metadata.get('auth',{}),'disabled':True}
            user.accesibilidad=metadata;db.session.commit()
            self.assertEqual(auth_session_version(user),version)
            return {'node_ids':['requirements']}
        try:
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=disable):
                response=client.post(self.url()+'/answer',json={'revision':state['revision'],'question':'consulta'})
            self.assertEqual(response.status_code,403,response.get_json())
            self.assertNotIn('nodes',response.get_json())
            self.assertNotIn('Respuesta institucional',response.get_data(as_text=True))
        finally:
            with self.app.app_context():
                user=db.session.get(User,self.accounts['acceptance-a']['id'])
                user.accesibilidad=original;db.session.commit()

    def test_exact_auth_session_retirement_during_selection_releases_no_answer(self):
        from database import db
        from models import User
        from services.auth_session_lifecycle import retire_session
        from utils.auth_helpers import auth_session_version
        from uuid import uuid4
        client=self.login();state=self.seed(client)
        descriptor=client.get('/auth/me').get_json()['session_retirement']
        with self.app.app_context():
            before=auth_session_version(db.session.get(User,self.accounts['acceptance-a']['id']))
        def retire_exact_session(*args):
            receipt=retire_session(descriptor['proof'],uuid4().hex)
            self.assertTrue(receipt['local_revoked'])
            self.assertEqual(auth_session_version(db.session.get(User,self.accounts['acceptance-a']['id'])),before)
            return {'node_ids':['requirements']}
        with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=retire_exact_session):
            response=client.post(self.url()+'/answer',json={'revision':state['revision'],'question':'consulta'})
        self.assertEqual(response.status_code,403,response.get_json())
        self.assertEqual(response.get_json(),{'reason_code':'knowledge_forbidden'})
        self.assertNotIn('nodes',response.get_json())
        self.assertNotIn('Respuesta institucional',response.get_data(as_text=True))

    def test_chat_navigation_uses_the_existing_interactive_contract(self):
        from database import db
        from models import TenantProfile,User
        from services.logic import responder_chatboc
        client=self.login();private=self.seed(client);state=self.put(client,'publish',private['revision']).get_json()
        with self.app.app_context():
            tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id']);owner=db.session.get(User,tenant.municipio_id)
            result=responder_chatboc('menu',owner_user=owner,tipo_chat='municipio',channel='web')
            self.assertEqual(result['fuente'],'institutional_knowledge')
            self.assertEqual(result['message_type'],'interactive_buttons')
            self.assertTrue(result['options_list'])
            self.assertEqual(result['botones'],result['options_list'])
            self.assertTrue(all(option['action_id'].startswith('knowledge:'+state['revision'][:16]+':') for option in result['options_list']))

    def test_legacy_owner_resolves_exact_institution_without_tenant_id(self):
        from database import db
        from models import TenantProfile,User
        from services.institutional_assistant import maybe_handle_institutional_question
        client=self.login();private=self.seed(client);self.put(client,'publish',private['revision'])
        with self.app.app_context():
            tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id']);owner=db.session.get(User,tenant.municipio_id)
            old=owner.tenant_id
            try:
                owner.tenant_id=None;db.session.commit()
                self.assertEqual(maybe_handle_institutional_question('menu',owner)['fuente'],'institutional_knowledge')
            finally:owner.tenant_id=old;db.session.commit()

    def test_contradictory_owner_tenant_is_not_replaced_by_a_fallback(self):
        from database import db
        from models import TenantProfile,User
        from services.institutional_assistant import maybe_handle_institutional_question
        client=self.login();private=self.seed(client);self.put(client,'publish',private['revision'])
        with self.app.app_context():
            tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id']);owner=db.session.get(User,tenant.municipio_id);old=owner.tenant_id
            try:
                owner.tenant_id=self.accounts['acceptance-b']['tenant_id'];db.session.commit()
                self.assertIsNone(maybe_handle_institutional_question('menu',owner))
            finally:owner.tenant_id=old;db.session.commit()

    def test_knowledge_confirmation_header_is_allowed_by_preflight(self):
        response=self.app.test_client().options(self.url(),headers={'Origin':'https://panel.example.invalid','Access-Control-Request-Method':'PUT','Access-Control-Request-Headers':'content-type,x-chatboc-knowledge'})
        self.assertIn(response.status_code,[200,204])
        self.assertIn('x-chatboc-knowledge',response.headers.get('Access-Control-Allow-Headers','').lower())
        self.assertEqual(response.headers.get('Access-Control-Allow-Origin'),'https://panel.example.invalid')

    def test_published_questions_do_not_require_credentialed_origin_allowlist(self):
        client=self.login();private=self.seed(client);published=self.put(client,'publish',private['revision']).get_json()
        response=self.app.test_client().post(self.url(True)+'/answer',json={'revision':published['revision'],'node_id':'requirements'},headers={'Origin':'https://institution.example.invalid'})
        self.assertEqual(response.status_code,200,response.get_json())
        self.assertNotEqual(response.headers.get('Access-Control-Allow-Credentials'),'true')

def load_tests(loader, suite, pattern):
    # The existing full-app CI runner also exercises regular public chat/demo
    # classification. Keep the original cases and add the complete new suite.
    suite.addTests(loader.loadTestsFromName('tests.regular_tenant_demo_classification_http'))
    suite.addTests(loader.loadTestsFromName('tests.public_lead_capture_scope_http'))
    suite.addTests(loader.loadTestsFromName('tests.twilio_voice_url_canonicalization'))
    suite.addTests(loader.loadTestsFromName('tests.institutional_assistant_audio_http'))
    return suite


if __name__ == '__main__': unittest.main(verbosity=2)
