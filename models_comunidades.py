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
    # Monthly rate (percent) charged on overdue principal when a new period is issued; NULL = no interest.
    interes_mensual = db.Column(db.Numeric(6, 3), nullable=True)
    # What neighbours ask the chat for: how to pay (alias, CBU, holder, bank) and useful phones.
    datos = db.Column(db.JSON, nullable=True)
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
    # Who it is for: todos, propietarios or inquilinos. A segmented notice is shown only to a person of that role.
    destinatarios = db.Column(db.String(20), nullable=False, default="todos", server_default="todos")
    creado_por = db.Column(db.Integer, nullable=True)
    # A scheduled notice carries its future moment here: until then no neighbour sees it.
    publicado_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    # True while a scheduled notice still owes its WhatsApp messages; the 10-minute job clears it.
    avisar_pendiente = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_avisos_tenant_comunidad_fecha", "tenant_id", "comunidad_id", "publicado_en"),)


class ComunidadLiquidacion(db.Model):
    """One period of common costs of a community. A draft collects expenses; once issued it never changes."""
    __tablename__ = "com_liquidaciones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    periodo = db.Column(db.String(7), nullable=False)  # YYYY-MM
    estado = db.Column(db.String(20), nullable=False, default="borrador")
    vencimiento = db.Column(db.Date, nullable=True)
    total = db.Column(db.Numeric(14, 2), nullable=False, default=0)
    emitida_en = db.Column(db.DateTime(timezone=True), nullable=True)
    emitida_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("comunidad_id", "periodo", name="uq_com_liquidacion_comunidad_periodo"),
                      Index("ix_com_liquidaciones_tenant_comunidad", "tenant_id", "comunidad_id"))


class ComunidadGasto(db.Model):
    __tablename__ = "com_gastos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    liquidacion_id = db.Column(db.Integer, db.ForeignKey("com_liquidaciones.id"), nullable=False, index=True)
    concepto = db.Column(db.String(200), nullable=False)
    rubro = db.Column(db.String(40), nullable=False, default="otros")
    tipo = db.Column(db.String(20), nullable=False, default="ordinario")
    proveedor = db.Column(db.String(200), nullable=True)
    comprobante = db.Column(db.String(80), nullable=True)
    comprobante_url = db.Column(db.String(500), nullable=True)
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)


class ComunidadCargo(db.Model):
    """What one unit owes for one issued period: its share, fixed at the moment of issuing."""
    __tablename__ = "com_cargos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    liquidacion_id = db.Column(db.Integer, db.ForeignKey("com_liquidaciones.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False, index=True)
    coeficiente = db.Column(db.Numeric(9, 6), nullable=False)
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    # Interest for paying late, fixed when this period was issued. Never part of the base of later interest.
    interes = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default="0")
    # Fines billed with this period (see ComunidadSancion.liquidacion_id).
    multas = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default="0")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("liquidacion_id", "unidad_id", name="uq_com_cargo_liquidacion_unidad"),
                      Index("ix_com_cargos_tenant_comunidad", "tenant_id", "comunidad_id"))


class ComunidadPago(db.Model):
    """Money received from a unit. Never edited: a mistake is voided and recorded again."""
    __tablename__ = "com_pagos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False, index=True)
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    medio = db.Column(db.String(20), nullable=False, default="transferencia")
    referencia = db.Column(db.String(80), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="registrado")
    registrado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_pagos_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadEspacio(db.Model):
    """A shared place that units can book: SUM, parrilla, cancha."""
    __tablename__ = "com_espacios"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    nombre = db.Column(db.String(120), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="activo")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)


class ComunidadReserva(db.Model):
    __tablename__ = "com_reservas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    espacio_id = db.Column(db.Integer, db.ForeignKey("com_espacios.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False, index=True)
    fecha = db.Column(db.Date, nullable=False)
    turno = db.Column(db.String(10), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="confirmada")
    # «espacio:fecha:turno» while the booking stands, NULL once cancelled: the database itself
    # refuses two bookings of the same slot, however many requests arrive at once.
    clave = db.Column(db.String(60), nullable=True, unique=True)
    origen = db.Column(db.String(20), nullable=False, default="panel")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_reservas_tenant_comunidad_fecha", "tenant_id", "comunidad_id", "fecha"),)


