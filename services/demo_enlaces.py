"""Create and count the demo links the platform team sends to prospects."""
import re
import secrets
from datetime import datetime, timezone

from sqlalchemy import func, select, update

from models_demo import DemoEnlace

SECTORES = {
    "municipios": ("ciudad", {"ciudad", "provincia", "departamento"}),
    "comunidades": ("nombre", {"nombre", "tipo", "pisos", "porPiso", "total"}),
    "comercios": ("nombre", {"nombre", "rubro"}),
    "colegios": ("nombre", {"nombre", "nivel"}),
}
ACCIONES = {"abrir": DemoEnlace.aperturas, "probar": DemoEnlace.pruebas, "contacto": DemoEnlace.contactos}
CODIGO = re.compile(r"[a-z2-9]{8}")
_LETRAS = "abcdefghijkmnpqrstuvwxyz23456789"  # no l, o, 0 or 1: a code may be read aloud
_TEXTO = re.compile(r"[^\w .,'º°()&-]")
MAX_ACTIVOS = 500


class DemoEnlaceError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def _limpio(value, maximo):
    if not isinstance(value, str):
        raise DemoEnlaceError("demo_enlace_invalido")
    return " ".join(_TEXTO.sub(" ", value).split())[:maximo].strip()


def _vista(row):
    fecha = lambda v: (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat() if v else None  # noqa: E731
    return {"id": row.id, "codigo": row.codigo, "sector": row.sector, "datos": row.datos, "cliente": row.cliente,
            "creado": fecha(row.created_at), "aperturas": row.aperturas, "pruebas": row.pruebas, "contactos": row.contactos,
            "ultima_apertura": fecha(row.ultima_apertura)}


def crear(session, data, *, autor_id=None):
    if not isinstance(data, dict) or set(data) - {"sector", "datos", "cliente"} or data.get("sector") not in SECTORES:
        raise DemoEnlaceError("demo_enlace_invalido")
    principal, permitidas = SECTORES[data["sector"]]
    crudos = data.get("datos")
    if not isinstance(crudos, dict) or set(crudos) - permitidas:
        raise DemoEnlaceError("demo_enlace_invalido")
    datos = {clave: texto for clave, valor in crudos.items() if (texto := _limpio(valor, 60))}
    if not datos.get(principal):
        raise DemoEnlaceError("demo_enlace_sin_nombre")
    if session.scalar(select(func.count(DemoEnlace.id)).where(DemoEnlace.estado == "activo")) >= MAX_ACTIVOS:
        raise DemoEnlaceError("demo_enlace_limite", 409)
    cliente = data.get("cliente")
    row = DemoEnlace(codigo="".join(secrets.choice(_LETRAS) for _ in range(8)), sector=data["sector"], datos=datos,
                     cliente=(_limpio(cliente, 120) or None) if cliente is not None else None,
                     creado_por=autor_id if type(autor_id) is int else None)
    session.add(row)
    session.flush()
    return _vista(row)


def listar(session):
    """The ones someone moved lately come first: that is who to call."""
    filas = session.scalars(select(DemoEnlace).where(DemoEnlace.estado == "activo")).all()
    vistas = [_vista(row) for row in filas]
    return sorted(vistas, key=lambda v: (v["ultima_apertura"] or "", v["creado"]), reverse=True)


def archivar(session, enlace_id):
    row = session.get(DemoEnlace, enlace_id)
    if row is None:
        raise DemoEnlaceError("demo_enlace_no_encontrado", 404)
    row.estado = "archivado"
    session.flush()
    return {"id": row.id}


def contar(session, codigo, accion):
    """One atomic +1. Nothing about the visitor reaches this function."""
    columna = ACCIONES.get(accion)
    if columna is None or not isinstance(codigo, str) or not CODIGO.fullmatch(codigo):
        return False
    valores = {columna: columna + 1}
    if accion == "abrir":
        valores[DemoEnlace.ultima_apertura] = datetime.now(timezone.utc)
    result = session.execute(update(DemoEnlace).where(DemoEnlace.codigo == codigo, DemoEnlace.estado == "activo")
                             .values(valores).execution_options(synchronize_session=False))
    return result.rowcount == 1
