"""WhatsApp message templates and Flows for Comunidades, ready to submit to Meta and to send.

Templates are UTILITY messages in Rioplatense Spanish (es_AR): each one says what happened to the
neighbour's unit and offers the next step as a button that the conversation engine already
understands. Flows are Flow JSON 6.0 forms that receive their lists (spaces, topics) as initial data
when sent, so they need no data endpoint.

Nothing here talks to Meta: `meta_template_payload` is what the administrator submits (Marcelo
publishes them), `mensaje_plantilla` is what the sender posts once a number is connected.
"""
from __future__ import annotations

import re
from copy import deepcopy

IDIOMA = "es_AR"
FLOW_JSON_VERSION = "6.0"

# Button ids the neighbour engine (services.comunidades_conversacion) already handles.
PLANTILLAS: list[dict] = [
    {"nombre": "com_bienvenida_vecino", "titulo": "Bienvenida al vecino", "momento": "Al cargar a una persona con su teléfono",
     "cuerpo": "Hola {{1}}, la administración de {{2}} ya te registró como {{3}} de la unidad {{4}}. Desde este WhatsApp podés "
               "consultar tus expensas, hacer reclamos con foto, reservar espacios y votar, sin dar tus datos cada vez.",
     "ejemplo": ["Lucía", "Edificio Mirador", "propietaria", "3º B"], "botones": [("vecino_saldo", "Mis expensas"), ("vecino_reclamo", "Hacer un reclamo")]},
    {"nombre": "com_expensa_emitida", "titulo": "Expensa del mes emitida", "momento": "Al emitir el período",
     "cuerpo": "Hola {{1}}, ya está la expensa de {{2}} de la unidad {{3}} de {{4}}: {{5}}. Vence el {{6}}.",
     "ejemplo": ["Lucía", "diciembre", "3º B", "Edificio Mirador", "$ 305.595,04", "10/01"], "botones": [("vecino_saldo", "Ver el detalle"), ("vecino_ya_pague", "Ya pagué")]},
    {"nombre": "com_recordatorio_vencimiento", "titulo": "Recordatorio antes del vencimiento", "momento": "Tres días antes del vencimiento, a quien no pagó",
     "cuerpo": "Hola {{1}}, te recordamos que la expensa de la unidad {{2}} de {{3}} vence el {{4}}. Saldo a pagar: {{5}}. Si ya pagaste, ignorá este mensaje.",
     "ejemplo": ["Lucía", "3º B", "Edificio Mirador", "10/01", "$ 305.595,04"], "botones": [("vecino_como_pagar", "Cómo pagar"), ("vecino_ya_pague", "Ya pagué")]},
    {"nombre": "com_deuda_vencida", "titulo": "Saldo vencido", "momento": "Después del vencimiento, a quien debe",
     "cuerpo": "Hola {{1}}, la unidad {{2}} de {{3}} tiene {{4}} vencidos. Si ya pagaste, respondé con el comprobante y lo imputamos.",
     "ejemplo": ["Lucía", "3º B", "Edificio Mirador", "$ 305.595,04"], "botones": [("vecino_saldo", "Ver el detalle"), ("vecino_persona", "Hablar con alguien")]},
    {"nombre": "com_pago_registrado", "titulo": "Pago registrado", "momento": "Al registrar un pago",
     "cuerpo": "Recibimos tu pago de {{1}} para la unidad {{2}} de {{3}}. Tu saldo quedó en {{4}}. ¡Gracias!",
     "ejemplo": ["$ 305.595,04", "3º B", "Edificio Mirador", "$ 0,00"], "botones": [("vecino_saldo", "Ver mi cuenta")]},
    {"nombre": "com_reclamo_recibido", "titulo": "Reclamo recibido", "momento": "Al registrar un reclamo",
     "cuerpo": "Registramos tu reclamo «{{1}}» con el número {{2}}. La administración ya lo ve y te avisamos por acá cada novedad.",
     "ejemplo": ["Pérdida de agua en el palier", "R-1042"], "botones": [("vecino_estado_reclamo", "Ver cómo va")]},
    {"nombre": "com_reclamo_actualizado", "titulo": "Novedad en un reclamo", "momento": "Cuando la administración cambia el estado",
     "cuerpo": "Tu reclamo {{1}} pasó a «{{2}}». Detalle: {{3}}. Te seguimos avisando por acá.",
     "ejemplo": ["R-1042", "En curso", "El plomero va mañana a las 10."], "botones": [("vecino_estado_reclamo", "Ver cómo va"), ("vecino_persona", "Hablar con alguien")]},
    {"nombre": "com_reclamo_resuelto", "titulo": "Reclamo resuelto", "momento": "Al cerrar un reclamo",
     "cuerpo": "Marcamos como resuelto tu reclamo {{1}} («{{2}}»). ¿Quedó bien?",
     "ejemplo": ["R-1042", "Pérdida de agua en el palier"], "botones": [("vecino_reclamo_ok", "Quedó bien"), ("vecino_reclamo_sigue", "Sigue el problema")]},
    {"nombre": "com_aviso_administracion", "titulo": "Aviso de la administración", "momento": "Al publicar un aviso con envío por WhatsApp",
     "cuerpo": "Aviso de la administración de {{1}}: {{2}}. {{3}} Si tenés dudas, respondé este mensaje.",
     "ejemplo": ["Edificio Mirador", "Corte de agua", "El martes de 9 a 13 se cambia la bomba del tanque."], "botones": [("vecino_avisos", "Ver todos los avisos")]},
    {"nombre": "com_votacion_abierta", "titulo": "Votación abierta", "momento": "Al abrir una votación",
     "cuerpo": "En {{1}} hay una votación abierta: «{{2}}». Podés votar hasta el {{3}}; tu voto pesa según el coeficiente de tu unidad.",
     "ejemplo": ["Edificio Mirador", "¿Pintamos el frente en marzo?", "20/12"], "botones": [("vecino_votar", "Votar")]},
    {"nombre": "com_asamblea_convocatoria", "titulo": "Convocatoria a asamblea", "momento": "Al convocar una asamblea",
     "cuerpo": "Se convoca a asamblea {{1}} de {{2}} el {{3}} a las {{4}} en {{5}}. Orden del día: {{6}}.",
     "ejemplo": ["ordinaria", "Edificio Mirador", "18/12", "19:00", "el SUM", "rendición de cuentas y presupuesto 2027"],
     "botones": [("vecino_asamblea_voy", "Voy a ir"), ("vecino_asamblea_no", "No puedo ir")]},
    {"nombre": "com_reserva_confirmada", "titulo": "Reserva confirmada", "momento": "Al confirmar una reserva",
     "cuerpo": "Reserva confirmada: {{1}} el {{2}}, turno {{3}}, para la unidad {{4}}.",
     "ejemplo": ["Parrilla", "sábado 19/12", "noche", "3º B"], "botones": [("vecino_cancelar_reserva", "Cancelar reserva")]},
    {"nombre": "com_visita_ingreso", "titulo": "Llegó tu visita", "momento": "Cuando la entrada marca el ingreso",
     "cuerpo": "Te avisamos que {{1}} acaba de ingresar a {{2}} por la unidad {{3}}.",
     "ejemplo": ["Tomás Ruiz", "Edificio Mirador", "1º A"], "botones": []},
    {"nombre": "com_encomienda_recibida", "titulo": "Llegó un paquete", "momento": "Cuando la portería recibe una encomienda",
     "cuerpo": "Llegó un paquete para la unidad {{1}} de {{2}}: {{3}}. Retiralo en {{4}}.",
     "ejemplo": ["3º B", "Edificio Mirador", "caja de Mercado Libre", "portería"], "botones": [("vecino_paquete_retirado", "Ya lo retiré")]},
    {"nombre": "com_sancion_notificada", "titulo": "Sanción notificada", "momento": "Al registrar una multa o apercibimiento",
     "cuerpo": "La administración de {{1}} registró un {{2}} para la unidad {{3}}: {{4}}.",
     "ejemplo": ["Edificio Mirador", "apercibimiento", "3º B", "ruidos molestos después de las 23"], "botones": [("vecino_persona", "Hablar con alguien")]},
]

