"""Appointments a municipality offers for its procedures. Invented offices, people and documents."""
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from models import TenantProfile, User, db
from models_turnos import MunicipalTurno
from services import municipal_turnos as mt
from services.institutional_assistant_content import ContentError

LICENCIA = {'name': 'Licencia de conducir', 'place': 'Av. Ejemplo 123', 'note': 'Traé tu documento.', 'days': [0, 1, 2, 3, 4],
            'start': '08:00', 'end': '10:00', 'every': 30, 'capacity': 2, 'ahead': 7}
# Wednesday 30 December 2026, 20:00 in Argentina.
NOW = datetime(2026, 12, 30, 23, 0, tzinfo=timezone.utc)


def test_agendas_are_stored_only_when_complete_and_get_a_stable_id():
    stored = mt.clean({'agendas': [LICENCIA, {'name': 'Licencia  de conducir', 'days': [5], 'start': '09:00', 'end': '10:00'}], 'closed': ['2027-01-01']})
    assert [agenda['id'] for agenda in stored['agendas']] == ['licencia-de-conducir', 'licencia-de-conducir-2']
    assert stored['agendas'][1] == {'id': 'licencia-de-conducir-2', 'name': 'Licencia de conducir', 'place': '', 'note': '', 'days': [5],
                                    'start': '09:00', 'end': '10:00', 'every': 30, 'capacity': 1, 'ahead': 14}
    # What was stored is valid again as it is: the panel sends the ids back.
    assert mt.clean(stored) == stored and mt.clean({'agendas': []}) == {'agendas': [], 'closed': []}
    for bad in (None, [], {'agendas': 'x'}, {'agendas': [{**LICENCIA, 'name': ''}]}, {'agendas': [{**LICENCIA, 'days': []}]}, {'agendas': [{**LICENCIA, 'days': [7]}]},
                {'agendas': [{**LICENCIA, 'days': [1, 1]}]}, {'agendas': [{**LICENCIA, 'start': '8:00'}]}, {'agendas': [{**LICENCIA, 'start': '10:00', 'end': '10:00'}]},
                {'agendas': [{**LICENCIA, 'every': 7}]}, {'agendas': [{**LICENCIA, 'capacity': 0}]}, {'agendas': [{**LICENCIA, 'capacity': True}]},
                {'agendas': [{**LICENCIA, 'ahead': 61}]}, {'agendas': [{**LICENCIA, 'otra': 1}]}, {'agendas': [{**LICENCIA, 'id': 'Con Mayúsculas'}]},
                {'agendas': [{**LICENCIA, 'id': 'a1'}, {**LICENCIA, 'id': 'a1'}]}, {'agendas': [LICENCIA] * 13}, {'agendas': [LICENCIA], 'closed': ['mañana']},
                {'agendas': [LICENCIA], 'closed': ['2027-02-30']}, {'agendas': [LICENCIA], 'otra': 1}):
        assert mt.clean(bad) is None
    assert mt.read(SimpleNamespace(configuracion={'appointments': 'roto'})) == {'agendas': [], 'closed': []} == mt.read(SimpleNamespace(configuracion=None))


def test_slots_follow_the_days_hours_and_closed_days_and_today_needs_an_hour_of_notice():
    agenda = mt.clean({'agendas': [LICENCIA]})['agendas'][0]
    offered = mt._offered(agenda, ['2027-01-04'], NOW)
    # Thursday 31, Friday 1, Tuesday 5 and Wednesday 6: no weekend, no Monday 4 (closed), and nothing today at 20:00.
    assert [day.isoformat() for day in offered] == ['2026-12-31', '2027-01-01', '2027-01-05', '2027-01-06']
    assert offered[date(2026, 12, 31)] == ['08:00', '08:30', '09:00', '09:30']
    morning = datetime(2026, 12, 30, 11, 20, tzinfo=timezone.utc)  # 08:20 in Argentina
    assert mt._offered(agenda, [], morning)[date(2026, 12, 30)] == ['09:30']
    assert mt.day_label(date(2027, 1, 5)) == 'martes 5 de enero'


