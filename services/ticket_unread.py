"""Whether a case has something its team member has not read yet.

One definition for the home, the tray and its filter: the last message *from the person* is newer than
the last one this team member has read.  A case nobody opened is unread, which is what the tray used to
miss; an answer of the team does not make a case unread.
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import and_, func, or_

from models import TicketComentario, TicketRealtimeState, db


def _comment_column(ticket_type: str):
    return TicketComentario.municipio_ticket_id if ticket_type == "municipio" else TicketComentario.pyme_ticket_id


def unread_for_viewer_condition(ticket_id_column, ticket_type: str, viewer_user_id: Any):
    """SQL condition over the cases table, for filters and counts."""
    last_message = (
        db.session.query(func.max(TicketComentario.id))
        .filter(_comment_column(ticket_type) == ticket_id_column, TicketComentario.es_admin.is_(False))
        .correlate(ticket_id_column.class_)
        .scalar_subquery()
    )
    last_read = (
        db.session.query(func.max(TicketRealtimeState.last_read_comment_id))
        .filter(
            TicketRealtimeState.ticket_type == ticket_type,
            TicketRealtimeState.ticket_id == ticket_id_column,
            TicketRealtimeState.viewer_user_id == viewer_user_id,
        )
        .correlate(ticket_id_column.class_)
        .scalar_subquery()
    )
    return and_(last_message.isnot(None), or_(last_read.is_(None), last_read < last_message))


def unread_ticket_ids(ticket_type: str, ticket_ids: Iterable[int], viewer_user_id: Any) -> set[int]:
    """The ones, of these cases, with something this viewer has not read. Two queries whatever the amount."""
    ids = sorted({int(ticket_id) for ticket_id in ticket_ids if ticket_id is not None})
    if not ids or not viewer_user_id:
        return set()
    column = _comment_column(ticket_type)
    unread: set[int] = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        last_message = dict(
            db.session.query(column, func.max(TicketComentario.id))
            .filter(column.in_(chunk), TicketComentario.es_admin.is_(False))
            .group_by(column).all()
        )
        last_read = dict(
            db.session.query(TicketRealtimeState.ticket_id, func.max(TicketRealtimeState.last_read_comment_id))
            .filter(
                TicketRealtimeState.ticket_type == ticket_type,
                TicketRealtimeState.ticket_id.in_(chunk),
                TicketRealtimeState.viewer_user_id == viewer_user_id,
            )
            .group_by(TicketRealtimeState.ticket_id).all()
        )
        unread.update(int(key) for key, message in last_message.items() if (last_read.get(key) or 0) < message)
    return unread
