"""The same assistant speaks each community's language.

A building has units and «expensas»; a gated community has lots; a club has members
and dues. The engine writes building Spanish once; this layer adapts its own fixed
phrases (never what the neighbour wrote, never names or codes) to the community type.
"""
from __future__ import annotations

import re

# (pattern, replacement) in order; patterns only match the engine's own phrases.
_REGLAS = {
    "barrio_cerrado": (
        (r"\bunidades\b", "lotes"), (r"\bUnidades\b", "Lotes"), (r"\bunidad\b", "lote"), (r"\bUnidad\b", "Lote"),
        (r"\bEl edificio\b", "El barrio"), (r"\bel edificio\b", "el barrio"), (r"\bdel edificio\b", "del barrio"),
        (r"\bEn el edificio\b", "En el barrio"),
    ),
    "complejo": (
        (r"\bunidades\b", "dúplex"), (r"\bUnidades\b", "Dúplex"), (r"\bunidad\b", "dúplex"), (r"\bUnidad\b", "Dúplex"),
        (r"\bEl edificio\b", "El complejo"), (r"\bel edificio\b", "el complejo"), (r"\bdel edificio\b", "del complejo"),
        (r"\bEn el edificio\b", "En el complejo"),
    ),
    "club": (
        (r"\bMis expensas\b", "Mi cuota"), (r"\bexpensas\b", "cuotas"), (r"\bExpensas\b", "Cuotas"),
        (r"\bexpensa\b", "cuota"), (r"\bExpensa\b", "Cuota"),
        (r"\btus unidades\b", "tus socios"), (r"\bunidades\b", "socios"), (r"\bunidad\b", "socio"), (r"\bUnidad\b", "Socio"),
        (r"\bEl edificio\b", "El club"), (r"\bel edificio\b", "el club"), (r"\bdel edificio\b", "del club"),
        (r"\bEn el edificio\b", "En el club"),
    ),
}
_COMPILADAS = {tipo: tuple((re.compile(p), r) for p, r in reglas) for tipo, reglas in _REGLAS.items()}


def adaptar_texto(texto: str, tipo: str | None, *, proteger: tuple[str, ...] = ()) -> str:
    reglas = _COMPILADAS.get(tipo or "")
    if not reglas or not isinstance(texto, str):
        return texto
    # Names (the community's own name, a unit code) must never be rewritten.
    guardados = {}
    for i, valor in enumerate(v for v in proteger if v):
        marca = f"\u0000{i}\u0000"
        if valor in texto:
            texto, guardados[marca] = texto.replace(valor, marca), valor
    for patron, reemplazo in reglas:
        texto = patron.sub(reemplazo, texto)
    for marca, valor in guardados.items():
        # «lote Lote 10» → «Lote 10»: the code already says what it is.
        palabra = valor.split(" ", 1)[0].casefold()
        texto = re.sub(r"\b([A-Za-zÁÉÍÓÚáéíóú]+) " + re.escape(marca),
                       lambda m: marca if m.group(1).casefold() == palabra else m.group(0), texto)
    for marca, valor in guardados.items():
        texto = texto.replace(marca, valor)
    return texto


def adaptar_mensajes(mensajes: list, tipo: str | None, *, proteger: tuple[str, ...] = ()) -> list:
    if tipo not in _COMPILADAS:
        return mensajes
    salida = []
    for mensaje in mensajes or []:
        nuevo = dict(mensaje)
        nuevo["texto"] = adaptar_texto(mensaje.get("texto"), tipo, proteger=proteger)
        nuevo["botones"] = [{**b, "titulo": adaptar_texto(b.get("titulo"), tipo, proteger=proteger)} for b in mensaje.get("botones") or []]
        salida.append(nuevo)
    return salida