def test_only_a_message_that_is_the_request_asks_for_an_appointment():
    for text in ('turno', 'TURNOS', '¿Quiero sacar un turno?', 'necesito un turno', ' Sacar turno '):
        assert mt.asked(text)
    for text in ('turno para la licencia', 'perdí mi turno de ayer', 'farmacia de turno', 'hola', '', None, 7, 'turno ' * 12):
        assert not mt.asked(text)
    assert mt.describe([{'name': 'Licencia de conducir'}, {'name': 'Habilitaciones'}, {'name': 'Castraciones'}], 'https://www.chatboc.ar/t/demo/turnos') == (
        'Turnos.\nPodés sacar turno para: Licencia de conducir, Habilitaciones y Castraciones.\nElegí día y horario acá: https://www.chatboc.ar/t/demo/turnos\nPara ver el menú, escribí MENÚ.')
    assert mt.maybe_handle_turnos('turno', None) is None and mt.maybe_handle_turnos('hola', SimpleNamespace(id=1, tenant_id=1)) is None


def test_the_institutional_whatsapp_flow_offers_appointments_only_where_there_are_agendas_and_before_the_knowledge_base():
    """A guard on the wiring of the live flow."""
    import inspect
    from services import tdf_meta_sandbox
    flow = inspect.getsource(tdf_meta_sandbox._answer)
    assert flow.index('fromlist=["answer_text"]).answer_text(tenant, question, whatsapp=True)') < flow.index('maybe_handle_institutional_question(question, owner, session)')
    assert 'if turnos_text:' in flow


@pytest.fixture
def office(client, app, monkeypatch):
    monkeypatch.setitem(app.config, 'SECRET_KEY', 'synthetic-appointments-secret-0001')
    monkeypatch.setitem(app.config, 'CUTOVER_WRITER_FENCE_ENABLED', False)
    owner = User(name='Synthetic desk', email='turnos-owner@example.invalid', rol='admin', tipo_chat='municipio')
    owner.set_password('synthetic-appointments-only')
    db.session.add(owner); db.session.flush()
    tenant = TenantProfile(slug='turnos-org', nombre='Synthetic appointments org', tipo='municipio', municipio_id=owner.id, is_active=True)
    db.session.add(tenant); db.session.flush()
    assert mt.save(tenant, {'agendas': [LICENCIA]})['agendas'][0]['id'] == 'licencia-de-conducir'
    db.session.commit()
    from extensions import limiter
    limiter.reset()
    return tenant


def test_a_shop_that_offers_appointments_answers_turno_with_its_own_link(client):
    """Not only municipalities: any organization that loads agendas answers, through its owner."""
    owner = User(name='Synthetic shop', email='turnos-shop@example.invalid', rol='admin', tipo_chat='pyme')
    owner.set_password('synthetic-appointments-only')
    db.session.add(owner); db.session.flush()
    tenant = TenantProfile(slug='turnos-shop', nombre='Synthetic shop', tipo='pyme', pyme_id=owner.id, is_active=True)
    db.session.add(tenant); db.session.commit()
    assert mt.maybe_handle_turnos('turno', owner) is None
    mt.save(tenant, {'agendas': [{'name': 'Corte de pelo', 'days': [1, 2, 3, 4, 5], 'start': '10:00', 'end': '18:00'}]}); db.session.commit()
    answer = mt.maybe_handle_turnos('Quiero sacar un turno', owner)
    assert answer['fuente'] == 'appointments'
    assert answer['message_body'].splitlines()[1:3] == ['Podés sacar turno para: Corte de pelo.', 'Elegí día y horario acá: https://www.chatboc.ar/t/turnos-shop/turnos']
    assert mt.maybe_handle_turnos('tengo turno mañana, ¿puedo cambiarlo?', owner) is None


def _code(error):
    return (error.value.code, error.value.status)


