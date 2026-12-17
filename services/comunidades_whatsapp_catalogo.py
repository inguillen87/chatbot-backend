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
    {"nombre": "com_cuentas_del_mes", "titulo": "Cuentas claras del mes", "momento": "Al emitir el período, con el enlace de Cuentas claras",
     "cuerpo": "Ya están las cuentas de {{1}} de {{2}}: el total de gastos fue {{3}}. Podés ver cada gasto con su factura y su "
               "comprobante en {{4}} . Cualquier duda, respondé este mensaje.",
     "ejemplo": ["diciembre", "Edificio Mirador", "$ 3.705.000,00", "https://www.chatboc.ar/cuentas/ejemplo"],
     "botones": [("vecino_detalle", "Ver los gastos"), ("vecino_saldo", "Mis expensas")]},
    {"nombre": "com_comprobante_recibido", "titulo": "Comprobante de pago recibido", "momento": "Cuando un vecino manda el comprobante de un pago",
     "cuerpo": "Recibimos tu comprobante para la unidad {{1}} de {{2}}. La administración lo imputa en las próximas horas y te avisamos por acá.",
     "ejemplo": ["3º B", "Edificio Mirador"], "botones": [("vecino_saldo", "Ver mi cuenta")]},
    {"nombre": "com_portal_invitacion", "titulo": "Invitación al portal del vecino", "momento": "Al sumar a un vecino, o cuando la administración lo invita",
     "cuerpo": "Hola {{1}}: ya tenés tu portal de vecino de {{2}}. Ahí ves tu cuenta, en qué se gastó, las obras con fotos, votás "
               "con un toque y usás el mercado vecinal. Tu enlace personal es {{3}} . No lo compartas.",
     "ejemplo": ["Lucía", "Edificio Mirador", "https://www.chatboc.ar/vecino/ejemplo"],
     "botones": [("vecino_portal", "Mi portal"), ("vecino_saldo", "Mis expensas")]},
    {"nombre": "com_obra_novedad", "titulo": "Novedad de una obra", "momento": "Cuando la administración cuenta un avance de una obra",
     "cuerpo": "Novedad de la obra «{{1}}» en {{2}}: {{3}} Avance: {{4}}. Las fotos de antes y después están en tu portal.",
     "ejemplo": ["Pintura del frente", "Edificio Mirador", "Terminaron de lijar; mañana empieza la pintura.", "40 %"],
     "botones": [("vecino_obras", "Ver la obra"), ("vecino_portal", "Mi portal")]},
    {"nombre": "com_reserva_recordatorio", "titulo": "Recordatorio de reserva", "momento": "El día anterior a una reserva",
     "cuerpo": "Hola {{1}}, te recordamos que mañana tenés reservado {{2}} en {{3}}, turno {{4}}. Si no vas a usarlo, liberalo para otro vecino.",
     "ejemplo": ["Lucía", "el SUM", "Edificio Mirador", "noche"], "botones": [("vecino_cancelar_reserva", "Cancelar reserva")]},
    {"nombre": "com_visita_pase", "titulo": "Pase de visita con código", "momento": "Al autorizar una visita",
     "cuerpo": "Autorizaste a {{1}} para entrar a {{2}} el {{3}}. Su código de ingreso es {{4}} : pasáselo para que lo diga en la entrada.",
     "ejemplo": ["Tomás Ruiz", "Edificio Mirador", "sábado 19/12", "482913"], "botones": [("vecino_visita", "Autorizar otra visita")]},
    {"nombre": "com_actividad_nueva", "titulo": "Nueva actividad", "momento": "Cuando la administración publica una actividad",
     "cuerpo": "Nueva actividad en {{1}}: «{{2}}», {{3}}. Hay {{4}} lugares; anotate desde este WhatsApp.",
     "ejemplo": ["Club Los Aromos", "Yoga para todos", "martes y jueves a las 9", "12"], "botones": [("vecino_agendar", "Anotarme")]},
    {"nombre": "com_actividad_lugar", "titulo": "Se liberó un lugar", "momento": "Cuando alguien de la lista de espera entra a una actividad",
     "cuerpo": "Buenas noticias: se liberó un lugar y {{1}} ya está dentro de «{{2}}» en {{3}} ({{4}}). Si ya no puede ir, avisanos.",
     "ejemplo": ["Juli", "Yoga para todos", "Club Los Aromos", "martes y jueves a las 9"], "botones": [("vecino_agendar", "Ver la agenda")]},
    {"nombre": "com_propuesta_apoyada", "titulo": "Tu idea juntó los apoyos", "momento": "Cuando una propuesta llega a la meta de apoyos",
     "cuerpo": "Tu propuesta «{{1}}» en {{2}} llegó a los {{3}} apoyos que hacían falta. La administración tiene que responderla.",
     "ejemplo": ["Más bicicleteros", "Edificio Mirador", "8"], "botones": [("vecino_portal", "Ver mi propuesta")]},
    {"nombre": "com_propuesta_respondida", "titulo": "Respondieron tu idea", "momento": "Cuando la administración responde una propuesta",
     "cuerpo": "La administración de {{1}} respondió la propuesta «{{2}}»: {{3}}. Estado: {{4}}.",
     "ejemplo": ["Edificio Mirador", "Más bicicleteros", "Se instalan en febrero, junto a la cochera", "aceptada"], "botones": [("vecino_portal", "Ver la respuesta")]},
    {"nombre": "com_presupuestos_votar", "titulo": "Presupuestos para elegir", "momento": "Cuando una obra tiene presupuestos para comparar",
     "cuerpo": "En {{1}} hay {{2}} presupuestos para la obra «{{3}}». Compará precio, plazo y garantía, y elegí el tuyo en tu portal.",
     "ejemplo": ["Edificio Mirador", "3", "Pintura del frente"], "botones": [("vecino_obras", "Ver la obra"), ("vecino_portal", "Mi portal")]},
    {"nombre": "com_beneficio_canjeado", "titulo": "Beneficio canjeado", "momento": "Cuando un vecino canjea puntos por un beneficio",
     "cuerpo": "Canjeaste «{{1}}» en {{2}}. Mostrá el código {{3}} en el comercio; sirve una sola vez.",
     "ejemplo": ["2x1 en la heladería", "Edificio Mirador", "730184"], "botones": [("vecino_portal", "Mis beneficios")]},
    {"nombre": "com_objeto_encontrado", "titulo": "Apareció algo perdido", "momento": "Cuando alguien publica un objeto encontrado",
     "cuerpo": "En {{1}} alguien encontró: {{2}}. Si es tuyo, respondé este mensaje y te contamos dónde retirarlo.",
     "ejemplo": ["Edificio Mirador", "un llavero con tres llaves, en el palier del 2º"], "botones": [("vecino_perdidos", "Ver perdidos")]},
]

