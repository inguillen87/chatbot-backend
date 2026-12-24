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


def _raiz_api() -> str:
    from flask import has_request_context, request
    raiz = str(request.url_root or "").rstrip("/") if has_request_context() else ""
    return raiz if raiz.startswith("https://") else (raiz or "https://api.chatboc.ar")


def _whatsapp(session, tenant_id: int, comunidad_id: int):
    from services.comunidades_numeros import numero_de_comunidad
    return numero_de_comunidad(session, tenant_id, comunidad_id)


def _lugar(session, tenant_id: int, item: dict, hoy: date) -> dict:
    from services import comunidades_cuentas as cuentas
    from services.comunidades_planes import del_vecino
    from services.comunidades_porteria import datos as datos_comunidad, texto_como_pagar
    from services.comunidades_operacion import CERRADOS
    from services.comunidades_vecino import vista
    from services import comunidades_actividades as actividades
    from services import comunidades_beneficios as beneficios
    from services.comunidades_propuestas import de_comunidad as propuestas_de
    from services.comunidades_vida import reservas, visitas_de_unidad as visitas_de, votaciones
    c, u = item["comunidad_id"], item["unidad_id"]
    comunidad = session.get(Comunidad, c)
    from services.comunidades_operacion import aviso_a_la_vista, avisos_para
    v = vista(session, tenant_id, c, u, hoy=hoy, rol=item.get("rol"))
    por_tipo = {m["tipo"]: m for m in v["mensajes"]}
    avisos = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id,
        ComunidadAviso.comunidad_id == c, ComunidadAviso.estado == "publicado", aviso_a_la_vista(), avisos_para(item.get("rol")))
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
    from models_comunidades import ComunidadAvisoLectura, ComunidadVoto
    from services.comunidades_participacion import participacion
    from services.comunidades_obras import obras as obras_de
    from services.comunidades_documentos import documentos as documentos_de, eventos as eventos_de
    from services.comunidades_porteria import codigo_retiro, pendientes as pendientes_de
    from services.comunidades_registros import de_unidad as registros_de
    abiertas = votaciones(session, tenant_id, c, solo_abiertas=True)[:5]
    mis_votos = dict(session.execute(select(ComunidadVoto.votacion_id, ComunidadVoto.opcion).where(
        ComunidadVoto.tenant_id == tenant_id, ComunidadVoto.unidad_id == u,
        ComunidadVoto.votacion_id.in_([x["id"] for x in abiertas] or [-1]))).all())
    leidos = set(session.scalars(select(ComunidadAvisoLectura.aviso_id).where(
        ComunidadAvisoLectura.unidad_id == u, ComunidadAvisoLectura.aviso_id.in_([a.id for a in avisos] or [-1]))))
    return {
        "comunidad_id": c, "unidad_id": u, "comunidad": comunidad.nombre, "tipo": comunidad.tipo, "moneda": comunidad.moneda,
        "unidad": item["unidad"], "rol": item["rol"],
        "whatsapp": _whatsapp(session, tenant_id, c),
        "cuenta": {"saldo": v["saldo"], "texto": por_tipo.get("estado_de_cuenta", {}).get("texto"),
                   "explicada": por_tipo.get("expensa_explicada", {}).get("texto"),
                   "como_pagar": texto_como_pagar(datos["pago"]),
                   "plan": None if not plan or plan["estado"] != "vigente" else
                       {key: plan[key] for key in ("cuotas", "importe_cuota", "cuotas_pagadas", "atrasado", "proxima")}},
        "cuentas_claras": cuentas.token(tenant_id, c),
        "avisos": [{"id": a.id, "titulo": a.titulo, "cuerpo": a.cuerpo, "publicado_en": a.publicado_en.isoformat() if a.publicado_en else None,
                    "leido": a.id in leidos}
                   for a in avisos],
        "reclamos": [{"asunto": asunto or "Reclamo", "numero": str(nro)[:8], "abierto": str(estado or "").strip().lower() not in CERRADOS,
                      "estado": estado, "fecha": fecha.isoformat() if fecha else None} for asunto, nro, estado, fecha in reclamos],
        "reservas": [{"espacio": r["espacio"], "fecha": r["fecha"], "turno": r["turno_texto"]} for r in reservas(session, tenant_id, c, unidad_id=u)][:5],
        # Open votes show the options and this unit's choice, never the running count, so nobody is swayed.
        "votaciones": [{"id": x["id"], "pregunta": x["pregunta"], "participacion_pct": x.get("participacion_pct"),
                        "opciones": [o["texto"] for o in x["opciones"]], "mi_voto": mis_votos.get(x["id"]),
                        "mayoria_texto": x.get("mayoria_texto")} for x in abiertas],
        "paquetes": [{"id": p["id"], "descripcion": p["descripcion"], "recibida_en": p["recibida_en"], "codigo": codigo_retiro(p["id"])}
                     for p in pendientes_de(session, tenant_id, c, unidad_id=u)][:6],
        "registros": registros_de(session, tenant_id, u),
        "visitas": visitas_de(session, tenant_id, u, hoy=hoy),
        "propuestas": propuestas_de(session, tenant_id, c, unidad_id=u),
        "actividades": actividades.de_comunidad(session, tenant_id, c, unidad_id=u),
        "beneficios": beneficios.de_comunidad(session, tenant_id, c, hoy=hoy),
        "canjes": beneficios.canjes_de_unidad(session, tenant_id, u),
        "documentos": documentos_de(session, tenant_id, c, solo_vecinos=True)[:20],
        "eventos": eventos_de(session, tenant_id, c, limite=8),
        "calendario": _raiz_api() + f"/api/v1/comunidades/calendario/{cuentas.token(tenant_id, c)}.ics",
        "obras": [o for o in obras_de(session, tenant_id, c, limite=8) if o["estado"] != "suspendida"][:6],
        "participacion": participacion(session, tenant_id, c, u, hoy=hoy, saldo=v["saldo"]),
        "telefonos": datos["telefonos"] + (EMERGENCIAS_AR if comunidad.pais == "AR" else []),
    }


