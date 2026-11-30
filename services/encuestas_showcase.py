"""One-click showcases: a ready survey, vote or poll with 100 synthetic participants.

Only for organizations on the synthetic-seeding allowlist (demo tenants). Every response is
marked ``synthetic_demo`` by the existing seeder, so it never mixes with real results, and the
instrument stays a draft: nothing is published, nobody is contacted.
"""
from __future__ import annotations

from typing import Any

from models import EncEncuesta, db
from services import encuestas_service as surveys
from services.encuestas_service import EncuestaError

SHOWCASE_COUNT = 100
GEO_PROFILE = "mendoza"  # Real map, fictional organization: the heat map has streets to paint.
# Real organizations get their own city on the map.
GEO_BY_SLUG = {"junin": "junin", "tierra-del-fuego": "tierra_del_fuego"}


def _geo_for(tenant_id: int) -> str:
    from models import TenantProfile

    tenant = db.session.get(TenantProfile, int(tenant_id))
    return GEO_BY_SLUG.get(str(getattr(tenant, "slug", "") or ""), GEO_PROFILE)

# Neutral, generic content: no real people, parties or brands.
SHOWCASES: dict[str, dict[str, Any]] = {
    "encuesta": {
        "label": "Encuesta de gestión",
        "summary": "Prioridades, satisfacción y servicios usados.",
        "survey": {
            "titulo": "Demo · Prioridades y gestión del municipio",
            "descripcion": "Encuesta de demostración con participantes simulados.",
            "tipo": "opinion",
            "preguntas": [
                {"orden": 1, "tipo": "opcion_unica", "obligatoria": True,
                 "texto": "¿Qué debería priorizar el municipio este año?",
                 "opciones": ["Iluminación", "Calles y veredas", "Plazas y espacios verdes", "Seguridad",
                              "Limpieza y residuos"]},
                {"orden": 2, "tipo": "opcion_unica", "obligatoria": True,
                 "texto": "¿Cómo calificás la gestión municipal?",
                 "opciones": ["Muy buena", "Buena", "Regular", "Mala", "Muy mala"]},
                {"orden": 3, "tipo": "multiple", "obligatoria": False,
                 "texto": "¿Qué servicios usaste en el último año?",
                 "opciones": ["Turnos de salud", "Reclamos", "Licencia de conducir", "Pago de tasas",
                              "Actividades culturales"]},
                {"orden": 4, "tipo": "abierta", "obligatoria": False,
                 "texto": "¿Qué propuesta harías para tu barrio?"},
            ],
        },
        "weights": {
            1: {"femenino": [30, 18, 22, 20, 10], "masculino": [14, 32, 12, 30, 12], "default": [22, 25, 17, 25, 11]},
            2: {"femenino": [12, 34, 30, 16, 8], "masculino": [8, 24, 32, 24, 12], "default": [10, 29, 31, 20, 10]},
        },
    },
    "votacion": {
        "label": "Votación de obra",
        "summary": "El barrio elige: plaza, pavimentación o ciclovía.",
        "survey": {
            "titulo": "Demo · ¿Qué obra querés para tu barrio?",
            "descripcion": "Votación de demostración con participantes simulados.",
            "tipo": "votacion",
            "es_votacion_envivo": True,
            "mostrar_resultados_envivo": True,
            "preguntas": [
                {"orden": 1, "tipo": "opcion_unica", "obligatoria": True,
                 "texto": "¿Qué obra querés para tu barrio?",
                 "opciones": ["Plaza nueva", "Pavimentación", "Ciclovía"]},
            ],
        },
        "weights": {1: {"femenino": [48, 34, 18], "masculino": [28, 52, 20], "default": [38, 43, 19]}},
    },
    "sondeo": {
        "label": "Sondeo de ordenanza",
        "summary": "Acuerdo con una ordenanza y cuánto le importa a la gente.",
        "survey": {
            "titulo": "Demo · Ordenanza de horario comercial extendido",
            "descripcion": "Sondeo de demostración con participantes simulados.",
            "tipo": "sondeo",
            "preguntas": [
                {"orden": 1, "tipo": "opcion_unica", "obligatoria": True,
                 "texto": "¿Estás de acuerdo con extender el horario comercial hasta las 22?",
                 "opciones": ["Sí", "No", "No sé"]},
                {"orden": 2, "tipo": "opcion_unica", "obligatoria": True,
                 "texto": "¿Qué tan importante es este tema para vos?",
                 "opciones": ["Muy importante", "Algo importante", "Poco importante", "Nada importante"]},
            ],
        },
        "weights": {
            1: {"femenino": [40, 44, 16], "masculino": [54, 34, 12], "default": [47, 39, 14]},
            2: {"default": [26, 38, 24, 12]},
        },
    },
}
# A sample with more women than the population (as many real online polls do), so the
# weighting has something visible to correct: femenino, masculino, no_binario, sin dato.
GENDER_WEIGHTS = (62, 33, 2, 3)