class ComunidadVotacion(db.Model):
    __tablename__ = "com_votaciones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    pregunta = db.Column(db.String(300), nullable=False)
    opciones = db.Column(db.JSON, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="abierta")
    # Share of the building (by coefficient) that must take part for the result to count, and the
    # majority the winning option needs: "simple" (most weight) or "dos_tercios" of who took part.
    quorum_pct = db.Column(db.Numeric(5, 2), nullable=True)
    mayoria = db.Column(db.String(20), nullable=True)
    # Last day to vote, when the administration set one. After it nobody can vote; closing stays a human act.
    cierra_el = db.Column(db.Date, nullable=True)
    cerrada_en = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)


class ComunidadVoto(db.Model):
    """One vote per unit, weighted by the unit's coefficient at the moment of voting."""
    __tablename__ = "com_votos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    votacion_id = db.Column(db.Integer, db.ForeignKey("com_votaciones.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    opcion = db.Column(db.Integer, nullable=False)
    coeficiente = db.Column(db.Numeric(9, 6), nullable=False, default=0)
    origen = db.Column(db.String(20), nullable=False, default="panel")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("votacion_id", "unidad_id", name="uq_com_voto_votacion_unidad"),)


class ComunidadSancion(db.Model):
    """A warning or fine given to a unit, with its date and reason: the same record for everyone."""
    __tablename__ = "com_sanciones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False, index=True)
    tipo = db.Column(db.String(20), nullable=False, default="apercibimiento")
    motivo = db.Column(db.String(300), nullable=False)
    importe = db.Column(db.Numeric(14, 2), nullable=True)
    fecha = db.Column(db.Date, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="vigente")
    # The period whose statement charged this fine. Once set, the fine can no longer be voided.
    liquidacion_id = db.Column(db.Integer, db.ForeignKey("com_liquidaciones.id"), nullable=True)
    registrada_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)


class ComunidadEnlaceConsejo(db.Model):
    """A read-only link for the owners' council. Only a hash of the secret is kept."""
    __tablename__ = "com_enlaces_consejo"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    estado = db.Column(db.String(20), nullable=False, default="activo")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)


class ComunidadVisita(db.Model):
    """Someone a unit lets in: the list the entrance checks, and when they actually came in."""
    __tablename__ = "com_visitas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    nota = db.Column(db.String(200), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="autorizada")
    origen = db.Column(db.String(20), nullable=False, default="panel")
    ingreso_en = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_visitas_tenant_comunidad_fecha", "tenant_id", "comunidad_id", "fecha"),)


class ComunidadProveedor(db.Model):
    """A supplier of the administration, shared by all its communities. The CUIT identifies it."""
    __tablename__ = "com_proveedores"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    nombre = db.Column(db.String(200), nullable=False)
    cuit = db.Column(db.String(11), nullable=True)
    rubro = db.Column(db.String(40), nullable=True)
    telefono = db.Column(db.String(40), nullable=True)
    email = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("tenant_id", "cuit", name="uq_com_proveedor_tenant_cuit"),
                      Index("ix_com_proveedores_tenant", "tenant_id"))


