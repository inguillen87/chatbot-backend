"""«Sin leer» means the same in the home, in the tray and in its filter, and reading a case lasts.

Before: the tray only counted as unread the cases somebody had already opened, so the home announced
unread cases and opening them showed an empty tray; and the mark of having read was deleted after a day.
"""
from datetime import timedelta

import pytest
from unittest.mock import patch

from app import db
from models import MunicipioTicket, TenantProfile, TicketComentario, TicketRealtimeState, User
from routes.backoffice import _inbox_summary_payload
from routes.ticket import get_tickets_del_usuario_logic
from services.ticket_realtime_state import build_ticket_collaboration_states, mark_ticket_read, prune_stale_ticket_realtime_states
from services.ticket_unread import unread_ticket_ids
from utils.time_utils import get_local_now


@pytest.fixture
def scene(client, app):
    def person(email, name):
        user = User(email=email, name=name, rol="admin", tipo_chat="municipio")
        user.set_password("pass")
        db.session.add(user)
        db.session.flush()
        return user

    admin, colleague = person("unread-a@test.com", "A"), person("unread-b@test.com", "B")
    tenant = TenantProfile(slug="unread-town", nombre="Town", tipo="municipio", municipio_id=admin.id)
    db.session.add(tenant)
    db.session.flush()
    cases = [
        MunicipioTicket(tenant_id=tenant.id, municipio_id=admin.id, pregunta=f"Caso {n}", estado="nuevo", nro_ticket=f"U-{n}")
        for n in range(4)
    ]
    db.session.add_all(cases)
    db.session.flush()
    never_opened, read, only_team, silent = cases
    messages = [
        TicketComentario(municipio_ticket_id=never_opened.id, comentario="¿Hay novedades?", es_admin=False),
        TicketComentario(municipio_ticket_id=read.id, comentario="Gracias", es_admin=False),
        TicketComentario(municipio_ticket_id=only_team.id, comentario="Lo estamos viendo", es_admin=True),
    ]
    db.session.add_all(messages)
    db.session.flush()
    mark_ticket_read(ticket_type="municipio", ticket_id=read.id, viewer_key=f"user:{admin.id}",
                     viewer_user_id=admin.id, last_read_comment_id=messages[1].id)
    db.session.commit()
    return {"app": app, "admin": admin, "colleague": colleague, "tenant": tenant, "never_opened": never_opened, "read": read,
            "ids": [case.id for case in cases]}


def _tray(scene, viewer, unread):
    with scene["app"].test_request_context(f"?unread={unread}&include=compact"), patch(
        "routes.ticket.get_current_tenant_profile", return_value=scene["tenant"]
    ):
        response = get_tickets_del_usuario_logic(viewer)
    assert response.status_code == 200
    return response.get_json()


def _home(scene, viewer):
    with scene["app"].test_request_context("?scope=municipio"):
        return _inbox_summary_payload(viewer, scene["tenant"], "test")


def test_the_home_the_tray_and_its_filter_agree(scene):
    summary = _home(scene, scene["admin"])
    tray = _tray(scene, scene["admin"], "unread")
    assert [row["id"] for row in tray["tickets"]] == [scene["never_opened"].id]
    assert tray["tickets"][0]["collaboration_state"]["has_unread"] is True
    assert summary["summary"]["unread"] == tray["pagination"]["total_items"] == 1
    view = next(item for item in summary["recommended_views"] if item["id"] == "unread")
    assert (view["count"], view["query"]) == (1, {"unread": True})


def test_read_cases_are_the_rest(scene):
    tray = _tray(scene, scene["admin"], "read")
    assert sorted(row["id"] for row in tray["tickets"]) == sorted(set(scene["ids"]) - {scene["never_opened"].id})
    assert all(row["collaboration_state"]["has_unread"] is False for row in tray["tickets"])


def test_what_one_member_read_is_still_unread_for_another(scene):
    assert unread_ticket_ids("municipio", scene["ids"], scene["colleague"].id) == {scene["never_opened"].id, scene["read"].id}
    assert unread_ticket_ids("municipio", scene["ids"], None) == set()


def test_having_read_a_case_lasts_longer_than_being_in_it(scene):
    week_ago = get_local_now() - timedelta(days=7)
    TicketRealtimeState.query.update({"last_presence_at": week_ago})
    db.session.add(TicketRealtimeState(ticket_type="municipio", ticket_id=scene["read"].id, viewer_key="anon:x",
                                       viewer_anon_id="x", presence_status="active", last_presence_at=week_ago))
    db.session.commit()
    # Whoever only passed by is forgotten; the mark of the team member stays.
    assert prune_stale_ticket_realtime_states() == 1
    db.session.commit()
    assert unread_ticket_ids("municipio", scene["ids"], scene["admin"].id) == {scene["never_opened"].id}
    # It is a memory of what was read, not somebody around the case.
    db.session.add(TicketComentario(municipio_ticket_id=scene["read"].id, comentario="Otra cosa", es_admin=False))
    db.session.commit()
    state = build_ticket_collaboration_states(ticket_type="municipio", ticket_ids=[scene["read"].id])[scene["read"].id]
    assert (state["active_viewers_count"], state["idle_viewers_count"], state["unread_viewer_count"]) == (0, 0, 0)
    assert unread_ticket_ids("municipio", scene["ids"], scene["admin"].id) == {scene["never_opened"].id, scene["read"].id}