FLOWS: dict[str, dict] = {
    "com_flow_reclamo": {"titulo": "Reclamo", "boton": "Hacer un reclamo", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "RECLAMO", "title": "Nuevo reclamo", "terminal": True,
            "data": {"temas": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}},
                               "__example__": [{"id": "agua", "title": "Agua y pérdidas"}, {"id": "electricidad", "title": "Luz y electricidad"}]}},
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "reclamo", "children": [
                {"type": "Dropdown", "name": "tema", "label": "¿Sobre qué es?", "required": True, "data-source": "${data.temas}"},
                {"type": "RadioButtonsGroup", "name": "urgencia", "label": "¿Es urgente?", "required": True, "data-source": [
                    {"id": "normal", "title": "Puede esperar"}, {"id": "urgente", "title": "Sí, es urgente"}]},
                {"type": "TextBody", "text": "Al enviar, te pido en el chat que cuentes qué pasa y dónde. Ahí podés mandar fotos."},
                {"type": "Footer", "label": "Seguir", "on-click-action": {"name": "complete", "payload": {
                    "accion": "reclamo", "tema": "${form.tema}", "urgencia": "${form.urgencia}"}}}]}]}}]}},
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
                {"type": "DatePicker", "name": "fecha", "label": "¿Qué día viene?", "required": True, "min-date": "${data.hoy}", "max-date": "${data.hasta}"},
                {"type": "TextBody", "text": "Al enviar, te pregunto en el chat el nombre de quien viene y lo anoto en la lista de la entrada."},
                {"type": "Footer", "label": "Seguir", "on-click-action": {"name": "complete", "payload": {
                    "accion": "visita", "fecha": "${form.fecha}"}}}]}]}}]}},
    "com_flow_alta_vecino": {"titulo": "Alta de vecino", "boton": "Sumarme", "flow": {
        "version": FLOW_JSON_VERSION,
        "screens": [{
            "id": "ALTA", "title": "Sumate", "terminal": True,
            "data": {"unidades": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}},
                                  "__example__": [{"id": "u1", "title": "1º A"}, {"id": "u2", "title": "1º B"}]}},
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": "alta", "children": [
                {"type": "Dropdown", "name": "unidad", "label": "Tu unidad", "required": True, "data-source": "${data.unidades}"},
                {"type": "RadioButtonsGroup", "name": "rol", "label": "Sos", "required": True, "data-source": [
                    {"id": "propietario", "title": "Propietario/a"}, {"id": "inquilino", "title": "Inquilino/a"}]},
                {"type": "TextBody", "text": "Al enviar, aceptás que la administración use este número para avisarte de tu unidad. Después te pido tu nombre en el chat."},
                {"type": "Footer", "label": "Acepto y sigo", "on-click-action": {"name": "complete", "payload": {
                    "accion": "alta", "unidad": "${form.unidad}", "rol": "${form.rol}"}}}]}]}}]}},
}

