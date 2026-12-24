"""Communities, day to day: claims placed in a community, notices and the administrator's board.

Claims live in the platform's ticket engine; this module only records which
community and unit each one belongs to. Every query is scoped by ``tenant_id``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from models import MunicipioTicket, TenantProfile
from decimal import Decimal

from models_comunidades import (Comunidad, ComunidadAviso, ComunidadCargo, ComunidadPago, ComunidadPersona,
                                ComunidadReclamo, ComunidadUnidad)
from services.comunidades import ComunidadError, _comunidad, _text, personas_por_telefono

CERRADOS = ("resuelto", "cerrado", "closed", "resolved", "finalizado", "completado", "completed", "done")
CATEGORIAS = ("Mantenimiento", "Ascensor", "Limpieza", "Seguridad", "Ruidos y convivencia", "Filtraciones y humedad",
              "Espacios comunes", "Administración", "Otro")
MAX_CUERPO = 4000


_TEMAS = (("Ascensor", ("ascensor",)),
          ("Ruidos y convivencia", ("ruido", "musica", "fiesta", "perro", "mascota", "ladr", "grit", "pelea", "humo",
                                    "basura en el pasillo", "estacion", "mal estacionad")),
          ("Filtraciones y humedad", ("filtra", "humedad", "gote", "perdida", "cano", "inund", "agua", "cloaca")),
          ("Seguridad", ("porton", "cerradura", "robo", "camara", "alarma", "extrano", "puerta de entrada", "portero")),
          ("Limpieza", ("limpieza", "sucio", "basura", "olor", "residuo")),
          ("Espacios comunes", ("sum", "parrilla", "pileta", "plaza", "plazoleta", "juegos", "gimnasio", "cancha", "jardin")),
          ("Mantenimiento", ("luz", "lampara", "foco", "roto", "rota", "romp", "pintura", "vidrio", "no funciona", "no anda")),
          ("Administración", ("expensa", "pago", "recibo", "liquidacion", "administra")))


def clasificar(texto) -> str:
    """The topic of a claim from the neighbour's own words, so nobody has to pick it from a list."""
    import unicodedata
    plano = "".join(c for c in unicodedata.normalize("NFD", str(texto or "").lower()) if unicodedata.category(c) != "Mn")
    return next((tema for tema, palabras in _TEMAS if any(p in plano for p in palabras)), "Otro")


def _abierto(estado) -> bool:
    return str(estado or "").strip().lower() not in CERRADOS


def _unidad(session, tenant_id, comunidad_id, codigo):
    if codigo in (None, ""):
        return None
    row = None
    if isinstance(codigo, str):
        row = session.scalar(select(ComunidadUnidad).where(
            ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad_id,
            func.lower(ComunidadUnidad.codigo) == " ".join(codigo.split()).lower()))
    if row is None:
        raise ComunidadError("reclamo_unidad_desconocida")
    return row