FLOWS: dict[str, dict] = {
    "com_flow_reclamo": {"titulo": "Reclamo con fotos", "boton": "Hacer un reclamo", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "RECLAMO", "title": "Nuevo reclamo", "terminal": True,
            "data": {"temas": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}},
                               "__example__": [{"id": "agua", "title": "Agua y pérdidas"}, {"id": "luz", "title": "Luz y electricidad"}]}},
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "reclamo", "children": [
                {"type": "Dropdown", "name": "tema", "label": "¿Sobre qué es?", "required": True, "data-source": "${data.temas}"},
                {"type": "TextArea", "name": "detalle", "label": "Contanos qué pasa y dónde", "required": True, "max-length": 600},
                {"type": "PhotoPicker", "name": "fotos", "label": "Fotos (opcional)", "description": "Hasta 3 fotos del problema",
                 "photo-source": "camera_gallery", "min-uploaded-photos": 0, "max-uploaded-photos": 3, "max-file-size-kb": 10240},
                {"type": "Footer", "label": "Enviar reclamo", "on-click-action": {"name": "complete", "payload": {
                    "accion": "reclamo", "tema": "${form.tema}", "detalle": "${form.detalle}", "fotos": "${form.fotos}"}}}]}]}}]}},
    "com_flow_reserva": {"titulo": "Reservar un espacio", "boton": "Reservar", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "RESERVA", "title": "Reservar", "terminal": True,
            "data": {"espacios": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}},
                                  "__example__": [{"id": "1", "title": "SUM"}, {"id": "2", "title": "Parrilla"}]},
                     "hoy": {"type": "string", "__example__": "2026-12-14"}, "hasta": {"type": "string", "__example__": "2027-02-14"}},
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "reserva", "children": [
                {"type": "Dropdown", "name": "espacio", "label": "Espacio", "required": True, "data-source": "${data.espacios}"},
                {"type": "DatePicker", "name": "fecha", "label": "Día", "required": True, "min-date": "${data.hoy}", "max-date": "${data.hasta}"},
                {"type": "Dropdown", "name": "turno", "label": "Turno", "required": True, "data-source": [
                    {"id": "manana", "title": "Mañana"}, {"id": "tarde", "title": "Tarde"}, {"id": "noche", "title": "Noche"}]},
                {"type": "Footer", "label": "Reservar", "on-click-action": {"name": "complete", "payload": {
                    "accion": "reserva", "espacio": "${form.espacio}", "fecha": "${form.fecha}", "turno": "${form.turno}"}}}]}]}}]}},
    "com_flow_visita": {"titulo": "Autorizar una visita", "boton": "Autorizar visita", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "VISITA", "title": "Autorizar visita", "terminal": True,
            "data": {"hoy": {"type": "string", "__example__": "2026-12-14"}, "hasta": {"type": "string", "__example__": "2027-01-13"}},
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "visita", "children": [
                {"type": "TextInput", "name": "nombre", "label": "Nombre de quien viene", "required": True, "input-type": "text"},
                {"type": "DatePicker", "name": "fecha", "label": "Día", "required": True, "min-date": "${data.hoy}", "max-date": "${data.hasta}"},
                {"type": "TextInput", "name": "nota", "label": "Nota para la entrada (opcional)", "required": False, "input-type": "text",
                 "helper-text": "Por ejemplo: trae un flete"},
                {"type": "Footer", "label": "Autorizar", "on-click-action": {"name": "complete", "payload": {
                    "accion": "visita", "nombre": "${form.nombre}", "fecha": "${form.fecha}", "nota": "${form.nota}"}}}]}]}}]}},
    "com_flow_alta_vecino": {"titulo": "Alta de vecino", "boton": "Completar mis datos", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "ALTA", "title": "Tus datos", "terminal": True,
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "alta", "children": [
                {"type": "TextInput", "name": "nombre", "label": "Nombre y apellido", "required": True, "input-type": "text"},
                {"type": "TextInput", "name": "unidad", "label": "Unidad (por ejemplo 3º B)", "required": True, "input-type": "text"},
                {"type": "RadioButtonsGroup", "name": "rol", "label": "Sos", "required": True, "data-source": [
                    {"id": "propietario", "title": "Propietario/a"}, {"id": "inquilino", "title": "Inquilino/a"}]},
                {"type": "OptIn", "name": "acepta", "label": "Acepto que la administración use este número para avisarme de mi unidad.", "required": True},
                {"type": "Footer", "label": "Enviar", "on-click-action": {"name": "complete", "payload": {
                    "accion": "alta", "nombre": "${form.nombre}", "unidad": "${form.unidad}", "rol": "${form.rol}"}}}]}]}}]}},
}