_OPCION = {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}}}
_DATOS_AGENDA = {
    "espacios": {"type": "array", "items": _OPCION, "__example__": [
        {"id": "1", "title": "SUM", "description": "Hasta 40 personas"}, {"id": "2", "title": "Parrilla", "description": "Hasta 12 personas"}]},
    "actividades": {"type": "array", "items": _OPCION, "__example__": [
        {"id": "7", "title": "Yoga en el SUM", "description": "Sábados 10 h · quedan 3 lugares"}]},
    "hoy": {"type": "string", "__example__": "2026-12-17"},
    "hasta": {"type": "string", "__example__": "2027-03-17"},
    "hasta_visita": {"type": "string", "__example__": "2027-01-16"},
    "dias_completos": {"type": "array", "items": {"type": "string"}, "__example__": ["2026-12-24", "2026-12-31"]},
}


def _datos(*claves):
    return {k: deepcopy(_DATOS_AGENDA[k]) for k in claves}


def _ir(pantalla, *claves):
    return {"name": "navigate", "next": {"type": "screen", "name": pantalla}, "payload": {k: "${data.%s}" % k for k in claves}}


# One Flow for everything that goes on a calendar: a common space, an activity, a visit.
# It opens on AGENDA, or straight on the screen the neighbour asked for in the chat. All lists
# arrive as initial data when it is sent, so it needs no data endpoint; the booking itself is
# checked again when the form comes back (someone else may have taken the slot meanwhile).
FLOW_AGENDA = {
    "version": "7.3",
    "screens": [
        # A screen with a NavigationList holds nothing else: the question is the screen's title.
        {"id": "AGENDA", "title": "¿Qué querés agendar?", "data": _datos(*_DATOS_AGENDA),
         "layout": {"type": "SingleColumnLayout", "children": [
             {"type": "NavigationList", "name": "que", "list-items": [
                 {"id": "espacio", "main-content": {"title": "Reservar un espacio", "metadata": "SUM, parrilla, cancha: elegís día y turno"},
                  "on-click-action": _ir("ESPACIO", "espacios", "hoy", "hasta", "dias_completos")},
                 {"id": "actividad", "main-content": {"title": "Anotarme a una actividad", "metadata": "Clases y talleres, para vos o alguien de tu casa"},
                  "on-click-action": _ir("ACTIVIDAD", "actividades")},
                 {"id": "visita", "main-content": {"title": "Autorizar una visita", "metadata": "Recibís un código para que pase por la entrada"},
                  "on-click-action": _ir("VISITA", "hoy", "hasta_visita")}]}]}},
        {"id": "ESPACIO", "title": "Reservar un espacio", "terminal": True, "success": True,
         "data": _datos("espacios", "hoy", "hasta", "dias_completos"),
         "layout": {"type": "SingleColumnLayout", "children": [
             {"type": "RadioButtonsGroup", "name": "espacio", "label": "Espacio", "required": True, "data-source": "${data.espacios}"},
             {"type": "CalendarPicker", "name": "fecha", "label": "Día", "mode": "single", "required": True,
              "min-date": "${data.hoy}", "max-date": "${data.hasta}", "unavailable-dates": "${data.dias_completos}",
              "helper-text": "Los días tachados ya están completos"},
             {"type": "RadioButtonsGroup", "name": "turno", "label": "Turno", "required": True, "data-source": [
                 {"id": "manana", "title": "Mañana"}, {"id": "tarde", "title": "Tarde"}, {"id": "noche", "title": "Noche"}]},
             {"type": "TextCaption", "text": "Al reservar te confirmo por el chat. Si justo se ocupó, te digo qué turnos quedan ese día."},
             {"type": "Footer", "label": "Reservar", "on-click-action": {"name": "complete", "payload": {
                 "espacio": "${form.espacio}", "fecha": "${form.fecha}", "turno": "${form.turno}"}}}]}},
        {"id": "ACTIVIDAD", "title": "Actividades", "terminal": True, "success": True, "data": _datos("actividades"),
         "layout": {"type": "SingleColumnLayout", "children": [
             {"type": "RadioButtonsGroup", "name": "actividad", "label": "Actividad", "required": True, "data-source": "${data.actividades}"},
             {"type": "TextInput", "name": "quien", "label": "¿Quién va?", "input-type": "text", "required": False,
              "helper-text": "Dejalo vacío si vas vos. Ej.: Juli (mi hija)"},
             {"type": "TextCaption", "text": "Si no quedan lugares, quedás en lista de espera y te aviso tu puesto."},
             {"type": "Footer", "label": "Anotar", "on-click-action": {"name": "complete", "payload": {
                 "actividad": "${form.actividad}", "quien": "${form.quien}"}}}]}},
        {"id": "VISITA", "title": "Autorizar una visita", "terminal": True, "success": True, "data": _datos("hoy", "hasta_visita"),
         "layout": {"type": "SingleColumnLayout", "children": [
             {"type": "TextInput", "name": "visita_nombre", "label": "¿Quién viene?", "input-type": "text", "required": True},
             {"type": "CalendarPicker", "name": "visita_fecha", "label": "¿Qué día?", "mode": "single", "required": True,
              "min-date": "${data.hoy}", "max-date": "${data.hasta_visita}"},
             {"type": "TextInput", "name": "visita_nota", "label": "Detalle (opcional)", "input-type": "text", "required": False,
              "helper-text": "Ej.: viene en auto, trae una mascota"},
             {"type": "TextCaption", "text": "Te mando por el chat un código de 6 cifras para que se lo pases."},
             {"type": "Footer", "label": "Autorizar", "on-click-action": {"name": "complete", "payload": {
                 "visita_nombre": "${form.visita_nombre}", "visita_fecha": "${form.visita_fecha}", "visita_nota": "${form.visita_nota}"}}}]}},
    ],
}
FLOWS["com_flow_agenda"] = {"titulo": "Agenda: espacios, actividades y visitas", "boton": "Abrir la agenda", "flow": FLOW_AGENDA}
PANTALLAS_AGENDA = {"agenda": "AGENDA", "espacio": "ESPACIO", "actividad": "ACTIVIDAD", "visita": "VISITA"}
VERSIONES = (FLOW_JSON_VERSION, "7.3")