def registrar_reclamo(session, tenant_id: int, comunidad_id: int, data: dict, *, crear_ticket=None) -> dict:
    """The administration records a claim for a community (a phone call, the front desk).

    The claim is created by the same engine as every other claim of the
    organization, so inbox, assignment, map and analytics see it as usual.
    """
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"asunto", "descripcion", "categoria", "unidad", "persona_id", "foto", "origen"}:
        raise ComunidadError("reclamo_campo_invalido")
    asunto = _text(data.get("asunto"), 200, required=True)
    descripcion = data.get("descripcion") or ""
    categoria = data.get("categoria") or clasificar(f"{asunto} {data.get('descripcion') or ''}")
    foto, origen = data.get("foto"), data.get("origen", "panel")
    if (foto is not None and (not isinstance(foto, str) or not 1 <= len(foto) <= 255)) or origen not in ("panel", "canal"):
        raise ComunidadError("reclamo_campo_invalido")
    if not isinstance(descripcion, str) or len(descripcion) > MAX_CUERPO or categoria not in CATEGORIAS:
        raise ComunidadError("reclamo_campo_invalido")
    unidad = _unidad(session, tenant_id, comunidad.id, data.get("unidad"))
    persona = None
    if data.get("persona_id") is not None:
        persona = session.scalar(select(ComunidadPersona).where(
            ComunidadPersona.id == data["persona_id"], ComunidadPersona.tenant_id == tenant_id,
            ComunidadPersona.comunidad_id == comunidad.id, ComunidadPersona.estado == "activa")) \
            if type(data["persona_id"]) is int else None
        if persona is None or (unidad is not None and persona.unidad_id not in (None, unidad.id)):
            raise ComunidadError("reclamo_persona_desconocida")
    tenant = session.get(TenantProfile, tenant_id)
    lugar = comunidad.nombre + (f" · Unidad {unidad.codigo}" if unidad else "")
    ticket_data = {
        "tenant_id": tenant_id, "municipio_id": getattr(tenant, "municipio_id", None),
        "asunto": asunto, "categoria": categoria, "pregunta": descripcion.strip() or asunto,
        "direccion": ", ".join(part for part in (comunidad.direccion, comunidad.localidad) if part) or None,
        "detalles": lugar, "canal_ingreso": "Panel" if origen == "panel" else "WhatsApp", "estado": "nuevo",
        # A private photo (from WhatsApp) is attached below and served only through the ticket's ACL.
        "foto_url_directa": None if es_privada(foto) else foto,
        "nombre_vecino": persona.nombre if persona else None,
        "telefono_vecino": persona.telefono if persona else None,
        "email_vecino": persona.email if persona else None,
        "datos_extra": {"comunidad_id": comunidad.id, "comunidad": comunidad.nombre,
                        "unidad": unidad.codigo if unidad else None},
    }
    comunidad_pk, unidad_pk, persona_pk = comunidad.id, unidad.id if unidad else None, persona.id if persona else None
    if crear_ticket is None:
        from services.ticket_service import ServicioTickets
        crear_ticket = lambda payload: ServicioTickets().crear_nuevo_ticket("municipio", payload, return_object=True)
    ticket = crear_ticket(ticket_data)
    if ticket is None or getattr(ticket, "id", None) is None:
        raise ComunidadError("reclamo_no_creado", 503)
    if es_privada(foto):
        adjuntar_foto(session, ticket.id, foto)
    session.add(ComunidadReclamo(tenant_id=tenant_id, ticket_id=ticket.id, comunidad_id=comunidad_pk,
                                 unidad_id=unidad_pk, persona_id=persona_pk, origen=origen))
    session.flush()
    return {"reclamo": {"ticket_id": ticket.id, "nro_ticket": ticket.nro_ticket, "estado": ticket.estado,
                        "categoria": categoria}}


def es_privada(foto) -> bool:
    return isinstance(foto, str) and foto.startswith("r2-private://")


def adjuntar_foto(session, ticket_id: int, referencia: str) -> None:
    """Links a privately stored WhatsApp photo to a ticket, as any other attachment."""
    from pathlib import PurePosixPath
    from models import ArchivoAdjunto
    if not es_privada(referencia) or len(referencia) > 255:
        raise ComunidadError("reclamo_campo_invalido")
    nombre = PurePosixPath(referencia).name
    mime = {".png": "image/png", ".webp": "image/webp"}.get(PurePosixPath(nombre).suffix, "image/jpeg")
    session.add(ArchivoAdjunto(municipio_ticket_id=ticket_id, filename=nombre[:255], nombre_original="Foto por WhatsApp",
                               mime=mime, tipo="whatsapp_foto", url=referencia))
    session.flush()


def ubicar_reclamo_por_telefono(session, tenant_id: int, ticket_id: int, telefono) -> bool:
    """Place a claim that arrived by a channel using who wrote it. Never guesses between communities."""
    if session.scalar(select(ComunidadReclamo.id).where(ComunidadReclamo.ticket_id == ticket_id)) is not None:
        return False
    if session.scalar(select(MunicipioTicket.id).where(MunicipioTicket.id == ticket_id,
                                                       MunicipioTicket.tenant_id == tenant_id)) is None:
        return False
    quien = personas_por_telefono(session, tenant_id, telefono if isinstance(telefono, str) else "")
    comunidades = {item["comunidad_id"] for item in quien}
    if len(comunidades) != 1:
        return False
    unidades = {item["unidad_id"] for item in quien if item["unidad_id"] is not None}
    session.add(ComunidadReclamo(tenant_id=tenant_id, ticket_id=ticket_id, comunidad_id=comunidades.pop(),
                                 unidad_id=unidades.pop() if len(unidades) == 1 else None,
                                 persona_id=quien[0]["persona_id"], origen="canal"))
    session.flush()
    return True