_NOMBRE = re.compile(r"^[a-z0-9_]{1,512}$")
_VARIABLE = re.compile(r"\{\{(\d+)\}\}")


def validar_plantilla(plantilla: dict) -> list[str]:
    """Meta's rules a template must meet before it is submitted. Returns the problems found."""
    problemas = []
    if not _NOMBRE.match(plantilla["nombre"]):
        problemas.append("nombre: solo minúsculas, números y guion bajo")
    cuerpo = plantilla["cuerpo"]
    numeros = [int(n) for n in _VARIABLE.findall(cuerpo)]
    if sorted(set(numeros)) != list(range(1, len(set(numeros)) + 1)):
        problemas.append("variables: deben ser {{1}}, {{2}}… sin saltos")
    if len(set(numeros)) != len(plantilla["ejemplo"]):
        problemas.append("ejemplo: un valor por variable")
    if len(cuerpo) > 1024:
        problemas.append("cuerpo: máximo 1024 caracteres")
    if cuerpo.strip().startswith("{{") or cuerpo.strip().endswith("}}"):
        problemas.append("cuerpo: no puede empezar ni terminar con una variable")
    palabras = len(re.findall(r"[^\s{}]+", _VARIABLE.sub(" ", cuerpo)))
    if numeros and palabras < 2 * len(set(numeros)):
        problemas.append("cuerpo: demasiadas variables para el largo del texto")
    if len(plantilla["botones"]) > 10 or any(len(texto) > 25 for _, texto in plantilla["botones"]):
        problemas.append("botones: hasta 10, de hasta 25 caracteres")
    return problemas