def _mi_lugar(session, valor, data) -> tuple[int, dict]:
    """The place a portal action is about, checked against the link's own number."""
    tenant_id, telefono = _abrir(valor)
    comunidad_id = data.get("comunidad_id") if isinstance(data, dict) else None
    if type(comunidad_id) is not int:
        raise ComunidadError("portal_campo_invalido")
    item = next((i for i in personas_por_telefono(session, tenant_id, telefono)
                 if i["comunidad_id"] == comunidad_id and i["unidad_id"] is not None), None)
    if item is None:
        raise ComunidadError("portal_sin_lugares", 404)
    return tenant_id, item


def votar(session, valor, data) -> dict:
    """The neighbour votes from the portal, for their own unit; voting again changes the choice."""
    from services import comunidades_vida as vida
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "votacion_id", "opcion"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    votacion_id = data.get("votacion_id")
    if type(votacion_id) is not int:
        raise ComunidadError("portal_campo_invalido")
    vida.votar(session, tenant_id, item["comunidad_id"], votacion_id,
               {"unidad_id": item["unidad_id"], "opcion": data.get("opcion")}, origen="portal")
    return {"lugar": _lugar(session, tenant_id, item, hoy_local())}


def _personas(session, tenant_id: int, valor) -> set[int]:
    _, telefono = _abrir(valor)
    return {i["persona_id"] for i in personas_por_telefono(session, tenant_id, telefono)}


def mercado(session, valor, comunidad_id) -> dict:
    from services import comunidades_mercado as m
    tenant_id, item = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return m.mercado(session, tenant_id, item["comunidad_id"], item["unidad_id"], _personas(session, tenant_id, valor))


def mercado_publicar(session, valor, data) -> dict:
    from services import comunidades_mercado as m
    tenant_id, item = _mi_lugar(session, valor, data)
    return m.publicar(session, tenant_id, item, data)


def mercado_accion(session, valor, publicacion_id: int, data) -> dict:
    """«Me interesa», «Denunciar», or the owner's «Reservada», «Cerrar» and «Renovar»."""
    from services import comunidades_mercado as m
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "accion"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    accion = data.get("accion")
    if accion == "interes":
        return m.interes(session, tenant_id, item, publicacion_id)
    if accion == "denunciar":
        return m.denunciar(session, tenant_id, item, publicacion_id)
    return m.cambiar_mia(session, tenant_id, _personas(session, tenant_id, valor), publicacion_id, accion)


def mercado_foto(session, valor, comunidad_id, publicacion_id: int, contenido) -> dict:
    from services import comunidades_mercado as m
    tenant_id, _ = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return m.agregar_foto(session, tenant_id, _personas(session, tenant_id, valor), publicacion_id, contenido)


def mercado_ver_foto(session, valor, comunidad_id: int, publicacion_id: int, n: int) -> dict:
    from services import comunidades_mercado as m
    tenant_id, item = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return m.ver_foto(session, tenant_id, item["comunidad_id"], _personas(session, tenant_id, valor), publicacion_id, n)


def oficios(session, valor, comunidad_id, oficio=None) -> dict:
    from services import comunidades_oficios as o
    tenant_id, item = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return o.red(session, tenant_id, item["unidad_id"], oficio=oficio)


