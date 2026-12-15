"""Copy whole communities from one organization to another (platform support only).

Used to give a new administration a fully working example to explore before loading
its own buildings. Every row is re-created under the destination organization with its
references remapped; nothing points back to the source. Links to people outside this
module (who registered a payment, who issued a period) are dropped, and so are tickets,
council links and suppliers, which belong to other systems or carry secrets.
"""
from __future__ import annotations

from sqlalchemy import select

import models_comunidades as m
from services.comunidades import ComunidadError

# Order matters: a table comes after every table it points to.
ORDEN = (m.ComunidadUnidad, m.ComunidadPersona, m.ComunidadEspacio, m.ComunidadAviso, m.ComunidadLiquidacion,
         m.ComunidadGasto, m.ComunidadCargo, m.ComunidadPago, m.ComunidadReserva, m.ComunidadVotacion,
         m.ComunidadVoto, m.ComunidadSancion, m.ComunidadVisita, m.ComunidadEncomienda)
_PERSONAS_AJENAS = {"creado_por", "emitida_por", "registrado_por", "registrada_por", "revisada_por"}
MAX_FILAS = 20000


def _columnas(modelo):
    return [c for c in modelo.__table__.columns if c.name not in ("id", "tenant_id")]


def copiar(session, origen_tenant_id: int, destino_tenant_id: int, comunidad_ids=None) -> dict:
    if origen_tenant_id == destino_tenant_id:
        raise ComunidadError("copia_misma_organizacion")
    query = select(m.Comunidad).where(m.Comunidad.tenant_id == origen_tenant_id).order_by(m.Comunidad.id)
    if comunidad_ids:
        query = query.where(m.Comunidad.id.in_([int(i) for i in comunidad_ids]))
    origen = session.scalars(query).all()
    if not origen:
        raise ComunidadError("comunidad_no_encontrada", 404)
    existentes = set(session.scalars(select(m.Comunidad.nombre).where(m.Comunidad.tenant_id == destino_tenant_id)))
    mapa: dict[str, dict[int, int]] = {"com_comunidades": {}}
    copiadas, filas = [], 0
    for comunidad in origen:
        if comunidad.nombre in existentes:
            continue  # copying twice never duplicates a community
        nueva = m.Comunidad(tenant_id=destino_tenant_id, **{c.name: getattr(comunidad, c.name) for c in _columnas(m.Comunidad)})
        session.add(nueva)
        session.flush()
        mapa["com_comunidades"][comunidad.id] = nueva.id
        copiadas.append({"origen": comunidad.id, "destino": nueva.id, "nombre": comunidad.nombre})
    ids_origen = list(mapa["com_comunidades"])
    for modelo in ORDEN:
        tabla = modelo.__table__.name
        mapa[tabla] = {}
        if not ids_origen:
            break
        if "comunidad_id" in modelo.__table__.columns:
            filtro = modelo.comunidad_id.in_(ids_origen)
        else:  # votes hang from their vote
            filtro = modelo.votacion_id.in_(list(mapa.get("com_votaciones", {})) or [-1])
        for fila in session.scalars(select(modelo).where(modelo.tenant_id == origen_tenant_id, filtro).order_by(modelo.id)):
            filas += 1
            if filas > MAX_FILAS:
                raise ComunidadError("copia_demasiado_grande", 413)
            valores = {}
            for columna in _columnas(modelo):
                valor = getattr(fila, columna.name)
                if columna.name in _PERSONAS_AJENAS:
                    valor = None
                elif columna.foreign_keys and valor is not None:
                    destino_tabla = list(columna.foreign_keys)[0].column.table.name
                    if destino_tabla in mapa:
                        valor = mapa[destino_tabla].get(valor)
                        if valor is None and not columna.nullable:
                            break  # points to something not copied: skip the row
                    elif not columna.nullable:
                        break
                    else:
                        valor = None
                valores[columna.name] = valor
            else:
                nueva = modelo(tenant_id=destino_tenant_id, **valores)
                session.add(nueva)
                session.flush()
                mapa[tabla][fila.id] = nueva.id
    return {"copiadas": copiadas, "filas": sum(len(v) for k, v in mapa.items() if k != "com_comunidades")}