def available(tenant_id: int | None, user: Any = None) -> bool:
    """Demo organizations offer showcases to their admins; real ones (allowlisted too) only to the
    platform's superadmin, so a client's own staff never finds demo drafts appearing on their own."""
    if not tenant_id or not surveys._synthetic_seed_canary_enabled():
        return False
    allowlist = surveys._synthetic_seed_tenant_allowlist() or frozenset()
    if int(tenant_id) not in allowlist:
        return False
    from flask import current_app
    from utils.roles import is_authorized_superadmin_user

    open_ids = {int(x) for x in str(current_app.config.get("SURVEY_SHOWCASE_OPEN_TENANT_IDS", "48") or "").split(",")
                if x.strip().isdigit()}
    return int(tenant_id) in open_ids or bool(user is not None and is_authorized_superadmin_user(user))


def catalog(tenant_id: int | None, user: Any = None) -> dict[str, Any]:
    return {
        "available": available(tenant_id, user),
        "count": SHOWCASE_COUNT,
        "kinds": [{"kind": kind, "label": item["label"], "summary": item["summary"]}
                  for kind, item in SHOWCASES.items()],
    }


def _payload(kind: str) -> dict[str, Any]:
    survey = SHOWCASES[kind]["survey"]
    questions = []
    for question in survey["preguntas"]:
        item = {key: value for key, value in question.items() if key != "opciones"}
        if "opciones" in question:
            item["opciones"] = [{"orden": index, "texto": text}
                                for index, text in enumerate(question["opciones"], start=1)]
        questions.append(item)
    return {**{k: v for k, v in survey.items() if k != "preguntas"}, "preguntas": questions,
            "politica_unicidad": "libre", "anonimo_permitido": True, "tags": ["demo"]}


def _discard(survey_id: int) -> None:
    """Remove a showcase draft whose simulated participants could not be generated."""
    try:
        survey = db.session.get(EncEncuesta, int(survey_id))
        if survey is not None and survey.estado == "borrador":
            db.session.delete(survey)
            db.session.commit()
    except Exception:
        db.session.rollback()


def create(kind: str, user: Any, tenant_id: int) -> dict[str, Any]:
    """A fresh draft of the chosen showcase with its 100 simulated participants."""
    if kind not in SHOWCASES:
        raise EncuestaError("Elegí una demostración válida.", status_code=400,
                            payload={"reason_code": "survey_showcase_kind_invalid"})
    if not available(tenant_id, user):
        raise EncuestaError("Las demostraciones están disponibles solo en organizaciones de prueba.",
                            status_code=403, payload={"reason_code": "survey_showcase_not_available"})
    survey = surveys.create_encuesta(_payload(kind), user, content_origin="manual")
    survey_id = survey.id
    try:
        result = surveys.seed_encuesta_respuestas_demo(
            survey_id, user, cantidad=SHOWCASE_COUNT, geo_profile_key=_geo_for(tenant_id), scenario="realtime",
            option_weights=SHOWCASES[kind]["weights"], gender_weights=GENDER_WEIGHTS)
    except Exception as exc:
        # Never leave an empty «Demo ·» draft behind in the organization's list.
        db.session.rollback()
        _discard(survey_id)
        from flask import current_app
        current_app.logger.warning("[showcase] seeding failed for survey %s: %s", survey_id, getattr(exc, "payload", exc))
        raise
    survey = db.session.get(EncEncuesta, survey_id)
    return {"survey_id": survey.id, "kind": kind, "title": survey.titulo,
            "responses": int((result or {}).get("creadas") or 0),
            "data_mode": "synthetic"}


PULSE_MAX = 10


def pulse(survey_id: int, user: Any, tenant_id: int, count: int = 3) -> dict[str, Any]:
    """A few more simulated votes «right now», so a demo board moves live during a presentation."""
    if not available(tenant_id, user):
        raise EncuestaError("Las demostraciones están disponibles solo en organizaciones de prueba.",
                            status_code=403, payload={"reason_code": "survey_showcase_not_available"})
    survey = db.session.get(EncEncuesta, int(survey_id))
    if survey is None or int(survey.tenant_id) != int(tenant_id):
        raise EncuestaError("Encuesta no encontrada.", status_code=404)
    kind = next((k for k, item in SHOWCASES.items() if item["survey"]["titulo"] == survey.titulo), None)
    if kind is None:
        raise EncuestaError("Solo las demostraciones pueden recibir votos simulados en vivo.", status_code=409,
                            payload={"reason_code": "survey_showcase_pulse_not_demo"})
    count = max(1, min(int(count or 3), PULSE_MAX))
    result = surveys.seed_encuesta_respuestas_demo(
        survey.id, user, cantidad=count, geo_profile_key=_geo_for(tenant_id), scenario="live",
        option_weights=SHOWCASES[kind]["weights"], gender_weights=GENDER_WEIGHTS)
    return {"survey_id": survey.id, "added": int((result or {}).get("creadas") or 0)}