def oficios_recomendar(session, valor, data) -> dict:
    from services import comunidades_oficios as o
    tenant_id, item = _mi_lugar(session, valor, data)
    return o.recomendar(session, tenant_id, item, data)


def oficios_denunciar(session, valor, oficio_id: int, data) -> dict:
    from services import comunidades_oficios as o
    tenant_id, item = _mi_lugar(session, valor, data)
    return o.denunciar(session, tenant_id, item, oficio_id)


def documento_vecino(session, valor, comunidad_id: int, documento_id: int) -> dict:
    from services.comunidades_documentos import abrir
    tenant_id, item = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return abrir(session, tenant_id, item["comunidad_id"], documento_id, vecino=True)


def registrar(session, valor, data) -> dict:
    from services.comunidades_registros import agregar
    tenant_id, item = _mi_lugar(session, valor, data)
    return agregar(session, tenant_id, item["comunidad_id"], item["unidad_id"], data)


def proponer(session, valor, data) -> dict:
    """A neighbour puts an idea forward for their own community."""
    from services import comunidades_propuestas as propuestas
    tenant_id, item = _mi_lugar(session, valor, data)
    hecha = propuestas.proponer(session, tenant_id, item["comunidad_id"], item["unidad_id"], data)
    return {"propuesta": hecha, "lugar": _lugar(session, tenant_id, item, hoy_local())}


