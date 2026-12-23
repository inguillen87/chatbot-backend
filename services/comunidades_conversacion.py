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
MAS = (("vecino_reservar", "Reservar un espacio"), ("vecino_votar", "Votaciones"), ("vecino_visita", "Autorizar una visita"),
       ("vecino_paquetes", "Paquetes en la entrada"), ("vecino_estado_reclamo", "Mis reclamos"), ("vecino_como_pagar", "Cómo pagar"),
       ("vecino_avisos", "Avisos"), ("vecino_telefonos", "Teléfonos útiles"), ("vecino_portal", "Mi portal"),
       ("vecino_persona", "Hablar con alguien"))
# What a neighbour writes when they need a tradesperson, and which trade it is.
OFICIOS_CLAVES = {"plomer": "plomero", "electricist": "electricista", "gasista": "gasista", "cerrajer": "cerrajero",
                  "pintor": "pintor", "albanil": "albanil", "aire acondicionado": "aire", "carpinter": "carpintero",
                  "jardiner": "jardinero", "flete": "fletes", "mudanza": "fletes", "tecnico": "tecnico", "oficio": None,
                  "recomenda": None, "conocen a": None, "conoces a": None}
OFICIOS_PALABRAS = tuple(OFICIOS_CLAVES)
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
    for palabras, intencion in ((("portal", "mi app", "la app", "pagina del vecino", "mi pagina", "link personal"), "vecino_portal"),
                                (("plan de pago", "en cuotas", "cuotas", "financiar", "no puedo pagar", "no llego a pagar"), "vecino_plan"),
                                (("tengo una idea", "una propuesta", "proponer", "propongo", "sugerencia", "sugiero"), "vecino_idea"),
                                (("la obra", "las obras", "una obra", "obras del", "obras en", "como va la pintura", "cuando terminan", "trabajos en el"), "vecino_obras"),
                                (("objetos perdidos", "perdidos y encontrados", "se me perdio", "se me cayo", "perdi mi", "perdi mis",
                                  "perdi el ", "perdi la ", "perdi las", "perdi los", "perdi un", "encontre un", "encontre el ",
                                  "encontre la ", "encontre las", "encontre los", "alguien encontro", "alguien vio"), "vecino_perdidos"),
                                (("novedades", "resumen del mes", "que paso este mes", "noticias del edificio", "noticias del barrio"), "vecino_novedades"),
                                (("reglamento", "el acta", "las actas", "acta de", "documento", "seguro del", "poliza", "planos", "papeles del"), "vecino_documentos"),
                                (("agenda", "calendario", "cuando es la asamblea", "proxima asamblea", "fumig",
                                  "proximo corte", "que eventos", "que hay esta semana"), "vecino_agenda"),
                                (("mercado", "vendo", "vender", "compro", "comprar", "regalo", "canje", "permuto", "presto"), "vecino_mercado"),
                                (("persona", "humano", "administrador", "con alguien", "operador"), "vecino_persona"),
                                (("como pago", "como pagar", "donde pago", "alias", "cbu", "transferi", "medios de pago"), "vecino_como_pagar"),
                                (("ya pague", "ya lo pague", "comprobante"), "vecino_ya_pague"),
                                (("mi reclamo", "mis reclamos", "estado del reclamo", "como va el reclamo", "numero de reclamo"), "vecino_estado_reclamo"),
                                (("paquete", "encomienda", "llego algo", "correo"), "vecino_paquetes"),
                                (("telefono", "emergencia", "de guardia", "numero del", "numero de la"), "vecino_telefonos"),
                                (("visita", "viene ", "vienen ", "invitad", "dejar pasar", "dejen pasar", "autoriz"), "vecino_visita"),
                                (("reclamo", "problema", "perdida", "roto", "rota", "romp", "gote", "inund", "no funciona", "no anda",
                                  "no cierra", "no prende", "sin luz", "sin agua", "queja"), "vecino_reclamo"),
                                (OFICIOS_PALABRAS, "vecino_oficios"),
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


def responder(session, tenant_id: int, comunidad_id: int, unidad_id: int, entrada, estado=None, **kw) -> dict:
    """The neighbour's conversation, in the words of this kind of community (building, gated community, club)."""
    resultado = _responder(session, tenant_id, comunidad_id, unidad_id, entrada, estado, **kw)
    from models_comunidades import Comunidad, ComunidadUnidad
    comunidad = session.get(Comunidad, comunidad_id)
    tipo = getattr(comunidad, "tipo", None)
    if tipo and tipo != "consorcio":
        from services.comunidades_vocabulario import adaptar_mensajes
        unidad = session.get(ComunidadUnidad, unidad_id)
        resultado = {**resultado, "mensajes": adaptar_mensajes(resultado.get("mensajes"), tipo,
                     proteger=(getattr(comunidad, "nombre", None), getattr(unidad, "codigo", None)))}
    return resultado


def _responder(session, tenant_id: int, comunidad_id: int, unidad_id: int, entrada, estado=None, *,
              persona_id=None, simular=False, hoy: date | None = None, registrar_reclamo=None,
              foto=None, nombre=None) -> dict:
    hoy = hoy or hoy_local()
    estado = dict(estado) if isinstance(estado, dict) else {}
    entrada = entrada.strip()[:1000] if isinstance(entrada, str) else ""
    paso, nota = estado.get("paso"), (NOTA if simular else "")
    fin = lambda mensajes, nuevo=None, derivar=False: {"mensajes": mensajes, "estado": nuevo or {}, "derivar": derivar}
    rol = None
    if type(persona_id) is int:
        from models_comunidades import ComunidadPersona
        quien = session.get(ComunidadPersona, persona_id)
        if quien is not None and quien.tenant_id == tenant_id and quien.comunidad_id == comunidad_id and quien.estado == "activa":
            rol = quien.rol
    datos = lambda: vista(session, tenant_id, comunidad_id, unidad_id, hoy=hoy, rol=rol)

    def a_la_administracion(asunto: str, texto: str, foto_ticket=None):
        """Leaves it in the organization's inbox (category Administración); the team answers from the ticket."""
        if simular:
            return None
        from services.comunidades_operacion import registrar_reclamo as real
        return (registrar_reclamo or real)(session, tenant_id, comunidad_id, {
            "asunto": asunto, "descripcion": texto, "categoria": "Administración", "unidad": datos()["unidad"],
            "origen": "canal", **({"foto": foto_ticket} if foto_ticket else {}),
            **({"persona_id": persona_id} if type(persona_id) is int else {})})["reclamo"]

    # A flow in progress takes the next message, unless the neighbour clearly asks for something else.
    intencion = _intencion(entrada)
    foto = foto if isinstance(foto, str) and 1 <= len(foto) <= 255 else estado.get("foto")
    if paso == "comprobante" and intencion in (None, "vecino_ya_pague"):
        if not foto and len(entrada) < 5:
            return fin([_msg("Mandame una foto del comprobante, o escribí el monto y la fecha del pago.")], {"paso": "comprobante"})
        # A person in the administration imputes it: the chat never marks a payment by itself.
        hecho = a_la_administracion("Comprobante de pago para imputar", entrada if len(entrada) >= 5 else "Comprobante enviado por WhatsApp.", foto)
        numero = f" (número {str(hecho['nro_ticket'])[:8]})" if hecho else ""
        return fin([_msg(f"Listo, la administración ya tiene tu comprobante{numero}. Cuando lo imputen vas a ver el saldo al día." + nota, MENU)])
    if foto and paso is None and len(entrada) < 5:
        # A photo on its own is almost always a problem being reported: keep it and ask for one sentence.
        return fin([_msg("Recibí la foto. Contame en una frase qué pasa y dónde, y lo registro.")],
                   {"paso": "reclamo_texto", "foto": foto})
    if foto and paso is None:
        paso, intencion = "reclamo_texto", None
    if paso == "reclamo_texto" and intencion != "vecino_persona":
        if len(entrada) < 5:
            return fin([_msg("Contame un poco más, en una frase: ¿qué pasa y dónde?")],
                       {**estado, "paso": "reclamo_texto", **({"foto": foto} if foto else {})})
        numero = "simulado"
        from services.comunidades_operacion import clasificar
        tema = estado.get("tema") or clasificar(entrada)
        if not simular:
            from services.comunidades_operacion import registrar_reclamo as real
            unidad = datos()["unidad"]
            hecho = (registrar_reclamo or real)(session, tenant_id, comunidad_id, {
                "asunto": (("URGENTE: " if estado.get("urgente") else "") + entrada)[:200], "descripcion": entrada, "unidad": unidad, "origen": "canal",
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
        if estado.get("fecha"):
            dia = date.fromisoformat(estado["fecha"])
            return responder(session, tenant_id, comunidad_id, unidad_id, f"{dia.day}/{dia.month}",
                             {"paso": "visita_fecha", "nombre": nombre}, persona_id=persona_id,
                             simular=simular, hoy=hoy, registrar_reclamo=registrar_reclamo, nombre=nombre)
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
        pase = ""
        if not simular:
            try:
                hecho = vida.autorizar_visita(session, tenant_id, comunidad_id, {"unidad_id": unidad_id, "nombre": estado.get("nombre"),
                                              "fecha": dia.isoformat()}, origen="canal", hoy=hoy)
                pase = f"\nCódigo de ingreso: *{vida.codigo_visita(hecho['visita']['id'])}*. Pasáselo para que lo diga en la entrada."
            except ComunidadError:
                return fin([_msg("No pude registrar la visita. Te paso con la administración.")], derivar=True)
        cuando = "hoy" if dia == hoy else "mañana" if dia == hoy + timedelta(days=1) else f"el {dia.day} de {MESES[dia.month - 1]}"
        return fin([_msg(f"Listo: {estado.get('nombre')} puede entrar {cuando}. Ya figura en la lista de la entrada. ✅{pase}{nota}", MENU)])
    if intencion == "vecino_ya_pague":
        return fin([_msg("¡Gracias! Mandame una foto del comprobante y se lo paso a la administración para que lo impute.")],
                   {"paso": "comprobante"})
    if intencion == "vecino_como_pagar":
        from services.comunidades_porteria import datos as datos_comunidad, texto_como_pagar
        texto = texto_como_pagar(datos_comunidad(session, tenant_id, comunidad_id)["pago"])
        if texto is None:
            return fin([_msg("La administración todavía no cargó los datos de pago. Te paso con alguien para que te los den.")], derivar=True)
        return fin([_msg(texto, (("vecino_ya_pague", "Ya pagué"), ("vecino_saldo", "Mis expensas")))])
    if intencion == "vecino_obras":
        from services.comunidades_obras import obras as obras_de
        lista = [o for o in obras_de(session, tenant_id, comunidad_id, limite=8) if o["estado"] in ("en_curso", "planificada")][:3]
        if not lista:
            terminadas = [o for o in obras_de(session, tenant_id, comunidad_id, limite=3) if o["estado"] == "terminada"]
            texto = ("No hay obras en curso. La última terminada: «" + terminadas[0]["titulo"] + "». ✅") if terminadas \
                else "No hay obras cargadas por ahora."
            return fin([_msg(texto, MENU)])
        lineas = []
        for o in lista:
            barra = "▰" * round(o["avance"] / 10) + "▱" * (10 - round(o["avance"] / 10))
            ultima = o["novedades"][0]["texto"] if o["novedades"] else ""
            lineas.append(f"🏗️ {o['titulo']}: {o['estado_texto'].lower()}\n{barra} {o['avance']} %" + (f"\nÚltima novedad: {ultima}" if ultima else ""))
        return fin([_msg("\n\n".join(lineas) + "\n\nLas fotos de antes y después están en tu portal.", (("vecino_portal", "Mi portal"),) + MENU[:2])])
    if intencion == "vecino_oficios":
        from services import comunidades_oficios as oficios_red
        texto_plano = _plano(entrada)
        oficio = next((valor for clave, valor in OFICIOS_CLAVES.items() if valor and clave in texto_plano), None)
        red = oficios_red.red(session, tenant_id, unidad_id, oficio=oficio)
        candidatos = (red["oficios"] + red["de_la_administracion"])[:3]
        nombre_oficio = oficios_red.OFICIOS[oficio][0].lower() if oficio else "oficios"
        if not candidatos:
            return fin([_msg(f"Todavía nadie recomendó {nombre_oficio}. Si conocés a alguien de confianza, recomendalo desde tu portal "
                             "y ayudás a todos tus vecinos.", (("vecino_portal", "Mi portal"),) + MENU[:2])])
        lineas = []
        for o in candidatos:
            sello = "✔ trabaja con tu administración" if o["de_la_administracion"] else \
                (f"{o['estrellas']:.1f} ★ · {o['recomendaciones']} vecino{'s' if o['recomendaciones'] != 1 else ''}" if o["estrellas"] else "")
            lineas.append(f"{o['emoji']} {o['nombre']} ({o['oficio_texto']}) {sello}\n{o['whatsapp']}")
        return fin([_msg(f"Los que recomiendan tus vecinos para {nombre_oficio}:\n\n" + "\n\n".join(lineas)
                         + "\n\nSi algo es de las partes comunes, mejor hacé un reclamo.", (("vecino_reclamo", "Hacer un reclamo"), ("vecino_portal", "Mi portal")))])
    if intencion == "vecino_novedades":
        from services.comunidades_cuentas import enlace as enlace_cuentas
        try:
            url = enlace_cuentas(tenant_id, comunidad_id).replace("/cuentas/", "/novedades/")
        except Exception:
            url = None
        if not url:
            return fin([_msg("Todavía no hay novedades para mostrar.", MENU)])
        return fin([_msg(f"📰 Las novedades de tu comunidad: en qué se gastó, cómo van las obras, lo que viene y lo que se votó.\n{url}", MENU)])
    if intencion == "vecino_documentos":
        from services.comunidades_documentos import documentos
        lista = documentos(session, tenant_id, comunidad_id, solo_vecinos=True)[:6]
        if not lista:
            return fin([_msg("La administración todavía no subió documentos. Si necesitás uno, te paso con alguien.",
                             (("vecino_persona", "Hablar con alguien"),) + MENU[:2])])
        lineas = [f"{d['emoji']} {d['titulo']} ({d['categoria_texto'].lower()})" for d in lista]
        return fin([_msg("Documentos de tu comunidad:\n" + "\n".join(lineas) + "\n\nLos abrís desde tu portal, en «Documentos».",
                         (("vecino_portal", "Mi portal"),) + MENU[:2])])
    if intencion == "vecino_agenda":
        from services.comunidades_documentos import eventos
        lista = eventos(session, tenant_id, comunidad_id, limite=5)
        if not lista:
            return fin([_msg("No hay nada agendado por ahora. 🗓️", MENU)])
        lineas = []
        for e in lista:
            dia = date.fromisoformat(e["fecha"])
            lineas.append(f"{e['emoji']} {dia.day} de {MESES[dia.month - 1]}, {e['hora']} h: {e['titulo']}" + (f" ({e['lugar']})" if e["lugar"] else ""))
        return fin([_msg("Lo que viene en tu comunidad:\n" + "\n".join(lineas) + "\n\nDesde tu portal lo sumás a tu calendario.",
                         (("vecino_portal", "Mi portal"),) + MENU[:2])])
    if intencion == "vecino_idea":
        # Without the idea form published, ideas are proposed and supported in the portal.
        return fin([_msg("¡Buenísimo! Las ideas se proponen desde tu portal: los vecinos las apoyan con un toque y, si juntan "
                         "los apoyos, la administración tiene que responderlas.", (("vecino_portal", "Mi portal"),))])
    if intencion == "vecino_agendar":
        # Without the agenda form published, the same three things go step by step in the chat.
        return fin([_msg("¿Qué querés agendar? Las actividades con cupo están en tu portal.",
                         (("vecino_reservar", "Reservar un espacio"), ("vecino_visita", "Autorizar una visita"), ("vecino_portal", "Mi portal")))])
    if intencion == "vecino_perdidos":
        return fin([_msg("En tu portal, en el mercado vecinal, publicás lo que perdiste o lo que encontraste: con foto, "
                         "dónde y cuándo. Lo ven tus vecinos y te escriben por WhatsApp si lo tienen. 🔎\n"
                         "Si encontraste un documento, no muestres los números en la foto.",
                         (("vecino_portal", "Mi portal"),) + MENU[:2])])
    if intencion == "vecino_mercado":
        return fin([_msg("En el mercado vecinal de tu portal podés vender, comprar, regalar, canjear o prestar cosas entre vecinos, "
                         "con fotos y contacto directo por WhatsApp. 🛍️", (("vecino_portal", "Mi portal"),) + MENU[:2])])
    if intencion == "vecino_telefonos":
        from services.comunidades import _comunidad
        from services.comunidades_porteria import datos as datos_comunidad
        telefonos = datos_comunidad(session, tenant_id, comunidad_id)["telefonos"]
        lineas = [f"• {t['nombre']}: {t['telefono']}" for t in telefonos]
        if _comunidad(session, tenant_id, comunidad_id).pais == "AR":
            lineas += ["• Emergencias: 911", "• Bomberos: 100", "• Emergencias médicas: 107"]
        return fin([_msg("Teléfonos útiles:\n" + "\n".join(lineas), MENU)])
    if intencion == "vecino_estado_reclamo":
        from services.comunidades_operacion import reclamos as reclamos_unidad
        propios = reclamos_unidad(session, tenant_id, comunidad_id, limite=3, unidad_id=unidad_id)
        if not propios:
            return fin([_msg("No tenés reclamos registrados. ¿Querés hacer uno?", (("vecino_reclamo", "Hacer un reclamo"),))])
        lineas = [f"• {r['nro_ticket'] or r['ticket_id']} «{r['asunto']}»: {str(r['estado'] or '').replace('_', ' ')}" for r in propios]
        return fin([_msg("Tus últimos reclamos:\n" + "\n".join(lineas), MENU)])
    if intencion == "vecino_reclamo_ok":
        return fin([_msg("¡Qué bueno! Gracias por avisar. 🙌", MENU)])
    if intencion == "vecino_reclamo_sigue":
        return fin([_msg("Uh, perdón. Contame qué sigue pasando y lo registro de nuevo con prioridad.")], {"paso": "reclamo_texto"})
    if intencion in ("vecino_asamblea_voy", "vecino_asamblea_no"):
        texto = "Anotado, ¡gracias! Te esperamos." if intencion == "vecino_asamblea_voy" \
            else "Gracias por avisar. Si se vota algo, vas a poder votar desde acá."
        return fin([_msg(texto + nota, MENU)])
    if intencion == "vecino_cancelar_reserva" or (paso == "cancelar_reserva" and entrada.startswith("cancelar_")):
        if entrada.startswith("cancelar_") and entrada[9:].isdigit():
            if not simular:
                try:
                    vida.cancelar_reserva(session, tenant_id, comunidad_id, int(entrada[9:]), unidad_id=unidad_id)
                except ComunidadError:
                    return fin([_msg("No encontré esa reserva.", MENU)])
            return fin([_msg("Listo, cancelé la reserva." + nota, MENU)])
        proximas = vida.reservas(session, tenant_id, comunidad_id, desde=hoy, unidad_id=unidad_id)[:3]
        if not proximas:
            return fin([_msg("No tenés reservas próximas.", MENU)])
        return fin([_msg("¿Cuál querés cancelar?", [(f"cancelar_{r['id']}", etiquetas([f"{r['espacio']} {r['fecha'][8:10]}/{r['fecha'][5:7]}"])[0])
                                                   for r in proximas])], {"paso": "cancelar_reserva"})
    if intencion in ("vecino_paquetes", "vecino_paquete_retirado"):
        from services.comunidades_porteria import entregar, pendientes
        paquetes = pendientes(session, tenant_id, comunidad_id, unidad_id=unidad_id)
        if not paquetes:
            return fin([_msg("No hay paquetes esperándote en la entrada.", MENU)])
        if intencion == "vecino_paquete_retirado":
            if not simular:
                entregar(session, tenant_id, comunidad_id, paquetes[0]["id"], por="vecino", unidad_id=unidad_id)
            return fin([_msg(f"Anotado: retiraste «{paquetes[0]['descripcion']}».{nota}", MENU)])
        lineas = [f"• {p['descripcion']}" for p in paquetes]
        return fin([_msg("Tenés en la entrada:\n" + "\n".join(lineas), (("vecino_paquete_retirado", "Ya lo retiré"),))])
    if intencion == "vecino_visita":
        return fin([_msg("¿Cómo se llama quien viene? Lo anoto en la lista de la entrada.")], {"paso": "visita_nombre"})
    if intencion == "vecino_portal":
        return fin([_msg("Por WhatsApp te mando tu enlace personal al portal: ahí ves tus expensas, cuentas claras, avisos y reclamos."
                         + (nota if simular else ""), MENU)])
    if intencion == "vecino_plan":
        from services.comunidades_planes import del_vecino
        from services.comunidades_vecino import dinero
        plan = del_vecino(session, tenant_id, unidad_id)
        if plan and plan["estado"] == "vigente":
            moneda = datos().get("moneda", "ARS")
            proxima = plan["proxima"]
            texto = (f"Tenés un plan de {plan['cuotas']} cuotas de {dinero(plan['importe_cuota'], moneda)}. "
                     f"Llevás {plan['cuotas_pagadas']} pagas.")
            if proxima:
                d = date.fromisoformat(proxima["vence"])
                texto += f" La próxima ({proxima['numero']}) vence el {d.day}/{d.month:02d}."
            if plan["atrasado"]:
                texto += " Tenés una cuota atrasada: si necesitás reacomodarlo, escribí «hablar con alguien»."
            return fin([_msg(texto, (("vecino_como_pagar", "Cómo pagar"), ("vecino_ya_pague", "Ya pagué")))])
        if simular:
            return fin([_msg("Le paso tu pedido de plan de pagos a la administración y te responden por acá con las cuotas." + nota, MENU)])
        hecho = a_la_administracion("Pide un plan de pagos", entrada if len(entrada) >= 12 and not entrada.startswith("vecino_")
                                    else "Pidió pagar su deuda en cuotas desde WhatsApp.")
        return fin([_msg(f"Listo, le pasé tu pedido de plan de pagos a la administración (consulta {str(hecho['nro_ticket'])[:8]}). "
                         "Te van a proponer las cuotas por este mismo chat.")],
                   {"derivado": hecho["ticket_id"], "nro": str(hecho["nro_ticket"])[:8]}, derivar=True)
    if intencion == "vecino_persona":
        if simular:
            return fin([_msg("Te paso con una persona de la administración. En la cuenta real, lo que escribas acá le llega "
                             "al equipo y te responden por este mismo chat." + nota, MENU)])
        pedido = entrada if len(entrada) >= 12 and not entrada.startswith("vecino_") else "Pidió hablar con una persona desde WhatsApp."
        hecho = a_la_administracion("Quiere hablar con la administración", pedido)
        return fin([_msg(f"Listo, le avisé a la administración (consulta {str(hecho['nro_ticket'])[:8]}). Escribí acá lo que "
                         "necesitás: una persona te responde por este mismo chat. Para volver al asistente, escribí «menú».")],
                   {"derivado": hecho["ticket_id"], "nro": str(hecho["nro_ticket"])[:8]}, derivar=True)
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
        if not detalle:
            return fin([_msg("Todavía no hay expensas emitidas para tu unidad.", MENU)])
        return fin([_msg(detalle["texto"] + _cada_gasto(session, tenant_id, comunidad_id), MENU)])
    if intencion == "vecino_avisos":
        avisos = [m for m in mensajes if m["tipo"] == "aviso"]
        if avisos and not simular:
            from services.comunidades_operacion import marcar_leidos
            marcar_leidos(session, tenant_id, unidad_id, [m.get("aviso_id") for m in avisos])
        return fin([_msg(m["texto"]) for m in avisos] or [_msg("No hay avisos vigentes.", MENU)])
    cuenta = por_tipo["estado_de_cuenta"]
    if intencion == "vecino_saldo":
        return fin([_msg(cuenta["texto"], (("vecino_detalle", "Ver el detalle"),) + MENU[1:])])
    if entrada and intencion is None and _plano(entrada) not in ("hola", "buenas", "buen dia", "menu"):
        # A frequent question the administration answered for this community: its words, not ours.
        from services.comunidades_preguntas import responder as pregunta_frecuente
        try:
            with session.begin_nested():
                cargada = pregunta_frecuente(session, tenant_id, comunidad_id, entrada, contar=not simular)
        except Exception:
            cargada = None
        if cargada:
            return fin([_msg(cargada, MENU)])
    saludo = f"Hola{', ' + nombre if nombre else ''}. Soy el asistente de {datos()['comunidad']}. " if not entrada or _plano(entrada) in ("hola", "buenas", "buen dia", "menu") \
        else "No llegué a entenderte, pero te puedo ayudar con esto. "
    return fin([_msg(saludo + "¿Qué necesitás?", MENU)])


def _cada_gasto(session, tenant_id: int, comunidad_id: int) -> str:
    """The biggest expenses of the last issued month, and the link to see every one with its receipt."""
    try:
        from services import comunidades_cuentas as cuentas
        from services.comunidades_vecino import dinero
        url = cuentas.enlace(tenant_id, comunidad_id)
        mes = cuentas.vista(session, url.rsplit("/", 1)[1])["cuentas"]
    except Exception:
        return ""
    if not mes["mes"]:
        return ""
    lineas = ["", "", "Los gastos más grandes:"]
    for g in mes["mes"]["gastos"][:4]:
        quien = f" ({g['proveedor']})" if g["proveedor"] else ""
        lineas.append(f"• {g['concepto']}{quien}: {dinero(g['importe'], mes['moneda'])}" + (" 📎" if g["con_comprobante"] else ""))
    lineas.append(f"\nCada gasto con su comprobante: {url}")
    return "\n".join(lineas)


def responder_por_telefono(session, tenant_id: int, telefono: str, entrada, estado=None, *, foto=None,
                           solo_comunidad: int | None = None, **kw) -> dict:
    """Entry point for a channel, in the language of the neighbour's community (Spanish, Portuguese or English).

    `solo_comunidad`: the message arrived at the WhatsApp number of that community, so only it answers."""
    from services.comunidades import personas_por_telefono
    from services.comunidades_idiomas import PAIS_A_IDIOMA, a_castellano, mensajes_a
    from models_comunidades import Comunidad
    lengua = "es"
    quien = personas_por_telefono(session, tenant_id, telefono, comunidad_id=solo_comunidad)
    if quien or solo_comunidad is not None:
        propia = quien[0]["comunidad_id"] if quien else solo_comunidad
        lengua = PAIS_A_IDIOMA.get(getattr(session.get(Comunidad, propia), "pais", None) or "", "es")
    if lengua != "es" and isinstance(entrada, str):
        entrada = a_castellano(entrada, lengua)
    resultado = _responder_por_telefono(session, tenant_id, telefono, entrada, estado, foto=foto,
                                        solo_comunidad=solo_comunidad, **kw)
    if lengua != "es" and isinstance(resultado, dict) and isinstance(resultado.get("mensajes"), list):
        resultado = {**resultado, "mensajes": mensajes_a(resultado["mensajes"], lengua)}
    return resultado


def _responder_por_telefono(session, tenant_id: int, telefono: str, entrada, estado=None, *, foto=None,
                            solo_comunidad: int | None = None, **kw) -> dict:
    """Entry point for a channel. The phone number is the neighbour's identity.

    Nobody is asked who they are. With one unit the answer is direct. With several,
    balances come for all of them at once, and the unit is only asked for what
    belongs to one unit (a booking, a vote).
    """
    from services.comunidades import personas_por_telefono
    quien = [item for item in personas_por_telefono(session, tenant_id, telefono, comunidad_id=solo_comunidad)
             if item["unidad_id"] is not None]
    unidades = {(item["comunidad_id"], item["unidad_id"]): item for item in quien}
    if not unidades:
        # Unknown number: sign-up in the same chat, left pending for the administration to approve.
        # On a community's own number the sign-up is for that community: nobody picks from a list.
        from services.comunidades_altas import conversar
        return conversar(session, tenant_id, telefono, entrada if isinstance(entrada, str) else "", estado,
                         simular=bool(kw.get("simular")), comunidad_id=solo_comunidad)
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
    if intencion == "vecino_portal":
        # The number that writes is the identity: the link opens every place this number has.
        from services.comunidades_portal import enlace
        try:
            url = enlace(tenant_id, telefono)
        except Exception:
            url = None
        if url:
            return {"mensajes": [_msg(f"Acá tenés tu portal, {nombre}: tus expensas, cuentas claras, avisos y reclamos de todos tus lugares.\n{url}\n"
                                      "Es personal: no lo compartas. Se renueva cada vez que lo abrís; si pasan dos semanas sin usarlo, pedilo de nuevo.", MENU)],
                    "estado": {}, "derivar": False}
    from models_comunidades import Comunidad
    tipo = getattr(session.get(Comunidad, claves[0][0]), "tipo", None)
    from services.comunidades_vocabulario import adaptar_mensajes
    propio = lambda mensajes: adaptar_mensajes(mensajes, tipo, proteger=tuple(unidades[k]["unidad"] for k in claves)
                                               + tuple(unidades[k]["comunidad"] for k in claves))
    if clave is None and not paso and intencion in ("vecino_reservar", "vecino_votar"):
        titulos = etiquetas([unidades[key]["unidad"] for key in claves[:3]])
        return {"mensajes": propio([_msg("¿Para cuál de tus unidades?", [(f"unidad_{c}-{u}", t) for (c, u), t in zip(claves[:3], titulos)])]),
                "estado": {"pendiente": intencion}, "derivar": False}
    if clave is None and not paso and not foto and intencion in (None, "vecino_saldo"):
        # Several units, a general question: every balance in one answer, no questions back.
        lineas = [responder(session, tenant_id, c, u, "vecino_saldo", **kw)["mensajes"][0]["texto"] for c, u in claves[:5]]
        cabeza = f"Hola, {nombre}. " if intencion is None else ""
        return {"mensajes": propio([_msg(cabeza + "Así están tus unidades:\n\n" + "\n\n".join(lineas), MENU)]), "estado": {}, "derivar": False}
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
    if len(botones) > 3:
        # More than three choices: a WhatsApp list (up to ten rows) instead of cutting options.
        return {"type": "interactive", "interactive": {"type": "list", "body": {"text": mensaje["texto"][:1024]},
                "action": {"button": "Ver opciones", "sections": [{"title": "Opciones", "rows": [
                    {"id": b["id"][:200], "title": b["titulo"][:24]} for b in botones[:10]]}]}}}
    return {"type": "interactive", "interactive": {"type": "button", "body": {"text": mensaje["texto"][:1024]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"][:256], "title": b["titulo"][:20]}}
                                   for b in botones[:3]]}}}


def de_whatsapp(message: dict) -> dict:
    """What the neighbour sent, from one inbound WhatsApp message: text or button id, and a photo if there is one."""
    tipo = message.get("type") if isinstance(message, dict) else None
    if tipo == "text":
        return {"entrada": str((message.get("text") or {}).get("body") or ""), "foto": None}
    if tipo == "interactive" and (message.get("interactive") or {}).get("type") == "nfm_reply":
        import json
        try:
            datos = json.loads(((message.get("interactive") or {}).get("nfm_reply") or {}).get("response_json") or "{}")
        except ValueError:
            datos = {}
        return {"entrada": "", "foto": None, "flow": datos if isinstance(datos, dict) else {}}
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


def responder_flow(session, tenant_id: int, comunidad_id: int, unidad_id: int, datos: dict, *, simular=False,
                   hoy: date | None = None, registrar_reclamo=None) -> dict:
    """A completed WhatsApp Flow (reclamo, reserva, visita) turned into the same result the chat would give."""
    hoy = hoy or hoy_local()
    nota = NOTA if simular else ""
    fin = lambda texto, derivar=False: {"mensajes": [_msg(texto, MENU)], "estado": {}, "derivar": derivar}
    datos = dict(datos or {})
    accion = str(datos.get("accion") or "")
    if not accion:
        # The agenda Flow sends only what was typed; which screen it came from tells what to do.
        if datos.get("visita_nombre") or datos.get("visita_fecha"):
            accion = "visita"
            datos.update(nombre=datos.get("visita_nombre"), fecha=datos.get("visita_fecha"), nota=datos.get("visita_nota"))
        elif "actividad" in datos:
            accion = "actividad"
        elif "espacio" in datos:
            accion = "reserva"
        elif "monto" in datos:
            accion = "pago"
        elif "titulo" in datos:
            accion = "idea"
        elif "opcion" in datos:
            accion = "voto"
    try:
        if accion == "actividad":
            from services import comunidades_actividades as actividades
            if str(datos.get("actividad")) == "0":
                return fin("Todavía no hay actividades publicadas. Cuando la administración sume una, te va a aparecer en la agenda.")
            quien = " ".join(str(datos.get("quien") or "").split())[:120]
            if not quien:
                from sqlalchemy import select
                from models_comunidades import ComunidadPersona
                quien = session.scalar(select(ComunidadPersona.nombre).where(ComunidadPersona.tenant_id == tenant_id,
                    ComunidadPersona.unidad_id == unidad_id).order_by(ComunidadPersona.id)) or "Vecino"
            if simular:
                return fin(f"Listo: {quien} queda anotado.{nota}")
            try:
                vista = actividades.inscribir(session, tenant_id, comunidad_id, unidad_id, int(datos.get("actividad")), quien)
            except ComunidadError as exc:
                if exc.code == "inscripcion_repetida":
                    return fin(f"{quien} ya estaba anotado en esa actividad. 👍")
                if exc.code == "actividad_pausada":
                    return fin("Esa actividad no está tomando inscripciones por ahora.")
                raise
            mia = vista["mias"][-1]
            if mia["estado"] == "espera":
                return fin(f"«{vista['nombre']}» está completa: {quien} quedó en lista de espera, en el puesto {mia['puesto']}. "
                           "Si se libera un lugar, entra solo. ⏳")
            return fin(f"Listo: {quien} queda anotado en «{vista['nombre']}»" + (f" ({vista['horario']})" if vista.get("horario") else "") + ". 🙌")
        if accion == "pago":
            # A person in the administration imputes it: a form never marks a payment by itself.
            monto = re.sub(r"[^0-9.,]", "", str(datos.get("monto") or ""))[:20]
            dia = date.fromisoformat(str(datos.get("fecha")))
            if not monto or dia > hoy:
                return fin("Faltó el monto o la fecha del pago. Abrí el formulario de nuevo y completalo.")
            medio = {"transferencia": "transferencia", "efectivo": "efectivo", "debito": "débito o billetera"}.get(str(datos.get("medio")), "otro medio")
            referencia = " ".join(str(datos.get("referencia") or "").split())[:60]
            texto = f"Pago avisado por formulario: $ {monto} el {dia.strftime('%d/%m/%Y')} por {medio}." + (f" Operación: {referencia}." if referencia else "")
            hecho = responder(session, tenant_id, comunidad_id, unidad_id, texto, {"paso": "comprobante"}, simular=simular, hoy=hoy,
                              registrar_reclamo=registrar_reclamo)
            hecho["mensajes"].append(_msg("Si tenés la foto del comprobante, mandala por acá y la sumo."))
            return hecho
        if accion == "idea":
            from services import comunidades_propuestas as propuestas
            titulo = " ".join(str(datos.get("titulo") or "").split())
            if len(titulo) < 5:
                return fin("Faltó contar la idea. Escribila en una frase y la publico.")
            if simular:
                return fin(f"Listo: «{titulo[:120]}» ya está publicada para que los vecinos la apoyen.{nota}")
            try:
                vista_idea = propuestas.proponer(session, tenant_id, comunidad_id, unidad_id, {"titulo": titulo[:120],
                    **({"detalle": str(datos["detalle"])[:1000]} if str(datos.get("detalle") or "").strip() else {})})
            except ComunidadError as exc:
                if exc.code == "propuesta_demasiadas":
                    return fin("Ya tenés tres ideas abiertas. Cuando la administración responda alguna, podés sumar otra.")
                raise
            return fin(f"Listo: «{vista_idea['titulo']}» ya está publicada. Necesita {vista_idea['meta']} apoyos para que la administración "
                       "tenga que responderla. 💡")
        if accion == "voto":
            # The option id carries its vote («12-0»): an answer never lands on another vote.
            votacion_id, _, indice = str(datos.get("opcion") or "").partition("-")
            if simular:
                return fin(f"Tu voto quedó registrado.{nota}")
            try:
                hecho = vida.votar(session, tenant_id, comunidad_id, int(votacion_id), {"unidad_id": unidad_id, "opcion": int(indice)}, origen="canal")
            except ComunidadError as exc:
                if exc.code == "votacion_cerrada":
                    return fin("Esa votación ya cerró. Te aviso cuando haya otra.")
                raise
            elegido = hecho["votacion"]["opciones"][int(indice)]["texto"]
            elegido = elegido.get("texto") if isinstance(elegido, dict) else elegido
            return fin(f"Voto registrado en «{hecho['votacion']['pregunta']}»: {elegido}. Podés cambiarlo mientras siga abierta. 🗳️")
        if accion == "visita":
            nombre = " ".join(str(datos.get("nombre") or "").split())[:120]
            dia = date.fromisoformat(str(datos.get("fecha")))
            if not nombre:
                # Flows on the channel carry options only: the name comes next, in the chat.
                if dia < hoy or dia > hoy + timedelta(days=vida.MAX_VISITA_DIAS):
                    return fin("Esa fecha no se puede. Elegí un día dentro del próximo mes.")
                return {"mensajes": [_msg(f"¿Cómo se llama quien viene el {dia.day} de {MESES[dia.month - 1]}?")],
                        "estado": {"paso": "visita_nombre", "fecha": dia.isoformat()}, "derivar": False}
            pase = ""
            if not simular:
                hecho = vida.autorizar_visita(session, tenant_id, comunidad_id, {"unidad_id": unidad_id, "nombre": nombre, "fecha": dia.isoformat(),
                                              **({"nota": str(datos["nota"])[:200]} if datos.get("nota") else {})}, origen="canal", hoy=hoy)
                pase = f"\nCódigo de ingreso: *{vida.codigo_visita(hecho['visita']['id'])}*. Pasáselo para que lo diga en la entrada."
            return fin(f"Listo: {nombre} puede entrar el {dia.day} de {MESES[dia.month - 1]}. Ya figura en la lista de la entrada. ✅{pase}{nota}")
        if accion == "reserva":
            if str(datos.get("espacio")) == "0":
                return fin("Esta comunidad todavía no tiene espacios para reservar.")
            dia = date.fromisoformat(str(datos.get("fecha")))
            espacio_id, turno = int(datos.get("espacio")), str(datos.get("turno"))
            lugar = next((e["nombre"] for e in vida.espacios(session, tenant_id, comunidad_id) if e["id"] == espacio_id), None)
            cuando = f"el {dia.day} de {MESES[dia.month - 1]}"
            if not simular:
                try:
                    vida.reservar(session, tenant_id, comunidad_id, {"espacio_id": espacio_id, "unidad_id": unidad_id,
                                  "fecha": dia.isoformat(), "turno": turno}, origen="canal")
                except ComunidadError as exc:
                    if exc.code != "reserva_turno_ocupado":
                        raise
                    # Someone took it while the form was open: say what is still free that day.
                    tomados = {r["turno"] for r in vida.reservas(session, tenant_id, comunidad_id, desde=dia)
                               if r["fecha"] == dia.isoformat() and r.get("espacio_id") == espacio_id and r.get("estado") != "cancelada"}
                    libres = [texto.lower() for clave, texto in vida.TURNOS.items() if clave not in tomados]
                    return fin(f"Justo se ocupó {lugar or 'ese espacio'} {cuando} a la {vida.TURNOS.get(turno, turno).lower()}. "
                               + (f"Ese día queda libre: {', '.join(libres)}. Abrí la agenda de nuevo y elegilo." if libres
                                  else "Ese día ya no quedan turnos; probá con otro."))
            return fin(f"Reserva confirmada: {lugar or 'tu espacio'}, {cuando}, turno {vida.TURNOS.get(turno, turno).lower()}. ✅{nota}")
        if accion == "reclamo":
            detalle = " ".join(str(datos.get("detalle") or "").split())
            if not detalle:
                from services.comunidades_whatsapp_catalogo import TEMAS_RECLAMO
                tema = dict(TEMAS_RECLAMO).get(str(datos.get("tema") or ""))
                urgente = datos.get("urgencia") == "urgente"
                return {"mensajes": [_msg(("Entendido, es urgente. " if urgente else "") +
                                          "Contame en una frase qué pasa y dónde. Si tenés una foto, mandala también.")],
                        "estado": {"paso": "reclamo_texto", **({"tema": tema} if tema else {}), **({"urgente": True} if urgente else {})},
                        "derivar": False}
            if len(detalle) < 5:
                return fin("Faltó contar qué pasa. Escribilo en una frase y lo registro.")
            fotos = datos.get("fotos") if isinstance(datos.get("fotos"), list) else []
            return responder(session, tenant_id, comunidad_id, unidad_id, detalle, {"paso": "reclamo_texto", "confirmado": True},
                             simular=simular, hoy=hoy, registrar_reclamo=registrar_reclamo,
                             foto="whatsapp-flow-foto" if fotos else None)
    except (ComunidadError, ValueError, TypeError):
        return fin("No pude completar eso. Te paso con la administración.", derivar=True)
    return fin("No reconocí ese formulario. ¿Qué necesitás?")
