"""Historial de cambios: who did what and when, in plain words.

Reads the audit records the panel already writes on every successful change. It shows the
action and the community, never the content of what was loaded: the history answers «who
touched this», and the data itself stays where it lives.
"""
from __future__ import annotations

from sqlalchemy import select

from models import AuditEvent, User
from models_comunidades import Comunidad

ACCIONES = {
    "comunidad_liquidacion_abierta": "Abrió una liquidación", "comunidad_gasto_agregado": "Cargó un gasto",
    "comunidad_gasto_quitado": "Quitó un gasto", "comunidad_liquidacion_emitida": "Emitió una liquidación",
    "comunidad_pago_registrado": "Registró un pago", "comunidad_pago_anulado": "Anuló un pago",
    "comunidad_saldos_iniciales": "Cargó saldos iniciales", "comunidad_conciliacion_confirmada": "Confirmó una conciliación bancaria",
    "comunidad_factura_cargada": "Cargó una factura", "comunidad_factura_imputada": "Imputó una factura",
    "comunidad_interes_configurado": "Cambió los intereses por mora", "comunidad_plan_pago_creado": "Creó un plan de pago",
    "comunidad_plan_pago_anulado": "Anuló un plan de pago",
    "comunidad_fondo_registrado": "Cargó un movimiento del fondo de reserva", "comunidad_fondo_anulado": "Anuló un movimiento del fondo de reserva",
    "comunidad_alta_personal": "Dio de alta a un empleado", "comunidad_baja_personal": "Dio de baja a un empleado",
    "comunidad_novedad_personal": "Cargó una novedad de personal",
    "comunidad_crear": "Creó una comunidad", "comunidad_unidades": "Cargó unidades", "comunidad_personas": "Cargó personas",
    "comunidad_baja_persona": "Dio de baja a una persona", "comunidad_asignar_accesos": "Cambió los permisos de un empleado",
    "comunidad_resolver_alta": "Resolvió un pedido de alta", "comunidad_crear_reclamo": "Cargó un reclamo",
    "comunidad_crear_aviso": "Publicó un aviso", "comunidad_archivar_aviso": "Archivó un aviso",
    "comunidad_crear_espacio": "Creó un espacio común", "comunidad_crear_reserva": "Cargó una reserva",
    "comunidad_cancelar_reserva": "Canceló una reserva", "comunidad_abrir_votacion": "Abrió una votación",
    "comunidad_cerrar_votacion": "Cerró una votación", "comunidad_registrar_voto": "Registró un voto",
    "comunidad_numero_whatsapp_asignar": "Cambió el número de WhatsApp de una comunidad",
    "comunidad_guardar_datos_comunidad": "Cambió los datos de la comunidad",
    "comunidad_recibir_encomienda": "Registró un paquete", "comunidad_entregar_encomienda": "Entregó un paquete",
    "comunidad_guardar_proveedor": "Guardó un proveedor", "comunidad_cargar_factura": "Cargó una factura",
    "comunidad_revisar_factura": "Revisó una factura", "comunidad_autorizar_visita": "Autorizó una visita",
    "comunidad_marcar_ingreso_visita": "Marcó el ingreso de una visita", "comunidad_cancelar_visita": "Canceló una visita",
    "comunidad_crear_sancion": "Cargó una multa", "comunidad_anular_sancion": "Anuló una multa",
    "comunidad_crear_enlace_consejo": "Creó un acceso para el consejo", "comunidad_revocar_enlace_consejo": "Quitó un acceso del consejo",
    "comunidad_adjuntar_comprobante_gasto": "Adjuntó el comprobante de un gasto",
    "comunidad_adjuntar_comprobante_factura": "Adjuntó el comprobante de una factura",
    "comunidad_crear_obra": "Creó una obra", "comunidad_avanzar_obra": "Actualizó el avance de una obra",
    "comunidad_obra_presupuesto": "Cargó un presupuesto", "comunidad_crear_vencimiento": "Cargó un vencimiento",
    "comunidad_vencimiento_hecho": "Marcó un vencimiento como hecho", "comunidad_subir_documento": "Subió un documento",
    "comunidad_crear_evento": "Creó un evento", "comunidad_cancelar_evento": "Canceló un evento",
    "comunidad_beneficio_crear": "Creó un beneficio", "comunidad_actividad_crear": "Creó una actividad",
    "comunidad_propuesta_responder": "Respondió una propuesta de un vecino",
    "comunidad_registrar_gestion": "Registró una gestión de cobro", "comunidad_guardar_pregunta": "Cargó una pregunta frecuente",
    "comunidad_cambiar_pregunta": "Cambió una pregunta frecuente", "comunidad_quitar_pregunta": "Quitó una pregunta frecuente",
    "comunidad_flow_publicar": "Publicó un formulario de WhatsApp", "comunidad_flow_agenda_publicar": "Publicó el formulario de reservas",
}
DINERO = {"comunidad_liquidacion_abierta", "comunidad_gasto_agregado", "comunidad_gasto_quitado", "comunidad_liquidacion_emitida",
          "comunidad_pago_registrado", "comunidad_pago_anulado", "comunidad_saldos_iniciales", "comunidad_conciliacion_confirmada",
          "comunidad_factura_cargada", "comunidad_factura_imputada", "comunidad_interes_configurado",
          "comunidad_plan_pago_creado", "comunidad_plan_pago_anulado", "comunidad_fondo_registrado", "comunidad_fondo_anulado"}


def _accion(evento: str) -> str:
    conocido = ACCIONES.get(evento)
    if conocido:
        return conocido
    palabras = evento.removeprefix("comunidad_").replace("_", " ").strip()
    return palabras[:1].upper() + palabras[1:] if palabras else "Cambio"


def historial(session, tenant_id: int, *, permitidas=None, comunidad_id: int | None = None, limite: int = 120) -> dict:
    filas = session.execute(select(AuditEvent.id, AuditEvent.event_type, AuditEvent.details, AuditEvent.created_at, User.name)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(AuditEvent.tenant_id == tenant_id, AuditEvent.resource_type.in_(("comunidades", "comunidad_expensas")))
        .order_by(AuditEvent.id.desc()).limit(600)).all()
    nombres = dict(session.execute(select(Comunidad.id, Comunidad.nombre).where(Comunidad.tenant_id == tenant_id)).all())
    cambios = []
    for fila in filas:
        cid = fila.details.get("comunidad_id") if isinstance(fila.details, dict) else None
        if comunidad_id is not None and cid != comunidad_id:
            continue
        if permitidas is not None and cid not in permitidas:
            continue  # an employee sees the history of their communities only
        cambios.append({"id": fila.id, "accion": _accion(fila.event_type), "dinero": fila.event_type in DINERO,
                        "quien": fila.name or "Soporte de la plataforma",
                        "comunidad": nombres.get(cid) if cid is not None else None,
                        "cuando": fila.created_at.isoformat() if fila.created_at else None})
        if len(cambios) >= limite:
            break
    return {"cambios": cambios, "comunidades": [{"id": cid, "nombre": nombre} for cid, nombre in sorted(nombres.items(), key=lambda par: par[1])
                                                if permitidas is None or cid in permitidas]}
