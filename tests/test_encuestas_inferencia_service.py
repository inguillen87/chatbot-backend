"""Inference over a real survey: weighting by sex, quality flags, sheet tied to the declared design."""
from __future__ import annotations

from app import db
from models import EncEncuesta, EncOpcion, EncPregunta, EncRespuesta, EncRespuestaDetalle
from services import encuestas_analytics_service as analytics
from services.encuestas_service import EncuestaError
from tests.test_integration_fixes import _create_admin_tenant, app, client  # noqa: F401

import pytest


def _survey(tenant):
    survey = EncEncuesta(tenant_id=tenant.id, slug=f"prioridades-{tenant.id}", titulo="Prioridades del barrio",
                         estado="publicada")
    db.session.add(survey); db.session.flush()
    question = EncPregunta(encuesta_id=survey.id, orden=1, tipo="opcion_unica", texto="¿Qué priorizar?")
    db.session.add(question); db.session.flush()
    luces = EncOpcion(pregunta_id=question.id, orden=1, texto="Luminarias")
    calles = EncOpcion(pregunta_id=question.id, orden=2, texto="Calles")
    db.session.add_all([luces, calles]); db.session.flush()
    # 70 women (mostly Luminarias) and 30 men (mostly Calles).
    for index in range(100):
        woman = index < 70
        choice = luces if (woman and index < 56) or (not woman and index >= 94) else calles
        row = EncRespuesta(encuesta_id=survey.id, tenant_id=tenant.id, response_origin="real", canal="whatsapp",
                           genero="Mujer" if woman else "Varón")
        db.session.add(row); db.session.flush()
        db.session.add(EncRespuestaDetalle(respuesta_id=row.id, pregunta_id=question.id, opcion_id=choice.id))
    db.session.commit()
    return survey, luces


def test_weighting_moves_the_result_and_the_sheet_follows_the_declared_design(client):  # noqa: F811
    _, tenant, _ = _create_admin_tenant(plan="full")
    survey, luces = _survey(tenant)
    raw = analytics.get_inference(survey.id)
    first = raw["results"][0]["options"][0]
    assert first["label"] == "Luminarias" and first["share"] == 0.62  # 56 + 6 of 100
    assert raw["design"] == "unknown" and raw["inference_authorized"] is False and first["low"] is None
    assert raw["technical_sheet"]["margin_of_error"] is None

    analytics.save_inference_config(survey.id, {"universe": 40000, "universe_label": "Mayores de 16",
                                                "variables": [{"field": "genero",
                                                               "targets": {"Mujer": 52, "Varón": 48}}]})
    weighted = analytics.get_inference(survey.id)
    share = weighted["results"][0]["options"][0]["share"]
    # 0.52 × 56/70 + 0.48 × 6/30 = 0.416 + 0.096 = 0.512
    assert share == 0.512 and weighted["weighting"]["applied"] is True
    assert weighted["results"][0]["options"][0]["raw_share"] == 0.62  # What people said, before correcting.
    lines = {line["label"]: line["value"] for line in weighted["technical_sheet"]["lines"]}
    assert lines["Ponderación"] == "Por sexo" and lines["Universo"] == "Mayores de 16"

    with pytest.raises(EncuestaError):
        analytics.save_inference_config(survey.id, {"variables": [{"field": "dni", "targets": {"a": 1, "b": 1}}]})


def test_a_declared_probability_design_brings_margins(client, monkeypatch):  # noqa: F811
    _, tenant, _ = _create_admin_tenant(plan="full")
    survey, _ = _survey(tenant)
    monkeypatch.setattr(analytics, "_declared_design", lambda encuesta: "probability")
    data = analytics.get_inference(survey.id)
    option = data["results"][0]["options"][0]
    assert data["inference_authorized"] is True and option["low"] < option["share"] < option["high"]
    assert data["technical_sheet"]["margin_of_error"] == 0.098  # ±9.8 % with 100 cases
