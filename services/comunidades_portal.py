"""Portal del vecino, phase 1: a personal link that opens «Mis lugares».

The phone number is the neighbour's identity, as in the chat. The assistant hands out a
signed link (two weeks) for that number; it opens every building, gated community or club
where the number is registered, each with its account, «Cuentas claras», notices, open
claims, bookings and open votes. Nobody else's data is ever part of it. When a person is
removed by the administration, their places disappear from the portal at once.
"""
from __future__ import annotations

from datetime import date

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select

from models import MunicipioTicket
from models_comunidades import Comunidad, ComunidadAviso, ComunidadReclamo
from services.comunidades import ComunidadError, hoy_local, personas_por_telefono, telefono_normalizado

DURACION = 14 * 24 * 3600
EMERGENCIAS_AR = [{"nombre": "Emergencias", "telefono": "911"}, {"nombre": "Emergencias médicas", "telefono": "107"},
                  {"nombre": "Bomberos", "telefono": "100"}]
_SAL = "comunidades-portal-v1"


def _firma() -> URLSafeTimedSerializer:
    secreto = current_app.config.get("SECRET_KEY") or current_app.secret_key
    if not secreto:
        raise ComunidadError("portal_no_disponible", 503)
    return URLSafeTimedSerializer(secreto, salt=_SAL)


def token(tenant_id: int, telefono: str) -> str:
    digitos = telefono_normalizado(telefono)
    if not digitos:
        raise ComunidadError("portal_telefono_invalido")
    return _firma().dumps([int(tenant_id), digitos])


def enlace(tenant_id: int, telefono: str) -> str:
    base = str(current_app.config.get("PUBLIC_FRONTEND_URL") or current_app.config.get("FRONTEND_URL") or "").split(",")[0].strip().rstrip("/")
    if not base.startswith("https://"):
        base = "https://www.chatboc.ar"
    return f"{base}/vecino/{token(tenant_id, telefono)}"


def _abrir(valor) -> tuple[int, str]:
    if not isinstance(valor, str) or not 10 <= len(valor) <= 300:
        raise ComunidadError("enlace_no_valido", 404)
    try:
        datos = _firma().loads(valor, max_age=DURACION)
    except SignatureExpired:
        raise ComunidadError("enlace_vencido", 410) from None
    except BadSignature:
        raise ComunidadError("enlace_no_valido", 404) from None
    if not (isinstance(datos, list) and len(datos) == 2 and type(datos[0]) is int and isinstance(datos[1], str)):
        raise ComunidadError("enlace_no_valido", 404)
    return datos[0], datos[1]


def _lugar(session, tenant_id: int, item: dict, hoy: date) -> dict:
    from services import comunidades_cuentas as cuentas
    from services.comunidades_planes import del_vecino
    from services.comunidades_porteria import datos as datos_comunidad, texto_como_pagar
    from services.comunidades_operacion import CERRADOS
    from services.comunidades_vecino import vista
    from services.comunidades_vida import reservas, votaciones
    c, u = item["comunidad_id"], item["unidad_id"]
    comunidad = session.get(Comunidad, c)
    v = vista(session, tenant_id, c, u, hoy=hoy)
    por_tipo = {m["tipo"]: m for m in v["mensajes"]}
    avisos = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id,
        ComunidadAviso.comunidad_id == c, ComunidadAviso.estado == "publicado")
        .order_by(ComunidadAviso.publicado_en.desc()).limit(5)).all()
    reclamos = session.execute(select(MunicipioTicket.asunto, MunicipioTicket.nro_ticket, MunicipioTicket.estado, MunicipioTicket.fecha)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.unidad_id == u, MunicipioTicket.tenant_id == tenant_id)
        .order_by(MunicipioTicket.id.desc()).limit(8)).all()
    datos = datos_comunidad(session, tenant_id, c)
    try:
        plan = del_vecino(session, tenant_id, u)
    except Exception:
        plan = None
    abiertas = votaciones(session, tenant_id, c, solo_abiertas=True)
    return {
        "comunidad_id": c, "unidad_id": u, "comunidad": comunidad.nombre, "tipo": comunidad.tipo, "moneda": comunidad.moneda,
        "unidad": item["unidad"], "rol": item["rol"],
        "cuenta": {"saldo": v["saldo"], "texto": por_tipo.get("estado_de_cuenta", {}).get("texto"),
                   "explicada": por_tipo.get("expensa_explicada", {}).get("texto"),
                   "como_pagar": texto_como_pagar(datos["pago"]),
                   "plan": None if not plan or plan["estado"] != "vigente" else
                       {key: plan[key] for key in ("cuotas", "importe_cuota", "cuotas_pagadas", "atrasado", "proxima")}},
        "cuentas_claras": cuentas.token(tenant_id, c),
        "avisos": [{"id": a.id, "titulo": a.titulo, "cuerpo": a.cuerpo, "publicado_en": a.publicado_en.isoformat() if a.publicado_en else None}
                   for a in avisos],
        "reclamos": [{"asunto": asunto or "Reclamo", "numero": str(nro)[:8], "abierto": str(estado or "").strip().lower() not in CERRADOS,
                      "estado": estado, "fecha": fecha.isoformat() if fecha else None} for asunto, nro, estado, fecha in reclamos],
        "reservas": [{"espacio": r["espacio"], "fecha": r["fecha"], "turno": r["turno_texto"]} for r in reservas(session, tenant_id, c, unidad_id=u)][:5],
        "votaciones": [{"pregunta": x["pregunta"], "participacion_pct": x.get("participacion_pct")} for x in abiertas][:5],
        "telefonos": datos["telefonos"] + (EMERGENCIAS_AR if comunidad.pais == "AR" else []),
    }


def vista_portal(session, valor) -> dict:
    tenant_id, telefono = _abrir(valor)
    quien = [item for item in personas_por_telefono(session, tenant_id, telefono) if item["unidad_id"] is not None]
    if not quien:
        raise ComunidadError("portal_sin_lugares", 404)
    hoy = hoy_local()
    from models import TenantProfile
    tenant = session.get(TenantProfile, tenant_id)
    return {"portal": {"nombre": quien[0]["nombre"].split(" ")[0], "administracion": getattr(tenant, "nombre", None),
                       "lugares": [_lugar(session, tenant_id, item, hoy) for item in quien[:8]]}}
