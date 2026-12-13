"""The neighbour's conversation: one engine for WhatsApp, the web assistant and the panel simulator.

``responder`` takes what the neighbour sent (text or the id of a button) plus the
small state of the conversation, and returns the messages to send, the new state
and whether a person should take over. It never sends anything itself. With
``simular=True`` nothing is written: the reply reads the same and says so.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

from services import comunidades_vida as vida
from services.comunidades import ComunidadError
from services.comunidades_vecino import MESES, vista

MENU = (("vecino_saldo", "Mis expensas"), ("vecino_reclamo", "Hacer un reclamo"), ("vecino_mas", "Más opciones"))
MAS = (("vecino_reservar", "Reservar un espacio"), ("vecino_votar", "Votaciones"), ("vecino_persona", "Hablar con alguien"))
_FECHA = re.compile(r"^\s*(\d{1,2})[/\-.](\d{1,2})(?:[/\-.](\d{2,4}))?\s*$")
NOTA = "\n\n(Simulación: no se registró nada.)"


def _plano(text) -> str:
    text = unicodedata.normalize("NFD", str(text or "").lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn").strip()


def _msg(texto, botones=()):
    return {"texto": texto, "botones": [{"id": key, "titulo": titulo} for key, titulo in botones]}


def _intencion(entrada: str) -> str | None:
    if entrada.startswith("vecino_"):
        return entrada
    texto = _plano(entrada)
    for palabras, intencion in ((("persona", "humano", "administrador", "alguien", "operador"), "vecino_persona"),
                                (("reclamo", "problema", "perdida", "roto", "rota", "romp", "gote", "inund", "no funciona", "no anda",
                                  "no cierra", "no prende", "sin luz", "sin agua", "queja"), "vecino_reclamo"),
                                (("reserv", "sum", "parrilla", "quincho", "cancha"), "vecino_reservar"),
                                (("vot", "asamblea", "consulta"), "vecino_votar"),
                                (("detalle", "por que", "en que se gast", "gastos"), "vecino_detalle"),
                                (("aviso", "novedad", "corte"), "vecino_avisos"),
                                (("debo", "expensa", "saldo", "deuda", "pagar", "cuanto"), "vecino_saldo")):
        if any(palabra in texto for palabra in palabras):
            return intencion
    return None


def responder(session, tenant_id: int, comunidad_id: int, unidad_id: int, entrada, estado=None, *,
              persona_id=None, simular=False, hoy: date | None = None, registrar_reclamo=None) -> dict:
    hoy = hoy or date.today()
    estado = dict(estado) if isinstance(estado, dict) else {}
    entrada = entrada.strip()[:1000] if isinstance(entrada, str) else ""
    paso, nota = estado.get("paso"), (NOTA if simular else "")
    fin = lambda mensajes, nuevo=None, derivar=False: {"mensajes": mensajes, "estado": nuevo or {}, "derivar": derivar}
    datos = lambda: vista(session, tenant_id, comunidad_id, unidad_id, hoy=hoy)

    # A flow in progress takes the next message, unless the neighbour clearly asks for something else.
    intencion = _intencion(entrada)
    if paso == "reclamo_texto" and not (intencion or "").startswith("vecino_p"):
        if len(entrada) < 5:
            return fin([_msg("Contame un poco más, en una frase: ¿qué pasa y dónde?")], estado)
        numero = "simulado"
        if not simular:
            from services.comunidades_operacion import registrar_reclamo as real
            unidad = datos()["unidad"]
            hecho = (registrar_reclamo or real)(session, tenant_id, comunidad_id, {
                "asunto": entrada[:200], "descripcion": entrada, "unidad": unidad,
                **({"persona_id": persona_id} if type(persona_id) is int else {})})
            numero = str(hecho["reclamo"]["nro_ticket"])[:8]
        return fin([_msg(f"Listo, quedó registrado. Tu número de seguimiento es {numero}. "
                         f"Te aviso por acá cuando haya novedades.{nota}", MENU)])
    if paso == "reserva_espacio" and entrada.startswith("espacio_"):
        return fin([_msg("¿Para qué día? Escribilo así: 24/12")], {"paso": "reserva_fecha", "espacio_id": int(entrada[8:])})
    if paso == "reserva_fecha" and intencion is None:
        match = _FECHA.match(entrada)
        try:
            dia = date(int(match.group(3) or hoy.year) % 100 + 2000 if match.group(3) else hoy.year,
                       int(match.group(2)), int(match.group(1))) if match else None
            if dia and not match.group(3) and dia < hoy:
                dia = dia.replace(year=hoy.year + 1)
        except ValueError:
            dia = None
        if dia is None or dia < hoy or dia > hoy + timedelta(days=vida.MAX_ANTICIPACION):
            return fin([_msg(f"No entendí la fecha. Escribila como 24/12, dentro de los próximos {vida.MAX_ANTICIPACION} días.")], estado)
        ocupados = {r["turno"] for r in vida.reservas(session, tenant_id, comunidad_id, desde=dia)
                    if r["fecha"] == dia.isoformat() and r["espacio_id"] == estado.get("espacio_id")}
        libres = [(f"turno_{key}", texto) for key, texto in vida.TURNOS.items() if key not in ocupados]
        if not libres:
            return fin([_msg(f"El {dia.day} de {MESES[dia.month - 1]} ya está todo reservado. Decime otro día.")], estado)
        return fin([_msg(f"El {dia.day} de {MESES[dia.month - 1]}, ¿en qué turno?", libres)],
                   {**estado, "paso": "reserva_turno", "fecha": dia.isoformat()})
    if paso == "reserva_turno" and entrada.startswith("turno_"):
        dia = date.fromisoformat(estado["fecha"])
        cuando = f"el {dia.day} de {MESES[dia.month - 1]} a la {vida.TURNOS.get(entrada[6:], '').lower()}"
        if not simular:
            try:
                vida.reservar(session, tenant_id, comunidad_id, {"espacio_id": estado["espacio_id"], "unidad_id": unidad_id,
                              "fecha": estado["fecha"], "turno": entrada[6:]}, origen="canal", hoy=hoy)
            except ComunidadError as exc:
                if exc.code == "reserva_turno_ocupado":
                    return fin([_msg("Justo lo acaban de reservar. Decime otro día.")], {**estado, "paso": "reserva_fecha"})
                return fin([_msg("No pude hacer la reserva. Te paso con la administración.")], derivar=True)
        return fin([_msg(f"Reservado {cuando}. ✅{nota}", MENU)])
    if paso == "voto" and entrada.startswith("voto_"):
        votacion_id, opcion = estado.get("votacion_id"), int(entrada[5:]) if entrada[5:].isdigit() else -1
        if not simular:
            try:
                vida.votar(session, tenant_id, comunidad_id, votacion_id, {"unidad_id": unidad_id, "opcion": opcion}, origen="canal")
            except ComunidadError:
                return fin([_msg("Esa votación ya cerró o la opción no es válida.", MENU)])
        return fin([_msg(f"Tu voto quedó registrado. Podés cambiarlo mientras la votación siga abierta.{nota}", MENU)])

    if intencion == "vecino_persona":
        return fin([_msg("Te paso con una persona de la administración. Mientras tanto el asistente no va a responder.")], derivar=True)
    if intencion == "vecino_reclamo":
        return fin([_msg("Contame qué pasa y dónde. Si es en tu unidad, lo anoto a tu nombre.")], {"paso": "reclamo_texto"})
    if intencion == "vecino_mas":
        return fin([_msg("También podés:", MAS)])
    if intencion == "vecino_reservar":
        lugares = vida.espacios(session, tenant_id, comunidad_id)
        if not lugares:
            return fin([_msg("Esta comunidad todavía no tiene espacios para reservar.", MENU)])
        return fin([_msg("¿Qué espacio querés reservar?", [(f"espacio_{l['id']}", l["nombre"][:20]) for l in lugares[:3]])],
                   {"paso": "reserva_espacio"})
    if intencion == "vecino_votar":
        abiertas = vida.votaciones(session, tenant_id, comunidad_id, solo_abiertas=True)
        if not abiertas:
            return fin([_msg("No hay votaciones abiertas en este momento.", MENU)])
        actual = abiertas[0]
        return fin([_msg(f"🗳️ {actual['pregunta']}\nVota una vez cada unidad.",
                         [(f"voto_{o['indice']}", o["texto"]) for o in actual["opciones"]])],
                   {"paso": "voto", "votacion_id": actual["id"]})
    mensajes = datos()["mensajes"]
    por_tipo = {m["tipo"]: m for m in mensajes}
    if intencion == "vecino_detalle":
        detalle = por_tipo.get("expensa_explicada")
        return fin([_msg(detalle["texto"] if detalle else "Todavía no hay expensas emitidas para tu unidad.", MENU)])
    if intencion == "vecino_avisos":
        avisos = [m for m in mensajes if m["tipo"] == "aviso"]
        return fin([_msg(m["texto"]) for m in avisos] or [_msg("No hay avisos vigentes.", MENU)])
    cuenta = por_tipo["estado_de_cuenta"]
    if intencion == "vecino_saldo":
        return fin([_msg(cuenta["texto"], (("vecino_detalle", "Ver el detalle"),) + MENU[1:])])
    saludo = "Hola. Soy el asistente de tu edificio. " if not entrada or _plano(entrada) in ("hola", "buenas", "buen dia", "menu") \
        else "No llegué a entenderte, pero te puedo ayudar con esto. "
    return fin([_msg(saludo + "¿Qué necesitás?", MENU)])


def responder_por_telefono(session, tenant_id: int, telefono: str, entrada, estado=None, **kw) -> dict:
    """Entry point for a channel: finds who is writing. Never guesses between two units."""
    from services.comunidades import personas_por_telefono
    quien = [item for item in personas_por_telefono(session, tenant_id, telefono) if item["unidad_id"] is not None]
    unidades = {(item["comunidad_id"], item["unidad_id"]): item for item in quien}
    if not unidades:
        return {"mensajes": [_msg("No encuentro tu número entre los vecinos. Te paso con la administración para que te den de alta.")],
                "estado": {}, "derivar": True}
    estado = dict(estado) if isinstance(estado, dict) else {}
    elegido = estado.get("unidad")
    if isinstance(entrada, str) and entrada.startswith("unidad_"):
        elegido, entrada = entrada[7:], ""
    clave = next((key for key in unidades if f"{key[0]}-{key[1]}" == elegido), None)
    if clave is None and len(unidades) == 1:
        clave = next(iter(unidades))
    if clave is None:
        opciones = [(f"unidad_{c}-{u}", f"{item['unidad']} · {item['comunidad']}"[:20]) for (c, u), item in list(unidades.items())[:3]]
        return {"mensajes": [_msg("Tenés más de una unidad. ¿Por cuál consultás?", opciones)], "estado": {}, "derivar": False}
    paso = {key: value for key, value in estado.items() if key != "unidad"}
    out = responder(session, tenant_id, clave[0], clave[1], entrada, paso, persona_id=unidades[clave]["persona_id"], **kw)
    out["estado"] = {**out["estado"], "unidad": f"{clave[0]}-{clave[1]}"}
    return out