def test_a_person_books_a_slot_and_only_their_name_and_three_digits_are_kept(office):
    booked = mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:30', '  Ana   Ejemplo ', '30.111.222', now=NOW)
    assert {key: booked[key] for key in ('agenda', 'date', 'label', 'time', 'place', 'note')} == {
        'agenda': 'Licencia de conducir', 'date': '2026-12-31', 'label': 'jueves 31 de diciembre', 'time': '08:30', 'place': 'Av. Ejemplo 123', 'note': 'Traé tu documento.'}
    assert len(booked['code']) == 6 and set(booked['code']) <= set(mt._CODE_ALPHABET)
    row = MunicipalTurno.query.one()
    assert (row.nombre, row.documento_fin, row.estado, row.origen) == ('Ana Ejemplo', '222', 'confirmado', 'web')
    stored = ' '.join(str(getattr(row, column.name)) for column in MunicipalTurno.__table__.columns)
    assert '30111222' not in stored and '30.111.222' not in stored and len(row.documento_hash) == 64
    day = mt.staff_day(office, 'licencia-de-conducir', '2026-12-31')
    assert day['bookings'] == [{'id': row.id, 'time': '08:30', 'name': 'Ana Ejemplo', 'document_end': '222', 'code': booked['code']}]
    assert mt.staff_counts(office, now=NOW) == {'licencia-de-conducir': [{'date': '2026-12-31', 'label': 'jueves 31 de diciembre', 'count': 1}]}


def test_a_slot_is_never_overbooked_and_a_person_holds_one_booking_per_agenda(office):
    mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    with pytest.raises(ContentError) as again:
        mt.book(office, 'licencia-de-conducir', '2026-12-31', '09:00', 'Ana Ejemplo', '30111222', now=NOW)
    assert _code(again) == ('appointments_already_booked', 409)
    mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Bruno Ejemplo', '30111333', now=NOW)
    with pytest.raises(ContentError) as full:
        mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Carla Ejemplo', '30111444', now=NOW)
    assert _code(full) == ('appointments_slot_taken', 409)
    days = mt.availability(office, 'licencia-de-conducir', now=NOW)
    assert days[0]['date'] == '2026-12-31' and days[0]['slots'] == [{'time': '08:30', 'free': 2}, {'time': '09:00', 'free': 2}, {'time': '09:30', 'free': 2}]
    assert MunicipalTurno.query.count() == 2


def test_what_is_not_offered_or_not_a_person_is_refused(office):
    for day, time, name, document, expected in (
            ('2027-01-02', '08:00', 'Ana Ejemplo', '30111222', 'appointments_slot_unknown'),   # a Saturday
            ('2026-12-31', '08:15', 'Ana Ejemplo', '30111222', 'appointments_slot_unknown'),   # not on the grid
            ('2026-12-29', '08:00', 'Ana Ejemplo', '30111222', 'appointments_slot_unknown'),   # yesterday
            ('mañana', '08:00', 'Ana Ejemplo', '30111222', 'appointments_slot_unknown'),
            ('2026-12-31', '08:00', 'A1', '30111222', 'appointments_invalid_name'),
            ('2026-12-31', '08:00', 'https://example.invalid', '30111222', 'appointments_invalid_name'),
            ('2026-12-31', '08:00', 'Ana Ejemplo', '12345', 'appointments_invalid_document'),
            ('2026-12-31', '08:00', 'Ana Ejemplo', 'abc', 'appointments_invalid_document')):
        with pytest.raises(ContentError) as refused:
            mt.book(office, 'licencia-de-conducir', day, time, name, document, now=NOW)
        assert refused.value.code == expected
    with pytest.raises(ContentError) as unknown:
        mt.book(office, 'otra-cosa', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    assert _code(unknown) == ('appointments_agenda_unknown', 404)
    assert MunicipalTurno.query.count() == 0


def test_cancelling_needs_the_code_and_the_document_and_frees_the_slot(office):
    booked = mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    for code, document in ((booked['code'], '30111999'), ('ZZZZZZ', '30111222'), ('', '30111222'), (booked['code'], ''), (None, None)):
        with pytest.raises(ContentError) as refused:
            mt.cancel(office, code, document, now=NOW)
        assert _code(refused) == ('appointments_booking_unknown', 404)
    assert mt.cancel(office, booked['code'].lower() + ' ', '30.111.222', now=NOW) is True
    row = MunicipalTurno.query.one()
    assert (row.estado, row.clave, row.persona) == ('cancelado', None, None)
    # The slot is free again and the same person may book another.
    assert mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)['time'] == '08:00'
    standing = MunicipalTurno.query.filter_by(estado='confirmado').one()
    assert mt.staff_cancel(office, standing.id) is True and mt.staff_day(office, 'licencia-de-conducir', '2026-12-31')['bookings'] == []
    with pytest.raises(ContentError):
        mt.staff_cancel(office, standing.id)


