"""Red de oficios de confianza: plumbers, electricians, gas fitters... that neighbours recommend.

- Anyone registered in a community recommends from their portal; one recommendation per
  unit and tradesperson (recommending again updates it). The same phone is one person.
- Shared by every community of the administration: a good find in one building helps all.
- The administration's own suppliers with a phone appear too, marked as such, with how many
  invoices they have with the administration: trust that comes from the books.
- Three reports hide a tradesperson until the administration looks; it can take one down.
"""
from __future__ import annotations

from sqlalchemy import func, select

from models_comunidades import ComunidadFactura, ComunidadOficio, ComunidadProveedor
from services.comunidades import ComunidadError, hoy_local, telefono_normalizado

OFICIOS = {"plomero": ("Plomería", "🚰"), "electricista": ("Electricidad", "💡"), "gasista": ("Gas", "🔥"),
           "cerrajero": ("Cerrajería", "🔑"), "pintor": ("Pintura", "🎨"), "albanil": ("Albañilería", "🧱"),
           "aire": ("Aire acondicionado", "❄️"), "carpintero": ("Carpintería", "🪚"), "jardinero": ("Jardinería", "🌿"),
           "limpieza": ("Limpieza", "🧽"), "fletes": ("Fletes y mudanzas", "🚚"), "tecnico": ("Técnico de electrodomésticos", "🔧"),
           "cuidado": ("Cuidado de personas", "🤝"), "clases": ("Clases particulares", "📚"), "otros": ("Otros", "⭐")}
RUBRO_A_OFICIO = {"mantenimiento": "otros", "limpieza": "limpieza", "ascensores": "tecnico", "seguridad": "otros"}
DENUNCIAS_PARA_OCULTAR = 3


def para_whatsapp(digitos: str | None, pais: str = "AR") -> str | None:
    """wa.me needs the country code: an Argentine «11 5555-0610» becomes 5491155550610."""
    if not digitos:
        return None
    if pais == "AR":
        d = digitos.lstrip("0")
        if d.startswith("54"):
            return d if d.startswith("549") or len(d) != 12 else "549" + d[2:]
        if len(d) == 10:
            return "549" + d
        return None
    return digitos if len(digitos) >= 11 else None


def _texto(valor, largo, codigo, *, obligatorio=False):
    if valor in (None, "") and not obligatorio:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError(codigo)
    return " ".join(valor.split())


def _resumen(recs: list[dict]) -> tuple[float | None, int]:
    if not recs:
        return None, 0
    return round(sum(r["estrellas"] for r in recs) / len(recs), 1), len(recs)


def _vista(row: ComunidadOficio, unidad_id: int | None, comunidades: dict[int, str], *, panel=False) -> dict:
    recs = row.recomendaciones or []
    promedio, cantidad = _resumen(recs)
    nombre, emoji = OFICIOS.get(row.oficio, OFICIOS["otros"])
    mia = next((r for r in recs if r.get("unidad_id") == unidad_id), None)
    datos = {"id": row.id, "nombre": row.nombre, "oficio": row.oficio, "oficio_texto": nombre, "emoji": emoji,
             "zona": row.zona, "matricula": row.matricula, "estrellas": promedio, "recomendaciones": cantidad,
             "whatsapp": f"https://wa.me/{row.telefono}", "telefono": row.telefono, "de_la_administracion": False,
             "mi_recomendacion": None if mia is None else {"estrellas": mia["estrellas"], "comentario": mia.get("comentario")},
             "comentarios": [{"estrellas": r["estrellas"], "texto": r["comentario"], "fecha": r.get("fecha"),
                              "comunidad": comunidades.get(r.get("comunidad_id"), "")}
                             for r in sorted(recs, key=lambda r: r.get("fecha") or "", reverse=True) if r.get("comentario")][:5],
             "estado": row.estado}
    if panel:
        datos["denuncias"] = len(row.denuncias or [])
    return datos


def red(session, tenant_id: int, unidad_id: int | None, *, oficio: str | None = None) -> dict:
    from models_comunidades import Comunidad
    comunidades = dict(session.execute(select(Comunidad.id, Comunidad.nombre).where(Comunidad.tenant_id == tenant_id)).all())
    query = select(ComunidadOficio).where(ComunidadOficio.tenant_id == tenant_id, ComunidadOficio.estado == "activo")
    if oficio in OFICIOS:
        query = query.where(ComunidadOficio.oficio == oficio)
    vecinos = [_vista(r, unidad_id, comunidades) for r in session.scalars(query.limit(200))]
    vecinos.sort(key=lambda o: (-(o["recomendaciones"] >= 2), -(o["estrellas"] or 0), -o["recomendaciones"]))
    trabajos = dict(session.execute(select(ComunidadFactura.proveedor_id, func.count(ComunidadFactura.id))
        .where(ComunidadFactura.tenant_id == tenant_id).group_by(ComunidadFactura.proveedor_id)).all())
    de_la_admin = []
    for p in session.scalars(select(ComunidadProveedor).where(ComunidadProveedor.tenant_id == tenant_id,
                                                              ComunidadProveedor.telefono.isnot(None)).limit(100)):
        try:
            digitos = para_whatsapp(telefono_normalizado(p.telefono))
        except ComunidadError:
            digitos = None
        clave = RUBRO_A_OFICIO.get(p.rubro or "", "otros")
        if not digitos or (oficio in OFICIOS and clave != oficio):
            continue
        nombre, emoji = OFICIOS[clave]
        de_la_admin.append({"id": f"p{p.id}", "nombre": p.nombre, "oficio": clave, "oficio_texto": nombre, "emoji": emoji,
                            "whatsapp": f"https://wa.me/{digitos}", "telefono": digitos, "de_la_administracion": True,
                            "trabajos": int(trabajos.get(p.id, 0)), "estrellas": None, "recomendaciones": 0, "comentarios": []})
    de_la_admin.sort(key=lambda o: -o["trabajos"])
    return {"oficios": vecinos, "de_la_administracion": de_la_admin[:20],
            "categorias": {k: {"texto": v[0], "emoji": v[1]} for k, v in OFICIOS.items()}}


