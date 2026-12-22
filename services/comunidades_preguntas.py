"""Preguntas frecuentes de cada comunidad: the administration writes the answer once and the
assistant gives exactly those words.

The pilot administration's rule is the design: «responder utilizando únicamente datos
autorizados… no debería inventar». So a question is answered only when it clearly matches one
the administration loaded; otherwise the conversation goes on as before (menu, or a person).
Each match is counted, which is how the panel shows what people ask most.
"""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy import select

from models_comunidades import ComunidadPregunta
from services.comunidades import ComunidadError

MAX = 60
VACIAS = {"el", "la", "los", "las", "un", "una", "de", "del", "al", "a", "en", "y", "o", "que", "se", "es", "son", "hay", "me", "mi",
          "mis", "te", "tu", "su", "por", "para", "con", "como", "cuando", "donde", "cual", "cuales", "quien", "puedo", "puede",
          "tengo", "tiene", "hace", "hacer", "esta", "estan", "lo", "le", "si", "no", "ya", "hola", "buenas", "gracias", "favor", "necesito", "quiero", "saber"}


def _palabras(texto: str) -> set[str]:
    plano = unicodedata.normalize("NFKD", str(texto or "").lower()).encode("ascii", "ignore").decode()
    return {p[:-1] if len(p) > 4 and p.endswith("s") else p for p in re.findall(r"[a-z0-9]{3,}", plano)} - VACIAS


def _vista(fila: ComunidadPregunta) -> dict:
    return {"id": fila.id, "pregunta": fila.pregunta, "respuesta": fila.respuesta, "consultas": int(fila.consultas or 0)}


def _activas(session, tenant_id: int, comunidad_id: int):
    return session.scalars(select(ComunidadPregunta).where(ComunidadPregunta.tenant_id == tenant_id,
        ComunidadPregunta.comunidad_id == comunidad_id, ComunidadPregunta.estado == "activa").order_by(ComunidadPregunta.id)).all()


def preguntas(session, tenant_id: int, comunidad_id: int) -> dict:
    filas = [_vista(f) for f in _activas(session, tenant_id, comunidad_id)]
    return {"preguntas": filas, "mas_consultadas": [f for f in sorted(filas, key=lambda f: -f["consultas"]) if f["consultas"]][:5]}


def _texto(valor, largo: int) -> str:
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError("pregunta_campo_invalido")
    return valor.strip()


def guardar(session, tenant_id: int, comunidad_id: int, data: dict, pregunta_id: int | None = None) -> dict:
    if not isinstance(data, dict) or set(data) - {"pregunta", "respuesta"}:
        raise ComunidadError("pregunta_campo_invalido")
    pregunta, respuesta = _texto(data.get("pregunta"), 200), _texto(data.get("respuesta"), 800)
    if not _palabras(pregunta):
        raise ComunidadError("pregunta_sin_palabras")
    if pregunta_id is None:
        if len(_activas(session, tenant_id, comunidad_id)) >= MAX:
            raise ComunidadError("pregunta_limite")
        fila = ComunidadPregunta(tenant_id=tenant_id, comunidad_id=comunidad_id, pregunta=pregunta, respuesta=respuesta)
        session.add(fila)
    else:
        fila = _una(session, tenant_id, comunidad_id, pregunta_id)
        fila.pregunta, fila.respuesta = pregunta, respuesta
    session.flush()
    return {"pregunta": _vista(fila)}


def _una(session, tenant_id: int, comunidad_id: int, pregunta_id: int) -> ComunidadPregunta:
    fila = session.scalar(select(ComunidadPregunta).where(ComunidadPregunta.id == pregunta_id, ComunidadPregunta.tenant_id == tenant_id,
        ComunidadPregunta.comunidad_id == comunidad_id, ComunidadPregunta.estado == "activa"))
    if fila is None:
        raise ComunidadError("pregunta_no_encontrada", 404)
    return fila


def quitar(session, tenant_id: int, comunidad_id: int, pregunta_id: int) -> dict:
    _una(session, tenant_id, comunidad_id, pregunta_id).estado = "quitada"
    session.flush()
    return {"quitada": pregunta_id}


def responder(session, tenant_id: int, comunidad_id: int, entrada: str, *, contar: bool = True) -> str | None:
    """The loaded answer whose question shares most of its meaningful words with what was asked,
    or None. Needs two shared words (one, when the loaded question has a single one), half of the
    loaded question said, and no tie: when in doubt it stays silent rather than answer wrong."""
    dichas = _palabras(entrada)
    if not dichas:
        return None
    puntajes = []
    for fila in _activas(session, tenant_id, comunidad_id):
        propias = _palabras(fila.pregunta)
        comunes = len(dichas & propias)
        if propias and comunes >= min(2, len(propias)):
            # How much of the loaded question was said: extra words from the asker do not count against it.
            puntajes.append((comunes / len(propias), comunes, fila))
    if not puntajes:
        return None
    puntajes.sort(key=lambda p: (-p[0], -p[1], p[2].id))
    if puntajes[0][0] < 0.5:
        return None
    if len(puntajes) > 1 and puntajes[0][:2] == puntajes[1][:2]:
        return None  # two loaded questions fit equally: not sure enough to pick one
    fila = puntajes[0][2]
    if contar:
        fila.consultas = int(fila.consultas or 0) + 1
        session.flush()
    return fila.respuesta
