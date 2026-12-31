"""Searching the way people type: «perez» finds «Pérez» and «GONZALEZ» finds «González».

A plain ILIKE ignores upper case but not accents, so whoever looks for a neighbour or a customer by name has
to remember how it was written. These helpers fold both sides the same way: lower case, the vowels without
their accent and «ñ» as «n», exactly as the search boxes of the panel do in the browser, so «nunez» typed
on a keyboard without that key still finds «Núñez».

Only `lower` and `replace` are used, so the same expression runs on PostgreSQL and on the SQLite of the tests
(whose `lower` only knows ASCII: that is why the upper-case accented vowels are listed too).
"""

from sqlalchemy import func

_PARES = (
    ("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u"),
    ("Á", "a"), ("É", "e"), ("Í", "i"), ("Ó", "o"), ("Ú", "u"), ("Ü", "u"), ("ñ", "n"), ("Ñ", "n"),
)
_TABLA = str.maketrans({con: sin for con, sin in _PARES})


def plano(texto) -> str:
    """The text as it is compared: lower case, vowels without accent, «ñ» as «n»."""
    return str(texto or "").translate(_TABLA).lower().translate(_TABLA)


def sin_tildes(columna):
    """SQL expression with the column folded the same way as `plano`."""
    expresion = func.lower(columna)
    for con, sin in _PARES:
        expresion = func.replace(expresion, con, sin)
    return expresion


def contiene(columna, texto):
    """Filter: the column holds what the person typed, whatever the case and the accents."""
    return sin_tildes(columna).like(f"%{plano(texto)}%")