def apoyar_propuesta(session, valor, propuesta_id: int, data) -> dict:
    from services import comunidades_propuestas as propuestas
    if not isinstance(data, dict) or set(data) - {"comunidad_id"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    return {"propuesta": propuestas.apoyar(session, tenant_id, item["comunidad_id"], item["unidad_id"], propuesta_id)}


def canjear(session, valor, beneficio_id: int, data) -> dict:
    """A neighbour exchanges their unit's points for a benefit and gets the code for the shop."""
    from services import comunidades_beneficios as beneficios
    if not isinstance(data, dict) or set(data) - {"comunidad_id"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    hecho = beneficios.canjear(session, tenant_id, item["comunidad_id"], item["unidad_id"], beneficio_id)
    return {"canje": hecho, "lugar": _lugar(session, tenant_id, item, hoy_local())}


def inscribir(session, valor, actividad_id: int, data) -> dict:
    """A neighbour signs up someone of their own unit (by default, themselves) for an activity."""
    from services import comunidades_actividades as actividades
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "nombre"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    return {"actividad": actividades.inscribir(session, tenant_id, item["comunidad_id"], item["unidad_id"], actividad_id,
                                                data.get("nombre") or item.get("nombre"))}


def baja_actividad(session, valor, actividad_id: int, inscripcion_id: int, data) -> dict:
    from services import comunidades_actividades as actividades
    if not isinstance(data, dict) or set(data) - {"comunidad_id"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    return {"actividad": actividades.baja(session, tenant_id, item["comunidad_id"], actividad_id, inscripcion_id,
                                          unidad_id=item["unidad_id"])["actividad"]}


MAX_VISITAS_PENDIENTES = 15


def autorizar_visita(session, valor, data) -> dict:
    """The neighbour lets someone in from the portal, for their own unit, and gets the pass to share."""
    from services import comunidades_vida as vida
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "nombre", "fecha", "nota"}:
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    if len(vida.visitas_de_unidad(session, tenant_id, item["unidad_id"])) >= MAX_VISITAS_PENDIENTES:
        raise ComunidadError("visita_demasiadas", 409)
    hecho = vida.autorizar_visita(session, tenant_id, item["comunidad_id"],
        {"unidad_id": item["unidad_id"], **{k: data[k] for k in ("nombre", "fecha", "nota") if k in data}}, origen="portal")
    visita = dict(hecho["visita"], codigo=vida.codigo_visita(hecho["visita"]["id"]))
    return {"visita": visita, "lugar": _lugar(session, tenant_id, item, hoy_local())}


def cancelar_visita(session, valor, visita_id: int, data) -> dict:
    from models_comunidades import ComunidadVisita
    from services import comunidades_vida as vida
    tenant_id, item = _mi_lugar(session, valor, data)
    propia = session.scalar(select(ComunidadVisita.id).where(ComunidadVisita.id == visita_id,
        ComunidadVisita.tenant_id == tenant_id, ComunidadVisita.unidad_id == item["unidad_id"]))
    if propia is None:
        raise ComunidadError("visita_no_encontrada", 404)
    vida.cancelar_visita(session, tenant_id, item["comunidad_id"], visita_id)
    return {"lugar": _lugar(session, tenant_id, item, hoy_local())}


def quitar_registro(session, valor, registro_id: int, data) -> dict:
    from services.comunidades_registros import quitar
    tenant_id, item = _mi_lugar(session, valor, data)
    return quitar(session, tenant_id, item["unidad_id"], registro_id)


def foto_obra(session, valor, comunidad_id: int, obra_id: int, n: int) -> dict:
    from services.comunidades_obras import ver_foto
    tenant_id, item = _mi_lugar(session, valor, {"comunidad_id": comunidad_id})
    return ver_foto(session, tenant_id, item["comunidad_id"], obra_id, n)


def leer_avisos(session, valor, data) -> dict:
    """Notices the neighbour opened in the portal count as read, as in the chat."""
    from services.comunidades_operacion import marcar_leidos
    if not isinstance(data, dict) or set(data) - {"comunidad_id", "avisos"} or not isinstance(data.get("avisos"), list):
        raise ComunidadError("portal_campo_invalido")
    tenant_id, item = _mi_lugar(session, valor, data)
    nuevos = marcar_leidos(session, tenant_id, item["unidad_id"], data["avisos"][:20], canal="portal")
    return {"nuevos": nuevos}


_HEX = __import__("re").compile(r"^#[0-9a-fA-F]{6}$")


def marca(tenant) -> dict:
    """The administration's own logo and colour, so the portal looks like theirs (white label)."""
    tema = getattr(tenant, "tema", None) if tenant is not None else None
    tema = tema if isinstance(tema, dict) else {}
    color = next((tema.get(k) for k in ("primaryColor", "primary_color", "primary") if isinstance(tema.get(k), str)), None)
    logo = getattr(tenant, "logo_url", None)
    return {"logo": logo if isinstance(logo, str) and logo.startswith("https://") and len(logo) <= 512 else None,
            "color": color if color and _HEX.match(color) else None}


def vista_portal(session, valor) -> dict:
    tenant_id, telefono = _abrir(valor)
    quien = [item for item in personas_por_telefono(session, tenant_id, telefono) if item["unidad_id"] is not None]
    if not quien:
        raise ComunidadError("portal_sin_lugares", 404)
    hoy = hoy_local()
    from models import TenantProfile
    tenant = session.get(TenantProfile, tenant_id)
    from services.comunidades_idiomas import PAIS_A_IDIOMA
    primero = session.get(Comunidad, quien[0]["comunidad_id"])
    return {"portal": {"nombre": quien[0]["nombre"].split(" ")[0], "administracion": getattr(tenant, "nombre", None),
                       "idioma_sugerido": PAIS_A_IDIOMA.get(getattr(primero, "pais", None) or "", "es"),
                       # A fresh two-week link each visit: the portal never expires for someone who uses it.
                       "renovado": token(tenant_id, telefono),
                       "marca": marca(tenant),
                       "lugares": [_lugar(session, tenant_id, item, hoy) for item in quien[:8]]}}


def invitaciones(session, tenant_id: int, comunidad_id: int) -> dict:
    """Every neighbour with a phone, with their personal link and the invitation ready to send.

    One row per phone: someone with two units gets a single link that opens both.
    """
    from models_comunidades import ComunidadPersona, ComunidadUnidad
    from services.comunidades import _comunidad
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    filas, vistos = [], set()
    for persona, codigo in session.execute(select(ComunidadPersona, ComunidadUnidad.codigo)
            .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadPersona.unidad_id)
            .where(ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id,
                   ComunidadPersona.estado == "activa", ComunidadPersona.telefono.isnot(None))
            .order_by(ComunidadUnidad.codigo, ComunidadPersona.nombre)):
        if persona.telefono in vistos:
            continue
        vistos.add(persona.telefono)
        url = enlace(tenant_id, persona.telefono)
        nombre = persona.nombre.split(" ")[0]
        filas.append({"persona_id": persona.id, "nombre": persona.nombre, "unidad": codigo, "telefono": persona.telefono, "url": url,
                      "mensaje": f"Hola {nombre}: ya tenés tu portal de vecino de {comunidad.nombre}. Ahí ves tu cuenta, en qué se gastó, "
                                 f"las obras con fotos, votás con un toque y usás el mercado vecinal. Es personal, no lo compartas: {url}"})
    return {"invitaciones": filas, "sin_telefono": session.scalar(select(__import__("sqlalchemy").func.count(ComunidadPersona.id)).where(
        ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id, ComunidadPersona.estado == "activa",
        ComunidadPersona.unidad_id.isnot(None), ComunidadPersona.telefono.is_(None))) or 0}
