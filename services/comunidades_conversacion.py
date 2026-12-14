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
from services.comunidades import ComunidadError, hoy_local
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
                                (("visita", "viene ", "vienen ", "invitad", "dejar pasar", "dejen pasar", "autoriz"), "vecino_visita"),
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


def etiquetas(nombres, limite=20) -> list[str]:
    """Button titles of at most ``limite`` characters that stay readable: «Parrilla de la terraza» → «Parrilla».

    Cuts at a word, drops trailing little words, and falls back to a numbered
    label only when two names would end up looking the same.
    """
    cortas = []
    for nombre in nombres:
        palabras, texto = " ".join(str(nombre).split()).split(" "), ""
        for palabra in palabras:
            if len((texto + " " + palabra).strip()) > limite:
                break
            texto = (texto + " " + palabra).strip()
        partes = texto.split(" ") if texto else [palabras[0][:limite]]
        if len(partes) < len(palabras):
            while len(partes) > 1 and len(partes[-1]) <= 3:
                partes.pop()
        cortas.append(" ".join(partes))
    if len({c.lower() for c in cortas}) < len(cortas):
        cortas = [f"{i + 1}. {c}"[:limite] for i, c in enumerate(cortas)]
    return cortas


def responder(session, tenant_id: int, comunidad_id: int, unidad_id: int, entrada, estado=None, *,
              persona_id=None, simular=False, hoy: date | None = None, registrar_reclamo=None,
              foto=None, nombre=None) -> dict:
    hoy = hoy or hoy_local()
    estado = dict(estado) if isinstance(estado, dict) else {}
    entrada = entrada.strip()[:1000] if isinstance(entrada, str) else ""
    paso, nota = estado.get("paso"), (NOTA if simular else "")
    fin = lambda mensajes, nuevo=None, derivar=False: {"mensajes": mensajes, "estado": nuevo or {}, "derivar": derivar}
    datos = lambda: vista(session, tenant_id, comunidad_id, unidad_id, hoy=hoy)

    # A flow in progress takes the next message, unless the neighbour clearly asks for something else.
    intencion = _intencion(entrada)
    foto = foto if isinstance(foto, str) and 1 <= len(foto) <= 255 else estado.get("foto")
    if foto and paso is None and len(entrada) < 5:
        # A photo on its own is almost always a problem being reported: keep it and ask for one sentence.
        return fin([_msg("Recibí la foto. Contame en una frase qué pasa y dónde, y lo registro.")],
                   {"paso": "reclamo_texto", "foto": foto})
    if foto and paso is None:
        paso, intencion = "reclamo_texto", None
    if paso == "reclamo_texto" and intencion != "vecino_persona":
        if len(entrada) < 5:
            return fin([_msg("Contame un poco más, en una frase: ¿qué pasa y dónde?")], {**estado, "paso": "reclamo_texto"})
        numero = "simulado"
        from services.comunidades_operacion import clasificar
        tema = clasificar(entrada)
        if not simular:
            from services.comunidades_operacion import registrar_reclamo as real
            unidad = datos()["unidad"]
            hecho = (registrar_reclamo or real)(session, tenant_id, comunidad_id, {
                "asunto": entrada[:200], "descripcion": entrada, "unidad": unidad, "origen": "canal",
                **({"foto": foto} if foto else {}),
                **({"persona_id": persona_id} if type(persona_id) is int else {})})
            numero = str(hecho["reclamo"]["nro_ticket"])[:8]
        seguimiento = ("En la cuenta real te llega acá mismo un número de seguimiento." if simular
                       else f"Tu número de seguimiento es {numero}.")
        return fin([_msg(f"Listo, quedó registrado{' con tu foto' if foto else ''} en «{tema}». "
                         f"{seguimiento} La administración ya lo tiene y te aviso por acá "
                         f"cuando haya novedades.{nota}", MENU)])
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

    if paso == "visita_nombre" and intencion is None:
        nombre = " ".join(entrada.split())[:120]
        if len(nombre) < 2:
            return fin([_msg("¿Cómo se llama quien viene?")], estado)
        return fin([_msg(f"¿Para qué día autorizo a {nombre}?", (("visita_hoy", "Hoy"), ("visita_manana", "Mañana")))],
                   {"paso": "visita_fecha", "nombre": nombre})
    if paso == "visita_fecha" and (intencion is None or entrada in ("visita_hoy", "visita_manana")):
        plano = _plano(entrada).lower()
        if entrada == "visita_hoy" or plano == "hoy":
            dia = hoy
        elif entrada == "visita_manana" or plano in ("manana", "mañana"):
            dia = hoy + timedelta(days=1)
        else:
            match = _FECHA.match(entrada)
            try:
                dia = date(hoy.year, int(match.group(2)), int(match.group(1))) if match else None
                if dia and dia < hoy:
                    dia = dia.replace(year=hoy.year + 1)
            except ValueError:
                dia = None
        if dia is None or dia > hoy + timedelta(days=vida.MAX_VISITA_DIAS):
            return fin([_msg("Decime hoy, mañana o una fecha como 24/12.", (("visita_hoy", "Hoy"), ("visita_manana", "Mañana")))], estado)
        if not simular:
            try:
                vida.autorizar_visita(session, tenant_id, comunidad_id, {"unidad_id": unidad_id, "nombre": estado.get("nombre"),
                                      "fecha": dia.isoformat()}, origen="canal", hoy=hoy)
            except ComunidadError:
                return fin([_msg("No pude registrar la visita. Te paso con la administración.")], derivar=True)
        cuando = "hoy" if dia == hoy else "mañana" if dia == hoy + timedelta(days=1) else f"el {dia.day} de {MESES[dia.month - 1]}"
        return fin([_msg(f"Listo: {estado.get('nombre')} puede entrar {cuando}. Ya figura en la lista de la entrada. ✅{nota}", MENU)])
    if intencion == "vecino_visita":
        return fin([_msg("¿Cómo se llama quien viene? Lo anoto en la lista de la entrada.")], {"paso": "visita_nombre"})
    if intencion == "vecino_persona":
        return fin([_msg("Te paso con una persona de la administración. Mientras tanto el asistente no va a responder.")], derivar=True)
    if intencion == "vecino_reclamo":
        if len(entrada) >= 25 and not entrada.startswith("vecino_"):
            # The neighbour already said what is wrong: do not make them repeat it.
            return responder(session, tenant_id, comunidad_id, unidad_id, entrada, {"paso": "reclamo_texto", "confirmado": True},
                             persona_id=persona_id, simular=simular, hoy=hoy, registrar_reclamo=registrar_reclamo, foto=foto)
        return fin([_msg("Contame qué pasa y dónde. Si tenés una foto, mandala también.")], {"paso": "reclamo_texto"})
    if intencion == "vecino_mas":
        return fin([_msg("También podés:", MAS)])
    if intencion == "vecino_reservar":
        lugares = vida.espacios(session, tenant_id, comunidad_id)
        if not lugares:
            return fin([_msg("Esta comunidad todavía no tiene espacios para reservar.", MENU)])
        titulos = etiquetas([l["nombre"] for l in lugares[:3]])
        return fin([_msg("¿Qué espacio querés reservar?", [(f"espacio_{l['id']}", t) for l, t in zip(lugares[:3], titulos)])],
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
    saludo = f"Hola{', ' + nombre if nombre else ''}. Soy el asistente de {datos()['comunidad']}. " if not entrada or _plano(entrada) in ("hola", "buenas", "buen dia", "menu") \
        else "No llegué a entenderte, pero te puedo ayudar con esto. "
    return fin([_msg(saludo + "¿Qué necesitás?", MENU)])


def responder_por_telefono(session, tenant_id: int, telefono: str, entrada, estado=None, *, foto=None, **kw) -> dict:
    """Entry point for a channel. The phone number is the neighbour's identity.

    Nobody is asked who they are. With one unit the answer is direct. With several,
    balances come for all of them at once, and the unit is only asked for what
    belongs to one unit (a booking, a vote).
    """
    from services.comunidades import personas_por_telefono
    quien = [item for item in personas_por_telefono(session, tenant_id, telefono) if item["unidad_id"] is not None]
    unidades = {(item["comunidad_id"], item["unidad_id"]): item for item in quien}
    if not unidades:
        return {"mensajes": [_msg("Este número todavía no está asociado a ninguna unidad. Ya le avisé a la administración "
                                  "para que te sumen; no hace falta que hagas nada más.")], "estado": {}, "derivar": True}
    estado = dict(estado) if isinstance(estado, dict) else {}
    entrada = entrada if isinstance(entrada, str) else ""
    elegido = estado.get("unidad")
    if entrada.startswith("unidad_"):
        elegido, entrada = entrada[7:], estado.pop("pendiente", "")
    claves = list(unidades)
    clave = next((key for key in claves if f"{key[0]}-{key[1]}" == elegido), claves[0] if len(claves) == 1 else None)
    paso = {key: value for key, value in estado.items() if key not in ("unidad", "pendiente")}
    nombre = quien[0]["nombre"].split(" ")[0]
    intencion = _intencion(entrada.strip())
    if clave is None and not paso and intencion in ("vecino_reservar", "vecino_votar"):
        titulos = etiquetas([unidades[key]["unidad"] for key in claves[:3]])
        return {"mensajes": [_msg("¿Para cuál de tus unidades?", [(f"unidad_{c}-{u}", t) for (c, u), t in zip(claves[:3], titulos)])],
                "estado": {"pendiente": intencion}, "derivar": False}
    if clave is None and not paso and not foto and intencion in (None, "vecino_saldo"):
        # Several units, a general question: every balance in one answer, no questions back.
        lineas = [responder(session, tenant_id, c, u, "vecino_saldo", **kw)["mensajes"][0]["texto"] for c, u in claves[:5]]
        cabeza = f"Hola, {nombre}. " if intencion is None else ""
        return {"mensajes": [_msg(cabeza + "Así están tus unidades:\n\n" + "\n\n".join(lineas), MENU)], "estado": {}, "derivar": False}
    clave = clave or claves[0]
    out = responder(session, tenant_id, clave[0], clave[1], entrada, paso, persona_id=unidades[clave]["persona_id"],
                    foto=foto, nombre=nombre, **kw)
    out["estado"] = {**out["estado"], **({"unidad": f"{clave[0]}-{clave[1]}"} if len(claves) == 1 or elegido else {})}
    return out


def a_whatsapp(mensaje: dict) -> dict:
    """One engine message as a WhatsApp Cloud API message body (without the recipient)."""
    botones = mensaje.get("botones") or []
    if not botones:
        return {"type": "text", "text": {"body": mensaje["texto"][:4096], "preview_url": False}}
    return {"type": "interactive", "interactive": {"type": "button", "body": {"text": mensaje["texto"][:1024]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"][:256], "title": b["titulo"][:20]}}
                                   for b in botones[:3]]}}}


def de_whatsapp(message: dict) -> dict:
    """What the neighbour sent, from one inbound WhatsApp message: text or button id, and a photo if there is one."""
    tipo = message.get("type") if isinstance(message, dict) else None
    if tipo == "text":
        return {"entrada": str((message.get("text") or {}).get("body") or ""), "foto": None}
    if tipo == "interactive":
        reply = (message.get("interactive") or {}).get("button_reply") or (message.get("interactive") or {}).get("list_reply") or {}
        return {"entrada": str(reply.get("id") or ""), "foto": None}
    if tipo == "button":
        return {"entrada": str((message.get("button") or {}).get("payload") or ""), "foto": None}
    if tipo == "image":
        image = message.get("image") or {}
        media = str(image.get("id") or "")
        return {"entrada": str(image.get("caption") or ""), "foto": f"whatsapp-media:{media}"[:255] if media else None}
    if tipo == "audio":
        return {"entrada": "", "foto": None, "audio": str((message.get("audio") or {}).get("id") or "")}
    return {"entrada": "", "foto": None}