def reclamos(session, tenant_id: int, comunidad_id: int, *, limite: int = 100, unidad_id=None) -> list[dict]:
    _comunidad(session, tenant_id, comunidad_id)
    query = (select(MunicipioTicket, ComunidadUnidad.codigo)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .outerjoin(ComunidadUnidad, ComunidadUnidad.id == ComunidadReclamo.unidad_id)
        .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.comunidad_id == comunidad_id,
               MunicipioTicket.tenant_id == tenant_id))
    if unidad_id is not None:
        query = query.where(ComunidadReclamo.unidad_id == unidad_id)
    rows = session.execute(query.order_by(MunicipioTicket.id.desc()).limit(max(1, min(int(limite), 200)))).all()
    return [_reclamo(ticket, codigo) for ticket, codigo in rows]


def _reclamo(ticket, codigo) -> dict:
    return {"ticket_id": ticket.id, "nro_ticket": ticket.nro_ticket, "asunto": ticket.asunto,
            "categoria": ticket.categoria, "estado": ticket.estado, "abierto": _abierto(ticket.estado),
            "unidad": codigo, "fecha": ticket.fecha.isoformat() if ticket.fecha else None}


DESTINATARIOS = {"todos": "Todos", "propietarios": "Solo propietarios", "inquilinos": "Solo inquilinos"}
ROLES_DE = {"propietarios": ("propietario", "consejo"), "inquilinos": ("inquilino",)}


def avisos_para(rol=None):
    """The notices a person of this role may see. Without a known role, only the ones for everyone:
    a notice for owners is never shown where we cannot tell who is reading."""
    return ComunidadAviso.destinatarios.in_(["todos", *(g for g, roles in ROLES_DE.items() if rol in roles)])


MAX_PROGRAMAR = timedelta(days=90)


def aviso_a_la_vista(ahora=None):
    """Neighbours see a notice once its moment has come: a scheduled one stays with the administration until then."""
    return ComunidadAviso.publicado_en <= (ahora or datetime.now(timezone.utc))


def _momento(valor, ahora):
    """When a scheduled notice goes out: a moment with its time zone, a few minutes ahead at least, three months at most."""
    if valor in (None, ""):
        return None
    try:
        momento = datetime.fromisoformat(str(valor).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ComunidadError("aviso_fecha_invalida") from None
    if momento.tzinfo is None or not ahora + timedelta(minutes=2) <= momento <= ahora + MAX_PROGRAMAR:
        raise ComunidadError("aviso_fecha_invalida")
    return momento.astimezone(timezone.utc)


def publicar_aviso(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None, ahora=None) -> dict:
    comunidad = _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"titulo", "cuerpo", "destinatarios", "programado_para"}:
        raise ComunidadError("aviso_campo_invalido")
    ahora = ahora or datetime.now(timezone.utc)
    momento = _momento(data.get("programado_para"), ahora)
    destinatarios = data.get("destinatarios", "todos")
    if destinatarios not in DESTINATARIOS:
        raise ComunidadError("aviso_campo_invalido")
    cuerpo = data.get("cuerpo")
    if not isinstance(cuerpo, str) or not cuerpo.strip() or len(cuerpo) > MAX_CUERPO:
        raise ComunidadError("aviso_campo_invalido")
    try:
        titulo = _text(data.get("titulo"), 200, required=True)
    except ComunidadError:
        raise ComunidadError("aviso_campo_invalido") from None
    row = ComunidadAviso(tenant_id=tenant_id, comunidad_id=comunidad.id, titulo=titulo, cuerpo=cuerpo.strip(), destinatarios=destinatarios,
                         creado_por=autor_id if type(autor_id) is int else None, publicado_en=momento or ahora,
                         avisar_pendiente=momento is not None)
    session.add(row)
    session.flush()
    return {"aviso": _aviso(row, ahora)}


