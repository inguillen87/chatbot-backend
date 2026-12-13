"""Communities line: consorcios, barrios cerrados and clubs.

Additive tables only. A community belongs to one organization (the administración);
its units are the things costs are split across (departamento, lote, socio).
"""
from datetime import datetime, timezone

from database import db
from sqlalchemy import UniqueConstraint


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


TABLES = (Comunidad.__table__, ComunidadUnidad.__table__, ComunidadPersona.__table__)