def _pantalla(pid, titulo, datos, hijos):
    return {"id": pid, "title": titulo, "terminal": True, "success": True, "data": datos,
            "layout": {"type": "SingleColumnLayout", "children": [{"type": "Form", "name": pid.lower(), "children": hijos}]}}


_FECHA = lambda ejemplo: {"type": "string", "__example__": ejemplo}
FLOW_PAGO = {"version": "7.3", "screens": [_pantalla("PAGO", "Avisar un pago", {"desde": _FECHA("2026-10-17"), "hoy": _FECHA("2026-12-17")}, [
    {"type": "TextSubheading", "text": "Contanos cómo pagaste"},
    {"type": "RadioButtonsGroup", "name": "medio", "label": "¿Cómo pagaste?", "required": True, "data-source": [
        {"id": "transferencia", "title": "Transferencia"}, {"id": "efectivo", "title": "Efectivo"},
        {"id": "debito", "title": "Débito o billetera"}, {"id": "otro", "title": "Otro medio"}]},
    {"type": "TextInput", "name": "monto", "label": "Monto pagado", "input-type": "number", "required": True, "helper-text": "Solo números, sin puntos"},
    {"type": "DatePicker", "name": "fecha", "label": "¿Qué día pagaste?", "required": True, "min-date": "${data.desde}", "max-date": "${data.hoy}"},
    {"type": "TextInput", "name": "referencia", "label": "Número de operación", "input-type": "text", "required": False, "helper-text": "Si lo tenés a mano"},
    {"type": "TextCaption", "text": "La administración lo imputa y te avisa por acá. Después podés mandar la foto del comprobante por el chat."},
    {"type": "Footer", "label": "Avisar el pago", "on-click-action": {"name": "complete", "payload": {
        "medio": "${form.medio}", "monto": "${form.monto}", "fecha": "${form.fecha}", "referencia": "${form.referencia}"}}}])]}