def avisar_programados(session, *, ahora=None, limite: int = 200) -> int:
    """The scheduled notices whose moment has come get their WhatsApp messages queued, once. Never raises."""
    from services.comunidades_envios import por_evento
    ahora = ahora or datetime.now(timezone.utc)
    hechos = 0
    try:
        rows = session.scalars(select(ComunidadAviso).where(ComunidadAviso.avisar_pendiente.is_(True),
            ComunidadAviso.publicado_en <= ahora).order_by(ComunidadAviso.publicado_en).limit(limite)).all()
        for row in rows:
            if row.estado == "publicado":
                por_evento(session, "aviso_publicado", row.tenant_id, row.comunidad_id, {"aviso": _aviso(row, ahora)})
                hechos += 1
            row.avisar_pendiente = False
        session.flush()
    except Exception:
        return hechos
    return hechos


def archivar_aviso(session, tenant_id: int, comunidad_id: int, aviso_id: int) -> dict:
    row = session.scalar(select(ComunidadAviso).where(ComunidadAviso.id == aviso_id,
        ComunidadAviso.tenant_id == tenant_id, ComunidadAviso.comunidad_id == comunidad_id))
    if row is None:
        raise ComunidadError("aviso_no_encontrado", 404)
    row.estado = "archivado"
    session.flush()
    return {"aviso": _aviso(row)}


def avisos(session, tenant_id: int, comunidad_id: int, *, limite: int = 50) -> list[dict]:
    _comunidad(session, tenant_id, comunidad_id)
    rows = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id,
        ComunidadAviso.comunidad_id == comunidad_id, ComunidadAviso.estado == "publicado")
        .order_by(ComunidadAviso.publicado_en.desc(), ComunidadAviso.id.desc()).limit(max(1, min(int(limite), 100)))).all()
    from models_comunidades import ComunidadAvisoLectura
    total = session.scalar(select(func.count(ComunidadUnidad.id)).where(
        ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad_id)) or 0
    leidos = dict(session.execute(select(ComunidadAvisoLectura.aviso_id, func.count(ComunidadAvisoLectura.id))
        .where(ComunidadAvisoLectura.tenant_id == tenant_id, ComunidadAvisoLectura.aviso_id.in_([r.id for r in rows]))
        .group_by(ComunidadAvisoLectura.aviso_id)).all()) if rows else {}
    # A segmented notice is measured against the units that have someone of that role.
    con_rol = {grupo: int(session.scalar(select(func.count(func.distinct(ComunidadPersona.unidad_id))).where(
        ComunidadPersona.tenant_id == tenant_id, ComunidadPersona.comunidad_id == comunidad_id,
        ComunidadPersona.estado == "activa", ComunidadPersona.unidad_id.isnot(None), ComunidadPersona.rol.in_(roles))) or 0)
        for grupo, roles in ROLES_DE.items() if any((r.destinatarios or "todos") == grupo for r in rows)}
    return [{**_aviso(row), "leido_por": int(leidos.get(row.id, 0)),
             "unidades": con_rol.get(row.destinatarios or "todos", int(total)),
             "opciones_destinatarios": [{"clave": k, "texto": v} for k, v in DESTINATARIOS.items()]} for row in rows]


def marcar_leidos(session, tenant_id: int, unidad_id: int, aviso_ids, *, canal: str = "chat") -> int:
    """First read of each notice by this unit; repeated reads change nothing. Returns how many were new."""
    from models_comunidades import ComunidadAvisoLectura
    ids = sorted({i for i in aviso_ids or () if type(i) is int})
    if not ids or type(unidad_id) is not int:
        return 0
    validos = set(session.scalars(select(ComunidadAviso.id).join(ComunidadUnidad,
        ComunidadUnidad.comunidad_id == ComunidadAviso.comunidad_id).where(
        ComunidadAviso.id.in_(ids), aviso_a_la_vista(), ComunidadAviso.tenant_id == tenant_id, ComunidadUnidad.id == unidad_id,
        ComunidadUnidad.tenant_id == tenant_id)))
    ya = set(session.scalars(select(ComunidadAvisoLectura.aviso_id).where(
        ComunidadAvisoLectura.unidad_id == unidad_id, ComunidadAvisoLectura.aviso_id.in_(validos or {-1}))))
    nuevos = validos - ya
    for aviso_id in nuevos:
        session.add(ComunidadAvisoLectura(tenant_id=tenant_id, aviso_id=aviso_id, unidad_id=unidad_id, canal=canal[:20]))
    session.flush()
    return len(nuevos)