def validar_flow(flow: dict) -> list[str]:
    problemas = []
    if flow.get("version") != FLOW_JSON_VERSION or not flow.get("screens"):
        problemas.append("version y screens son obligatorios")
    for pantalla in flow.get("screens", []):
        if not re.fullmatch(r"[A-Z_]+", pantalla.get("id", "")):
            problemas.append(f"{pantalla.get('id')}: el id va en mayúsculas")
        hijos = pantalla.get("layout", {}).get("children", [])
        formulario = next((h for h in hijos if h.get("type") == "Form"), None)
        campos = formulario.get("children", []) if formulario else hijos
        if pantalla.get("terminal") and not any(c.get("type") == "Footer" for c in campos):
            problemas.append(f"{pantalla['id']}: una pantalla final necesita Footer")
        nombres = {c.get("name") for c in campos if c.get("name")}
        for campo in campos:
            payload = campo.get("on-click-action", {}).get("payload", {})
            for valor in payload.values():
                for ref in re.findall(r"\$\{form\.([a-z_]+)\}", str(valor)):
                    if ref not in nombres:
                        problemas.append(f"{pantalla['id']}: ${{form.{ref}}} no existe")
    return problemas


def ejemplo_texto(plantilla: dict) -> str:
    texto = plantilla["cuerpo"]
    for i, valor in enumerate(plantilla["ejemplo"], start=1):
        texto = texto.replace("{{%d}}" % i, valor)
    return texto


def meta_template_payload(plantilla: dict) -> dict:
    """The body to POST to /{waba_id}/message_templates to submit this template for review."""
    componentes = [{"type": "BODY", "text": plantilla["cuerpo"], "example": {"body_text": [list(plantilla["ejemplo"])]}}]
    if plantilla["botones"]:
        componentes.append({"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": texto} for _, texto in plantilla["botones"]]})
    return {"name": plantilla["nombre"], "language": IDIOMA, "category": "UTILITY", "components": componentes}


