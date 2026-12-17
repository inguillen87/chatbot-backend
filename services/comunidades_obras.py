"""Obras: every work of the community told from the decision to the last photo.

The administration opens a work (optionally tied to the vote that decided it), moves it
forward with short news and a progress percentage, and adds photos from before, during and
after. Neighbours see the same story in their portal. News and photos are appended and
never rewritten, so the trail cannot be tidied up afterwards.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models_comunidades import ComunidadObra, ComunidadVotacion
from services.comunidades import ComunidadError, _comunidad, hoy_local

ESTADOS = {"planificada": "Planificada", "en_curso": "En curso", "terminada": "Terminada", "suspendida": "Suspendida"}
MOMENTOS = {"antes": "Antes", "durante": "Durante", "despues": "Después"}
MAX_FOTOS, MAX_NOVEDADES = 12, 40
_IMAGENES = {"image/jpeg", "image/png", "image/webp"}


def _fecha(valor, campo):
    if valor in (None, ""):
        return None
    try:
        return date.fromisoformat(valor)
    except (TypeError, ValueError):
        raise ComunidadError(f"obra_{campo}_invalida") from None


def _texto(valor, largo, codigo, *, obligatorio=False):
    if valor in (None, "") and not obligatorio:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError(codigo)
    return " ".join(valor.split()) if largo <= 200 else valor.strip()


def _obra(session, tenant_id, comunidad_id, obra_id, *, bloquear=False) -> ComunidadObra:
    query = select(ComunidadObra).where(ComunidadObra.id == obra_id, ComunidadObra.tenant_id == tenant_id,
                                        ComunidadObra.comunidad_id == comunidad_id)
    row = session.scalar(query.with_for_update() if bloquear else query)
    if row is None:
        raise ComunidadError("obra_no_encontrada", 404)
    return row


def vista(row: ComunidadObra, *, pregunta: str | None = None, presupuestos: list | None = None) -> dict:
    fotos = row.fotos or []
    return {"presupuestos": presupuestos or [],
            "id": row.id, "titulo": row.titulo, "descripcion": row.descripcion, "estado": row.estado,
            "estado_texto": ESTADOS.get(row.estado, row.estado), "avance": row.avance,
            "presupuesto": None if row.presupuesto is None else str(row.presupuesto), "proveedor": row.proveedor,
            "votacion_id": row.votacion_id, "decidida_en": pregunta,
            "inicio": row.inicio.isoformat() if row.inicio else None,
            "fin_estimado": row.fin_estimado.isoformat() if row.fin_estimado else None,
            "terminada_en": row.terminada_en.isoformat() if row.terminada_en else None,
            "fotos": [{"n": i, "momento": f.get("momento"), "momento_texto": MOMENTOS.get(f.get("momento"), ""),
                       "fecha": f.get("fecha")} for i, f in enumerate(fotos)],
            "novedades": list(reversed(row.novedades or [])),
            "actualizada": row.updated_at.isoformat() if row.updated_at else None}


def _preguntas(session, tenant_id, rows) -> dict:
    ids = {r.votacion_id for r in rows if r.votacion_id}
    if not ids:
        return {}
    return dict(session.execute(select(ComunidadVotacion.id, ComunidadVotacion.pregunta)
                                .where(ComunidadVotacion.tenant_id == tenant_id, ComunidadVotacion.id.in_(ids))).all())


def obras(session, tenant_id: int, comunidad_id: int, *, limite: int = 30) -> list[dict]:
    rows = session.scalars(select(ComunidadObra).where(ComunidadObra.tenant_id == tenant_id,
        ComunidadObra.comunidad_id == comunidad_id).order_by(ComunidadObra.updated_at.desc()).limit(limite)).all()
    orden = {"en_curso": 0, "planificada": 1, "suspendida": 2, "terminada": 3}
    preguntas = _preguntas(session, tenant_id, rows)
    from services.comunidades_presupuestos import de_obras
    quotes = de_obras(session, tenant_id, [r.id for r in rows])
    return [vista(r, pregunta=preguntas.get(r.votacion_id), presupuestos=quotes.get(r.id))
            for r in sorted(rows, key=lambda r: orden.get(r.estado, 9))]


def crear(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    permitidos = {"titulo", "descripcion", "presupuesto", "proveedor", "votacion_id", "inicio", "fin_estimado"}
    if not isinstance(data, dict) or set(data) - permitidos:
        raise ComunidadError("obra_campo_invalido")
    presupuesto = data.get("presupuesto")
    if presupuesto not in (None, ""):
        try:
            presupuesto = Decimal(str(presupuesto).replace(",", "."))
        except InvalidOperation:
            raise ComunidadError("obra_presupuesto_invalido") from None
        if not presupuesto.is_finite() or not Decimal(0) < presupuesto < Decimal("1e12"):
            raise ComunidadError("obra_presupuesto_invalido")
        presupuesto = presupuesto.quantize(Decimal("0.01"))
    else:
        presupuesto = None
    votacion_id = data.get("votacion_id")
    if votacion_id not in (None, ""):
        if type(votacion_id) is not int or session.scalar(select(ComunidadVotacion.id).where(
                ComunidadVotacion.id == votacion_id, ComunidadVotacion.tenant_id == tenant_id,
                ComunidadVotacion.comunidad_id == comunidad_id)) is None:
            raise ComunidadError("obra_votacion_invalida")
    else:
        votacion_id = None
    inicio, fin = _fecha(data.get("inicio"), "inicio"), _fecha(data.get("fin_estimado"), "fin")
    if inicio and fin and fin < inicio:
        raise ComunidadError("obra_fin_invalida")
    hoy = hoy_local()
    row = ComunidadObra(tenant_id=tenant_id, comunidad_id=comunidad_id,
                        titulo=_texto(data.get("titulo"), 200, "obra_titulo_invalido", obligatorio=True),
                        descripcion=_texto(data.get("descripcion"), 2000, "obra_descripcion_invalida"),
                        presupuesto=presupuesto, proveedor=_texto(data.get("proveedor"), 200, "obra_proveedor_invalido"),
                        votacion_id=votacion_id, inicio=inicio, fin_estimado=fin, estado="planificada", avance=0,
                        fotos=[], novedades=[{"fecha": hoy.isoformat(), "texto": "Se cargó la obra.", "avance": 0}],
                        creado_por=autor_id)
    session.add(row)
    session.flush()
    return {"obra": vista(row)}


def avanzar(session, tenant_id: int, comunidad_id: int, obra_id: int, data: dict) -> dict:
    """A short news item, with the new progress and state. Reaching 100 % finishes the work."""
    if not isinstance(data, dict) or set(data) - {"texto", "avance", "estado", "avisar"}:
        raise ComunidadError("obra_campo_invalido")
    row = _obra(session, tenant_id, comunidad_id, obra_id, bloquear=True)
    texto = _texto(data.get("texto"), 500, "obra_novedad_invalida", obligatorio=True)
    avance, estado = data.get("avance", row.avance), data.get("estado")
    if type(avance) is not int or not 0 <= avance <= 100:
        raise ComunidadError("obra_avance_invalido")
    if estado is not None and estado not in ESTADOS:
        raise ComunidadError("obra_estado_invalido")
    novedades = list(row.novedades or [])
    if len(novedades) >= MAX_NOVEDADES:
        raise ComunidadError("obra_novedades_completas", 409)
    hoy = hoy_local()
    if estado is None:
        estado = "terminada" if avance == 100 else ("en_curso" if avance > 0 and row.estado == "planificada" else row.estado)
    if estado == "terminada":
        avance = 100
    if estado == "en_curso" and row.inicio is None:
        row.inicio = hoy
    row.terminada_en = hoy if estado == "terminada" else None
    row.avance, row.estado = avance, estado
    novedades.append({"fecha": hoy.isoformat(), "texto": texto, "avance": avance})
    row.novedades = novedades
    session.flush()
    aviso = None
    if data.get("avisar") is True:
        # The same news as a notice: neighbours who ask the assistant for notices see it too.
        from services.comunidades_operacion import publicar_aviso
        titulo = (f"Obra terminada: {row.titulo}" if estado == "terminada" else f"Obra: {row.titulo} ({avance} %)")[:200]
        aviso = publicar_aviso(session, tenant_id, comunidad_id, {"titulo": titulo, "cuerpo": texto})
    return {"obra": vista(row), "aviso_publicado": aviso is not None}


def agregar_foto(session, tenant_id: int, comunidad_id: int, obra_id: int, momento, contenido, *, storage=None) -> dict:
    from services import comunidades_cuentas as cuentas
    if momento not in MOMENTOS:
        raise ComunidadError("obra_momento_invalido")
    if not isinstance(contenido, bytes) or cuentas.formato(contenido) not in _IMAGENES:
        raise ComunidadError("obra_foto_invalida")
    row = _obra(session, tenant_id, comunidad_id, obra_id, bloquear=True)
    fotos = list(row.fotos or [])
    if len(fotos) >= MAX_FOTOS:
        raise ComunidadError("obra_fotos_completas", 409)
    referencia = cuentas.guardar_archivo(session, tenant_id, contenido, storage=storage)
    fotos.append({"ref": referencia, "momento": momento, "fecha": hoy_local().isoformat()})
    row.fotos = fotos
    session.flush()
    return {"obra": vista(row)}


def ver_foto(session, tenant_id: int, comunidad_id: int, obra_id: int, n: int) -> dict:
    from services.comunidades_cuentas import abrir_archivo, disponible
    row = _obra(session, tenant_id, comunidad_id, obra_id)
    fotos = row.fotos or []
    if type(n) is not int or not 0 <= n < len(fotos) or not disponible(fotos[n].get("ref")):
        raise ComunidadError("obra_foto_no_encontrada", 404)
    return {"url": abrir_archivo(fotos[n]["ref"])}
