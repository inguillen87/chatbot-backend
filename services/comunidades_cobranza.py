"""Gestión de cobro: each step taken on a unit in arrears, and what was agreed.

Asked for by the pilot administration: «dejar asentadas respuestas, compromisos, acuerdos y el
resultado de las gestiones». A step is a fact the administration records about its own work; it
changes no balance. A promise whose date passed while the unit still owes is shown as overdue,
so the next call starts from what was said in the last one.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from models import User
from models_comunidades import ComunidadGestion, ComunidadUnidad
from services.comunidades import ComunidadError

TIPOS = {"llamada": "Llamada", "whatsapp": "WhatsApp", "email": "Correo", "carta": "Carta", "visita": "En persona", "acuerdo": "Acuerdo de pago"}
RESULTADOS = {"sin_respuesta": "Sin respuesta", "promete_pagar": "Se comprometió a pagar", "pago": "Pagó", "reclama": "Discute el importe",
              "legal": "Pasa a asesoramiento legal", "otro": "Otro"}


def _unidad(session, tenant_id: int, comunidad_id: int, codigo) -> ComunidadUnidad:
    if not isinstance(codigo, str) or not codigo.strip():
        raise ComunidadError("gestion_campo_invalido")
    unidad = session.scalar(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
        ComunidadUnidad.comunidad_id == comunidad_id, ComunidadUnidad.codigo == codigo.strip()))
    if unidad is None:
        raise ComunidadError("gestion_unidad_no_encontrada", 404)
    return unidad


def registrar(session, tenant_id: int, comunidad_id: int, data: dict, *, autor_id=None, hoy: date | None = None) -> dict:
    if not isinstance(data, dict) or set(data) - {"unidad", "tipo", "resultado", "nota", "compromiso_fecha", "compromiso_importe"}:
        raise ComunidadError("gestion_campo_invalido")
    unidad = _unidad(session, tenant_id, comunidad_id, data.get("unidad"))
    tipo, resultado, nota = data.get("tipo"), data.get("resultado"), data.get("nota")
    if tipo not in TIPOS or resultado not in RESULTADOS or (nota is not None and (not isinstance(nota, str) or len(nota) > 300)):
        raise ComunidadError("gestion_campo_invalido")
    fecha, importe = None, None
    if data.get("compromiso_fecha") not in (None, ""):
        try:
            fecha = date.fromisoformat(str(data["compromiso_fecha"]))
        except ValueError:
            raise ComunidadError("gestion_campo_invalido") from None
        if fecha < (hoy or date.today()):
            raise ComunidadError("gestion_compromiso_pasado")
    if data.get("compromiso_importe") not in (None, ""):
        try:
            importe = Decimal(str(data["compromiso_importe"])).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise ComunidadError("gestion_campo_invalido") from None
        if not Decimal("0") < importe < Decimal("1000000000"):
            raise ComunidadError("gestion_campo_invalido")
    if (fecha or importe) and resultado != "promete_pagar":
        raise ComunidadError("gestion_compromiso_sin_promesa")
    fila = ComunidadGestion(tenant_id=tenant_id, comunidad_id=comunidad_id, unidad_id=unidad.id, tipo=tipo, resultado=resultado,
                            nota=" ".join(nota.split()) or None if isinstance(nota, str) else None,
                            compromiso_fecha=fecha, compromiso_importe=importe,
                            autor_id=autor_id if type(autor_id) is int else None)
    session.add(fila)
    session.flush()
    return {"gestion": _vista(fila, unidad.codigo, None, hoy or date.today(), True)}


def _vista(fila: ComunidadGestion, unidad: str, autor: str | None, hoy: date, debe: bool) -> dict:
    return {"id": fila.id, "unidad": unidad, "tipo": fila.tipo, "tipo_texto": TIPOS.get(fila.tipo, fila.tipo),
            "resultado": fila.resultado, "resultado_texto": RESULTADOS.get(fila.resultado, fila.resultado), "nota": fila.nota,
            "compromiso_fecha": fila.compromiso_fecha.isoformat() if fila.compromiso_fecha else None,
            "compromiso_importe": f"{fila.compromiso_importe:.2f}" if fila.compromiso_importe is not None else None,
            "compromiso_vencido": bool(fila.compromiso_fecha and fila.compromiso_fecha < hoy and debe),
            "quien": autor, "cuando": fila.created_at.isoformat() if fila.created_at else None}


def gestiones(session, tenant_id: int, comunidad_id: int, *, hoy: date | None = None) -> dict:
    """Units that owe, each with its steps (newest first) and whether a promise is overdue."""
    from services import comunidades_expensas as expensas
    hoy = hoy or date.today()
    cuenta = expensas.cuenta_corriente(session, tenant_id, comunidad_id)
    deben = {fila["unidad"]: fila for fila in cuenta["unidades"] if float(fila.get("vencido") or 0) > 0}
    filas = session.execute(select(ComunidadGestion, ComunidadUnidad.codigo, User.name)
        .join(ComunidadUnidad, ComunidadUnidad.id == ComunidadGestion.unidad_id)
        .outerjoin(User, User.id == ComunidadGestion.autor_id)
        .where(ComunidadGestion.tenant_id == tenant_id, ComunidadGestion.comunidad_id == comunidad_id)
        .order_by(ComunidadGestion.id.desc()).limit(1000)).all()
    por_unidad: dict[str, list] = {}
    for fila, codigo, autor in filas:
        por_unidad.setdefault(codigo, []).append(_vista(fila, codigo, autor, hoy, codigo in deben))
    unidades = []
    for codigo in sorted(set(deben) | set(por_unidad)):
        pasos = por_unidad.get(codigo, [])
        deuda = deben.get(codigo)
        unidades.append({"unidad": codigo, "debe": str(deuda["vencido"]) if deuda else None, "titular": deuda.get("titular") if deuda else None,
                         "gestiones": pasos, "sin_gestion": bool(deuda) and not pasos,
                         "compromiso_vencido": bool(pasos and pasos[0]["compromiso_vencido"])})
    unidades.sort(key=lambda u: (not u["compromiso_vencido"], not u["sin_gestion"], u["unidad"]))
    return {"unidades": unidades, "tipos": [{"clave": k, "texto": v} for k, v in TIPOS.items()],
            "resultados": [{"clave": k, "texto": v} for k, v in RESULTADOS.items()],
            "resumen": {"con_deuda": len(deben), "sin_gestion": sum(1 for u in unidades if u["sin_gestion"]),
                        "compromisos_vencidos": sum(1 for u in unidades if u["compromiso_vencido"])}}
