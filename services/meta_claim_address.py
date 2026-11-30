"""Understand where a claim happens, the way people say it (typed or spoken).

Corners ("Rivadavia y Arias", "Rivadavia esq. Arias", "cruce de Arias con
Rivadavia"), between streets ("Arias entre Rivadavia y Primera Junta") and
street + number keep working. Vague answers ("acá", "en mi casa") are not
taken as an address: the person gets clear examples instead.
"""
from __future__ import annotations

import re
import unicodedata

_VAGUE = {"aca", "aqui", "ahi", "alla", "en mi casa", "mi casa", "la plaza", "la esquina", "enfrente",
          "en la esquina", "por aca", "cerca", "no se", "nose", "en el barrio", "la calle", "en la calle"}
_NOT_A_STREET = re.compile(
    r"\b(arbol|arboles|rama|ramas|basura|pozo|bache|luz|luces|agua|perro|perros|auto|autos|ruido|olor|"
    r"problema|reclamo|roto|rota|rotos|caido|caida|hola|gracias|cancelar|confirmar)\b")
_PREFIX = re.compile(r"^(?:en\s+)?(?:la\s+)?(?:esquina\s+(?:de\s+)?|cruce\s+(?:de\s+)?|interseccion\s+(?:de\s+)?)",
                     re.IGNORECASE)
_STREET = r"[A-Za-zÀ-ÿ0-9º°'.][A-Za-zÀ-ÿ0-9º°'. ]{1,40}?"
_BETWEEN = re.compile(rf"^(?:calle\s+)?({_STREET})\s+entre\s+({_STREET})\s+y\s+({_STREET})$", re.IGNORECASE)
_CORNER = re.compile(rf"^(?:calle\s+)?({_STREET})\s+(?:y|e|con|esq\.?|esquina)\s+(?:calle\s+)?({_STREET})$",
                     re.IGNORECASE)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _clean(part: str) -> str:
    return " ".join(part.strip(" ,.;").split())


def _streetlike(part: str) -> bool:
    folded = _fold(part)
    return (2 <= len(folded) <= 40 and any(c.isalpha() for c in folded)
            and not _NOT_A_STREET.search(folded) and folded not in _VAGUE)


def understand_address(text: str | None) -> dict | None:
    """{"text": canonical, "kind": "esquina"|"entre"} for corners and between-streets; else None."""
    if not isinstance(text, str):
        return None
    raw = " ".join(text.strip().rstrip(".!").split())
    if not 3 <= len(raw) <= 160 or re.search(r"https?://|@", raw):
        return None
    body = _PREFIX.sub("", raw).strip()
    body = re.sub(r",?\s*(?:jun[ií]n|buenos aires|bs\.? ?as\.?)\s*$", "", body, flags=re.IGNORECASE).strip()
    between = _BETWEEN.match(body)
    if between:
        street, first, second = (_clean(group) for group in between.groups())
        if all(_streetlike(part) for part in (street, first, second)):
            return {"text": f"{street} entre {first} y {second}", "kind": "entre"}
    corner = _CORNER.match(body)
    if corner:
        first, second = (_clean(group) for group in corner.groups())
        if _streetlike(first) and _streetlike(second) and _fold(first) != _fold(second):
            return {"text": f"{first} y {second}", "kind": "esquina"}
    return None


def is_vague_place(text: str | None) -> bool:
    return isinstance(text, str) and _fold(text).strip(" .!?") in _VAGUE


ADDRESS_HELP = ("No me quedó clara la ubicación 🤔 Podés decírmela de cualquiera de estas formas:\n\n"
                "• Calle y número: *Rivadavia 300*\n"
                "• Una esquina: *Rivadavia y Arias*\n"
                "• Entre calles: *Arias entre Rivadavia y Primera Junta*\n"
                "• Con una referencia: *frente a la Plaza 25 de Mayo*\n"
                "• 📍 Tu ubicación: tocá el clip 📎 → *Ubicación* → *Enviar tu ubicación actual*\n\n"
                "También podés mandarme un audio diciéndolo.")
