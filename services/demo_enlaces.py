"""Create and count the demo links the platform team sends to prospects."""
import re
import secrets
from datetime import datetime, timezone

from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from models_demo import DemoContacto, DemoEnlace, DemoUso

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


_USO = {"abrir": DemoUso.aperturas, "probar": DemoUso.pruebas, "contacto": DemoUso.contactos}
MAX_CONTACTOS = 300


def contar_uso(session, sector, accion):
    """One more for today's total of that demo. Nothing about the visitor reaches this function."""
    from services.comunidades import hoy_local
    columna = _USO.get(accion)
    if columna is None or sector not in SECTORES:
        return False
    hoy = hoy_local()
    sumar = update(DemoUso).where(DemoUso.dia == hoy, DemoUso.sector == sector).values({columna: columna + 1}).execution_options(synchronize_session=False)
    if session.execute(sumar).rowcount:
        return True
    try:
        with session.begin_nested():
            session.add(DemoUso(dia=hoy, sector=sector, **{clave: int(clave == columna.key) for clave in ("aperturas", "pruebas", "contactos")}))
        return True
    except IntegrityError:  # another visitor created today's row first
        return session.execute(sumar).rowcount == 1


def uso(session, dias=30):
    from services.comunidades import hoy_local
    desde = hoy_local() - timedelta(days=dias - 1)
    filas = session.execute(select(DemoUso.sector, func.sum(DemoUso.aperturas), func.sum(DemoUso.pruebas), func.sum(DemoUso.contactos))
                            .where(DemoUso.dia >= desde).group_by(DemoUso.sector)).all()
    por_sector = {sector: (int(a or 0), int(p or 0), int(c or 0)) for sector, a, p, c in filas}
    return {"dias": dias, "sectores": [{"sector": sector, "aperturas": por_sector.get(sector, (0, 0, 0))[0],
                                        "pruebas": por_sector.get(sector, (0, 0, 0))[1], "contactos": por_sector.get(sector, (0, 0, 0))[2]}
                                       for sector in SECTORES]}


def pedir_contacto(session, data):
    """«Que me llamen»: a name, a phone and which demo. No free text."""
    if not isinstance(data, dict) or set(data) - {"nombre", "telefono", "sector", "demo", "web"} or data.get("sector") not in SECTORES:
        raise DemoEnlaceError("demo_contacto_invalido")
    if data.get("web"):  # a field people never see: only a form-filling robot writes in it
        return {"recibido": True}
    nombre = _limpio(data.get("nombre"), 80)
    telefono = re.sub(r"[\s().+-]", "", data["telefono"]) if isinstance(data.get("telefono"), str) else ""
    if len(nombre) < 2:
        raise DemoEnlaceError("demo_contacto_nombre")
    if not re.fullmatch(r"[0-9]{8,15}", telefono):
        raise DemoEnlaceError("demo_contacto_telefono")
    demo = _limpio(data["demo"], 80) if data.get("demo") is not None else ""
    if session.scalar(select(DemoContacto.id).where(DemoContacto.telefono == telefono, DemoContacto.sector == data["sector"]).limit(1)):
        return {"recibido": True}  # asked twice: one call is enough
    if session.scalar(select(func.count(DemoContacto.id))) >= MAX_CONTACTOS:
        raise DemoEnlaceError("demo_contacto_lleno", 429)
    # Several requests in a row ring the team's devices once.
    reciente = session.scalar(select(func.max(DemoContacto.created_at)))
    session.add(DemoContacto(nombre=nombre, telefono=telefono, sector=data["sector"], demo=demo or None))
    contar_uso(session, data["sector"], "contacto")
    session.flush()
    if reciente is not None and reciente.tzinfo is None:
        reciente = reciente.replace(tzinfo=timezone.utc)
    return {"recibido": True, "avisar": reciente is None or (datetime.now(timezone.utc) - reciente).total_seconds() > 60}


def contactos(session):
    filas = session.scalars(select(DemoContacto).order_by(DemoContacto.id.desc())).all()
    return [{"id": row.id, "nombre": row.nombre, "telefono": row.telefono, "sector": row.sector, "demo": row.demo,
             "creado": (row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)).isoformat()} for row in filas]


def borrar_contacto(session, contacto_id):
    """The call was made: their data goes away."""
    if not session.execute(delete(DemoContacto).where(DemoContacto.id == contacto_id)).rowcount:
        raise DemoEnlaceError("demo_contacto_no_encontrado", 404)
    return {"id": contacto_id}