FLOW_IDEA = {"version": "7.3", "screens": [_pantalla("IDEA", "Proponer una idea", {}, [
    {"type": "TextSubheading", "text": "¿Qué mejorarías?"},
    {"type": "TextInput", "name": "titulo", "label": "Tu idea en una frase", "input-type": "text", "required": True, "max-chars": 120},
    {"type": "TextArea", "name": "detalle", "label": "Contá un poco más", "required": False, "max-length": 1000},
    {"type": "TextCaption", "text": "Los vecinos la apoyan con un toque. Si junta los apoyos, la administración tiene que responderla. Nadie ve quién propuso ni quién apoyó."},
    {"type": "Footer", "label": "Publicar la idea", "on-click-action": {"name": "complete", "payload": {
        "titulo": "${form.titulo}", "detalle": "${form.detalle}"}}}])]}
FLOW_VOTO = {"version": "7.3", "screens": [_pantalla("VOTO", "Votación", {
    "pregunta": {"type": "string", "__example__": "¿Pintamos el frente en marzo?"},
    "cierre": {"type": "string", "__example__": "Tu voto pesa según el coeficiente de tu unidad."},
    "opciones": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}},
                 "__example__": [{"id": "12-0", "title": "Sí"}, {"id": "12-1", "title": "No"}]}}, [
    {"type": "TextSubheading", "text": "${data.pregunta}"},
    {"type": "RadioButtonsGroup", "name": "opcion", "label": "Tu voto", "required": True, "data-source": "${data.opciones}"},
    {"type": "TextCaption", "text": "${data.cierre}"},
    {"type": "Footer", "label": "Votar", "on-click-action": {"name": "complete", "payload": {"opcion": "${form.opcion}"}}}])]}