def lecturas(session, tenant_id: int, comunidad_id: int, aviso_id: int) -> dict:
    """Who saw a notice and who still has not."""
    from models_comunidades import ComunidadAvisoLectura
    aviso = session.scalar(select(ComunidadAviso).where(ComunidadAviso.id == aviso_id,
        ComunidadAviso.tenant_id == tenant_id, ComunidadAviso.comunidad_id == comunidad_id))
    if aviso is None:
        raise ComunidadError("aviso_no_encontrado", 404)
    leyeron = {uid: cuando for uid, cuando in session.execute(select(ComunidadAvisoLectura.unidad_id, ComunidadAvisoLectura.leido_en)
        .where(ComunidadAvisoLectura.aviso_id == aviso.id, ComunidadAvisoLectura.tenant_id == tenant_id)).all()}
    unidades = session.execute(select(ComunidadUnidad.id, ComunidadUnidad.codigo).where(
        ComunidadUnidad.tenant_id == tenant_id, ComunidadUnidad.comunidad_id == comunidad_id).order_by(ComunidadUnidad.codigo)).all()
    return {"aviso": _aviso(aviso),
            "leyeron": [{"unidad": codigo, "leido_en": leyeron[uid].isoformat()} for uid, codigo in unidades if uid in leyeron],
            "faltan": [codigo for uid, codigo in unidades if uid not in leyeron]}


def _aviso(row, ahora=None) -> dict:
    destinatarios = row.destinatarios or "todos"
    publicado = row.publicado_en if row.publicado_en is None or row.publicado_en.tzinfo else row.publicado_en.replace(tzinfo=timezone.utc)
    return {"id": row.id, "titulo": row.titulo, "cuerpo": row.cuerpo, "estado": row.estado,
            "programado": bool(publicado and publicado > (ahora or datetime.now(timezone.utc))),
            "destinatarios": destinatarios, "destinatarios_texto": DESTINATARIOS.get(destinatarios, destinatarios),
            "publicado_en": row.publicado_en.isoformat() if row.publicado_en else None}