def test_past_bookings_free_the_person_and_are_deleted_after_the_retention(office):
    mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    later = datetime(2027, 1, 6, 15, 0, tzinfo=timezone.utc)
    # A week later the same person books again: the old booking no longer holds them.
    assert mt.book(office, 'licencia-de-conducir', '2027-01-07', '08:00', 'Ana Ejemplo', '30111222', now=later)['date'] == '2027-01-07'
    assert MunicipalTurno.query.count() == 2
    much_later = datetime(2027, 2, 10, 15, 0, tzinfo=timezone.utc)
    mt.book(office, 'licencia-de-conducir', '2027-02-11', '08:00', 'Bruno Ejemplo', '30111333', now=much_later)
    assert [row.fecha.isoformat() for row in MunicipalTurno.query.order_by(MunicipalTurno.fecha)] == ['2027-02-11']


def test_an_agenda_with_people_booked_cannot_be_removed(office):
    mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    with pytest.raises(ContentError) as refused:
        mt.save(office, {'agendas': []}, now=NOW)
    assert _code(refused) == ('appointments_agenda_has_bookings', 409)
    # Changing its hours keeps the agenda, so it is allowed.
    assert mt.save(office, {'agendas': [{**LICENCIA, 'id': 'licencia-de-conducir', 'end': '12:00'}]}, now=NOW)['agendas'][0]['end'] == '12:00'
    mt.staff_cancel(office, MunicipalTurno.query.one().id)
    assert mt.save(office, {'agendas': []}, now=NOW) == {'agendas': [], 'closed': []} and 'appointments' not in office.configuracion


def test_the_desk_is_for_the_staff_of_that_organization_and_nobody_else(office):
    from utils.tenant_admin_access import can_attend_tenant_desk, can_manage_tenant_control_plane
    people = {}
    for label, role, tenant_id in (('empleado', 'empleado', office.id), ('vecino', 'usuario', office.id), ('ajeno', 'empleado', None)):
        person = User(name='Synthetic ' + label, email='turnos-' + label + '@example.invalid', rol=role, tipo_chat='municipio', tenant_id=tenant_id,
                      tenant_slug=office.slug if tenant_id else None)
        person.set_password('synthetic-appointments-only')
        db.session.add(person); people[label] = person
    db.session.commit()
    assert can_attend_tenant_desk(people['empleado'], office) and not can_manage_tenant_control_plane(people['empleado'], office)
    assert not can_attend_tenant_desk(people['vecino'], office) and not can_attend_tenant_desk(people['ajeno'], office)
    assert not can_attend_tenant_desk(None, office) and not can_attend_tenant_desk(people['empleado'], None)
    office.is_active = False
    assert not can_attend_tenant_desk(people['empleado'], office)
    office.is_active = True


def test_without_a_real_secret_nothing_is_booked(office, app, monkeypatch):
    monkeypatch.setitem(app.config, 'SECRET_KEY', mt._DEVELOPMENT_SECRET)
    with pytest.raises(ContentError) as refused:
        mt.book(office, 'licencia-de-conducir', '2026-12-31', '08:00', 'Ana Ejemplo', '30111222', now=NOW)
    assert _code(refused) == ('appointments_unavailable', 503) and MunicipalTurno.query.count() == 0