FLOWS["com_flow_pago"] = {"titulo": "Avisar un pago", "boton": "Avisar un pago", "flow": FLOW_PAGO}
FLOWS["com_flow_idea"] = {"titulo": "Proponer una idea", "boton": "Proponer una idea", "flow": FLOW_IDEA}
FLOWS["com_flow_votacion"] = {"titulo": "Votar", "boton": "Votar ahora", "flow": FLOW_VOTO}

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
    if flow.get("version") not in VERSIONES or not flow.get("screens"):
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
        "flows": [{"nombre": nombre, "titulo": f["titulo"], "boton": f["boton"], "version": f["flow"]["version"],
                   "pantallas": [s["title"] for s in f["flow"]["screens"]],
                   "campos": [c.get("label") for s in f["flow"]["screens"] for h in s["layout"]["children"]
                              for c in (h["children"] if h.get("type") == "Form" else [h]) if c.get("type") not in ("Footer",) and c.get("label")],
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
    if nombre == "com_flow_alta_vecino":
        from sqlalchemy import select
        from models_comunidades import ComunidadUnidad
        filas = session.scalars(select(ComunidadUnidad).where(ComunidadUnidad.tenant_id == tenant_id,
            ComunidadUnidad.comunidad_id == comunidad_id).order_by(ComunidadUnidad.codigo)).all()
        return {"unidades": [{"id": f"u{u.id}", "title": u.codigo[:30]} for u in filas][:200]}
    if nombre == "com_flow_visita":
        return {"hoy": hoy.isoformat(), "hasta": (hoy + timedelta(days=vida.MAX_VISITA_DIAS)).isoformat()}
    if nombre == "com_flow_agenda":
        return datos_agenda(session, tenant_id, comunidad_id, hoy=hoy)
    if nombre == "com_flow_pago":
        return {"desde": (hoy - timedelta(days=60)).isoformat(), "hoy": hoy.isoformat()}
    if nombre == "com_flow_votacion":
        return datos_votacion(session, tenant_id, comunidad_id) or {}
    return {}


def datos_votacion(session, tenant_id: int, comunidad_id: int) -> dict | None:
    """The newest open vote as the Flow shows it. Each option id carries the vote it belongs to («12-0»), so an
    answer that arrives after that vote closed can never land on another one."""
    from services import comunidades_vida as vida
    abiertas = vida.votaciones(session, tenant_id, comunidad_id, solo_abiertas=True)
    if not abiertas:
        return None
    v = abiertas[0]
    textos = [o.get("texto") if isinstance(o, dict) else o for o in v.get("opciones") or []]
    return {"pregunta": str(v.get("pregunta") or "Votación")[:80],
            "cierre": "Tu voto pesa según el coeficiente de tu unidad. Podés cambiarlo mientras la votación siga abierta.",
            "opciones": [{"id": f"{v['id']}-{i}", "title": str(t)[:30]} for i, t in enumerate(textos)][:20]}


def datos_agenda(session, tenant_id: int, comunidad_id: int, *, hoy=None) -> dict:
    """What the agenda Flow shows when it is sent: this community's spaces and activities, the date limits and
    the days on which every space is taken in every slot. An empty list is never sent (a screen with no
    options cannot be completed): it carries one line saying there is nothing yet."""
    from collections import Counter
    from datetime import timedelta
    from services import comunidades_actividades as actividades
    from services import comunidades_vida as vida
    from services.comunidades import hoy_local
    hoy = hoy or hoy_local()
    lugares = vida.espacios(session, tenant_id, comunidad_id)[:20]
    espacios = [{"id": str(e["id"]), "title": e["nombre"][:30],
                 "description": "Turnos: mañana, tarde o noche"} for e in lugares]
    completos: list[str] = []
    if lugares:
        tomados = Counter(r["fecha"] for r in vida.reservas(session, tenant_id, comunidad_id, desde=hoy) if r.get("estado") != "cancelada")
        completos = sorted(dia for dia, n in tomados.items() if n >= len(lugares) * len(vida.TURNOS))[:60]
    clases = []
    for a in actividades.de_comunidad(session, tenant_id, comunidad_id)[:20]:
        lugar = "sin cupo: lista de espera" if a["quedan"] == 0 else f"quedan {a['quedan']} lugares" if a["quedan"] is not None else "hay lugar"
        clases.append({"id": str(a["id"]), "title": a["nombre"][:30], "description": " · ".join(x for x in (a["horario"], lugar) if x)[:300]})
    return {"espacios": espacios or [{"id": "0", "title": "Todavía no hay espacios", "description": "La administración aún no cargó espacios para reservar."}],
            "actividades": clases or [{"id": "0", "title": "Todavía no hay actividades", "description": "Cuando la administración publique una, aparece acá."}],
            "hoy": hoy.isoformat(), "hasta": (hoy + timedelta(days=vida.MAX_ANTICIPACION)).isoformat(),
            "hasta_visita": (hoy + timedelta(days=vida.MAX_VISITA_DIAS)).isoformat(), "dias_completos": completos}


def mensaje_flow(nombre: str, telefono: str, flow_id: str, texto: str, datos: dict, *, token: str) -> dict:
    """The body to POST to /{phone_number_id}/messages to open a published Flow with its initial data."""
    flow = FLOWS[nombre]
    pantalla = flow["flow"]["screens"][0]["id"]
    parametros = {"flow_message_version": "3", "flow_token": token, "flow_id": str(flow_id), "flow_cta": flow["boton"][:30],
                  "flow_action": "navigate", "flow_action_payload": {"screen": pantalla, **({"data": datos} if datos else {})}}
    return {"messaging_product": "whatsapp", "to": re.sub(r"\D", "", telefono), "type": "interactive",
            "interactive": {"type": "flow", "body": {"text": texto[:1024]}, "action": {"name": "flow", "parameters": parametros}}}
