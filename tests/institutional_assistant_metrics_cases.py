"""Anonymous question-outcome metrics, mixed into the disposable full-application HTTP suite."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

MODEL = 'services.llm_utils.llamar_llm_para_json_estructurado'
# A marker that cannot appear in any fixture, identifier or generated value.
SECRET = 'Zeta-Quark-7731 mi vecina Ofelia no puede caminar'


class QuestionMetricsCases:
    def metrics_events(self):
        from models import AnalyticsEventV2
        with self.app.app_context():
            return [(row.channel, dict(row.metadata_payload), row) for row in AnalyticsEventV2.query.filter_by(
                tenant_id=self.accounts['acceptance-a']['tenant_id'],
                event_name='institutional_assistant.question').order_by(AnalyticsEventV2.ts).all()]

    def clear_metrics(self):
        from database import db
        from extensions import limiter
        from models import AnalyticsEventV2
        with self.app.app_context():
            AnalyticsEventV2.query.filter_by(event_name='institutional_assistant.question').delete()
            AnalyticsEventV2.query.filter_by(event_name='institutional_assistant.feedback').delete()
            AnalyticsEventV2.query.filter_by(event_name='institutional_assistant.visit').delete()
            db.session.commit()
            # These cases ask many public questions from one address; leave the
            # shared per-address budget as the other cases of the suite expect it.
            limiter.reset()
        self.addCleanup(self.reset_limits)

    def reset_limits(self):
        from extensions import limiter
        with self.app.app_context(): limiter.reset()

    def published(self):
        client = self.login(); state = self.seed(client)
        self.clear_metrics()
        return client, self.put(client, 'publish', state['revision']).get_json()

    def ask(self, published, question=None, node='start', client=None, public=True):
        body = {'revision': published['revision'], 'node_id': node}
        if question is not None: body['question'] = question
        return (client or self.app.test_client()).post(self.url(public) + '/answer', json=body)

    def metrics(self, client, query=''):
        return client.get(self.url() + '/metrics' + query)

    def test_public_question_records_only_canonical_identifiers(self):
        from database import db
        _, published = self.published()
        with patch(MODEL, return_value={'node_ids': ['requirements']}):
            response = self.ask(published, SECRET)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(response.get_json()['selection_performed'])
        self.assertFalse(response.get_json()['business_writes_performed'])
        events = self.metrics_events()
        self.assertEqual(len(events), 1)
        channel, payload, row = events[0]
        self.assertEqual(channel, 'web_reader')
        self.assertEqual(payload, {'outcome': 'answered', 'node': 'start', 'selected': ['requirements'],
                                   'revision': published['revision'][:16], 'selection_performed': True})
        for field in ('user_id', 'anon_id', 'session_id', 'lat', 'lng', 'entity_ref'):
            self.assertIsNone(getattr(row, field), field)
        # Nothing the person wrote is persisted anywhere in the database.
        from sqlalchemy import inspect, text
        with self.app.app_context():
            tables = inspect(db.engine).get_table_names()
            self.assertIn('analytics_events_v2', tables)
            for table in tables:
                for stored in db.session.execute(text('SELECT * FROM "' + table.replace('"', '""') + '"')).all():
                    content = repr(tuple(stored))
                    for fragment in (SECRET, 'Zeta-Quark', 'Ofelia', 'vecina'):
                        self.assertNotIn(fragment, content, table)

    def test_each_typed_outcome_is_classified_once(self):
        from services.institutional_assistant_content import ContentError
        _, published = self.published()
        with patch(MODEL, return_value={'node_ids': []}):
            uncovered = self.ask(published, 'Consulta sin cobertura', node='requirements')
        self.assertEqual(uncovered.status_code, 200, uncovered.get_json()); self.assertEqual(uncovered.get_json()['nodes'], [])
        with patch(MODEL, side_effect=AssertionError('exact commands must not call the model')):
            menu = self.ask(published, 'volver al menú', node='requirements')
            typed = self.ask(published, 'Requisitos')
            sources = self.ask(published, 'fuentes', node='requirements')
        for response in (menu, typed, sources): self.assertEqual(response.status_code, 200, response.get_json())
        with patch('services.institutional_assistant.select_nodes',
                   side_effect=ContentError('knowledge_interpretation_unavailable', 503)):
            unavailable = self.ask(published, 'Consulta con el intérprete caído', node='requirements')
        self.assertEqual(unavailable.status_code, 503); self.assertNotIn('nodes', unavailable.get_json())
        prefix = published['revision'][:16]
        self.assertEqual([payload for _, payload, _ in self.metrics_events()], [
            {'outcome': 'uncovered', 'node': 'requirements', 'selected': [], 'revision': prefix, 'selection_performed': True},
            {'outcome': 'typed_navigation', 'node': 'requirements', 'selected': ['start'], 'revision': prefix, 'selection_performed': False},
            {'outcome': 'typed_navigation', 'node': 'start', 'selected': ['requirements'], 'revision': prefix, 'selection_performed': False},
            {'outcome': 'sources', 'node': 'requirements', 'selected': [], 'revision': prefix, 'selection_performed': False},
            {'outcome': 'unavailable', 'node': 'requirements', 'selected': [], 'revision': prefix, 'selection_performed': True},
        ])

    def test_navigation_previews_and_rejected_requests_are_not_counted(self):
        client, published = self.published()
        public = self.app.test_client()
        self.assertEqual(public.get(self.url(True)).status_code, 200)
        self.assertEqual(public.get(self.node_url(published['revision'], public=True)).status_code, 200)
        self.assertEqual(self.ask(published).status_code, 200)
        with patch(MODEL, return_value={'node_ids': ['requirements']}):
            self.assertEqual(self.ask(published, 'Vista previa del equipo', client=client, public=False).status_code, 200)
            self.assertEqual(self.ask({'revision': '0' * 64}, 'Revisión vieja').status_code, 412)
            self.assertEqual(self.ask(published, 'Nodo inexistente', node='missing').status_code, 400)
        self.assertEqual(self.metrics_events(), [])

    def test_metric_failure_never_changes_the_answer(self):
        from database import db
        from sqlalchemy.exc import OperationalError
        _, published = self.published()
        with patch(MODEL, return_value={'node_ids': ['requirements']}):
            expected = self.ask(published, 'Consulta de referencia').get_json()
            with patch('services.analytics.ingestor.analytics_ingestor.track', side_effect=RuntimeError('synthetic')):
                failed = self.ask(published, 'Consulta de referencia')
            with patch.object(db.session, 'commit', side_effect=OperationalError('synthetic', {}, Exception('down'))):
                unavailable = self.ask(published, 'Consulta de referencia')
        for response in (failed, unavailable):
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json(), expected)
        self.assertEqual(len(self.metrics_events()), 1)
        # The session stays usable after a failed metric write.
        with patch(MODEL, return_value={'node_ids': ['requirements']}):
            self.assertEqual(self.ask(published, 'Consulta posterior').status_code, 200)
        self.assertEqual(len(self.metrics_events()), 2)

    def test_cutover_fence_answers_no_question_and_counts_nothing(self):
        from services.institutional_assistant_metrics import record_question_outcomes
        _, published = self.published()
        self.app.config['CUTOVER_WRITER_FENCE_ENABLED'] = True
        with patch(MODEL, side_effect=AssertionError('fenced request must not reach the model')):
            self.assertEqual(self.ask(published, 'Consulta en mantenimiento').status_code, 503)
        with self.app.app_context():
            stored = record_question_outcomes(self.accounts['acceptance-a']['tenant_id'], 'municipio', 'web_reader', [
                {'outcome': 'answered', 'node': 'start', 'selected': ['requirements'], 'revision': published['revision'][:16]}])
        self.assertEqual(stored, 0)
        self.app.config['CUTOVER_WRITER_FENCE_ENABLED'] = False
        self.assertEqual(self.metrics_events(), [])

    def test_only_validated_canonical_values_are_stored(self):
        from services.institutional_assistant_metrics import record_question_outcomes
        _, published = self.published()
        tenant_id, prefix = self.accounts['acceptance-a']['tenant_id'], published['revision'][:16]
        valid = {'outcome': 'answered', 'node': 'start', 'selected': ['requirements'], 'revision': prefix}
        rejected = [
            {**valid, 'outcome': 'other'}, {**valid, 'node': 'texto libre con espacios'},
            {**valid, 'selected': ['a', 'b', 'c', 'd']}, {**valid, 'selected': [SECRET]},
            {**valid, 'revision': published['revision']}, {**valid, 'revision': 'Z' * 16}, 'answered', None,
        ]
        with self.app.app_context():
            self.assertEqual(record_question_outcomes(tenant_id, 'municipio', 'web_reader', rejected), 0)
            self.assertEqual(record_question_outcomes(tenant_id, 'municipio', 'unknown_channel', [valid]), 0)
            self.assertEqual(record_question_outcomes(None, 'municipio', 'web_reader', [valid]), 0)
            self.assertEqual(record_question_outcomes(tenant_id, 'municipio', 'web_reader', [{**valid, 'question': SECRET}]), 1)
        events = self.metrics_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(set(events[0][1]), {'outcome', 'node', 'selected', 'revision', 'selection_performed'})

    def test_the_zone_calendar_is_public_to_read_and_only_the_team_replaces_it(self):
        client, published = self.published()
        slug = published['tenant']['slug'] if isinstance(published.get('tenant'), dict) and 'slug' in published['tenant'] else 'acceptance-a'
        public = self.app.test_client()
        url = '/api/admin/tenants/' + slug + '/zone-calendar'
        headers = {'X-Chatboc-Knowledge': '1', 'Origin': 'http://localhost'}
        zones = [{'name': 'Centro', 'lines': [{'service': 'Recolección de residuos', 'when': 'lunes y jueves, de noche'}]}]
        self.assertEqual(public.get('/api/public/tenants/' + slug + '/zone-calendar').get_json()['zones'], [])
        self.assertIn(public.put(url, json={'zones': zones}, headers=headers).status_code, (401, 403))
        self.assertEqual(client.put(url, json={'zones': [{'name': 'Centro', 'lines': []}]}, headers=headers).status_code, 400)
        self.assertEqual(client.put(url, json={'zones': zones}, headers=headers).get_json()['zones'], zones)
        self.assertEqual(public.get('/api/public/tenants/' + slug + '/zone-calendar').get_json()['zones'], zones)
        self.assertEqual(client.put(url, json={'zones': []}, headers=headers).get_json()['zones'], [])

    def test_the_team_sets_its_appointment_agendas_and_sees_and_cancels_who_comes(self):
        from database import db
        from models import TenantProfile
        from models_turnos import MunicipalTurno
        client, published = self.published()
        slug = published['tenant']['slug'] if isinstance(published.get('tenant'), dict) and 'slug' in published['tenant'] else 'acceptance-a'
        public = self.app.test_client()
        url = '/api/admin/tenants/' + slug + '/appointments'
        headers = {'X-Chatboc-Knowledge': '1', 'Origin': 'http://localhost'}
        agenda = {'name': 'Licencia de conducir', 'place': 'Av. Ejemplo 123', 'days': [0, 1, 2, 3, 4, 5, 6], 'start': '00:00', 'end': '23:30', 'every': 30, 'capacity': 1, 'ahead': 3}
        previous = self.app.config.get('SECRET_KEY')
        self.app.config['SECRET_KEY'] = 'synthetic-appointments-secret-0002'
        try:
            self.assertEqual(client.get(url).get_json()['agendas'], [])
            self.assertEqual(client.put(url, json={'agendas': [agenda]}).status_code, 400)  # without the confirmation header
            self.assertEqual(client.put(url, json={'agendas': [{**agenda, 'days': []}]}, headers=headers).status_code, 400)
            saved = client.put(url, json={'agendas': [agenda], 'closed': []}, headers=headers).get_json()
            self.assertEqual((saved['agendas'][0]['id'], saved['counts']), ('licencia-de-conducir', {}))
            days = public.get('/api/public/tenants/' + slug + '/appointments/slots?agenda=licencia-de-conducir').get_json()['days']
            slot = {'agenda': 'licencia-de-conducir', 'date': days[-1]['date'], 'time': days[-1]['slots'][0]['time']}
            made = public.post('/api/public/tenants/' + slug + '/appointments', json={**slot, 'name': 'Ana Ejemplo', 'document': '30111222'})
            self.assertEqual(made.status_code, 201)
            self.assertEqual(client.get(url).get_json()['counts']['licencia-de-conducir'][0]['count'], 1)
            day = client.get(url + '/day?agenda=licencia-de-conducir&date=' + slot['date']).get_json()
            self.assertEqual([(row['name'], row['document_end'], row['code']) for row in day['bookings']], [('Ana Ejemplo', '222', made.get_json()['booking']['code'])])
            # People are booked: the agenda cannot be removed until the desk cancels them.
            refused = client.put(url, json={'agendas': []}, headers=headers)
            self.assertEqual((refused.status_code, refused.get_json()['reason_code']), (409, 'appointments_agenda_has_bookings'))
            cancel = url + '/' + str(day['bookings'][0]['id']) + '/cancel'
            # The desk is staffed by employees: they see who comes and cancel, but do not change the agendas.
            self.assertEqual(client.get(url).get_json()['can_edit'], True)
            desk = self.login('viewer')
            seen = desk.get(url).get_json()
            self.assertEqual((seen['can_edit'], seen['counts']['licencia-de-conducir'][0]['count']), (False, 1))
            self.assertEqual(len(desk.get(url + '/day?agenda=licencia-de-conducir&date=' + slot['date']).get_json()['bookings']), 1)
            self.assertEqual(desk.put(url, json={'agendas': []}, headers=headers).status_code, 403)
            # Staff of another organization see nothing of this one.
            other = self.login('acceptance-b')
            self.assertEqual(other.get(url).status_code, 403)
            self.assertEqual(other.get(url + '/day?agenda=licencia-de-conducir&date=' + slot['date']).status_code, 403)
            self.assertEqual(other.post(cancel, headers=headers).status_code, 403)
            self.assertEqual(client.post(cancel).status_code, 400)
            self.assertEqual(desk.post(cancel, headers=headers).get_json(), {'cancelled': True})
            self.assertEqual(client.post(cancel, headers=headers).status_code, 404)
            self.assertEqual(client.put(url, json={'agendas': []}, headers=headers).get_json()['agendas'], [])
            self.assertEqual(public.get('/api/public/tenants/' + slug + '/appointments').get_json()['agendas'], [])
        finally:
            self.app.config['SECRET_KEY'] = previous
            with self.app.app_context():
                tenant = TenantProfile.query.filter_by(slug=slug).first()
                MunicipalTurno.query.filter_by(tenant_id=tenant.id).delete()
                stored = dict(tenant.configuracion or {}); stored.pop('appointments', None); tenant.configuracion = stored
                db.session.commit()

    def test_help_lines_are_public_to_read_and_only_the_team_replaces_them(self):
        client, published = self.published()
        slug = published['tenant']['slug'] if isinstance(published.get('tenant'), dict) and 'slug' in published['tenant'] else 'acceptance-a'
        public = self.app.test_client()
        self.assertEqual(public.get('/api/public/tenants/' + slug + '/help-lines').get_json()['lines'], [])
        url = '/api/admin/tenants/' + slug + '/help-lines'
        headers = {'X-Chatboc-Knowledge': '1', 'Origin': 'http://localhost'}
        self.assertIn(public.put(url, json={'lines': []}, headers=headers).status_code, (401, 403))
        self.assertEqual(client.put(url, json={'lines': [{'name': 'Sin teléfono'}]}, headers=headers).status_code, 400)
        saved = client.put(url, json={'lines': [{'name': 'Emergencias médicas', 'phone': '107'}]}, headers=headers)
        self.assertEqual((saved.status_code, saved.get_json()['lines']), (200, [{'name': 'Emergencias médicas', 'phone': '107'}]))
        self.assertEqual(public.get('/api/public/tenants/' + slug + '/help-lines').get_json()['lines'], [{'name': 'Emergencias médicas', 'phone': '107'}])
        self.assertEqual(client.put(url, json={'lines': []}, headers=headers).get_json()['lines'], [])
        self.assertEqual(public.get('/api/public/tenants/' + slug + '/help-lines').get_json()['lines'], [])

    def test_next_buses_at_a_stop_answer_only_with_a_configured_source(self):
        slug = self.accounts['acceptance-a']['tenant_slug'] if 'tenant_slug' in self.accounts['acceptance-a'] else 'acceptance-a'
        client = self.app.test_client(); base = '/api/public/tenants/' + slug + '/transit/stops/'
        missing = client.get(base + '1234')
        self.assertEqual((missing.status_code, missing.get_json()['reason']), (404, 'not_configured'))
        self.assertEqual(client.get(base + 'a%20b').status_code, 400)
        source = {'provider': 'onebusaway', 'base_url': 'https://transporte.example.invalid', 'key': '', 'city': ''}
        arriving = {'data': {'entry': {'stopId': 'X', 'arrivalsAndDepartures': [{'routeShortName': '110', 'tripHeadsign': 'Centro', 'predictedArrivalTime': 4102444800000}]}}}
        with patch('services.transit_arrivals.read_config', return_value=source), patch('requests.get') as asked:
            asked.return_value.json.return_value = arriving
            answered = client.get(base + '1234')
            self.assertEqual(asked.call_args.args[0], 'https://transporte.example.invalid/api/where/arrivals-and-departures-for-stop/1234.json')
        self.assertEqual(answered.status_code, 200)
        self.assertEqual(answered.get_json()['text'], 'No hay colectivos por llegar a la parada 1234 en la próxima hora y media.')
        with patch('services.transit_arrivals.read_config', return_value=source), patch('requests.get', side_effect=RuntimeError('sin red')):
            self.assertEqual(client.get(base + '1234').status_code, 503)
        self.assertEqual(client.get('/api/public/tenants/no-existe/transit/stops/1234').status_code, 404)
        near = '/api/public/tenants/' + slug + '/transit/nearby'
        self.assertEqual((client.get(near + '?lat=-32.89&lng=-68.84').status_code, client.get(near).status_code), (404, 400))
        self.assertEqual(client.get(near + '?lat=-32.89&lng=-68.84&otra=1').status_code, 400)
        with patch('services.transit_arrivals._stops_source', return_value={'url': 'https://datos.example.invalid/stops.txt', 'credit': ''}), patch('requests.get') as asked:
            asked.return_value.text = 'stop_code,stop_name,stop_lat,stop_lon\n77,Plaza de ejemplo,-32.8901,-68.8400\n'
            close = client.get(near + '?lat=-32.89&lng=-68.84')
        self.assertEqual((close.status_code, close.get_json()['text']), (200, 'La parada más cercana es la 77, Plaza de ejemplo, a 10 metros (1 cuadra).'))

    def test_a_transcribed_voice_note_counts_for_the_assistant_without_tokens_or_text(self):
        from models import AnalyticsEventV2
        from services import institutional_assistant_metrics as metrics
        tenant_id = self.accounts['acceptance-a']['tenant_id']
        with self.app.app_context():
            # As the WhatsApp flow does: noted while answering, saved with the counts after the answer left.
            with metrics.observe_question_outcomes() as outcomes:
                outcomes.model_uses.append(('voice_note', {'calls': 1, 'provider': 'openai', 'model': 'modelo-de-voz', 'input_tokens': None, 'output_tokens': None}))
            metrics.record_question_outcomes(tenant_id, 'municipio', 'whatsapp', outcomes)
            stored = [row.metadata_payload for row in AnalyticsEventV2.query.filter_by(tenant_id=tenant_id, event_name=metrics.MODEL_USE_EVENT).all()]
            self.assertEqual(stored, [{'purpose': 'voice_note', 'llm': {'calls': 1, 'provider': 'openai', 'model': 'modelo-de-voz', 'input_tokens': None, 'output_tokens': None}}])
            usage = metrics.llm_usage(tenant_id)
            self.assertEqual((usage['calls'], usage['voice_notes'], usage['easy_reads'], usage['answers_measured'], usage['input_tokens']), (1, 1, 0, 0, 0))
            self.assertEqual(outcomes.model_uses, [])
            # The cases share one database: leave no consumption behind for the others to count.
            from models import db
            AnalyticsEventV2.query.filter_by(tenant_id=tenant_id, event_name=metrics.MODEL_USE_EVENT).delete(); db.session.commit()

    def test_each_interpreted_question_records_what_the_model_consumed(self):
        from models import AnalyticsEventV2
        from services.institutional_assistant_metrics import llm_usage
        from services.llm_usage_meter import note_llm_usage
        client, published = self.published()
        tenant_id = self.accounts['acceptance-a']['tenant_id']
        def model(*args, **kwargs):
            # A model call notes its own consumption, as the real bridge does.
            note_llm_usage('openai', 'modelo-demo', {'input_tokens': 1500, 'output_tokens': 30})
            return {'node_ids': ['requirements']}
        with patch(MODEL, side_effect=model):
            for _ in range(2): self.assertEqual(self.ask(published, 'Con respuesta').status_code, 200)
        with patch(MODEL, return_value={'node_ids': []}):
            self.assertEqual(self.ask(published, 'Sin medir').status_code, 200)
        with self.app.app_context():
            rows = [row.metadata_payload for row in AnalyticsEventV2.query.filter_by(tenant_id=tenant_id, event_name='institutional_assistant.question').all()]
            measured = [row['llm'] for row in rows if 'llm' in row]
            self.assertEqual(measured, [{'calls': 1, 'provider': 'openai', 'model': 'modelo-demo', 'input_tokens': 1500, 'output_tokens': 30}] * 2)
            self.assertNotIn('Con respuesta', str(rows))
            usage = llm_usage(tenant_id)
            self.assertEqual((usage['calls'], usage['input_tokens'], usage['output_tokens'], usage['answers_measured'], usage['answers_before_measuring']), (2, 3000, 60, 2, 1))
            self.assertEqual(usage['by_model'], [{'provider': 'openai', 'model': 'modelo-demo', 'calls': 2, 'input_tokens': 3000, 'output_tokens': 60}])
            self.assertEqual(llm_usage(self.accounts['acceptance-b']['tenant_id'])['calls'], 0)
    def test_metrics_endpoint_aggregates_for_tenant_administrators_only(self):
        from database import db
        from models import AnalyticsEventV2
        client, published = self.published()
        tenant_id, prefix = self.accounts['acceptance-a']['tenant_id'], published['revision'][:16]
        with patch(MODEL, return_value={'node_ids': []}):
            for _ in range(2): self.assertEqual(self.ask(published, 'Sin cobertura', node='requirements').status_code, 200)
            self.assertEqual(self.ask(published, 'Sin cobertura desde el inicio').status_code, 200)
        with patch(MODEL, return_value={'node_ids': ['requirements']}):
            self.assertEqual(self.ask(published, 'Con respuesta').status_code, 200)
        now = datetime.now(timezone.utc)
        with self.app.app_context():
            db.session.add_all([
                # Outside the requested window, another tenant, another event and a damaged payload.
                AnalyticsEventV2(tenant_id=tenant_id, event_name='institutional_assistant.question', channel='web_reader',
                    ts=now - timedelta(days=40), metadata_payload={'outcome': 'uncovered', 'node': 'requirements', 'selected': [], 'revision': prefix, 'selection_performed': True}),
                AnalyticsEventV2(tenant_id=self.accounts['acceptance-b']['tenant_id'], event_name='institutional_assistant.question', channel='web_reader',
                    ts=now, metadata_payload={'outcome': 'uncovered', 'node': 'requirements', 'selected': [], 'revision': prefix, 'selection_performed': True}),
                AnalyticsEventV2(tenant_id=tenant_id, event_name='page_view', channel='web_reader', ts=now, metadata_payload={'outcome': 'uncovered'}),
                AnalyticsEventV2(tenant_id=tenant_id, event_name='institutional_assistant.question', channel='web_reader', ts=now, metadata_payload={'outcome': 'uncovered', 'node': SECRET}),
                AnalyticsEventV2(tenant_id=tenant_id, event_name='institutional_assistant.question', channel='web_reader', ts=now,
                    metadata_payload={'outcome': 'uncovered', 'node': 'retired-node', 'selected': [], 'revision': 'f' * 16, 'selection_performed': True}),
            ]); db.session.commit()
        with patch.object(db.session, 'commit', side_effect=AssertionError('metrics are read-only')):
            response = self.metrics(client)
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        self.assertEqual(data['contract_version'], 'chatboc.institutional_assistant_metrics.v1')
        self.assertEqual(data['tenant'], {'id': tenant_id, 'slug': 'acceptance-a'})
        self.assertEqual((data['days'], data['utc_offset_minutes'], data['truncated']), (30, 0, False))
        self.assertEqual(data['totals'], {'answered': 1, 'uncovered': 4, 'typed_navigation': 0, 'sources': 0, 'unavailable': 0})
        self.assertEqual(data['uncovered_rate'], 0.8)
        self.assertEqual((data['resolution_rate'], data['interpreted']), (0.2, 5))
        self.assertEqual(data['by_channel'], {'web_reader': data['totals'],
                                              'whatsapp': dict.fromkeys(data['totals'], 0)})
        self.assertEqual(len(data['by_day']), 30)
        self.assertEqual(data['by_day'][-1]['date'], data['to'])
        self.assertEqual(sum(day['uncovered'] for day in data['by_day']), 4)
        self.assertEqual(data['uncovered_by_node'], [
            {'node_id': 'requirements', 'count': 2, 'title': 'Requisitos', 'is_start': False},
            {'node_id': 'retired-node', 'count': 1, 'title': None, 'is_start': False},
            {'node_id': 'start', 'count': 1, 'title': 'Inicio', 'is_start': True}])
        self.assertEqual(data['answered_by_node'], [{'node_id': 'requirements', 'count': 1, 'title': 'Requisitos', 'is_start': False}])
        self.assertNotIn(SECRET, response.get_data(as_text=True))
        # The panel wording travels with the data; every label is non-empty text.
        self.assertEqual(set(data['ui']), {
            'title', 'description', 'period', 'answered', 'uncovered', 'typed_navigation', 'sources',
            'unavailable', 'uncovered_rate', 'resolution_rate', 'resolution_detail', 'uncovered_by_node', 'answered_by_node', 'node', 'count',
            'retired_node', 'empty', 'privacy', 'truncated', 'feedback_title', 'feedback_description',
            'feedback_helpful', 'feedback_unhelpful', 'feedback_rate', 'feedback_by_node', 'feedback_empty',
            'activity', 'activity_detail', 'activity_empty', 'channels', 'channel_web_reader', 'channel_whatsapp',
            'by_day', 'day', 'by_week', 'week', 'improve_open', 'visited_by_node', 'improve', 'improve_description', 'improve_empty', 'improve_uncovered',
            'improve_unhelpful', 'improve_start', 'details', 'download', 'print', 'period_choice', 'period_option',
            'feedback_reasons', 'reason_unclear', 'reason_incomplete', 'reason_off_topic'})
        self.assertTrue(all(isinstance(text, str) and text.strip() and len(text) <= 200 for text in data['ui'].values()))
        self.assertIn('{days}', data['ui']['period'])
        # The administration workspace names the panel before any metric is requested.
        self.assertEqual(self.get(client)['ui']['question_metrics'], data['ui']['title'])
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        wide = self.metrics(client, '?days=90&utc_offset_minutes=-180').get_json()
        self.assertEqual((wide['days'], wide['utc_offset_minutes'], len(wide['by_day'])), (90, -180, 90))
        self.assertEqual(wide['totals']['uncovered'], 5)
        for query in ('?days=0', '?days=91', '?days=abc', '?days=7&days=7', '?utc_offset_minutes=841',
                      '?utc_offset_minutes=1.5', '?unknown=1', '?tenant=acceptance-b', '?days='):
            with self.subTest(query=query): self.assertEqual(self.metrics(client, query).status_code, 400)
        self.assertEqual(client.get(self.url() + '/metrics', headers={'X-Tenant': 'acceptance-b'}).status_code, 400)
        self.assertIn(self.metrics(self.app.test_client()).status_code, (401, 403))
        for account in ('acceptance-b', 'viewer'):
            self.assertEqual(self.metrics(self.login(account)).status_code, 403)
        self.assertEqual(client.get(self.url().replace('/acceptance-a/', '/missing-tenant/') + '/metrics').status_code, 404)
        self.assertEqual(client.post(self.url() + '/metrics', json={}).status_code, 405)

    def test_metrics_are_available_before_any_knowledge_or_question(self):
        client = self.login(); self.clear_metrics()
        data = self.metrics(client, '?days=1').get_json()
        self.assertIsNone(data['revision']); self.assertIsNone(data['uncovered_rate'])
        self.assertIsNone(data['resolution_rate']); self.assertEqual(data['interpreted'], 0)
        self.assertEqual(len(data['by_day']), 1)
        self.assertEqual(data['uncovered_by_node'], []); self.assertEqual(data['answered_by_node'], [])

    def feedback_events(self):
        from models import AnalyticsEventV2
        with self.app.app_context():
            return [(row.channel, dict(row.metadata_payload), row.user_id) for row in AnalyticsEventV2.query.filter_by(
                tenant_id=self.accounts['acceptance-a']['tenant_id'],
                event_name='institutional_assistant.feedback').order_by(AnalyticsEventV2.ts).all()]

    def mark(self, published, node='requirements', helpful=True, **extra):
        body = {'revision': published['revision'], 'node_id': node, 'helpful': helpful, **extra}
        return self.app.test_client().post(self.url(True) + '/feedback', json=body)

    def test_answer_feedback_keeps_only_topic_and_yes_or_no(self):
        client, published = self.published()
        self.assertEqual(self.mark(published).get_json(), {'received': True})
        self.assertEqual(self.mark(published, helpful=False).status_code, 200)
        self.assertEqual(self.mark(published, helpful=False).status_code, 200)
        self.assertEqual(self.feedback_events(), [
            ('web_reader', {'node': 'requirements', 'revision': published['revision'][:16], 'helpful': value}, None)
            for value in (True, False, False)])
        data = self.metrics(client).get_json()
        self.assertEqual(data['feedback'], {'helpful': 1, 'unhelpful': 2, 'helpful_rate': 0.3333,
            'unhelpful_by_node': [{'node_id': 'requirements', 'count': 2, 'title': 'Requisitos', 'is_start': False}], 'reasons': {'unclear': 0, 'incomplete': 0, 'off_topic': 0}})
        self.assertEqual(self.metrics_events(), [])

    def test_answer_feedback_rejects_comments_stale_versions_and_unknown_topics(self):
        _, published = self.published()
        for response in (self.mark(published, comment=SECRET), self.mark(published, helpful='yes'),
                         self.mark(published, helpful=1), self.mark(published, node='no-such-topic'),
                         self.mark({'revision': '0' * 64})):
            self.assertEqual(response.status_code, 400, response.get_json())
        self.assertEqual(self.feedback_events(), [])

    def test_metrics_report_no_feedback_before_anyone_marks_an_answer(self):
        client, _ = self.published()
        self.assertEqual(self.metrics(client).get_json()['feedback'],
                         {'helpful': 0, 'unhelpful': 0, 'helpful_rate': None, 'unhelpful_by_node': [], 'reasons': {'unclear': 0, 'incomplete': 0, 'off_topic': 0}})

    def test_opening_a_topic_counts_the_topic_and_nobody(self):
        from models import AnalyticsEventV2
        client, published = self.published()
        reader = self.app.test_client()
        address = self.url(True) + '/nodes/{}?revision=' + published['revision']
        for node in ('requirements', 'requirements', 'start'):  # returning to the menu is not a topic
            self.assertEqual(reader.get(address.format(node)).status_code, 200)
        self.assertEqual(client.get(self.url() + '/nodes/requirements?revision=' + published['revision']).status_code, 200)
        with self.app.app_context():
            rows = AnalyticsEventV2.query.filter_by(event_name='institutional_assistant.visit').all()
            self.assertEqual([dict(row.metadata_payload) for row in rows],
                             [{'node': 'requirements', 'revision': published['revision'][:16]}] * 2)
            self.assertTrue(all(row.user_id is None and row.anon_id is None for row in rows))
        self.mark(published, helpful=False)
        data = self.metrics(client).get_json()
        activity = data['activity']
        self.assertEqual((activity['total'], activity['visits'], activity['questions']), (2, 2, 0))
        self.assertEqual(activity['by_channel'], {'web_reader': 2, 'whatsapp': 0})
        self.assertEqual((len(activity['by_day']), activity['by_day'][-1]['count']), (30, 2))
        self.assertEqual(activity['by_node'][0]['title'], 'Requisitos')
        self.assertEqual(data['improve'], [{'node_id': 'requirements', 'title': 'Requisitos', 'is_start': False,
                                            'uncovered': 0, 'unhelpful': 1}])
