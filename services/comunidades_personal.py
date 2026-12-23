"""Personal de cada comunidad: who works there and what happened with each one.

Asked for by the pilot administration (novedades, licencias, recibos). It is a register with
dates and who loaded it — it does not compute salaries or apply labour rules, which the
administration said must be validated by a professional before becoming automatic.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from models import User
from models_comunidades import ComunidadEmpleado, ComunidadNovedadPersonal
from services.comunidades import ComunidadError, _comunidad, hoy_local

PUESTOS = {"encargado": "Encargado/a", "suplente": "Suplente", "limpieza": "Limpieza", "vigilancia": "Vigilancia",
           "mantenimiento": "Mantenimiento", "administrativo": "Administrativo/a", "otro": "Otro"}
TIPOS = {"licencia": "Licencia", "vacaciones": "Vacaciones", "ausencia": "Ausencia", "horas_extra": "Horas extra",
         "recibo_entregado": "Recibo de sueldo firmado", "otro": "Otra novedad"}
AUSENCIAS = ("licencia", "vacaciones", "ausencia")
MAX = 60


def _texto(valor, largo, *, obligatorio=False):
    if valor in (None, "") and not obligatorio:
        return None
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > largo:
        raise ComunidadError("personal_campo_invalido")
    return " ".join(valor.split())


def _fecha(valor, *, obligatoria=False):
    if valor in (None, "") and not obligatoria:
        return None
    try:
        dia = date.fromisoformat(valor)
    except (TypeError, ValueError):
        raise ComunidadError("personal_campo_invalido") from None
    if not 1950 <= dia.year <= 2100:
        raise ComunidadError("personal_campo_invalido")
    return dia


def _empleado(session, tenant_id, comunidad_id, empleado_id):
    fila = session.scalar(select(ComunidadEmpleado).where(ComunidadEmpleado.id == empleado_id,
        ComunidadEmpleado.tenant_id == tenant_id, ComunidadEmpleado.comunidad_id == comunidad_id)) if type(empleado_id) is int else None
    if fila is None:
        raise ComunidadError("personal_no_encontrado", 404)
    return fila


def alta(session, tenant_id: int, comunidad_id: int, data: dict) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    if not isinstance(data, dict) or set(data) - {"nombre", "puesto", "ingreso", "horario"}:
        raise ComunidadError("personal_campo_invalido")
    puesto = data.get("puesto", "encargado")
    if puesto not in PUESTOS:
        raise ComunidadError("personal_campo_invalido")
    activos = session.scalars(select(ComunidadEmpleado.id).where(ComunidadEmpleado.tenant_id == tenant_id,
        ComunidadEmpleado.comunidad_id == comunidad_id, ComunidadEmpleado.estado == "activa")).all()
    if len(activos) >= MAX:
        raise ComunidadError("personal_limite")
    ingreso = _fecha(data.get("ingreso"))
    if ingreso and ingreso > hoy_local():
        raise ComunidadError("personal_campo_invalido")
    fila = ComunidadEmpleado(tenant_id=tenant_id, comunidad_id=comunidad_id, nombre=_texto(data.get("nombre"), 200, obligatorio=True),
                             puesto=puesto, ingreso=ingreso, horario=_texto(data.get("horario"), 120))
    session.add(fila)
    session.flush()
    return {"empleado": {"id": fila.id, "nombre": fila.nombre}}


def baja(session, tenant_id: int, comunidad_id: int, empleado_id: int) -> dict:
    fila = _empleado(session, tenant_id, comunidad_id, empleado_id)
    fila.estado = "baja"
    session.flush()
    return {"empleado": {"id": fila.id, "estado": fila.estado}}


def novedad(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None) -> dict:
    if not isinstance(data, dict) or set(data) - {"empleado_id", "tipo", "desde", "hasta", "nota"}:
        raise ComunidadError("personal_campo_invalido")
    empleado = _empleado(session, tenant_id, comunidad_id, data.get("empleado_id"))
    tipo = data.get("tipo")
    desde, hasta = _fecha(data.get("desde"), obligatoria=True), _fecha(data.get("hasta"))
    if tipo not in TIPOS or empleado.estado != "activa" or (hasta and hasta < desde) or (hasta and tipo not in AUSENCIAS):
        raise ComunidadError("personal_campo_invalido")
    fila = ComunidadNovedadPersonal(tenant_id=tenant_id, comunidad_id=comunidad_id, empleado_id=empleado.id, tipo=tipo,
                                    desde=desde, hasta=hasta, nota=_texto(data.get("nota"), 300),
                                    autor_id=autor_id if type(autor_id) is int else None)
    session.add(fila)
    session.flush()
    return {"novedad": {"id": fila.id, "tipo": tipo}}


def personal(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None) -> dict:
    _comunidad(session, tenant_id, comunidad_id)
    hoy = hoy or hoy_local()
    empleados = session.scalars(select(ComunidadEmpleado).where(ComunidadEmpleado.tenant_id == tenant_id,
        ComunidadEmpleado.comunidad_id == comunidad_id, ComunidadEmpleado.estado == "activa").order_by(ComunidadEmpleado.nombre)).all()
    ids = [e.id for e in empleados]
    novedades = session.scalars(select(ComunidadNovedadPersonal).where(ComunidadNovedadPersonal.tenant_id == tenant_id,
        ComunidadNovedadPersonal.empleado_id.in_(ids or [-1])).order_by(ComunidadNovedadPersonal.desde.desc(), ComunidadNovedadPersonal.id.desc())).all()
    autores = dict(session.execute(select(User.id, User.name).where(
        User.id.in_(sorted({n.autor_id for n in novedades if n.autor_id}) or [-1]))).all())
    por_empleado, ausentes, con_recibo = {}, set(), set()
    for n in novedades:
        if n.tipo in AUSENCIAS and n.desde <= hoy <= (n.hasta or n.desde):
            ausentes.add(n.empleado_id)
        if n.tipo == "recibo_entregado" and (n.desde.year, n.desde.month) == (hoy.year, hoy.month):
            con_recibo.add(n.empleado_id)
        por_empleado.setdefault(n.empleado_id, []).append(
            {"id": n.id, "tipo": n.tipo, "tipo_texto": TIPOS.get(n.tipo, n.tipo), "desde": n.desde.isoformat(),
             "hasta": n.hasta.isoformat() if n.hasta else None, "nota": n.nota, "quien": autores.get(n.autor_id)})
    return {"empleados": [{"id": e.id, "nombre": e.nombre, "puesto": e.puesto, "puesto_texto": PUESTOS.get(e.puesto, e.puesto),
                           "ingreso": e.ingreso.isoformat() if e.ingreso else None, "horario": e.horario,
                           "ausente_hoy": e.id in ausentes, "recibo_del_mes": e.id in con_recibo,
                           "novedades": por_empleado.get(e.id, [])[:8]} for e in empleados],
            "puestos": [{"clave": k, "texto": v} for k, v in PUESTOS.items()],
            "tipos": [{"clave": k, "texto": v, "con_hasta": k in AUSENCIAS} for k, v in TIPOS.items()],
            "resumen": {"activos": len(empleados), "ausentes_hoy": len(ausentes), "recibos_del_mes": len(con_recibo)}}