def recomendar(session, tenant_id: int, item: dict, data: dict) -> dict:
    """Add a tradesperson (or find them by phone) and leave this unit's recommendation."""
    permitidos = {"comunidad_id", "oficio_id", "nombre", "oficio", "telefono", "zona", "matricula", "estrellas", "comentario",
                  "confirmo_contacto_comercial"}
    if not isinstance(data, dict) or set(data) - permitidos:
        raise ComunidadError("oficio_campo_invalido")
    estrellas = data.get("estrellas")
    if type(estrellas) is not int or not 1 <= estrellas <= 5:
        raise ComunidadError("oficio_estrellas_invalidas")
    comentario = _texto(data.get("comentario"), 280, "oficio_comentario_invalido")
    oficio_id = data.get("oficio_id")
    if oficio_id is not None:
        if type(oficio_id) is not int:
            raise ComunidadError("oficio_campo_invalido")
        row = session.scalar(select(ComunidadOficio).where(ComunidadOficio.id == oficio_id, ComunidadOficio.tenant_id == tenant_id,
                                                           ComunidadOficio.estado == "activo").with_for_update())
        if row is None:
            raise ComunidadError("oficio_no_encontrado", 404)
    else:
        if data.get("confirmo_contacto_comercial") is not True:
            raise ComunidadError("oficio_falta_confirmacion")
        if data.get("oficio") not in OFICIOS:
            raise ComunidadError("oficio_campo_invalido")
        from models_comunidades import Comunidad
        pais = session.scalar(select(Comunidad.pais).where(Comunidad.id == item["comunidad_id"])) or "AR"
        try:
            telefono = para_whatsapp(telefono_normalizado(data.get("telefono")), pais)
        except ComunidadError:
            telefono = None
        if not telefono:
            raise ComunidadError("oficio_telefono_invalido")
        row = session.scalar(select(ComunidadOficio).where(ComunidadOficio.tenant_id == tenant_id,
                                                           ComunidadOficio.telefono == telefono).with_for_update())
        if row is None:
            row = ComunidadOficio(tenant_id=tenant_id, comunidad_id=item["comunidad_id"], telefono=telefono,
                                  nombre=_texto(data.get("nombre"), 120, "oficio_nombre_invalido", obligatorio=True),
                                  oficio=data["oficio"], zona=_texto(data.get("zona"), 120, "oficio_zona_invalida"),
                                  matricula=_texto(data.get("matricula"), 60, "oficio_matricula_invalida"),
                                  estado="activo", recomendaciones=[], denuncias=[], creado_por=item.get("persona_id"))
            session.add(row)
        elif row.estado != "activo":
            raise ComunidadError("oficio_en_revision", 409)
    recs = [r for r in (row.recomendaciones or []) if r.get("unidad_id") != item["unidad_id"]]
    recs.append({"unidad_id": item["unidad_id"], "comunidad_id": item["comunidad_id"], "estrellas": estrellas,
                 "comentario": comentario, "fecha": hoy_local().isoformat()})
    row.recomendaciones = recs
    session.flush()
    promedio, cantidad = _resumen(recs)
    return {"oficio": {"id": row.id, "estrellas": promedio, "recomendaciones": cantidad}}


def denunciar(session, tenant_id: int, item: dict, oficio_id: int) -> dict:
    row = session.scalar(select(ComunidadOficio).where(ComunidadOficio.id == oficio_id, ComunidadOficio.tenant_id == tenant_id)
                         .with_for_update())
    if row is None:
        raise ComunidadError("oficio_no_encontrado", 404)
    lista = list(row.denuncias or [])
    if item["unidad_id"] not in lista:
        lista.append(item["unidad_id"])
    row.denuncias = lista
    if len(lista) >= DENUNCIAS_PARA_OCULTAR and row.estado == "activo":
        row.estado = "en_revision"
    session.flush()
    return {"recibida": True}


# --- Administration -------------------------------------------------------------------------

def moderacion(session, tenant_id: int) -> dict:
    from models_comunidades import Comunidad
    comunidades = dict(session.execute(select(Comunidad.id, Comunidad.nombre).where(Comunidad.tenant_id == tenant_id)).all())
    filas = [_vista(r, None, comunidades, panel=True) for r in session.scalars(select(ComunidadOficio)
             .where(ComunidadOficio.tenant_id == tenant_id).order_by(ComunidadOficio.id.desc()).limit(200))]
    orden = {"en_revision": 0, "activo": 1}
    return {"oficios": sorted(filas, key=lambda o: orden.get(o["estado"], 2)),
            "en_revision": sum(1 for o in filas if o["estado"] == "en_revision")}


def moderar(session, tenant_id: int, oficio_id: int, accion: str) -> dict:
    row = session.scalar(select(ComunidadOficio).where(ComunidadOficio.id == oficio_id, ComunidadOficio.tenant_id == tenant_id)
                         .with_for_update())
    if row is None:
        raise ComunidadError("oficio_no_encontrado", 404)
    if accion == "quitar":
        row.estado = "quitado"
    elif accion == "restaurar":
        row.estado, row.denuncias = "activo", []
    else:
        raise ComunidadError("oficio_campo_invalido")
    session.flush()
    return {"oficio": {"id": row.id, "estado": row.estado}}
