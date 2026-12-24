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
