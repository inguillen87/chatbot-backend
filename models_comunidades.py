"""Communities line: consorcios, barrios cerrados and clubs.

Additive tables only. A community belongs to one organization (the administración);
its units are the things costs are split across (departamento, lote, socio).
"""
from datetime import datetime, timezone

from database import db
from sqlalchemy import Index, UniqueConstraint


def _utc_now():
    return datetime.now(timezone.utc)


class Comunidad(db.Model):
    __tablename__ = "com_comunidades"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False, index=True)
    tipo = db.Column(db.String(30), nullable=False, default="consorcio")
    nombre = db.Column(db.String(200), nullable=False)
    direccion = db.Column(db.String(300), nullable=True)
    localidad = db.Column(db.String(120), nullable=True)
    pais = db.Column(db.String(2), nullable=False, default="AR")
    moneda = db.Column(db.String(3), nullable=False, default="ARS")
    zona_horaria = db.Column(db.String(64), nullable=False, default="America/Argentina/Buenos_Aires")
    estado = db.Column(db.String(20), nullable=False, default="activa")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (UniqueConstraint("tenant_id", "nombre", name="uq_com_comunidad_tenant_nombre"),)


class ComunidadUnidad(db.Model):
    __tablename__ = "com_unidades"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False, index=True)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    codigo = db.Column(db.String(40), nullable=False)
    tipo = db.Column(db.String(30), nullable=False, default="departamento")
    piso = db.Column(db.String(20), nullable=True)
    # Share of common costs as a percentage with six decimals (12.345678 = 12.345678 %).
    coeficiente = db.Column(db.Numeric(9, 6), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activa")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (UniqueConstraint("comunidad_id", "codigo", name="uq_com_unidad_comunidad_codigo"),)


class ComunidadPersona(db.Model):
    __tablename__ = "com_personas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False, index=True)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=True, index=True)
    nombre = db.Column(db.String(200), nullable=False)
    rol = db.Column(db.String(30), nullable=False, default="propietario")
    telefono = db.Column(db.String(32), nullable=True)
    email = db.Column(db.String(254), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activa")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (Index("ix_com_personas_tenant_telefono", "tenant_id", "telefono"),)


class ComunidadReclamo(db.Model):
    """Which community (and unit, when known) a claim of the organization belongs to.

    The claim itself stays in the platform's ticket engine; this row only places it.
    """
    __tablename__ = "com_reclamos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    ticket_id = db.Column(db.Integer, db.ForeignKey("municipio_ticket.id"), nullable=False, unique=True)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=True, index=True)
    persona_id = db.Column(db.Integer, db.ForeignKey("com_personas.id"), nullable=True)
    origen = db.Column(db.String(20), nullable=False, default="panel")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_reclamos_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadAviso(db.Model):
    """A notice from the administration to one community."""
    __tablename__ = "com_avisos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    cuerpo = db.Column(db.Text, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="publicado")
    creado_por = db.Column(db.Integer, nullable=True)
    publicado_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_avisos_tenant_comunidad_fecha", "tenant_id", "comunidad_id", "publicado_en"),)


TABLES = (Comunidad.__table__, ComunidadUnidad.__table__, ComunidadPersona.__table__,
          ComunidadReclamo.__table__, ComunidadAviso.__table__)
