"""What a neighbour gets in a conversation: balance, the month explained, notices and their claims.

One place builds these answers so WhatsApp, the web assistant and the panel
preview say exactly the same thing. Output is plain text plus up to three reply
buttons (the limit of a WhatsApp interactive message); nothing here sends anything.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from models import MunicipioTicket
from models_comunidades import (Comunidad, ComunidadAviso, ComunidadCargo, ComunidadGasto, ComunidadLiquidacion, ComunidadPago,
                                ComunidadReclamo, ComunidadUnidad)
from services.comunidades import ComunidadError, hoy_local
from services.comunidades_expensas import _comparacion, _m
from services.comunidades_operacion import CERRADOS, aviso_a_la_vista, avisos_para

MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")
RUBROS = {"sueldos_y_cargas": "sueldos del personal", "servicios": "servicios (luz, agua, gas)",
          "mantenimiento": "mantenimiento", "limpieza": "limpieza", "seguros": "seguros",
          "administracion": "administración", "ascensores": "ascensores", "seguridad": "seguridad",
          "fondo_de_reserva": "fondo de reserva", "otros": "otros gastos"}
SIMBOLOS = {"ARS": "$", "USD": "US$", "UYU": "$U", "CLP": "CLP$", "MXN": "MX$", "COP": "COL$", "BRL": "R$", "EUR": "€"}
BOTONES = (("vecino_detalle", "Ver el detalle"), ("vecino_reclamo", "Hacer un reclamo"),
           ("vecino_persona", "Hablar con alguien"))


def dinero(value, moneda: str) -> str:
    """1234567.5 → «$ 1.234.567,50». Spanish grouping; the currency is always shown."""
    number = Decimal(str(value)).quantize(Decimal("0.01"))
    entero, _, centavos = f"{abs(number):,.2f}".partition(".")
    return f"{'-' if number < 0 else ''}{SIMBOLOS.get(moneda, moneda + ' ')} {entero.replace(',', '.')},{centavos}".replace("  ", " ")


def periodo_texto(periodo: str) -> str:
    if periodo == "0000-00":
        return "saldo de inicio"
    year, month = periodo.split("-")
    return f"{MESES[int(month) - 1]} de {year}"


def _fecha(value: date) -> str:
    return f"{value.day} de {MESES[value.month - 1]}"


def vista(session, tenant_id: int, comunidad_id: int, unidad_id: int, *, hoy: date | None = None, rol: str | None = None) -> dict:
    """Everything one unit is told, as the messages it would receive."""
    hoy = hoy or hoy_local()
    fila = session.execute(select(ComunidadUnidad, Comunidad).join(Comunidad, Comunidad.id == ComunidadUnidad.comunidad_id)
        .where(ComunidadUnidad.id == unidad_id, ComunidadUnidad.tenant_id == tenant_id,
               ComunidadUnidad.comunidad_id == comunidad_id, Comunidad.tenant_id == tenant_id)).first()
    if fila is None:
        raise ComunidadError("unidad_no_encontrada", 404)
    unidad, comunidad = fila
    moneda = comunidad.moneda
    cargado = Decimal(str(session.scalar(select(func.coalesce(func.sum(ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas), 0))
        .where(ComunidadCargo.tenant_id == tenant_id, ComunidadCargo.unidad_id == unidad.id)) or 0))
    pagado = Decimal(str(session.scalar(select(func.coalesce(func.sum(ComunidadPago.importe), 0))
        .where(ComunidadPago.tenant_id == tenant_id, ComunidadPago.unidad_id == unidad.id,
               ComunidadPago.estado == "registrado")) or 0))
    saldo = cargado - pagado
    ultima = session.execute(select(ComunidadLiquidacion, ComunidadCargo.importe + ComunidadCargo.interes + ComunidadCargo.multas)
        .join(ComunidadCargo, ComunidadCargo.liquidacion_id == ComunidadLiquidacion.id)
        .where(ComunidadCargo.unidad_id == unidad.id, ComunidadCargo.tenant_id == tenant_id,
               ComunidadLiquidacion.periodo != "0000-00")
        .order_by(ComunidadLiquidacion.periodo.desc()).limit(1)).first()

    if ultima is None and saldo > 0:
        # Only the balance carried over from before the system.
        cuenta = (f"{comunidad.nombre}, unidad {unidad.codigo}: tenés {dinero(saldo, moneda)} para pagar."
                  "\nEs deuda de períodos anteriores.")
    elif ultima is None and saldo == 0:
        cuenta = f"{comunidad.nombre}, unidad {unidad.codigo}: todavía no hay expensas emitidas."
    elif saldo <= 0:
        cuenta = (f"{comunidad.nombre}, unidad {unidad.codigo}: estás al día. ✅"
                  + (f"\nTenés {dinero(-saldo, moneda)} a favor para el próximo mes." if saldo < 0 else ""))
    else:
        liquidacion, _importe = ultima
        vence = liquidacion.vencimiento
        cuando = "" if vence is None else (f"\nVenció el {_fecha(vence)}." if vence < hoy else f"\nVence el {_fecha(vence)}.")
        cuenta = f"{comunidad.nombre}, unidad {unidad.codigo}: tenés {dinero(saldo, moneda)} para pagar.{cuando}"

    mensajes = [{"tipo": "estado_de_cuenta", "texto": cuenta,
                 "botones": [{"id": key, "titulo": titulo} for key, titulo in BOTONES]}]

    if ultima is not None:
        liquidacion, importe = ultima
        por_rubro = {rubro: Decimal(str(valor)) for rubro, valor in session.execute(select(ComunidadGasto.rubro,
            func.sum(ComunidadGasto.importe)).where(ComunidadGasto.liquidacion_id == liquidacion.id,
            ComunidadGasto.tenant_id == tenant_id).group_by(ComunidadGasto.rubro)).all()}
        total = sum(por_rubro.values(), Decimal(0))
        lineas = [f"Tu expensa de {periodo_texto(liquidacion.periodo)}: {dinero(importe, moneda)}.",
                  f"El edificio gastó {dinero(total, moneda)} en total. Lo que más pesó:"]
        for rubro, valor in sorted(por_rubro.items(), key=lambda kv: -kv[1])[:3]:
            lineas.append(f"• {RUBROS.get(rubro, rubro).capitalize()}: {dinero(valor, moneda)}")
        comparacion = _comparacion(session, tenant_id, liquidacion, total, por_rubro)
        if comparacion and Decimal(comparacion["diferencia"]):
            sube = Decimal(comparacion["diferencia"]) > 0
            motivo = ""
            if comparacion["cambios"]:
                principal = comparacion["cambios"][0]
                if (Decimal(principal["diferencia"]) > 0) == sube:
                    motivo = f", sobre todo por {RUBROS.get(principal['rubro'], principal['rubro'])}"
            porcentaje = str(abs(Decimal(comparacion["variacion_pct"]))).replace(".", ",")
            lineas.append(f"Es {porcentaje} % {'más' if sube else 'menos'} que en "
                          f"{periodo_texto(comparacion['periodo'])}{motivo}.")
        mensajes.append({"tipo": "expensa_explicada", "texto": "\n".join(lineas), "botones": []})

    avisos = session.scalars(select(ComunidadAviso).where(ComunidadAviso.tenant_id == tenant_id,
        ComunidadAviso.comunidad_id == comunidad.id, ComunidadAviso.estado == "publicado", aviso_a_la_vista(), avisos_para(rol))
        .order_by(ComunidadAviso.publicado_en.desc()).limit(2)).all()
    for aviso in avisos:
        mensajes.append({"tipo": "aviso", "aviso_id": aviso.id, "texto": f"📣 {aviso.titulo}\n{aviso.cuerpo}", "botones": []})

    abiertos = session.execute(select(MunicipioTicket.asunto, MunicipioTicket.nro_ticket)
        .join(ComunidadReclamo, ComunidadReclamo.ticket_id == MunicipioTicket.id)
        .where(ComunidadReclamo.tenant_id == tenant_id, ComunidadReclamo.unidad_id == unidad.id,
               MunicipioTicket.tenant_id == tenant_id,
               func.lower(func.coalesce(MunicipioTicket.estado, "")).notin_(CERRADOS))
        .order_by(MunicipioTicket.id.desc()).limit(3)).all()
    if abiertos:
        mensajes.append({"tipo": "reclamos", "botones": [], "texto": "Tus reclamos en curso:\n" + "\n".join(
            f"• {asunto or 'Reclamo'} (seguimiento {str(numero)[:8]})" for asunto, numero in abiertos)})
    if comunidad.tipo != "consorcio":
        from services.comunidades_vocabulario import adaptar_mensajes
        mensajes = adaptar_mensajes(mensajes, comunidad.tipo, proteger=(comunidad.nombre, unidad.codigo))
    return {"unidad": unidad.codigo, "comunidad": comunidad.nombre, "saldo": _m(saldo), "moneda": moneda,
            "mensajes": mensajes}
