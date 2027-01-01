from __future__ import annotations

from typing import Any
import os
import time
import unicodedata

from services.common_utils import build_menu_tts_cache_namespace
from services.openai_model_defaults import DEFAULT_OPENAI_TTS_MODEL

EDUCATION_PROFILE_CONTRACT_VERSION = "education.profile.v1"
EDUCATION_QUICK_MENU_CONTRACT_VERSION = "education.quick_menu.v1"
EDUCATION_ADMIN_MENU_CONTRACT_VERSION = "education.admin_menu.v1"
EDUCATION_WHATSAPP_PLAYBOOK_CONTRACT_VERSION = "education.whatsapp_playbook.v1"
EDUCATION_CASE_INTAKE_CONTRACT_VERSION = "education.case_intake.v1"


def education_primary_actions() -> list[dict[str, str]]:
    return [
        {"label": "Crear caso escolar", "texto": "Crear caso escolar", "action_id": "create_school_case", "id": "create_school_case"},
        {"label": "Justificar inasistencia", "texto": "Justificar inasistencia", "action_id": "justify_absence", "id": "justify_absence"},
        {"label": "Hablar con secretaría", "texto": "Hablar con secretaría", "action_id": "talk_secretary", "id": "talk_secretary"},
    ]


def _repair_mojibake(value: str) -> str:
    try:
        repaired = value.encode("latin1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value
    return repaired or value


def fold_text(value: Any) -> str:
    text = _repair_mojibake(str(value or ""))
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    return " ".join(text.lower().split())


def _owner_rubro_label(tenant: Any) -> str:
    owner = getattr(tenant, "pyme", None) or getattr(tenant, "municipio", None)
    rubro = getattr(owner, "rubro", None) if owner else None
    return str(getattr(rubro, "nombre", None) or "")


def _education_capabilities(tenant: Any) -> dict[str, Any]:
    capabilities = getattr(tenant, "capabilities_json", None)
    if not isinstance(capabilities, dict):
        return {}
    education = capabilities.get("education")
    return education if isinstance(education, dict) else {}


def education_institution_type(tenant: Any = None, *, text: str | None = None) -> str:
    capabilities = _education_capabilities(tenant)
    configured = fold_text(capabilities.get("institution_type"))
    if configured in {"public", "private", "general"}:
        return configured

    haystack = " ".join(
        [
            fold_text(text),
            fold_text(getattr(tenant, "nombre", None)),
            fold_text(getattr(tenant, "subvertical", None)),
            fold_text(_owner_rubro_label(tenant)),
        ]
    )
    if "privad" in haystack:
        return "private"
    if any(token in haystack for token in ("public", "estatal", "municipal", "provincial")):
        return "public"
    return "general"


def is_education_tenant(tenant: Any) -> bool:
    if not tenant:
        return False

    capabilities = _education_capabilities(tenant)
    if capabilities.get("enabled") is True:
        return True

    vertical = fold_text(getattr(tenant, "vertical", None))
    if vertical in {"educacion", "education", "colegios", "schools"}:
        return True

    haystack = " ".join(
        [
            fold_text(getattr(tenant, "nombre", None)),
            fold_text(getattr(tenant, "subvertical", None)),
            fold_text(_owner_rubro_label(tenant)),
        ]
    )
    keywords = (
        "colegio",
        "escuela",
        "educacion",
        "instituto",
        "jardin",
        "campus",
        "alumno",
        "familia escolar",
        "preceptoria",
    )
    return any(keyword in haystack for keyword in keywords)


def education_module_ids(tenant: Any = None) -> list[str]:
    configured = _education_capabilities(tenant).get("modules")
    if isinstance(configured, list):
        modules = [str(item).strip() for item in configured if str(item).strip()]
        if modules:
            return modules
    return [
        "family_context",
        "attendance",
        "asistencia",
        "communications",
        "academic_agenda",
        "agenda_academica",
        "secretary_tickets",
        "tramites_secretaria",
        "admissions",
        "billing",
        "wellbeing",
    ]


def build_education_profile(tenant: Any = None, *, rubro_label: str | None = None) -> dict[str, Any]:
    is_education = is_education_tenant(tenant) or any(
        keyword in fold_text(rubro_label)
        for keyword in ("colegio", "escuela", "educacion", "instituto", "jardin")
    )
    if not is_education:
        return {"is_education": False}

    tenant_tipo = str(getattr(tenant, "tipo", None) or "pyme").strip().lower() or "pyme"
    endpoint = "/ask/municipio" if tenant_tipo == "municipio" else "/ask/pyme"
    institution_type = education_institution_type(tenant, text=rubro_label)

    return {
        "contract_version": EDUCATION_PROFILE_CONTRACT_VERSION,
        "is_education": True,
        "vertical": "educacion",
        "subvertical": getattr(tenant, "subvertical", None) or "colegio",
        "institution_type": institution_type,
        "modules": education_module_ids(tenant),
        "surfaces": ["widget", "whatsapp", "admin_panel", "tenant_profile", "demo"],
        "chat_endpoint": endpoint,
        "ticket_type": "pyme" if tenant_tipo != "municipio" else "municipio",
        "features": [
            "asistencia_y_justificaciones",
            "comunicados_familiares",
            "agenda_academica",
            "tramites_secretaria",
            "documentacion_y_certificados",
            "pagos_admisiones_si_aplica",
            "convivencia_con_handoff",
        ],
        "media_inputs": {
            "text": True,
            "audio": True,
            "image": True,
            "location": True,
            "file": True,
        },
        "admin_endpoints": {
            "capabilities": "/api/v1/education/tenant/capabilities",
            "admin_menu": "/api/v1/education/admin/menu",
            "operations_summary": "/api/v1/education/operations/summary",
            "operations_heatmap": "/api/v1/education/operations/heatmap",
            "taxonomy": "/api/v1/education/cases/taxonomy",
            "family_context": "/api/v1/education/me/family-context",
            "cases": "/api/v1/education/cases",
        },
        "public_endpoints": {
            "guardian_lookup": "/api/v1/education/guardians/lookup",
            "guardian_verify": "/api/v1/education/guardians/verify",
        },
    }


def education_case_taxonomy() -> list[dict[str, Any]]:
    return [
        {
            "key": "secretaria",
            "label": "Secretaría",
            "description": "Constancias, certificados, documentación y trámites generales.",
            "sensitivity_level": "normal",
            "queue": "secretaria",
        },
        {
            "key": "preceptoria",
            "label": "Preceptoría",
            "description": "Asistencia, inasistencias, llegadas tarde y seguimiento del curso.",
            "sensitivity_level": "normal",
            "queue": "preceptoria",
        },
        {
            "key": "inasistencia",
            "label": "Inasistencia",
            "description": "Justificaciones, certificados médicos y avisos de ausencia.",
            "sensitivity_level": "normal",
            "queue": "preceptoria",
        },
        {
            "key": "comunicados",
            "label": "Comunicados",
            "description": "Consultas sobre mensajes institucionales enviados a familias.",
            "sensitivity_level": "normal",
            "queue": "comunicaciones",
        },
        {
            "key": "agenda_academica",
            "label": "Agenda académica",
            "description": "Fechas, reuniones, actos, evaluaciones y actividades.",
            "sensitivity_level": "normal",
            "queue": "academica",
        },
        {
            "key": "documentacion",
            "label": "Documentación",
            "description": "Certificados, autorizaciones, legajos y archivos adjuntos.",
            "sensitivity_level": "normal",
            "queue": "secretaria",
        },
        {
            "key": "cobranza",
            "label": "Tesorería",
            "description": "Cuotas, pagos, comprobantes, becas y deuda.",
            "sensitivity_level": "private",
            "queue": "tesoreria",
        },
        {
            "key": "admisiones",
            "label": "Admisiones",
            "description": "Inscripciones, vacantes, entrevistas y documentación de ingreso.",
            "sensitivity_level": "normal",
            "queue": "admisiones",
        },
        {
            "key": "convivencia",
            "label": "Convivencia",
            "description": "Situaciones de convivencia, bullying, cuidado y derivación adulta.",
            "sensitivity_level": "sensitive",
            "queue": "bienestar",
            "requires_handoff": True,
        },
        {
            "key": "mantenimiento",
            "label": "Mantenimiento",
            "description": "Infraestructura, limpieza, seguridad edilicia y espacios del colegio.",
            "sensitivity_level": "normal",
            "queue": "operaciones",
        },
        {
            "key": "tecnologia",
            "label": "Tecnología",
            "description": "Campus virtual, accesos, dispositivos, plataformas y soporte técnico.",
            "sensitivity_level": "normal",
            "queue": "tecnologia",
        },
        {
            "key": "transporte",
            "label": "Transporte",
            "description": "Recorridos, retiro, autorizaciones, ubicación y cambios de logística.",
            "sensitivity_level": "private",
            "queue": "operaciones",
        },
        {
            "key": "comedor",
            "label": "Comedor",
            "description": "Menú, alergias informadas, viandas y consultas de comedor.",
            "sensitivity_level": "private",
            "queue": "comedor",
        },
    ]


def education_taxonomy_dict() -> dict[str, str]:
    return {item["key"]: item["label"] for item in education_case_taxonomy()}


def education_quick_menu(
    tenant: Any = None,
    *,
    institution_type: str | None = None,
    surface: str = "widget",
) -> list[dict[str, Any]]:
    institution = institution_type or education_institution_type(tenant)
    shared: list[dict[str, Any]] = [
        {
            "id": "menu_asistencia",
            "label": "Asistencia",
            "intent": "asistencia_alumno",
            "category": "preceptoria",
            "requires_verification": True,
        },
        {
            "id": "menu_inasistencia",
            "label": "Justificar inasistencia",
            "intent": "justificar_inasistencia",
            "category": "inasistencia",
            "requires_verification": True,
            "accepted_media": ["image", "file", "audio", "text"],
        },
        {
            "id": "menu_comunicados",
            "label": "Comunicados",
            "intent": "comunicados_familias",
            "category": "comunicados",
        },
        {
            "id": "menu_agenda",
            "label": "Agenda académica",
            "intent": "agenda_academica",
            "category": "agenda_academica",
        },
        {
            "id": "menu_documentacion",
            "label": "Documentación",
            "intent": "documentacion_certificados",
            "category": "documentacion",
            "accepted_media": ["image", "file", "text"],
        },
        {
            "id": "menu_tramites",
            "label": "Trámites de secretaría",
            "intent": "tramites_secretaria",
            "category": "secretaria",
        },
        {
            "id": "menu_convivencia",
            "label": "Convivencia",
            "intent": "convivencia_escolar",
            "category": "convivencia",
            "sensitivity_level": "sensitive",
            "requires_handoff": True,
        },
        {
            "id": "menu_humano",
            "label": "Hablar con secretaría",
            "intent": "derivar_humano",
            "category": "secretaria",
        },
    ]

    if institution in {"private", "general"}:
        shared.insert(
            6,
            {
                "id": "menu_pagos",
                "label": "Pagos y cuotas",
                "intent": "pagos_cuotas",
                "category": "cobranza",
                "requires_verification": True,
                "accepted_media": ["image", "file", "text"],
            },
        )
        shared.insert(
            7,
            {
                "id": "menu_admisiones",
                "label": "Admisiones",
                "intent": "admisiones_colegio",
                "category": "admisiones",
            },
        )

    surfaces = ["widget", "whatsapp", "admin_panel", "tenant_profile"]
    menu = []
    for item in shared:
        enriched = {
            **item,
            "contract_version": EDUCATION_QUICK_MENU_CONTRACT_VERSION,
            "action_id": item.get("intent") or item.get("id"),
            "institution_type": institution,
            "vertical": "educacion",
            "surface": surface,
            "channel_support": {
                "widget": "widget" in surfaces,
                "whatsapp": "whatsapp" in surfaces,
                "panel": "admin_panel" in surfaces,
            },
        }
        menu.append(enriched)
    return menu


def education_menu_item_for_intent(intent: str | None, tenant: Any = None) -> dict[str, Any] | None:
    normalized = str(intent or "").strip().lower()
    if not normalized:
        return None
    for item in education_quick_menu(tenant, surface="whatsapp"):
        if normalized in {item.get("intent"), item.get("id")}:
            return item
    return None


_EDUCATION_ACTION_ALIASES = {
    "create_school_case": "tramites_secretaria",
    "crear_caso_escolar": "tramites_secretaria",
    "school_case": "tramites_secretaria",
    "justify_absence": "justificar_inasistencia",
    "justificar_inasistencia": "justificar_inasistencia",
    "absence": "justificar_inasistencia",
    "talk_secretary": "derivar_humano",
    "hablar_secretaria": "derivar_humano",
    "hablar_con_secretaria": "derivar_humano",
    "menu_humano": "derivar_humano",
    "human_handoff": "derivar_humano",
    "secretaria": "derivar_humano",
    "menu_colegio": "menu_colegio",
    "menu_principal": "menu_colegio",
}


def education_intent_from_action(action: Any, tenant: Any = None) -> str | None:
    normalized = fold_text(action).replace(" ", "_")
    if not normalized:
        return None
    normalized = _EDUCATION_ACTION_ALIASES.get(normalized, normalized)
    if normalized in {"menu_colegio", "menu_principal"}:
        return "menu_colegio"
    if education_menu_item_for_intent(normalized, tenant):
        return normalized
    return None


def education_intents(tenant: Any = None) -> set[str]:
    values: set[str] = set()
    for item in education_quick_menu(tenant, surface="whatsapp"):
        values.add(str(item.get("intent") or ""))
        values.add(str(item.get("id") or ""))
    return {item for item in values if item}


def education_prompt_for_intent(intent: str | None, tenant: Any = None) -> dict[str, Any]:
    item = education_menu_item_for_intent(intent, tenant) or {}
    category = item.get("category") or "secretaria"
    prompts = {
        "asistencia_alumno": "Decime el nombre y apellido del alumno, el curso y la fecha. Si preferís, mandá un audio.",
        "justificar_inasistencia": "Mandame alumno, curso, fecha y motivo. Podés adjuntar una foto o el PDF del certificado.",
        "comunicados_familias": "Contame qué comunicado querés consultar y de qué curso o familia.",
        "agenda_academica": "Decime qué curso, fecha o actividad querés revisar.",
        "documentacion_certificados": "Indicá qué documento necesitás o adjuntá la autorización o el certificado.",
        "tramites_secretaria": "Contame el trámite y a qué alumno o familia corresponde.",
        "pagos_cuotas": "Contame la consulta de pago o adjuntá el comprobante. No compartas datos completos de tarjeta.",
        "admisiones_colegio": "Decime nivel, sala, grado o año y datos de contacto para admisiones.",
        "convivencia_escolar": "Contame qué pasó con el mayor detalle posible. Si hay riesgo inmediato, avisá al colegio o a emergencias.",
        "derivar_humano": "Te puedo derivar con secretaría. Contame el motivo y el mejor horario de contacto.",
    }
    body = prompts.get(str(item.get("intent") or intent), "Contame el detalle y lo dejo encaminado.")
    return {
        "category": category,
        "message_body": body,
        "options_list": [
            {"texto": "Enviar detalle", "action_id": "education_send_detail"},
            {"texto": "Hablar con secretaría", "action_id": "derivar_humano"},
            {"texto": "Menú del colegio", "action_id": "menu_principal"},
        ],
    }


def build_education_whatsapp_playbook(tenant: Any = None) -> dict[str, Any]:
    institution = education_institution_type(tenant)
    return {
        "contract_version": EDUCATION_WHATSAPP_PLAYBOOK_CONTRACT_VERSION,
        "enabled": True,
        "vertical": "educacion",
        "institution_type": institution,
        "welcome": {
            "assistant_label": "Asistente del colegio",
            "message": "Hola, soy el asistente del colegio. Puedo ayudarte con asistencia, comunicados, agenda, trámites y secretaría.",
            "menu_action": "menu_colegio",
        },
        "primary_actions": education_primary_actions(),
        "quick_menu": education_quick_menu(tenant, surface="whatsapp"),
        "starter_messages": [
            "Quiero justificar una inasistencia",
            "Te mando una foto del certificado médico",
            "Necesito ver comunicados del curso",
            "Quiero consultar pagos o admisiones",
        ],
        "media_intelligence": {
            "text": {
                "enabled": True,
                "expected_behavior": "Detectar alumno, curso, fecha, motivo y área; pedir solo lo faltante.",
            },
            "audio": {
                "enabled": True,
                "transcribe": True,
                "intents": ["justificar_inasistencia", "consulta_familia", "derivar_humano"],
                "expected_behavior": "Transcribir, resumir y confirmar antes de crear un caso escolar.",
            },
            "image": {
                "enabled": True,
                "intents": ["certificado_medico", "comprobante_pago", "autorizacion_firmada", "evidencia_convivencia"],
                "expected_behavior": "Leer evidencia, clasificar el trámite y adjuntar al ticket escolar.",
            },
            "location": {
                "enabled": True,
                "intents": ["transporte_escolar", "sede_mas_cercana", "retiro_alumno", "mantenimiento"],
                "expected_behavior": "Confirmar sede o referencia antes de persistir coordenadas.",
            },
            "file": {
                "enabled": True,
                "intents": ["documentacion_certificados", "pagos_cuotas", "admisiones_colegio"],
                "expected_behavior": "Guardar el adjunto y abrir seguimiento con secretaría si hace falta.",
            },
        },
        "routing_rules": [
            {"when": "intent == convivencia_escolar", "action": "handoff_required", "queue": "bienestar"},
            {"when": "media.image && intent in certificados", "action": "attach_to_school_case", "queue": "secretaria"},
            {"when": "location.shared", "action": "confirm_location_then_ticket", "queue": "operaciones"},
        ],
        "safety": {
            "avoid_public_sensitive_data": True,
            "requires_guardian_verification_for": ["asistencia_alumno", "pagos_cuotas", "documentacion_certificados"],
            "handoff_required_for": ["convivencia_escolar", "retirar_alumno", "salud_urgente"],
        },
    }


def build_education_admin_menu(tenant: Any = None) -> dict[str, Any]:
    profile = build_education_profile(tenant)
    tenant_slug = getattr(tenant, "slug", None)
    return {
        "contract_version": EDUCATION_ADMIN_MENU_CONTRACT_VERSION,
        "tenant_id": getattr(tenant, "id", None),
        "tenant_slug": tenant_slug,
        "vertical": "educacion",
        "profile": profile,
        "quick_menu": education_quick_menu(tenant, surface="admin_panel"),
        "taxonomy": education_case_taxonomy(),
        "panel_sections": [
            {
                "id": "education_overview",
                "label": "Resumen colegio",
                "route": "/educacion",
                "endpoint": "/api/v1/education/operations/summary",
                "secondary_endpoints": ["/api/v1/education/operations/heatmap"],
                "capability": "education.overview",
                "widgets": ["tenant_health", "open_cases", "attendance_alerts", "whatsapp_cases", "case_heatmap"],
            },
            {
                "id": "family_context",
                "label": "Familias y alumnos",
                "route": "/educacion/familias",
                "endpoint": "/api/v1/education/me/family-context",
                "secondary_endpoints": [],
                "capability": "education.family_context",
                "widgets": ["guardians", "students", "family_context"],
            },
            {
                "id": "school_cases",
                "label": "Casos escolares",
                "route": "/educacion/casos",
                "endpoint": "/api/v1/education/cases",
                "secondary_endpoints": ["/api/v1/education/cases?envelope=1"],
                "capability": "education.cases",
                "widgets": ["case_list", "case_detail", "assignment"],
            },
            {
                "id": "school_structure",
                "label": "Sedes y cursos",
                "route": "/educacion/estructura",
                "endpoint": "/api/v1/education/schools",
                "endpoints": ["/api/v1/education/schools", "/api/v1/education/campuses", "/api/v1/education/sections"],
                "secondary_endpoints": ["/api/v1/education/campuses", "/api/v1/education/sections"],
                "capability": "education.structure",
                "widgets": ["schools", "campuses", "sections"],
            },
            {
                "id": "whatsapp_school",
                "label": "WhatsApp colegio",
                "route": "/integraciones/whatsapp",
                "endpoint": "/api/v1/education/whatsapp/playbook",
                "secondary_endpoints": [],
                "capability": "education.whatsapp",
                "widgets": ["whatsapp_menu", "media_rules", "handoff_rules"],
            },
        ],
        "profile_fields": [
            {"id": "vertical", "label": "Vertical", "value": "educacion", "editable": False},
            {"id": "subvertical", "label": "Tipo de institución", "value": getattr(tenant, "subvertical", None) or "colegio"},
            {"id": "institution_type", "label": "Gestion", "value": education_institution_type(tenant)},
            {"id": "modules", "label": "Modulos activos", "value": education_module_ids(tenant)},
        ],
        "whatsapp_playbook": build_education_whatsapp_playbook(tenant),
    }


def build_education_whatsapp_menu_payload(
    tenant: Any = None,
    *,
    profile_name: str | None = None,
    reduced: bool = False,
    channel: str = "whatsapp",
) -> dict[str, Any]:
    playbook = build_education_whatsapp_playbook(tenant)
    tenant_name = getattr(tenant, "nombre", None) or "el colegio"
    name_part = f", {profile_name}" if profile_name else ""
    body = (
        f"Hola{name_part}. Soy el asistente de {tenant_name}. "
        "Puedo ayudarte con asistencia, comunicados, agenda, documentación o secretaría."
    )
    menu_items = playbook.get("quick_menu") or []
    if reduced:
        menu_items = menu_items[:5]
    options = [
        {
            "id": item.get("id"),
            "texto": item.get("label"),
            "action_id": item.get("intent"),
            "category_name": item.get("category"),
            "requires_verification": item.get("requires_verification", False),
        }
        for item in menu_items
    ]
    audio_options = [
        f"Opción {idx}: {option.get('texto')}."
        for idx, option in enumerate(options, start=1)
        if option.get("texto")
    ]
    audio_text = " ".join(
        [
            f"Hola. Soy el asistente de {tenant_name}.",
            "Puedo ayudarte con asistencia, comunicados, agenda, documentación, pagos o secretaría.",
            "Elegí una opción del menú o contame qué necesitás.",
            *audio_options,
            "También podés mandar audio, foto, archivo o ubicación cuando corresponda.",
        ]
    )
    try:
        menu_tts_speed = float(os.getenv("OPENAI_TTS_MENU_SPEED", "0.92"))
    except (TypeError, ValueError):
        menu_tts_speed = 0.92
    channel = str(channel or "whatsapp").strip().lower() or "whatsapp"
    return {
        "message_body": body,
        "message_type": "interactive_list" if len(options) > 3 else "interactive_buttons",
        "options_list": options,
        "fuente": "education_whatsapp_menu",
        "generar_audio": True,
        "menu_audio_enabled": True,
        "audio_text": audio_text,
        "tts_cache_text": audio_text,
        "tts_cache_namespace": build_menu_tts_cache_namespace(
            context={
                "tenant_slug": getattr(tenant, "slug", None),
                "tenant": getattr(tenant, "slug", None) or tenant_name,
            },
            tenant_name=tenant_name,
            menu_key="menu_colegio",
            channel=channel,
            reduced=reduced,
            version="v1",
        ),
        "tts_voice": "shimmer",
        "tts_model": os.getenv("OPENAI_TTS_MENU_MODEL", DEFAULT_OPENAI_TTS_MODEL),
        "tts_speed": menu_tts_speed,
        "menu_key": "menu_colegio",
        "menu_version": "v1",
        "channel": channel,
        "reduced": reduced,
        "audio_cache_policy": {
            "kind": "fixed_menu",
            "scope": "tenant",
            "cache": "tts_audio_cache",
            "inclusive": True,
        },
        "education_context": {
            "contract_version": EDUCATION_CASE_INTAKE_CONTRACT_VERSION,
            "vertical": "educacion",
            "institution_type": playbook.get("institution_type"),
            "media_intelligence": playbook.get("media_intelligence"),
        },
    }


def build_education_pending_case(intent: str, selected_option: dict[str, Any] | None = None) -> dict[str, Any]:
    item = education_menu_item_for_intent(intent) or selected_option or {}
    return {
        "contract_version": EDUCATION_CASE_INTAKE_CONTRACT_VERSION,
        "intent": intent,
        "category": item.get("category") or item.get("category_name") or "secretaria",
        "label": item.get("label") or item.get("texto") or "Consulta escolar",
        "requires_verification": bool(item.get("requires_verification")),
        "created_at": int(time.time()),
        "status": "awaiting_detail",
    }


def build_education_case_ack_payload(ticket: dict[str, Any] | None, *, intent: str | None = None) -> dict[str, Any]:
    ticket = ticket if isinstance(ticket, dict) else {}
    nro_ticket = ticket.get("nro_ticket") or ticket.get("id")
    body = "Listo, deje tu consulta escolar registrada para seguimiento."
    if nro_ticket:
        body = f"Listo, deje tu consulta escolar registrada con ticket #{nro_ticket}."
    return {
        "message_body": body,
        "message_type": "interactive_buttons",
        "options_list": [
            {"texto": "Ver estado", "action_id": "estado_ticket"},
            {"texto": "Menú del colegio", "action_id": "menu_principal"},
            {"texto": "Hablar con secretaría", "action_id": "derivar_humano"},
        ],
        "fuente": "education_whatsapp_case_created",
        "ticket_id": ticket.get("id"),
        "data": {
            "contract_version": EDUCATION_CASE_INTAKE_CONTRACT_VERSION,
            "intent": intent,
            "ticket": ticket,
        },
    }