def tablero(session, tenant_id: int) -> dict:
    """What the administration needs first thing: where things are open, community by community."""
    comunidades = session.scalars(select(Comunidad).where(Comunidad.tenant_id == tenant_id)
                                  .order_by(Comunidad.nombre)).all()
    def por_comunidad(column, *where):
        return dict(session.execute(select(column.table.c.comunidad_id, func.count(column))
            .where(column.table.c.tenant_id == tenant_id, *where).group_by(column.table.c.comunidad_id)).all())
    unidades = por_comunidad(ComunidadUnidad.id)
    coeficientes = dict(session.execute(select(ComunidadUnidad.comunidad_id,
        func.coalesce(func.sum(ComunidadUnidad.coeficiente), 0)).where(ComunidadUnidad.tenant_id == tenant_id)
        .group_by(ComunidadUnidad.comunidad_id)).all())
    personas = por_comunidad(ComunidadPersona.id, ComunidadPersona.estado == "activa")
    con_personas = dict(session.execute(select(ComunidadPersona.comunidad_id,
        func.count(func.distinct(ComunidadPersona.unidad_id))).where(ComunidadPersona.tenant_id == tenant_id,
        ComunidadPersona.estado == "activa", ComunidadPersona.unidad_id.isnot(None))
        .group_by(ComunidadPersona.comunidad_id)).all())
    vigentes = por_comunidad(ComunidadAviso.id, ComunidadAviso.estado == "publicado", aviso_a_la_vista())
    estados = session.execute(select(ComunidadReclamo.comunidad_id, MunicipioTicket.estado, func.count(MunicipioTicket.id))
        .join(MunicipioTicket, MunicipioTicket.id == ComunidadReclamo.ticket_id)
        .where(ComunidadReclamo.tenant_id == tenant_id, MunicipioTicket.tenant_id == tenant_id)
        .group_by(ComunidadReclamo.comunidad_id, MunicipioTicket.estado)).all()
    abiertos, totales = {}, {}
    for comunidad_id, estado, cantidad in estados:
        totales[comunidad_id] = totales.get(comunidad_id, 0) + int(cantidad)
        if _abierto(estado):
            abiertos[comunidad_id] = abiertos.get(comunidad_id, 0) + int(cantidad)
    recientes = session.execute(select(MunicipioTicket, ComunidadUnidad.codigo, Comunidad.nombre)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .join(Comunidad, Comunidad.id == ComunidadReclamo.comunidad_id)
        .outerjoin(ComunidadUnidad, ComunidadUnidad.id == ComunidadReclamo.unidad_id)
        .where(ComunidadReclamo.tenant_id == tenant_id, MunicipioTicket.tenant_id == tenant_id,
               func.lower(func.coalesce(MunicipioTicket.estado, "")).notin_(CERRADOS))
        .order_by(MunicipioTicket.id.desc()).limit(8)).all()
    emitido = dict(session.execute(select(ComunidadCargo.comunidad_id, func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .where(ComunidadCargo.tenant_id == tenant_id).group_by(ComunidadCargo.comunidad_id)).all())
    cobrado = dict(session.execute(select(ComunidadPago.comunidad_id, func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.estado == "registrado")
        .group_by(ComunidadPago.comunidad_id)).all())
    def saldo(comunidad_id):
        return max(Decimal(0), Decimal(str(emitido.get(comunidad_id, 0))) - Decimal(str(cobrado.get(comunidad_id, 0))))
    filas = []
    for c in comunidades:
        n = int(unidades.get(c.id, 0))
        suma = float(coeficientes.get(c.id, 0) or 0)
        filas.append({"id": c.id, "nombre": c.nombre, "tipo": c.tipo, "localidad": c.localidad, "unidades": n,
                      "personas": int(personas.get(c.id, 0)),
                      "unidades_sin_personas": max(0, n - int(con_personas.get(c.id, 0))),
                      "coeficientes_completos": n > 0 and abs(suma - 100) < 0.000001,
                      "reclamos_abiertos": int(abiertos.get(c.id, 0)), "reclamos_total": int(totales.get(c.id, 0)),
                      "avisos_vigentes": int(vigentes.get(c.id, 0)), "moneda": c.moneda,
                      "saldo_a_cobrar": str(saldo(c.id).quantize(Decimal("0.01")))})
    pendientes = []
    for fila in filas:
        if fila["unidades"] == 0:
            pendientes.append({"comunidad_id": fila["id"], "comunidad": fila["nombre"], "tarea": "cargar_unidades"})
        elif not fila["coeficientes_completos"]:
            pendientes.append({"comunidad_id": fila["id"], "comunidad": fila["nombre"], "tarea": "completar_coeficientes"})
        if fila["unidades"] and fila["unidades_sin_personas"]:
            pendientes.append({"comunidad_id": fila["id"], "comunidad": fila["nombre"], "tarea": "cargar_personas",
                               "cantidad": fila["unidades_sin_personas"]})
    return {"totales": {key: sum(fila[key] for fila in filas) for key in
                        ("unidades", "personas", "reclamos_abiertos", "reclamos_total", "avisos_vigentes")}
                       | {"comunidades": len(filas)},
            # One figure per currency: amounts in different currencies are never added together.
            "saldos_a_cobrar": [{"moneda": moneda, "importe": str(sum((Decimal(f["saldo_a_cobrar"]) for f in filas
                                 if f["moneda"] == moneda), Decimal(0)).quantize(Decimal("0.01")))}
                                for moneda in sorted({f["moneda"] for f in filas})],
            "comunidades": filas, "pendientes": pendientes,
            "reclamos_recientes": [{**_reclamo(t, codigo), "comunidad": nombre} for t, codigo, nombre in recientes],
            "categorias": list(CATEGORIAS)}
