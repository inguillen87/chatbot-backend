"""Integration cases mixed into the disposable full-application HTTP suite."""
from unittest.mock import patch
from types import SimpleNamespace

class ExistingResponderCases:
    def prepare_published_owner(self):
        from database import db
        from models import TenantProfile,User
        client=self.login();state=self.seed(client);state=self.put(client,'publish',state['revision']).get_json()
        tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
        owner=db.session.get(User,tenant.municipio_id or tenant.pyme_id)
        return tenant,owner,state

    def test_text_whatsapp_menu_codes_follow_current_node_without_model(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from utils.whatsapp import _build_text_fallback_body
        from models import AuditEvent
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            audit_before=AuditEvent.query.count()
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('explicit menu codes must not call the model')):
                menu=maybe_handle_institutional_question('menu',owner,session)
                rendered=_build_text_fallback_body(menu['message_body'],botones=menu['botones'])
                self.assertIn('1. Requisitos',rendered)
                self.assertEqual(menu['botones'][0]['reply_code'],'1')
                response=maybe_handle_institutional_question(' 1 ',owner,session)
                self.assertIn('Respuesta institucional de prueba.',response['message_body'])
                self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'requirements')
                self.assertEqual(response['botones'][0]['reply_code'],'9')
                returned=maybe_handle_institutional_question('9',owner,session)
                self.assertIn('Elegí una consulta.',returned['message_body'])
                # The menu shown just before stays readable by number for one more turn.
                self.assertEqual(session.context_data['institutional_knowledge'],{'revision':state['revision'],'node_id':'start','reply_node_id':'start','reply_choices':{'1':'requirements'},
                    'reply_previous':{'9':'start'},'reply_previous_node_id':'requirements'})
            self.assertEqual(AuditEvent.query.count(),audit_before)

    def test_text_whatsapp_codes_reject_stale_unknown_and_foreign_context(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            valid={'institutional_knowledge':{'revision':state['revision'],'node_id':'start','reply_node_id':'start','reply_choices':{'1':'requirements'}}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data=valid)
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('rejected code must not call the model')):
                self.assertEqual(maybe_handle_institutional_question('99',owner,session)['fuente'],'institutional_knowledge_unknown_choice')
                self.assertEqual(session.context_data,valid)
                stale={'institutional_knowledge':{'revision':'0'*64,'node_id':'start'}}
                session.context_data=stale
                self.assertEqual(maybe_handle_institutional_question('1',owner,session)['fuente'],'institutional_knowledge_stale')
                self.assertEqual(session.context_data,stale)
                session.context_data={}
                self.assertEqual(maybe_handle_institutional_question('1',owner,session)['fuente'],'institutional_knowledge_stale')
                session.tenant_id=self.accounts['acceptance-b']['tenant_id']
                session.context_data=valid
                self.assertIsNone(maybe_handle_institutional_question('1',owner,session))

    def test_keycap_reply_selects_only_the_displayed_menu_without_model(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from services.response_formatter import build_interactive_response
        from routes.whatsapp_webhook import _resolve_whatsapp_menu_selection
        from models import AuditEvent
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            audit_before=AuditEvent.query.count()
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('keycap menu input must not call the model')):
                for keycap in ('1\ufe0f\u20e3','1\u20e3'):
                    with self.subTest(keycap=keycap):
                        session=SimpleNamespace(tenant_id=tenant.id,context_data={})
                        menu=maybe_handle_institutional_question('menu',owner,session)
                        rendered=build_interactive_response(options=menu['botones'],body_text=menu['message_body'],
                            channel='whatsapp',message_type=menu['message_type'],original_bot_response=menu)
                        session.context_data.update(rendered['contexto_actualizado'])
                        self.assertIn('*1*. Requisitos',rendered['text']['body'])
                        self.assertEqual(_resolve_whatsapp_menu_selection(keycap,session.context_data),(None,None))
                        response=maybe_handle_institutional_question(' '+keycap+' ',owner,session)
                        self.assertEqual(response['fuente'],'institutional_knowledge')
                        self.assertIn('Respuesta institucional de prueba.',response['message_body'])
                        self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'requirements')
                        returned=maybe_handle_institutional_question('9\ufe0f\u20e3',owner,session)
                        self.assertIn('Elegí una consulta.',returned['message_body'])
                        self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'start')
            self.assertEqual(AuditEvent.query.count(),audit_before)

    def test_keycap_ten_is_the_tenth_displayed_choice(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from tests.test_institutional_assistant_content import sample
        from models import TenantProfile,User
        with self.app.app_context():
            client=self.login()
            bundle=sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')
            first=bundle['nodes']['start']['actions'][0]
            bundle['nodes']['start']['actions']=[{**first,'code':str(n),'label':'Opción '+str(n)} for n in range(1,10)]+[{**first,'code':'10'}]
            state=self.put(client,'import',None,bundle).get_json()
            state=self.put(client,'publish',state['revision']).get_json()
            db=self.app.extensions['sqlalchemy'].session
            tenant=db.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=db.get(User,tenant.municipio_id or tenant.pyme_id)
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('keycap ten must not call the model')):
                maybe_handle_institutional_question('menu',owner,session)
                response=maybe_handle_institutional_question('\U0001f51f',owner,session)
            self.assertIn('Respuesta institucional de prueba.',response['message_body'])
            self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'requirements')

    def test_keycap_zero_is_a_choice_only_when_it_was_advertised(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from tests.test_institutional_assistant_content import sample
        from models import TenantProfile,User
        with self.app.app_context():
            client=self.login()
            bundle=sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')
            bundle['nodes']['requirements']['actions'][0]['code']='0'
            state=self.put(client,'import',None,bundle).get_json()
            state=self.put(client,'publish',state['revision']).get_json()
            db=self.app.extensions['sqlalchemy'].session
            tenant=db.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=db.get(User,tenant.municipio_id or tenant.pyme_id)
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('zero requires the displayed choice')):
                maybe_handle_institutional_question('menu',owner,session)
                self.assertEqual(maybe_handle_institutional_question('0\ufe0f\u20e3',owner,session)['fuente'],'institutional_knowledge_unknown_choice')
                maybe_handle_institutional_question('1\ufe0f\u20e3',owner,session)
                returned=maybe_handle_institutional_question('0\u20e3',owner,session)
                self.assertEqual(returned['fuente'],'institutional_knowledge')
                self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'start')

    def test_keycap_reply_rejects_stale_unknown_foreign_and_unshown_menu(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from copy import deepcopy
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            valid={'institutional_knowledge':{'revision':state['revision'],'node_id':'start','reply_node_id':'start','reply_choices':{'1':'requirements'}}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data=deepcopy(valid))
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('rejected keycaps must not call the model')):
                for code in ('0\ufe0f\u20e3','9\u20e3'):
                    self.assertEqual(maybe_handle_institutional_question(code,owner,session)['fuente'],'institutional_knowledge_unknown_choice')
                    self.assertEqual(session.context_data,valid)
                cases=(
                    ({'revision':'0'*64},'institutional_knowledge_stale'),
                    ({'reply_node_id':'requirements'},'institutional_knowledge_stale'),
                    ({'reply_choices':{'1':'start'}},'institutional_knowledge_unknown_choice'),
                    ({'reply_choices':{}},'institutional_knowledge_unknown_choice'),
                    ({'reply_choices':None},'institutional_knowledge_stale'),
                )
                for change,expected in cases:
                    context=deepcopy(valid)
                    context['institutional_knowledge'].update(change)
                    session.context_data=context
                    self.assertEqual(maybe_handle_institutional_question('1\ufe0f\u20e3',owner,session)['fuente'],expected)
                    # A number that is not on screen shows the real options again; a stale turn changes nothing.
                    self.assertEqual(session.context_data,valid if expected.endswith('unknown_choice') else context)
                for context in ({},{'institutional_knowledge':{'revision':state['revision'],'node_id':'start'}}):
                    session.context_data=context
                    self.assertEqual(maybe_handle_institutional_question('1\ufe0f\u20e3',owner,session)['fuente'],'institutional_knowledge_stale')
                    self.assertEqual(session.context_data,context)
                session.tenant_id=self.accounts['acceptance-b']['tenant_id']
                session.context_data=deepcopy(valid)
                self.assertIsNone(maybe_handle_institutional_question('1\ufe0f\u20e3',owner,session))
                self.assertEqual(session.context_data,valid)

    def test_keycap_in_a_question_or_other_emoji_is_not_inferred_as_a_choice(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        import json
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            for text in ('1\ufe0f\u20e3 necesito requisitos','Necesito ayuda \U0001f91d','1\ufe0f\u20e3 9\ufe0f\u20e3',
                         '#\ufe0f\u20e3','*\u20e3','\uff11','1\ufe0f'):
                with self.subTest(text=text):
                    session=SimpleNamespace(tenant_id=tenant.id,context_data={})
                    maybe_handle_institutional_question('menu',owner,session)
                    with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':['requirements']}) as selector:
                        response=maybe_handle_institutional_question(text,owner,session)
                    selector.assert_called_once()
                    request=json.loads(selector.call_args.args[1])
                    self.assertEqual(request['question'],text)
                    self.assertEqual(request['current_node'],'start')
                    self.assertEqual(response['fuente'],'institutional_knowledge')

    def test_number_reply_does_not_hijack_an_active_operational_flow(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from services.constants import CONTEXTO_MUNICIPIO
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={
                'institutional_knowledge':{'revision':state['revision'],'node_id':'start'},
                CONTEXTO_MUNICIPIO:{'stage':'location'}})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('active operational flow retains control')):
                for text in ('1','1\ufe0f\u20e3'):
                    self.assertIsNone(maybe_handle_institutional_question(text,owner,session))

    def test_multiple_selected_nodes_number_their_options_once_and_resolve_them(self):
        from copy import deepcopy
        # Reader-mode test (9/12): an answer made of two topics showed its options
        # without numbers. Each node's own codes collide, so the merged list is
        # numbered 1..N and a reply resolves against that list only.
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':['start','requirements']}) as selector:
                response=maybe_handle_institutional_question('consulta con dos temas',owner,session)
            selector.assert_called_once()
            codes=[choice['reply_code'] for choice in response['botones']]
            self.assertEqual(codes,[str(n) for n in range(1,len(codes)+1)])
            previous=deepcopy(session.context_data)
            knowledge=previous['institutional_knowledge']
            self.assertIsNone(knowledge['reply_node_id'])
            self.assertTrue(knowledge['reply_merged'])
            self.assertEqual(knowledge['reply_choices'],{choice['reply_code']:choice['action_id'].split(':')[2] for choice in response['botones']})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('a shown number must not call the model')):
                unlisted=maybe_handle_institutional_question(str(len(codes)+1),owner,session)
                self.assertEqual(unlisted['fuente'],'institutional_knowledge_unknown_choice')
                self.assertEqual(session.context_data,previous)
                chosen=maybe_handle_institutional_question('1\ufe0f\u20e3',owner,session)
                self.assertEqual(chosen['fuente'],'institutional_knowledge')
                self.assertEqual(session.context_data['institutional_knowledge']['node_id'],knowledge['reply_choices']['1'])

    def test_legacy_context_without_displayed_numeric_menu_is_not_inferred(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            previous={'institutional_knowledge':{'revision':state['revision'],'node_id':'start'}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data=previous)
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('a number requires a displayed menu')):
                self.assertEqual(maybe_handle_institutional_question('1',owner,session)['fuente'],'institutional_knowledge_stale')
                self.assertEqual(session.context_data,previous)

    def test_real_whatsapp_formatter_and_inbound_resolver_keep_the_shown_code(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from services.response_formatter import build_interactive_response
        from routes.whatsapp_webhook import _resolve_whatsapp_menu_selection
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            def format_response(response):
                formatted=build_interactive_response(options=response['botones'],body_text=response['message_body'],
                    channel='whatsapp',message_type=response['message_type'],original_bot_response=response)
                session.context_data={**session.context_data,**formatted['contexto_actualizado']}
                return formatted
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('the displayed numeric reply must not use the model')):
                menu=format_response(maybe_handle_institutional_question('menu',owner,session))
                self.assertIn('*1*. Requisitos',menu['text']['body'])
                self.assertEqual(_resolve_whatsapp_menu_selection('1',session.context_data),(None,None))
                requirements=format_response(maybe_handle_institutional_question('1',owner,session))
                self.assertIn('*9*. Volver',requirements['text']['body'])
                self.assertNotIn('*1*. Volver',requirements['text']['body'])
                self.assertEqual(_resolve_whatsapp_menu_selection('9',session.context_data),(None,None))
                # «1» is not in this answer, but it was the first option of the menu shown just before.
                again=maybe_handle_institutional_question('1',owner,session)
                self.assertEqual(again['fuente'],'institutional_knowledge')
                self.assertIn('Respuesta institucional de prueba.',again['message_body'])
                # A number that is in neither says so and shows the options: never «not in the sources».
                missing=maybe_handle_institutional_question('7',owner,session)
                self.assertEqual(missing['fuente'],'institutional_knowledge_unknown_choice')
                self.assertEqual(missing['message_body'],'No tengo la opción 7 acá. Estas son las opciones:')
                self.assertEqual([b['reply_code'] for b in missing['botones']],['9'])
                self.assertIn('Elegí una consulta.',maybe_handle_institutional_question('9',owner,session)['message_body'])

    def test_hidden_duplicate_and_long_numeric_codes_cannot_select_a_target(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from tests.test_institutional_assistant_content import sample
        from models import TenantProfile,User
        with self.app.app_context():
            client=self.login()
            data=sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')
            data['nodes']['start']['actions'].extend([
                {'code':'2','label':'Requisitos','target':'requirements'},
                {'code':'1234','label':'Código extenso','target':'requirements'}])
            state=self.put(client,'import',None,data).get_json()
            state=self.put(client,'publish',state['revision']).get_json()
            db=self.app.extensions['sqlalchemy'].session
            tenant=db.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=db.get(User,tenant.municipio_id or tenant.pyme_id)
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('hidden numeric codes must not use the model')):
                menu=maybe_handle_institutional_question('menu',owner,session)
                self.assertEqual(session.context_data['institutional_knowledge']['reply_choices'],{'1':'requirements'})
                self.assertEqual([b.get('reply_code') for b in menu['botones']],['1',None])
                for code in ('2','1234'):
                    self.assertEqual(maybe_handle_institutional_question(code,owner,session)['fuente'],'institutional_knowledge_unknown_choice')

    def test_channel_cites_text_snapshot_and_image_without_native_page_claim(self):
        from services.institutional_assistant import maybe_handle_institutional_question
        from tests.test_institutional_assistant_content import sample
        from models import TenantProfile,User
        with self.app.app_context():
            client=self.login()
            bundle=sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')
            bundle['sources']['a'].update(format='text',page_count=1,review_status='conflict',current_validity='not_verified',
                                         origin_url='https://drive.google.com/file/d/private-origin/view')
            for refs in bundle['node_evidence'].values():
                for entry in refs:
                    entry.pop('pages',None);entry['page']=1
            state=self.put(client,'import',None,bundle).get_json()
            state=self.put(client,'publish',state['revision']).get_json()
            tenant=self.app.extensions['sqlalchemy'].session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=self.app.extensions['sqlalchemy'].session.get(User,tenant.municipio_id or tenant.pyme_id)
            response=maybe_handle_institutional_question('knowledge:'+state['revision'][:16]+':requirements',owner)
            self.assertIn('Documento de prueba · texto extraído · fuentes por conciliar',response['message_body'])
            self.assertNotIn('private-origin',str(response))
            self.assertEqual(response['knowledge_sources'][0]['pagination'],'logical_snapshot')
            bundle['sources']['a'].update(format='jpeg',mime_type='image/jpeg',printed_year=2025,review_status='needs_review')
            state=self.put(client,'import',state['revision'],bundle).get_json()
            state=self.put(client,'publish',state['revision']).get_json()
            response=maybe_handle_institutional_question('knowledge:'+state['revision'][:16]+':requirements',owner)
            self.assertIn('Documento de prueba · imagen · edición 2025 · revisión pendiente',response['message_body'])
            self.assertNotIn('private-origin',str(response))

    def test_catalogue_handler_keeps_priority_over_knowledge_selection(self):
        from services.logic import responder_chatboc
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            expected={'message_body':'Catalogue handler response','fuente':'catalogue'}
            with patch('services.logic.maybe_handle_catalog_share',return_value=expected) as catalogue,patch('services.llm_utils.llamar_llm_para_json_estructurado') as selector:
                result=responder_chatboc('compartir catalogo',owner_user=owner,tipo_chat='municipio')
            self.assertEqual(result,expected);catalogue.assert_called_once();selector.assert_not_called()

    def test_a_stop_number_is_answered_with_the_next_buses_only_where_transit_is_connected(self):
        from services.logic import responder_chatboc
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            expected={'message_body':'Operational handler response','fuente':'operational'}
            source={'provider':'onebusaway','base_url':'https://transporte.example.invalid','key':'','city':''}
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}),patch('services.logic.maybe_handle_catalog_share',return_value=None),patch('services.municipio_responder.responder_municipio',return_value=expected):
                # No transit source: the message follows its usual path.
                usual=responder_chatboc('parada 1234',owner_user=owner,tipo_chat='municipio')
                self.assertNotIn('colectivos',str(usual))
                with patch('services.transit_arrivals.read_config',return_value=source),patch('requests.get') as asked:
                    asked.return_value.json.return_value={'data':{'entry':{'stopId':'X','arrivalsAndDepartures':[]}}}
                    answered=responder_chatboc('parada 1234',owner_user=owner,tipo_chat='municipio')
                    claim=responder_chatboc('hay un bache frente a la parada 1234',owner_user=owner,tipo_chat='municipio')
            self.assertIn('No hay colectivos por llegar a la parada 1234',str(answered))
            self.assertNotIn('colectivos',str(claim));asked.assert_called_once();self.assertEqual(answered.get('fuente'),'transit')

    def test_a_zone_question_is_answered_from_the_calendar_the_organization_loaded_and_only_then(self):
        from database import db
        from services import zone_calendar
        from services.logic import responder_chatboc
        zones=[{'name':'Centro','lines':[{'service':'Recolección de residuos','when':'lunes y jueves, de noche'}]}]
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}):
                before=responder_chatboc('recolección Centro',owner_user=owner,tipo_chat='municipio')
                self.assertEqual(zone_calendar.save(tenant,zones),zones);db.session.commit()
                answered=responder_chatboc('recolección Centro',owner_user=owner,tipo_chat='municipio')
                claim=responder_chatboc('no pasó la recolección en Centro',owner_user=owner,tipo_chat='municipio')
                self.assertEqual(zone_calendar.save(tenant,[]),[]);db.session.commit()
            self.assertNotIn('Zona Centro',str(before));self.assertNotIn('Zona Centro',str(claim))
            self.assertEqual((answered.get('fuente'),answered.get('message_body')),('zone_calendar','Zona Centro.\nRecolección de residuos: lunes y jueves, de noche.\nPara ver el menú, escribí MENÚ.'))

    def test_an_appointment_request_gets_the_booking_link_only_where_the_organization_offers_appointments(self):
        from database import db
        from services import municipal_turnos
        from services.logic import responder_chatboc
        agenda={'name':'Licencia de conducir','days':[0,1,2,3,4],'start':'08:00','end':'12:00'}
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}):
                before=responder_chatboc('quiero sacar un turno',owner_user=owner,tipo_chat='municipio')
                self.assertEqual(len(municipal_turnos.save(tenant,{'agendas':[agenda]})['agendas']),1);db.session.commit()
                answered=responder_chatboc('quiero sacar un turno',owner_user=owner,tipo_chat='municipio')
                other=responder_chatboc('perdí mi turno de ayer',owner_user=owner,tipo_chat='municipio')
                self.assertEqual(municipal_turnos.save(tenant,{'agendas':[]})['agendas'],[]);db.session.commit()
            self.assertNotIn('/turnos',str(before));self.assertNotIn('/turnos',str(other))
            self.assertEqual(answered.get('fuente'),'appointments')
            self.assertEqual(answered.get('message_body'),'Turnos.\nPodés sacar turno para: Licencia de conducir.\nElegí día y horario acá: https://www.chatboc.ar/t/'+tenant.slug+'/turnos\nPara ver el menú, escribí MENÚ.')

    def test_help_is_answered_with_the_phones_the_organization_loaded_and_only_then(self):
        from database import db
        from services import help_lines
        from services.logic import responder_chatboc
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}):
                before=responder_chatboc('ayuda',owner_user=owner,tipo_chat='municipio')
                self.assertNotIn('Teléfonos de ayuda',str(before))
                self.assertEqual(help_lines.save(tenant,[{'name':'Emergencias médicas','phone':'107'}]),[{'name':'Emergencias médicas','phone':'107'}])
                db.session.commit()
                answered=responder_chatboc('ayuda',owner_user=owner,tipo_chat='municipio')
                claim=responder_chatboc('ayuda con mi reclamo',owner_user=owner,tipo_chat='municipio')
                self.assertEqual(help_lines.save(tenant,[]),[]);db.session.commit()
            self.assertEqual((answered.get('fuente'),answered.get('message_body')),('help_lines','Teléfonos de ayuda.\n107: Emergencias médicas.\nSi alguien está en peligro ahora, llamá ya.\nPara ver el menú, escribí MENÚ.'))
            self.assertNotIn('Teléfonos de ayuda',str(claim));self.assertNotIn('help_lines',tenant.configuracion)

    def test_unmatched_question_reaches_the_existing_municipal_handler(self):
        from services.logic import responder_chatboc
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            expected={'message_body':'Operational handler response','fuente':'operational'}
            with patch('services.logic.maybe_handle_catalog_share',return_value=None),patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('exact operational command must not select knowledge')) as selector,patch('services.municipio_responder.responder_municipio',return_value=expected) as operational:
                result=responder_chatboc('iniciar un reclamo',owner_user=owner,tipo_chat='municipio')
            selector.assert_not_called();operational.assert_called_once()
            self.assertEqual(result['fuente'],'operational')

    def test_unmatched_published_question_keeps_corpus_and_retired_corpus_keeps_legacy_handler(self):
        from services.logic import responder_chatboc
        from services.institutional_assistant import UI
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            expected={'message_body':'Operational handler response','fuente':'operational'}
            with patch('services.logic.maybe_handle_catalog_share',return_value=None),patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}) as selector,patch('services.municipio_responder.responder_municipio',return_value=expected) as operational:
                result=responder_chatboc('pregunta sin información en las fuentes',owner_user=owner,tipo_chat='municipio')
            selector.assert_called_once();operational.assert_not_called()
            self.assertEqual(result['fuente'],'institutional_knowledge_unknown_question')
            self.assertEqual(result['message_body'],UI['unknown'])
            self.assertEqual(result['context_revision'],state['revision'])
            self.assertEqual([(b['texto'],b['action_id']) for b in result['botones']],
                [('Requisitos','knowledge:'+state['revision'][:16]+':requirements')])
            self.assertEqual(self.put(self.login(),'retire',state['revision']).status_code,200)
            with patch('services.logic.maybe_handle_catalog_share',return_value=None),patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('retired knowledge must not select')) as selector,patch('services.municipio_responder.responder_municipio',return_value=expected) as operational:
                result=responder_chatboc('pregunta sin información en las fuentes',owner_user=owner,tipo_chat='municipio')
            selector.assert_not_called()
            operational.assert_called_once();self.assertEqual(result['fuente'],'operational')

    # TDF feedback (#2854): typed navigation, typed menu topics and continuity.
    def test_typed_menu_commands_and_typed_option_labels_navigate_without_the_model(self):
        from copy import deepcopy
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            start={'revision':state['revision'],'node_id':'start','reply_node_id':'start','reply_choices':{'1':'requirements'}}
            topic={'institutional_knowledge':{'revision':state['revision'],'node_id':'requirements','reply_node_id':'requirements','reply_choices':{'9':'start'}}}
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('typed navigation must not call the model')) as selector,\
                 patch('services.municipio_responder.responder_municipio',side_effect=AssertionError('typed navigation must stay in the corpus')):
                for text in ('volver al menú inicial','Volver al menu principal','¡Ir al menú!','empezar de nuevo'):
                    with self.subTest(text=text):
                        session=SimpleNamespace(tenant_id=tenant.id,context_data=deepcopy(topic))
                        result=maybe_handle_institutional_question(text,owner,session)
                        self.assertEqual(result['fuente'],'institutional_knowledge')
                        self.assertIn('Elegí una consulta.',result['message_body'])
                        self.assertEqual([(b['texto'],b['reply_code']) for b in result['botones']],[('Requisitos','1')])
                        self.assertEqual(session.context_data['institutional_knowledge'],{**start,'reply_previous':{'9':'start'},'reply_previous_node_id':'requirements'})
                session=SimpleNamespace(tenant_id=tenant.id,context_data={})
                topic_result=maybe_handle_institutional_question('requisitos',owner,session)
                self.assertIn('Respuesta institucional de prueba.',topic_result['message_body'])
                self.assertEqual(session.context_data['institutional_knowledge'],topic['institutional_knowledge'])
                back=maybe_handle_institutional_question('Volver.',owner,session)
                self.assertIn('Elegí una consulta.',back['message_body'])
                # The code shown beside an option, typed with its label, is that option.
                again=maybe_handle_institutional_question('1 Requisitos',owner,session)
                self.assertIn('Respuesta institucional de prueba.',again['message_body'])
                back=maybe_handle_institutional_question('Volver.',owner,session)
                self.assertIn('Elegí una consulta.',back['message_body'])
                self.assertEqual(session.context_data['institutional_knowledge'],{**start,'reply_previous':{'9':'start'},'reply_previous_node_id':'requirements'})
            selector.assert_not_called()

    def test_web_answer_resolves_typed_navigation_with_the_same_canonical_nodes(self):
        client=self.login();state=self.seed(client)
        body={'revision':state['revision'],'node_id':'requirements'}
        canonical_start=client.post(self.url()+'/answer',json={**body,'node_id':'start'}).get_json()['nodes']
        canonical_topic=client.post(self.url()+'/answer',json=body).get_json()['nodes']
        with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('typed navigation must not call the model')) as model:
            home=client.post(self.url()+'/answer',json={**body,'question':'Volver al menú inicial'})
            typed=client.post(self.url()+'/answer',json={**body,'node_id':'start','question':'REQUISITOS'})
        model.assert_not_called()
        for response,expected in ((home,canonical_start),(typed,canonical_topic)):
            self.assertEqual(response.status_code,200,response.get_json())
            payload=response.get_json()
            self.assertEqual(payload['nodes'],expected)
            self.assertFalse(payload['selection_performed']);self.assertFalse(payload['business_writes_performed'])
            self.assertNotIn('result_type',payload)

    def test_uncovered_follow_up_keeps_the_topic_its_options_and_numbered_replies(self):
        import json
        from services.institutional_assistant import UI, maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            topic={'revision':state['revision'],'node_id':'requirements','reply_node_id':'requirements','reply_choices':{'9':'start'}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data={'institutional_knowledge':dict(topic)})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}) as selector,\
                 patch('services.municipio_responder.responder_municipio',side_effect=AssertionError('an uncovered question must not get a free answer')):
                result=maybe_handle_institutional_question('¿Y si soy de Ushuaia?',owner,session)
            request=json.loads(selector.call_args.args[1])
            self.assertEqual((request['current_node'],request['current_topic']),('requirements',{'id':'requirements','title':'Requisitos'}))
            self.assertEqual(result['fuente'],'institutional_knowledge_unknown_question')
            self.assertEqual(result['message_body'],UI['unknown_in_topic'].format(title='Requisitos'))
            self.assertIn('Seguís en «Requisitos»',result['message_body'])
            self.assertEqual([(b['texto'],b['action_id'],b['reply_code']) for b in result['botones']],
                [('Volver','knowledge:'+state['revision'][:16]+':start','9')])
            self.assertNotIn('knowledge_nodes',result)
            # The tenant travels with the notice so the web chat can scope it.
            self.assertEqual(result['knowledge_tenant'],{'id':tenant.id,'slug':tenant.slug})
            # The person's words are not copied into the persisted context.
            self.assertEqual(session.context_data['institutional_knowledge'],topic)
            self.assertNotIn('Ushuaia',json.dumps(session.context_data,ensure_ascii=False))
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=AssertionError('numbered reply must not call the model')):
                back=maybe_handle_institutional_question('9',owner,session)
            self.assertIn('Elegí una consulta.',back['message_body'])

    def test_start_menu_label_typed_inside_a_topic_is_interpreted_with_that_topic(self):
        import json
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={'institutional_knowledge':{
                'revision':state['revision'],'node_id':'requirements','reply_node_id':'requirements','reply_choices':{'9':'start'}}})
            # "Requisitos" is a start-menu option, but it is not on screen here.
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':['requirements']}) as selector:
                result=maybe_handle_institutional_question('Requisitos',owner,session)
            selector.assert_called_once()
            request=json.loads(selector.call_args.args[1])
            self.assertEqual((request['question'],request['current_topic']['id']),('Requisitos','requirements'))
            self.assertIn('Respuesta institucional de prueba.',result['message_body'])

    def test_uncovered_question_in_a_leaf_or_after_several_nodes(self):
        from copy import deepcopy
        from services.institutional_assistant import UI, maybe_handle_institutional_question
        from tests.test_institutional_assistant_content import sample
        with self.app.app_context():
            client=self.login();state=self.seed(client)
            bundle=sample(self.accounts['acceptance-a']['tenant_id'],'acceptance-a')
            bundle['nodes']['leaf']={'id':'leaf','title':'Hoja sin opciones','text':'Respuesta de hoja.','actions':[]}
            bundle['node_evidence']['leaf']=[{'source_id':'a','page':2}]
            bundle['nodes']['start']['actions'].append({'code':'2','label':'Hoja','target':'leaf'})
            imported=self.put(client,'import',state['revision'],bundle);self.assertEqual(imported.status_code,200,imported.get_json())
            state=self.put(client,'publish',imported.get_json()['revision']).get_json()
            from database import db
            from models import TenantProfile,User
            tenant=db.session.get(TenantProfile,self.accounts['acceptance-a']['tenant_id'])
            owner=db.session.get(User,tenant.municipio_id or tenant.pyme_id)
            leaf={'revision':state['revision'],'node_id':'leaf','reply_node_id':'leaf','reply_choices':{}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data={'institutional_knowledge':dict(leaf)})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}):
                result=maybe_handle_institutional_question('¿Y en Tolhuin?',owner,session)
            self.assertEqual(result['message_body'],UI['unknown_in_topic_no_options'].format(title='Hoja sin opciones'))
            self.assertEqual((result['botones'],result['message_type']),([],'text'))
            self.assertEqual(session.context_data['institutional_knowledge'],leaf)
            # After a multi-node answer there is no single topic to keep.
            several={'revision':state['revision'],'node_id':'leaf','reply_node_id':None,'reply_choices':{}}
            session=SimpleNamespace(tenant_id=tenant.id,context_data={'institutional_knowledge':deepcopy(several)})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value={'node_ids':[]}):
                result=maybe_handle_institutional_question('¿Y en Tolhuin?',owner,session)
            self.assertEqual(result['message_body'],UI['unknown'])
            self.assertEqual(session.context_data['institutional_knowledge']['node_id'],'start')

    def test_fast_transient_interpreter_failure_is_retried_once(self):
        from services.institutional_assistant import UI, maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            session=SimpleNamespace(tenant_id=tenant.id,context_data={})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',side_effect=[None,{'node_ids':['requirements']}]) as selector:
                result=maybe_handle_institutional_question('¿Qué hace falta para el trámite?',owner,session)
            self.assertEqual(selector.call_count,2)
            self.assertEqual(selector.call_args_list[0],selector.call_args_list[1])
            self.assertEqual(result['fuente'],'institutional_knowledge')
            self.assertIn('Respuesta institucional de prueba.',result['message_body'])
            with patch('services.llm_utils.llamar_llm_para_json_estructurado',return_value=None) as selector:
                failed=maybe_handle_institutional_question('¿Qué hace falta para el trámite?',owner,session)
            self.assertEqual(selector.call_count,2)
            self.assertEqual((failed['fuente'],failed['message_body']),('institutional_knowledge_unavailable',UI['error']))

    def test_operational_context_and_explicit_action_do_not_call_knowledge_model(self):
        from services.constants import CONTEXTO_MUNICIPIO
        from services.institutional_assistant import maybe_handle_institutional_question
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            context=SimpleNamespace(tenant_id=tenant.id,context_data={CONTEXTO_MUNICIPIO:{'stage':'location'}})
            with patch('services.llm_utils.llamar_llm_para_json_estructurado') as selector:
                self.assertIsNone(maybe_handle_institutional_question('texto del reclamo',owner,context))
                self.assertIsNone(maybe_handle_institutional_question({'action':'iniciar_reclamo'},owner))
                selector.assert_not_called()

    def test_knowledge_answer_preserves_the_existing_audio_response_path(self):
        from services.logic import responder_chatboc
        with self.app.app_context():
            tenant,owner,state=self.prepare_published_owner()
            with patch('services.logic.maybe_handle_catalog_share',return_value=None),patch('services.google_text_to_speech.generate_audio_url',return_value='https://example.test/audio') as voice:
                result=responder_chatboc('knowledge:'+state['revision'][:16]+':requirements',owner_user=owner,tipo_chat='municipio',channel='voice')
            voice.assert_called_once();self.assertEqual(result['audio_url'],'https://example.test/audio')
            self.assertEqual(result['fuente'],'institutional_knowledge')