def test_the_public_routes_list_book_and_cancel_and_never_show_who_booked(office, client):
    base = '/api/public/tenants/turnos-org/appointments'
    listed = client.get(base).get_json()
    assert listed['agendas'] == [{'id': 'licencia-de-conducir', 'name': 'Licencia de conducir', 'place': 'Av. Ejemplo 123', 'note': 'Traé tu documento.'}]
    assert listed['ui']['confirm'] == 'Confirmar turno'
    days = client.get(base + '/slots?agenda=licencia-de-conducir').get_json()['days']
    assert days and set(days[0]) == {'date', 'label', 'slots'} and set(days[0]['slots'][0]) == {'time', 'free'}
    assert client.get(base + '/slots?agenda=otra').status_code == 404 and client.get(base + '/slots?otra=1').status_code == 400
    slot = {'agenda': 'licencia-de-conducir', 'date': days[0]['date'], 'time': days[0]['slots'][0]['time']}
    assert client.post(base, json={**slot, 'name': 'Ana Ejemplo'}).status_code == 400
    # Like the rest of the public surface it may be called from the organization's own address: no session is used.
    made = client.post(base, json={**slot, 'name': 'Ana Ejemplo', 'document': '30111222'}, headers={'Origin': 'https://turnos.example.invalid'})
    assert made.status_code == 201 and set(made.get_json()['booking']) == {'code', 'agenda', 'date', 'label', 'time', 'place', 'note'}
    after = client.get(base + '/slots?agenda=licencia-de-conducir').get_json()['days'][0]['slots'][0]
    assert after == {'time': slot['time'], 'free': 1} and 'Ana' not in client.get(base + '/slots?agenda=licencia-de-conducir').get_data(as_text=True)
    twice = client.post(base, json={**slot, 'name': 'Ana Ejemplo', 'document': '30111222'})
    assert (twice.status_code, twice.get_json()['reason_code']) == (409, 'appointments_already_booked')
    code = made.get_json()['booking']['code']
    assert client.post(base + '/cancel', json={'code': code, 'document': '30111999'}).status_code == 404
    assert client.post(base + '/cancel', json={'code': code, 'document': '30111222'}).get_json() == {'cancelled': True}
    # The desk's routes are not for the public.
    for method, url in (('get', '/api/admin/tenants/turnos-org/appointments'), ('put', '/api/admin/tenants/turnos-org/appointments'),
                        ('get', '/api/admin/tenants/turnos-org/appointments/day?agenda=licencia-de-conducir&date=' + slot['date']),
                        ('post', '/api/admin/tenants/turnos-org/appointments/1/cancel')):
        assert getattr(client, method)(url, headers={'X-Chatboc-Knowledge': '1'}).status_code in (401, 403)


def test_a_link_handed_on_whatsapp_says_so_and_the_month_counts_where_bookings_began(office, client):
    assert mt.public_link(office) == 'https://www.chatboc.ar/t/turnos-org/turnos' and mt.public_link(office, whatsapp=True) == 'https://www.chatboc.ar/t/turnos-org/turnos?via=wa'
    assert mt.answer_text(office, 'turno', whatsapp=True).splitlines()[2] == 'Elegí día y horario acá: https://www.chatboc.ar/t/turnos-org/turnos?via=wa'
    assert mt.staff_month(office) == {'booked': 0, 'whatsapp': 0, 'cancelled': 0}
    base = '/api/public/tenants/turnos-org/appointments'
    days = client.get(base + '/slots?agenda=licencia-de-conducir').get_json()['days']
    slot = {'agenda': 'licencia-de-conducir', 'date': days[-1]['date'], 'time': days[-1]['slots'][0]['time']}
    assert client.post(base, json={**slot, 'name': 'Ana Ejemplo', 'document': '30111222', 'via': 'otra'}).status_code == 400
    first = client.post(base, json={**slot, 'name': 'Ana Ejemplo', 'document': '30111222', 'via': 'wa'})
    second = client.post(base, json={**slot, 'name': 'Bruno Ejemplo', 'document': '30111333'})
    assert (first.status_code, second.status_code) == (201, 201)
    assert sorted(row.origen for row in MunicipalTurno.query.all()) == ['web', 'whatsapp']
    mt.cancel(office, second.get_json()['booking']['code'], '30111333')
    assert mt.staff_month(office) == {'booked': 2, 'whatsapp': 1, 'cancelled': 1}
    # Last month's bookings are not this month's.
    assert mt.staff_month(office, now=datetime(2030, 1, 15, tzinfo=timezone.utc)) == {'booked': 0, 'whatsapp': 0, 'cancelled': 0}


def test_the_maintenance_fence_stops_bookings(office, client, app, monkeypatch):
    monkeypatch.setitem(app.config, 'CUTOVER_WRITER_FENCE_ENABLED', True)
    body = {'agenda': 'licencia-de-conducir', 'date': '2026-12-31', 'time': '08:00', 'name': 'Ana Ejemplo', 'document': '30111222'}
    assert client.post('/api/public/tenants/turnos-org/appointments', json=body).status_code == 503 and MunicipalTurno.query.count() == 0