def mensaje_plantilla(nombre: str, telefono: str, valores: list[str]) -> dict:
    """The body to POST to /{phone_number_id}/messages to send this template to one neighbour.

    Each quick-reply button carries the engine's action id as payload, so the reply lands in the
    right step of the conversation.
    """
    plantilla = plantilla_por_nombre(nombre)
    if len(valores) != len(plantilla["ejemplo"]):
        raise ValueError("plantilla_valores_invalidos")
    componentes = [{"type": "body", "parameters": [{"type": "text", "text": str(v)[:1024]} for v in valores]}]
    for indice, (accion, _) in enumerate(plantilla["botones"]):
        componentes.append({"type": "button", "sub_type": "quick_reply", "index": str(indice),
                            "parameters": [{"type": "payload", "payload": accion}]})
    return {"messaging_product": "whatsapp", "to": re.sub(r"\D", "", telefono), "type": "template",
            "template": {"name": nombre, "language": {"code": IDIOMA}, "components": componentes}}


def plantilla_por_nombre(nombre: str) -> dict:
    for plantilla in PLANTILLAS:
        if plantilla["nombre"] == nombre:
            return plantilla
    raise KeyError(nombre)


def catalogo() -> dict:
    """Everything the panel shows: templates with preview and Meta payload, Flows with their JSON."""
    return {
        "idioma": IDIOMA,
        "plantillas": [{"nombre": p["nombre"], "titulo": p["titulo"], "momento": p["momento"], "categoria": "UTILITY",
                        "cuerpo": p["cuerpo"], "vista_previa": ejemplo_texto(p), "botones": [t for _, t in p["botones"]],
                        "problemas": validar_plantilla(p), "meta": meta_template_payload(p)} for p in PLANTILLAS],
        "flows": [{"nombre": nombre, "titulo": f["titulo"], "boton": f["boton"], "version": FLOW_JSON_VERSION,
                   "campos": [c.get("label") for s in f["flow"]["screens"] for h in s["layout"]["children"] if h.get("type") == "Form"
                              for c in h["children"] if c.get("type") not in ("Footer",) and c.get("label")],
                   "problemas": validar_flow(f["flow"]), "flow_json": deepcopy(f["flow"])} for nombre, f in FLOWS.items()],
    }


TEMAS_RECLAMO = [("agua", "Agua y pérdidas"), ("electricidad", "Luz y electricidad"), ("ascensor", "Ascensor"),
                 ("limpieza", "Limpieza"), ("seguridad", "Seguridad y accesos"), ("ruidos", "Ruidos y convivencia"),
                 ("espacios", "Espacios comunes"), ("otro", "Otro")]


def datos_iniciales_flow(session, tenant_id: int, comunidad_id: int, nombre: str) -> dict:
    """What a Flow screen needs when it is sent: today's limits, this community's spaces, the topics."""
    from datetime import timedelta
    from services import comunidades_vida as vida
    from services.comunidades import hoy_local
    hoy = hoy_local()
    if nombre == "com_flow_reclamo":
        return {"temas": [{"id": key, "title": titulo} for key, titulo in TEMAS_RECLAMO]}
    if nombre == "com_flow_reserva":
        return {"espacios": [{"id": str(e["id"]), "title": e["nombre"][:30]} for e in vida.espacios(session, tenant_id, comunidad_id)][:20],
                "hoy": hoy.isoformat(), "hasta": (hoy + timedelta(days=vida.MAX_ANTICIPACION)).isoformat()}
    if nombre == "com_flow_visita":
        return {"hoy": hoy.isoformat(), "hasta": (hoy + timedelta(days=vida.MAX_VISITA_DIAS)).isoformat()}
    return {}


def mensaje_flow(nombre: str, telefono: str, flow_id: str, texto: str, datos: dict, *, token: str) -> dict:
    """The body to POST to /{phone_number_id}/messages to open a published Flow with its initial data."""
    flow = FLOWS[nombre]
    pantalla = flow["flow"]["screens"][0]["id"]
    parametros = {"flow_message_version": "3", "flow_token": token, "flow_id": str(flow_id), "flow_cta": flow["boton"][:30],
                  "flow_action": "navigate", "flow_action_payload": {"screen": pantalla, **({"data": datos} if datos else {})}}
    return {"messaging_product": "whatsapp", "to": re.sub(r"\D", "", telefono), "type": "interactive",
            "interactive": {"type": "flow", "body": {"text": texto[:1024]}, "action": {"name": "flow", "parameters": parametros}}}
