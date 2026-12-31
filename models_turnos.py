"""Appointments a municipality offers for its procedures («turnos»). Additive table only."""
from datetime import datetime, timezone

from database import db
from sqlalchemy import Index


def _utc_now():
    return datetime.now(timezone.utc)


class MunicipalTurno(db.Model):
    """One booked appointment.

    It keeps as little of the person as the desk needs to recognise them: the name they typed and the last
    three digits of their document. The whole document is never stored; `documento_hash` is a keyed digest
    used only to refuse a second standing booking by the same person.
    """
    __tablename__ = "mun_turnos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    agenda = db.Column(db.String(40), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    hora = db.Column(db.String(5), nullable=False)
    nombre = db.Column(db.String(80), nullable=False)
    documento_fin = db.Column(db.String(3), nullable=False)
    documento_hash = db.Column(db.String(64), nullable=False)
    # What the person shows at the desk and uses to cancel.
    codigo = db.Column(db.String(8), nullable=False, unique=True)
    estado = db.Column(db.String(12), nullable=False, default="confirmado")
    # «tenant:agenda:fecha:hora:puesto» while the booking stands, NULL once cancelled or past: the database
    # itself refuses to overbook a slot, however many requests arrive at once.
    clave = db.Column(db.String(90), nullable=True, unique=True)
    # «tenant:agenda:persona» while the booking stands: one standing booking per person and agenda.
    persona = db.Column(db.String(120), nullable=True, unique=True)
    origen = db.Column(db.String(12), nullable=False, default="web")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_mun_turnos_tenant_agenda_fecha", "tenant_id", "agenda", "fecha"),)
