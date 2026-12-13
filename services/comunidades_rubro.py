"""The «Comunidades» line of business: consorcios, barrios cerrados and clubs.

A community is a group of people who share a place, its costs and its rules.
This module only declares the catalogue rows (existing ``rubro`` table, no new
schema) so organizations of this line can be created; everything else builds on it.
"""
from __future__ import annotations

ROOT = ("comunidades_root", "Soluciones para Comunidades",
        "Administración de consorcios, barrios cerrados y clubes.")
KINDS = (
    ("consorcios", "Consorcios y edificios",
     "Edificios en propiedad horizontal: expensas, reclamos, avisos y asambleas."),
    ("barrios_cerrados", "Barrios cerrados y countries",
     "Urbanizaciones con lotes, accesos, espacios comunes y expensas."),
    ("clubes", "Clubes y asociaciones",
     "Socios, cuotas, actividades y reserva de instalaciones."),
)
KEYS = (ROOT[0],) + tuple(kind[0] for kind in KINDS)


def ensure_comunidades_rubros(session):
    """Create or align the catalogue rows; idempotent. Returns {clave: created?}.

    The caller owns the commit. Existing rows keep their id and are only
    renamed/reparented, so anything already pointing at them stays valid.
    """
    from models import Rubro
    created = {}

    def ensure(clave, nombre, descripcion, padre_id):
        row = session.query(Rubro).filter_by(clave=clave).first()
        created[clave] = row is None
        if row is None:
            row = Rubro(clave=clave)
            session.add(row)
        row.nombre, row.descripcion, row.es_publico, row.padre_id = nombre, descripcion, True, padre_id
        session.flush()
        return row

    root = ensure(*ROOT, None)
    for clave, nombre, descripcion in KINDS:
        ensure(clave, nombre, descripcion, root.id)
    return created


# --- Organizations of this line -------------------------------------------------
# An organization of the communities line keeps the claims/surveys/CRM engine it
# already shares with government organizations (``tipo`` stays ``municipio``) and
# is told apart by ``vertical``. Nothing else in the platform has to branch on a
# fourth ``tipo``; presentation, vocabulary and modules read the line.
LINE = "comunidades"
LINE_LABEL = "Comunidades"
LINE_ALIASES = frozenset({"comunidad", "comunidades", "consorcio", "consorcios", "community", "communities"})


def requested_line(value) -> bool:
    """True when a creation request asks for the communities line by any of its names."""
    return isinstance(value, str) and value.strip().lower() in LINE_ALIASES


def is_comunidades(tenant) -> bool:
    return str(getattr(tenant, "vertical", "") or "").strip().lower() == LINE


def mark_tenant(session, tenant) -> None:
    """Make an organization part of the line. Idempotent; the caller commits."""
    from models import Rubro
    from sqlalchemy.orm.attributes import flag_modified
    tenant.vertical = LINE
    config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
    config["tenant_line"] = LINE
    tenant.configuracion = config
    flag_modified(tenant, "configuracion")
    rubro = session.query(Rubro).filter_by(clave="consorcios").first()
    if rubro is not None and hasattr(tenant, "rubro_id") and getattr(tenant, "rubro_id", None) is None:
        tenant.rubro_id = rubro.id
