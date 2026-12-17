"""Marketplace vecinal: buy, sell, give away, swap and lend between neighbours, and lost and found.

Rules of the house, enforced here and not left to good will:
- Only people registered in a community can post, from their personal portal link.
- A post shows the neighbour's WhatsApp only because they ticked that they agree, and only
  to the neighbours who can see it (their community, or the administration's communities).
- Posts expire after 30 days; nobody keeps more than 5 open at once.
- Three neighbours reporting a post hide it until the administration looks at it; the
  administration can take any post down. Nothing is ever deleted: it is closed, so there is
  a trail of what was offered and by whom.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import or_, select

from models_comunidades import Comunidad, ComunidadPersona, ComunidadPublicacion
from services.comunidades import ComunidadError, hoy_local

TIPOS = {"vendo": "Vendo", "compro": "Busco", "regalo": "Regalo", "canje": "Canjeo", "presto": "Presto",
         "perdido": "Perdí", "encontrado": "Encontré"}
# Lost and found: no price, and the post is closed when the thing is back with its owner.
SIN_PRECIO = ("regalo", "presto", "canje", "perdido", "encontrado")
CATEGORIAS = {"hogar": "Hogar y muebles", "tecnologia": "Tecnología", "ropa": "Ropa y calzado", "chicos": "Chicos",
              "deportes": "Deportes", "plantas": "Plantas y jardín", "herramientas": "Herramientas", "comida": "Comida casera",
              "mascotas": "Mascotas", "llaves": "Llaves y documentos", "otros": "Otros"}
ALCANCES = {"comunidad": "Solo mi comunidad", "administracion": "Todas las comunidades de mi administración"}
DIAS, MAX_ABIERTAS, MAX_FOTOS, DENUNCIAS_PARA_OCULTAR = 30, 5, 4, 3
ABIERTAS = ("publicada", "reservada")
_IMAGENES = {"image/jpeg", "image/png", "image/webp"}


def precio_texto(valor) -> str:
    """«45.000», «$ 45.000,50» or 45000 as people write prices in Argentina."""
    if isinstance(valor, bool) or not isinstance(valor, (str, int, float)):
        raise TypeError
    texto = str(valor).replace("$", "").replace(" ", "").strip()
    if isinstance(valor, str):
        if "," in texto:
            texto = texto.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", texto):
            texto = texto.replace(".", "")
    return texto


def _texto(valor, largo, codigo, *, obligatorio=False):
    if valor in (None, "") and not obligatorio:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError(codigo)
    return valor.strip()


def _estado(row: ComunidadPublicacion, hoy: date) -> str:
    """An open post past its date reads as expired; reading never writes."""
    return "vencida" if row.estado in ABIERTAS and row.vence < hoy else row.estado


def _vista(row: ComunidadPublicacion, *, comunidad: str, vendedor: str, telefono: str | None, mia: bool, unidad_id: int | None,
           panel: bool = False) -> dict:
    interesados = row.interesados or []
    estado = _estado(row, hoy_local())
    datos = {"id": row.id, "tipo": row.tipo, "tipo_texto": TIPOS.get(row.tipo, row.tipo), "categoria": row.categoria,
             "categoria_texto": CATEGORIAS.get(row.categoria, "Otros"), "titulo": row.titulo, "descripcion": row.descripcion,
             "precio": None if row.precio is None else str(row.precio), "alcance": row.alcance, "estado": estado,
             "fotos": len(row.fotos or []), "interesados": len(interesados), "me_interesa": unidad_id in interesados,
             "comunidad": comunidad, "vendedor": vendedor, "mia": mia, "comunidad_id": row.comunidad_id,
             "publicada": row.created_at.date().isoformat() if row.created_at else None, "vence": row.vence.isoformat()}
    if telefono and estado in ABIERTAS and not mia:
        datos["whatsapp"] = f"https://wa.me/{telefono}"
    if panel:
        datos["denuncias"] = len(row.denuncias or [])
    return datos


def _filas(session, tenant_id: int, query):
    return session.execute(query.add_columns(Comunidad.nombre, ComunidadPersona.nombre, ComunidadPersona.telefono)
                           .join(Comunidad, Comunidad.id == ComunidadPublicacion.comunidad_id)
                           .join(ComunidadPersona, ComunidadPersona.id == ComunidadPublicacion.persona_id)
                           .where(ComunidadPublicacion.tenant_id == tenant_id, Comunidad.tenant_id == tenant_id)).all()


def mercado(session, tenant_id: int, comunidad_id: int, unidad_id: int, persona_ids: set[int], *, hoy: date | None = None) -> dict:
    """What one neighbour sees: open posts of their community, and the administration-wide ones."""
    hoy = hoy or hoy_local()
    visibles = select(ComunidadPublicacion).where(or_(
        ComunidadPublicacion.comunidad_id == comunidad_id, ComunidadPublicacion.alcance == "administracion"),
        ComunidadPublicacion.estado.in_(ABIERTAS), ComunidadPublicacion.vence >= hoy).order_by(ComunidadPublicacion.id.desc()).limit(60)
    mias = select(ComunidadPublicacion).where(ComunidadPublicacion.persona_id.in_(persona_ids or {-1}),
        ComunidadPublicacion.estado.notin_(("quitada",))).order_by(ComunidadPublicacion.id.desc()).limit(20)
    def armar(filas):
        return [_vista(row, comunidad=com, vendedor=(nombre or "Vecino").split(" ")[0], telefono=tel,
                       mia=row.persona_id in persona_ids, unidad_id=unidad_id) for row, com, nombre, tel in filas]
    return {"publicaciones": [p for p in armar(_filas(session, tenant_id, visibles)) if not p["mia"]],
            "mias": armar(_filas(session, tenant_id, mias)),
            "tipos": TIPOS, "categorias": CATEGORIAS, "alcances": ALCANCES}


def publicar(session, tenant_id: int, item: dict, data: dict, *, hoy: date | None = None) -> dict:
    hoy = hoy or hoy_local()
    permitidos = {"comunidad_id", "tipo", "categoria", "titulo", "descripcion", "precio", "alcance", "acepto_mostrar_whatsapp"}
    if not isinstance(data, dict) or set(data) - permitidos:
        raise ComunidadError("mercado_campo_invalido")
    if data.get("acepto_mostrar_whatsapp") is not True:
        raise ComunidadError("mercado_falta_consentimiento")
    tipo, categoria, alcance = data.get("tipo"), data.get("categoria") or "otros", data.get("alcance") or "comunidad"
    if tipo not in TIPOS or categoria not in CATEGORIAS or alcance not in ALCANCES:
        raise ComunidadError("mercado_campo_invalido")
    precio = data.get("precio")
    if precio in (None, "") or tipo in SIN_PRECIO:
        precio = None
    else:
        try:
            precio = Decimal(precio_texto(precio))
        except (InvalidOperation, TypeError):
            raise ComunidadError("mercado_precio_invalido") from None
        if not precio.is_finite() or not Decimal(0) < precio < Decimal("1e10"):
            raise ComunidadError("mercado_precio_invalido")
        precio = precio.quantize(Decimal("0.01"))
    abiertas = session.scalars(select(ComunidadPublicacion.id).where(ComunidadPublicacion.tenant_id == tenant_id,
        ComunidadPublicacion.persona_id == item["persona_id"], ComunidadPublicacion.estado.in_(ABIERTAS),
        ComunidadPublicacion.vence >= hoy)).all()
    if len(abiertas) >= MAX_ABIERTAS:
        raise ComunidadError("mercado_demasiadas_abiertas", 409)
    row = ComunidadPublicacion(tenant_id=tenant_id, comunidad_id=item["comunidad_id"], unidad_id=item["unidad_id"],
        persona_id=item["persona_id"], tipo=tipo, categoria=categoria,
        titulo=" ".join(_texto(data.get("titulo"), 120, "mercado_titulo_invalido", obligatorio=True).split()),
        descripcion=_texto(data.get("descripcion"), 1000, "mercado_descripcion_invalida"), precio=precio, alcance=alcance,
        estado="publicada", fotos=[], interesados=[], denuncias=[], vence=hoy + timedelta(days=DIAS))
    session.add(row)
    session.flush()
    return {"publicacion": {"id": row.id, "estado": row.estado, "vence": row.vence.isoformat()}}


def _visible(session, tenant_id: int, comunidad_id: int, publicacion_id: int, *, bloquear=False) -> ComunidadPublicacion:
    query = select(ComunidadPublicacion).where(ComunidadPublicacion.id == publicacion_id, ComunidadPublicacion.tenant_id == tenant_id,
        or_(ComunidadPublicacion.comunidad_id == comunidad_id, ComunidadPublicacion.alcance == "administracion"))
    row = session.scalar(query.with_for_update() if bloquear else query)
    if row is None:
        raise ComunidadError("mercado_no_encontrada", 404)
    return row


def _propia(session, tenant_id: int, persona_ids: set[int], publicacion_id: int) -> ComunidadPublicacion:
    row = session.scalar(select(ComunidadPublicacion).where(ComunidadPublicacion.id == publicacion_id,
        ComunidadPublicacion.tenant_id == tenant_id, ComunidadPublicacion.persona_id.in_(persona_ids or {-1})).with_for_update())
    if row is None:
        raise ComunidadError("mercado_no_encontrada", 404)
    return row


def interes(session, tenant_id: int, item: dict, publicacion_id: int) -> dict:
    row = _visible(session, tenant_id, item["comunidad_id"], publicacion_id, bloquear=True)
    if _estado(row, hoy_local()) not in ABIERTAS:
        raise ComunidadError("mercado_cerrada", 409)
    lista = list(row.interesados or [])
    if item["unidad_id"] in lista:
        lista.remove(item["unidad_id"])
    else:
        lista.append(item["unidad_id"])
    row.interesados = lista
    session.flush()
    return {"interesados": len(lista), "me_interesa": item["unidad_id"] in lista}


def denunciar(session, tenant_id: int, item: dict, publicacion_id: int) -> dict:
    row = _visible(session, tenant_id, item["comunidad_id"], publicacion_id, bloquear=True)
    lista = list(row.denuncias or [])
    if item["unidad_id"] not in lista:
        lista.append(item["unidad_id"])
    row.denuncias = lista
    if len(lista) >= DENUNCIAS_PARA_OCULTAR and row.estado in ABIERTAS:
        row.estado = "en_revision"
    session.flush()
    return {"recibida": True}


def cambiar_mia(session, tenant_id: int, persona_ids: set[int], publicacion_id: int, estado: str, *, hoy: date | None = None) -> dict:
    """The owner marks it reserved, closes it, or renews it for another 30 days."""
    hoy = hoy or hoy_local()
    row = _propia(session, tenant_id, persona_ids, publicacion_id)
    if row.estado in ("quitada", "en_revision"):
        raise ComunidadError("mercado_en_revision", 409)
    if estado == "renovar":
        row.estado, row.vence = "publicada", hoy + timedelta(days=DIAS)
    elif estado in ("publicada", "reservada", "cerrada"):
        row.estado = estado
    else:
        raise ComunidadError("mercado_campo_invalido")
    session.flush()
    return {"publicacion": {"id": row.id, "estado": row.estado, "vence": row.vence.isoformat()}}


def agregar_foto(session, tenant_id: int, persona_ids: set[int], publicacion_id: int, contenido, *, storage=None) -> dict:
    from services import comunidades_cuentas as cuentas
    if not isinstance(contenido, bytes) or cuentas.formato(contenido) not in _IMAGENES:
        raise ComunidadError("mercado_foto_invalida")
    row = _propia(session, tenant_id, persona_ids, publicacion_id)
    fotos = list(row.fotos or [])
    if len(fotos) >= MAX_FOTOS:
        raise ComunidadError("mercado_fotos_completas", 409)
    fotos.append({"ref": cuentas.guardar_archivo(session, tenant_id, contenido, storage=storage)})
    row.fotos = fotos
    session.flush()
    return {"fotos": len(fotos)}


def ver_foto(session, tenant_id: int, comunidad_id: int, persona_ids: set[int], publicacion_id: int, n: int) -> dict:
    from services.comunidades_cuentas import abrir_archivo, disponible
    try:
        row = _visible(session, tenant_id, comunidad_id, publicacion_id)
    except ComunidadError:
        row = _propia(session, tenant_id, persona_ids, publicacion_id)
    fotos = row.fotos or []
    if _estado(row, hoy_local()) not in ABIERTAS and row.persona_id not in persona_ids:
        raise ComunidadError("mercado_no_encontrada", 404)
    if type(n) is not int or not 0 <= n < len(fotos) or not disponible(fotos[n].get("ref")):
        raise ComunidadError("mercado_foto_no_encontrada", 404)
    return {"url": abrir_archivo(fotos[n]["ref"])}


# --- Administration -------------------------------------------------------------------------

def moderacion(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None) -> dict:
    filas = _filas(session, tenant_id, select(ComunidadPublicacion).where(ComunidadPublicacion.comunidad_id == comunidad_id)
                   .order_by(ComunidadPublicacion.id.desc()).limit(100))
    lista = [_vista(row, comunidad=com, vendedor=nombre or "Vecino", telefono=None, mia=False, unidad_id=None, panel=True)
             for row, com, nombre, _ in filas]
    orden = {"en_revision": 0, "publicada": 1, "reservada": 2}
    return {"publicaciones": sorted(lista, key=lambda p: orden.get(p["estado"], 3)),
            "en_revision": sum(1 for p in lista if p["estado"] == "en_revision")}


def moderar(session, tenant_id: int, comunidad_id: int, publicacion_id: int, accion: str) -> dict:
    row = session.scalar(select(ComunidadPublicacion).where(ComunidadPublicacion.id == publicacion_id,
        ComunidadPublicacion.tenant_id == tenant_id, ComunidadPublicacion.comunidad_id == comunidad_id).with_for_update())
    if row is None:
        raise ComunidadError("mercado_no_encontrada", 404)
    if accion == "quitar":
        row.estado = "quitada"
    elif accion == "restaurar":
        row.estado, row.denuncias = "publicada", []
    else:
        raise ComunidadError("mercado_campo_invalido")
    session.flush()
    return {"publicacion": {"id": row.id, "estado": row.estado}}
