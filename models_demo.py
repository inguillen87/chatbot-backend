"""Demo links sent to prospects. Counters only: who opened one is never recorded."""
from datetime import datetime, timezone

from database import db


class DemoEnlace(db.Model):
    __tablename__ = "demo_enlaces"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(12), nullable=False, unique=True)
    sector = db.Column(db.String(20), nullable=False)
    datos = db.Column(db.JSON, nullable=False)
    # Who the platform team made it for. Internal: it never travels in the link.
    cliente = db.Column(db.String(120), nullable=True)
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    aperturas = db.Column(db.Integer, nullable=False, default=0)
    pruebas = db.Column(db.Integer, nullable=False, default=0)
    contactos = db.Column(db.Integer, nullable=False, default=0)
    ultima_apertura = db.Column(db.DateTime(timezone=True), nullable=True)
    estado = db.Column(db.String(12), nullable=False, default="activo")


class DemoUso(db.Model):
    """How many times each demo was opened, tried and led to a contact, per day. Totals only."""
    __tablename__ = "demo_uso"

    id = db.Column(db.Integer, primary_key=True)
    dia = db.Column(db.Date, nullable=False)
    sector = db.Column(db.String(20), nullable=False)
    aperturas = db.Column(db.Integer, nullable=False, default=0)
    pruebas = db.Column(db.Integer, nullable=False, default=0)
    contactos = db.Column(db.Integer, nullable=False, default=0)

    __table_args__ = (db.UniqueConstraint("dia", "sector", name="uq_demo_uso_dia_sector"),)


class DemoContacto(db.Model):
    """Someone asked to be called after a demo. Only what they typed for that purpose; deleted from the panel."""
    __tablename__ = "demo_contactos"

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(80), nullable=False)
    telefono = db.Column(db.String(20), nullable=False)
    sector = db.Column(db.String(20), nullable=False)
    demo = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class PlataformaPush(db.Model):
    """A device of the platform team that asked to be notified. The address its browser gave, nothing else."""
    __tablename__ = "plataforma_push"

    id = db.Column(db.Integer, primary_key=True)
    endpoint = db.Column(db.String(1000), nullable=False, unique=True)
    user_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class EquipoPush(db.Model):
    """A device of one institution's team that asked to be notified. What its browser gave to receive notices, nothing else."""
    __tablename__ = "equipo_push"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, nullable=False, index=True)
    endpoint = db.Column(db.String(1000), nullable=False)
    # The browser's public key and shared secret for this subscription: only that browser can read a notice.
    p256dh = db.Column(db.String(100), nullable=False)
    auth = db.Column(db.String(40), nullable=False)
    user_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    avisado_en = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (db.UniqueConstraint("tenant_id", "endpoint", name="uq_equipo_push_tenant_endpoint"),)