class ComunidadFactura(db.Model):
    """A supplier's invoice for one community: loaded, approved, then charged to a period as an expense."""
    __tablename__ = "com_facturas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    proveedor_id = db.Column(db.Integer, db.ForeignKey("com_proveedores.id"), nullable=False)
    numero = db.Column(db.String(40), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    vencimiento = db.Column(db.Date, nullable=True)
    concepto = db.Column(db.String(200), nullable=False)
    rubro = db.Column(db.String(40), nullable=False, default="otros")
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    comprobante_url = db.Column(db.String(500), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="pendiente")
    motivo = db.Column(db.String(300), nullable=True)
    revisada_por = db.Column(db.Integer, nullable=True)
    revisada_en = db.Column(db.DateTime(timezone=True), nullable=True)
    gasto_id = db.Column(db.Integer, db.ForeignKey("com_gastos.id"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("tenant_id", "proveedor_id", "numero", name="uq_com_factura_proveedor_numero"),
                      Index("ix_com_facturas_tenant_comunidad", "tenant_id", "comunidad_id"))


class ComunidadEncomienda(db.Model):
    """A parcel the entrance received for a unit, until someone picks it up."""
    __tablename__ = "com_encomiendas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    descripcion = db.Column(db.String(200), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="en_porteria")
    recibida_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    retirada_en = db.Column(db.DateTime(timezone=True), nullable=True)
    retirada_por = db.Column(db.String(20), nullable=True)

    __table_args__ = (Index("ix_com_encomiendas_tenant_comunidad_estado", "tenant_id", "comunidad_id", "estado"),)


class ComunidadAvisoLectura(db.Model):
    """The first time a unit saw a notice (in the chat), so the administration knows who is informed."""
    __tablename__ = "com_aviso_lecturas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    aviso_id = db.Column(db.Integer, db.ForeignKey("com_avisos.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    canal = db.Column(db.String(20), nullable=False, default="chat")
    leido_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("aviso_id", "unidad_id", name="uq_com_aviso_lecturas_aviso_unidad"),
                      Index("ix_com_aviso_lecturas_tenant_aviso", "tenant_id", "aviso_id"))


class ComunidadAcceso(db.Model):
    """Which communities an employee of the administration may see or operate. Admins see all."""
    __tablename__ = "com_accesos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    nivel = db.Column(db.String(10), nullable=False, default="ver")
    creado_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (UniqueConstraint("user_id", "comunidad_id", name="uq_com_accesos_user_comunidad"),
                      Index("ix_com_accesos_tenant_user", "tenant_id", "user_id"))


class ComunidadPlanPago(db.Model):
    """A unit's debt split into monthly instalments. Payments keep going to the account as always;
    the plan only says how much is expected and when, and how far along the unit is."""
    __tablename__ = "com_planes_pago"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    deuda = db.Column(db.Numeric(14, 2), nullable=False)
    cuotas = db.Column(db.Integer, nullable=False)
    importe_cuota = db.Column(db.Numeric(14, 2), nullable=False)
    desde = db.Column(db.Date, nullable=False)
    primera = db.Column(db.Date, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="vigente")
    creado_por = db.Column(db.Integer, nullable=True)
    creado_en = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_planes_pago_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadObra(db.Model):
    """A work in the community (painting, a new pump, the pool) told from start to finish:
    what was decided, who does it, how far along it is, and photos from before, during and after."""
    __tablename__ = "com_obras"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    descripcion = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="planificada")
    avance = db.Column(db.Integer, nullable=False, default=0)
    presupuesto = db.Column(db.Numeric(14, 2), nullable=True)
    proveedor = db.Column(db.String(200), nullable=True)
    # The vote where the community decided it, when there was one.
    votacion_id = db.Column(db.Integer, db.ForeignKey("com_votaciones.id"), nullable=True)
    inicio = db.Column(db.Date, nullable=True)
    fin_estimado = db.Column(db.Date, nullable=True)
    terminada_en = db.Column(db.Date, nullable=True)
    # [{"ref": private reference, "momento": "antes|durante|despues", "fecha": iso}] and
    # [{"fecha": iso, "texto": str, "avance": int}]: appended, never rewritten.
    fotos = db.Column(db.JSON, nullable=True)
    novedades = db.Column(db.JSON, nullable=True)
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (Index("ix_com_obras_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadPublicacion(db.Model):
    """Marketplace vecinal: one neighbour sells, buys, gives away, swaps or lends something.

    The neighbour chooses to show their WhatsApp to the neighbours who can see the post, and
    who those are: their own community, or every community of the same administration.
    """
    __tablename__ = "com_publicaciones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=True)
    persona_id = db.Column(db.Integer, db.ForeignKey("com_personas.id"), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)
    categoria = db.Column(db.String(30), nullable=False, default="otros")
    titulo = db.Column(db.String(120), nullable=False)
    descripcion = db.Column(db.Text, nullable=True)
    precio = db.Column(db.Numeric(14, 2), nullable=True)
    alcance = db.Column(db.String(20), nullable=False, default="comunidad")
    estado = db.Column(db.String(20), nullable=False, default="publicada")
    # [{"ref": private reference}], and the units that showed interest or reported it.
    fotos = db.Column(db.JSON, nullable=True)
    interesados = db.Column(db.JSON, nullable=True)
    denuncias = db.Column(db.JSON, nullable=True)
    vence = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (Index("ix_com_publicaciones_tenant_estado", "tenant_id", "estado"),)


class ComunidadOficio(db.Model):
    """Red de oficios de confianza: a tradesperson that neighbours recommend to each other.

    Shared by every community of the administration, so one good plumber found in one building
    helps the next. Recommendations are kept one per unit, with stars and a short comment.
    """
    __tablename__ = "com_oficios"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    oficio = db.Column(db.String(30), nullable=False)
    telefono = db.Column(db.String(32), nullable=False)
    zona = db.Column(db.String(120), nullable=True)
    matricula = db.Column(db.String(60), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activo")
    # [{"unidad_id", "comunidad_id", "estrellas", "comentario", "fecha"}], and units that reported it.
    recomendaciones = db.Column(db.JSON, nullable=True)
    denuncias = db.Column(db.JSON, nullable=True)
    creado_por = db.Column(db.Integer, db.ForeignKey("com_personas.id"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (Index("ix_com_oficios_tenant_oficio", "tenant_id", "oficio"),
                      UniqueConstraint("tenant_id", "telefono", name="uq_com_oficios_tenant_telefono"))


class ComunidadDocumento(db.Model):
    """A document of the community (bylaws, minutes, insurance, plans) kept privately, shown to neighbours when chosen."""
    __tablename__ = "com_documentos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    categoria = db.Column(db.String(30), nullable=False, default="otros")
    archivo = db.Column(db.String(500), nullable=False)
    mime = db.Column(db.String(60), nullable=False)
    tamano = db.Column(db.Integer, nullable=False, default=0)
    visible_vecinos = db.Column(db.Boolean, nullable=False, default=True)
    estado = db.Column(db.String(20), nullable=False, default="vigente")
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_documentos_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadEvento(db.Model):
    """The community's agenda: assemblies, maintenance, water cuts, fumigation, gatherings."""
    __tablename__ = "com_eventos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    tipo = db.Column(db.String(20), nullable=False, default="otro")
    inicio = db.Column(db.DateTime(timezone=True), nullable=False)
    fin = db.Column(db.DateTime(timezone=True), nullable=True)
    lugar = db.Column(db.String(120), nullable=True)
    descripcion = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="vigente")
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_eventos_tenant_comunidad_inicio", "tenant_id", "comunidad_id", "inicio"),)


class ComunidadVencimiento(db.Model):
    """A recurring legal or technical duty of the building (fire extinguishers, tank cleaning, lifts, insurance)."""
    __tablename__ = "com_vencimientos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    tipo = db.Column(db.String(30), nullable=False)
    titulo = db.Column(db.String(200), nullable=False)
    vence = db.Column(db.Date, nullable=False)
    cada_meses = db.Column(db.Integer, nullable=True)
    proveedor = db.Column(db.String(200), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="vigente")
    # [{"fecha": iso, "nota": str, "comprobante": bool}]: every time it was done, appended.
    historial = db.Column(db.JSON, nullable=True)
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_vencimientos_tenant_vence", "tenant_id", "vence"),)


class ComunidadRegistro(db.Model):
    """A unit's vehicle (plate) or pet, registered by the neighbour, for the gate and the administration."""
    __tablename__ = "com_registros"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)
    nombre = db.Column(db.String(40), nullable=False)
    detalle = db.Column(db.String(120), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activo")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_registros_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadPresupuesto(db.Model):
    """One provider's quote for a work, so the community compares before deciding."""
    __tablename__ = "com_presupuestos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey("com_obras.id"), nullable=False)
    proveedor = db.Column(db.String(120), nullable=False)
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    plazo_dias = db.Column(db.Integer, nullable=True)
    garantia_meses = db.Column(db.Integer, nullable=True)
    detalle = db.Column(db.String(300), nullable=True)
    elegido = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_presupuestos_tenant_obra", "tenant_id", "obra_id"),)


class ComunidadBeneficio(db.Model):
    """Something a neighbourhood shop offers in exchange for participation points."""
    __tablename__ = "com_beneficios"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    comercio = db.Column(db.String(120), nullable=False)
    titulo = db.Column(db.String(120), nullable=False)
    detalle = db.Column(db.String(300), nullable=True)
    puntos = db.Column(db.Integer, nullable=False)
    cupo = db.Column(db.Integer, nullable=True)
    vence = db.Column(db.Date, nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activo")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_beneficios_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadCanje(db.Model):
    """One unit exchanging points for a benefit; the shop honours it with the code."""
    __tablename__ = "com_canjes"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    beneficio_id = db.Column(db.Integer, db.ForeignKey("com_beneficios.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    puntos = db.Column(db.Integer, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="pendiente")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    usado_en = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_com_canjes_tenant_comunidad", "tenant_id", "comunidad_id"),
                      Index("ix_com_canjes_unidad", "tenant_id", "unidad_id"))


class ComunidadActividad(db.Model):
    """A class or activity people sign up for: football school, yoga in the common room, a workshop."""
    __tablename__ = "com_actividades"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    detalle = db.Column(db.String(300), nullable=True)
    horario = db.Column(db.String(120), nullable=True)
    lugar = db.Column(db.String(120), nullable=True)
    a_cargo = db.Column(db.String(120), nullable=True)
    cupo = db.Column(db.Integer, nullable=True)
    cuota = db.Column(db.Numeric(14, 2), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activa")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_actividades_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadInscripcion(db.Model):
    """One person of a unit signed up for an activity (or waiting for a place)."""
    __tablename__ = "com_inscripciones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    actividad_id = db.Column(db.Integer, db.ForeignKey("com_actividades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="inscripta")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_inscripciones_tenant_actividad", "tenant_id", "actividad_id"),
                      Index("ix_com_inscripciones_unidad", "tenant_id", "unidad_id"))


class ComunidadPropuesta(db.Model):
    """An idea a neighbour puts forward for the community; others back it and the administration answers."""
    __tablename__ = "com_propuestas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    titulo = db.Column(db.String(120), nullable=False)
    detalle = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="abierta")
    respuesta = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (Index("ix_com_propuestas_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadApoyo(db.Model):
    """One unit backing one proposal (once)."""
    __tablename__ = "com_propuesta_apoyos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    propuesta_id = db.Column(db.Integer, db.ForeignKey("com_propuestas.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (db.UniqueConstraint("propuesta_id", "unidad_id", name="uq_com_propuesta_apoyo"),
                      Index("ix_com_propuesta_apoyos_tenant", "tenant_id", "propuesta_id"))


TABLES = (Comunidad.__table__, ComunidadUnidad.__table__, ComunidadPersona.__table__,
          ComunidadReclamo.__table__, ComunidadAviso.__table__, ComunidadLiquidacion.__table__,
          ComunidadGasto.__table__, ComunidadCargo.__table__, ComunidadPago.__table__,
          ComunidadEspacio.__table__, ComunidadReserva.__table__, ComunidadVotacion.__table__, ComunidadVoto.__table__,
          ComunidadSancion.__table__, ComunidadEnlaceConsejo.__table__, ComunidadVisita.__table__,
          ComunidadProveedor.__table__, ComunidadFactura.__table__,
          ComunidadEncomienda.__table__, ComunidadAvisoLectura.__table__, ComunidadAcceso.__table__,
          ComunidadPlanPago.__table__, ComunidadObra.__table__, ComunidadPublicacion.__table__, ComunidadOficio.__table__,
          ComunidadDocumento.__table__, ComunidadEvento.__table__,
          ComunidadVencimiento.__table__, ComunidadRegistro.__table__,
          ComunidadPropuesta.__table__, ComunidadApoyo.__table__, ComunidadPresupuesto.__table__,
          ComunidadBeneficio.__table__, ComunidadCanje.__table__,
          ComunidadActividad.__table__, ComunidadInscripcion.__table__)


class ComunidadEnvio(db.Model):
    """One WhatsApp template waiting to go (or gone) to one person because something happened:
    a payment was registered, a parcel arrived. Holds the person, never the phone number."""
    __tablename__ = "com_envios"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    persona_id = db.Column(db.Integer, db.ForeignKey("com_personas.id"), nullable=False)
    plantilla = db.Column(db.String(64), nullable=False)
    valores = db.Column(db.JSON, nullable=False)
    clave = db.Column(db.String(120), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="pendiente")
    motivo = db.Column(db.String(60), nullable=True)
    mensaje_id = db.Column(db.String(160), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)
    enviado_en = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "clave", name="uq_com_envios_tenant_clave"),
                      Index("ix_com_envios_tenant_estado", "tenant_id", "estado", "created_at"))
class ComunidadGestion(db.Model):
    """One collection step on a unit in arrears: a call, a message, an agreement. What was done,
    what the person committed to, and who did it — so chasing a debt leaves a trail."""
    __tablename__ = "com_gestiones"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    unidad_id = db.Column(db.Integer, db.ForeignKey("com_unidades.id"), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)
    resultado = db.Column(db.String(20), nullable=False)
    nota = db.Column(db.String(300), nullable=True)
    compromiso_fecha = db.Column(db.Date, nullable=True)
    compromiso_importe = db.Column(db.Numeric(14, 2), nullable=True)
    autor_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_gestiones_tenant_comunidad_unidad", "tenant_id", "comunidad_id", "unidad_id"),)


class ComunidadPregunta(db.Model):
    """A frequent question of one community and the answer the administration wrote for it.
    The assistant answers with these words only; `consultas` counts how often it was asked."""
    __tablename__ = "com_preguntas"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    pregunta = db.Column(db.String(200), nullable=False)
    respuesta = db.Column(db.String(800), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="activa")
    consultas = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_preguntas_tenant_comunidad", "tenant_id", "comunidad_id"),)


TABLES = (*TABLES, ComunidadEnvio.__table__, ComunidadGestion.__table__, ComunidadPregunta.__table__)


class ComunidadEmpleado(db.Model):
    """Someone who works for one community (caretaker, cleaning, security). A register, not a payroll."""
    __tablename__ = "com_empleados"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    nombre = db.Column(db.String(200), nullable=False)
    puesto = db.Column(db.String(30), nullable=False, default="encargado")
    ingreso = db.Column(db.Date, nullable=True)
    horario = db.Column(db.String(120), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="activa")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_empleados_tenant_comunidad", "tenant_id", "comunidad_id"),)


class ComunidadNovedadPersonal(db.Model):
    """Something that happened with an employee: leave, holidays, an absence, extra hours, a signed payslip handed in."""
    __tablename__ = "com_novedades_personal"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    empleado_id = db.Column(db.Integer, db.ForeignKey("com_empleados.id"), nullable=False)
    tipo = db.Column(db.String(30), nullable=False)
    desde = db.Column(db.Date, nullable=False)
    hasta = db.Column(db.Date, nullable=True)
    nota = db.Column(db.String(300), nullable=True)
    autor_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_novedades_personal_tenant_empleado", "tenant_id", "empleado_id", "desde"),)


TABLES = (*TABLES, ComunidadEmpleado.__table__, ComunidadNovedadPersonal.__table__)


class ComunidadFondoMovimiento(db.Model):
    """What the monthly settlements do not say about the reserve fund: what it held at the start and what was spent."""
    __tablename__ = "com_fondo_movimientos"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenant_profile.id"), nullable=False)
    comunidad_id = db.Column(db.Integer, db.ForeignKey("com_comunidades.id"), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)  # saldo_inicial | uso
    fecha = db.Column(db.Date, nullable=False)
    concepto = db.Column(db.String(200), nullable=False)
    comprobante = db.Column(db.String(80), nullable=True)
    importe = db.Column(db.Numeric(14, 2), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default="registrado")
    registrado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_com_fondo_mov_tenant_comunidad", "tenant_id", "comunidad_id"),)


TABLES = (*TABLES, ComunidadFondoMovimiento.__table__)
