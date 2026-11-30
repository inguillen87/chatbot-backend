"""One-click showcases: only on demo organizations, 100 simulated participants, apart from real data."""
from models import EncEncuesta, EncRespuesta
from services.survey_response_provenance import SURVEY_RESPONSE_ORIGIN_SYNTHETIC_DEMO
import config.feature_flags as feature_flags
import routes.encuestas_admin as encuestas_admin_routes
from tests.test_encuestas_admin_legacy_endpoint import _auth_headers, admin_user  # noqa: F401


def _enable(client, monkeypatch, tenant_ids):
    monkeypatch.setattr(feature_flags, "FEATURE_ENCUESTAS", True)
    monkeypatch.setattr(encuestas_admin_routes, "FEATURE_ENCUESTAS", True)
    monkeypatch.setitem(client.application.config, "ALLOW_SURVEY_DEMO_SEEDING", False)
    monkeypatch.setitem(client.application.config, "ENABLE_SURVEY_SYNTHETIC_SEEDING_V1", bool(tenant_ids))
    monkeypatch.setitem(client.application.config, "SURVEY_SYNTHETIC_SEED_TENANT_IDS", tenant_ids)
    monkeypatch.setitem(client.application.config, "SURVEY_SHOWCASE_OPEN_TENANT_IDS", tenant_ids)


def _tenant_id(client, headers):
    created = client.post("/admin/encuestas", headers=headers, json={"titulo": "Sonda", "preguntas": [
        {"orden": 1, "tipo": "opcion_unica", "texto": "¿?", "obligatoria": True,
         "opciones": [{"orden": 1, "texto": "Sí"}, {"orden": 2, "texto": "No"}]}]})
    assert created.status_code == 201, created.get_json()
    with client.application.app_context():
        return EncEncuesta.query.get(created.get_json()["id"]).tenant_id


def test_a_demo_organization_gets_a_vote_with_100_uneven_simulated_participants(client, monkeypatch, admin_user):  # noqa: F811
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    tenant_id = _tenant_id(client, headers)
    _enable(client, monkeypatch, str(tenant_id))

    listing = client.get("/admin/encuestas/demos", headers=headers).get_json()
    assert listing["available"] is True and [k["kind"] for k in listing["kinds"]] == ["encuesta", "votacion", "sondeo"]

    survey = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "encuesta"}).get_json()
    quality = client.get(f"/api/encuestas/{survey['survey_id']}/analytics/inference?data_mode=synthetic",
                         headers=headers).get_json()["quality"]
    assert quality["score"] >= 0.9, quality  # A demo must not look like a fraud case.

    made = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "votacion"})
    assert made.status_code == 201, made.get_json()
    body = made.get_json()
    assert body["responses"] == 100 and body["data_mode"] == "synthetic"
    with client.application.app_context():
        survey = EncEncuesta.query.get(body["survey_id"])
        assert survey.estado == "borrador" and survey.tenant_id == tenant_id
        rows = EncRespuesta.query.filter_by(encuesta_id=survey.id).all()
        assert len(rows) == 100 and {r.response_origin for r in rows} == {SURVEY_RESPONSE_ORIGIN_SYNTHETIC_DEMO}
        assert sum(1 for r in rows if r.lat is not None) > 50
        # Spread like real answers, not stacked on three dots: the heat map needs many distinct places.
        assert len({(round(r.lat, 3), round(r.lng, 3)) for r in rows if r.lat is not None}) > 40
        women = sum(1 for r in rows if (r.genero or "").startswith("f"))
        assert women > 45  # The skew the weighting panel then corrects.

    inference = client.get(f"/api/encuestas/{body['survey_id']}/analytics/inference?data_mode=synthetic",
                           headers=headers)
    assert inference.status_code == 200, inference.get_json()
    assert inference.get_json()["sample"]["responses"] == 100


def test_real_organizations_never_get_showcases(client, monkeypatch, admin_user):  # noqa: F811
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    assert client.get("/admin/encuestas/demos", headers=headers).get_json()["available"] is False
    refused = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "encuesta"})
    assert refused.status_code == 403
    assert refused.get_json()["reason_code"] == "survey_showcase_not_available"
    _enable(client, monkeypatch, "999999")
    assert client.post("/admin/encuestas/demos", headers=headers, json={"kind": "encuesta"}).status_code == 403


def test_a_demo_receives_live_votes_but_a_normal_draft_never_does(client, monkeypatch, admin_user):  # noqa: F811
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    tenant_id = _tenant_id(client, headers)
    _enable(client, monkeypatch, str(tenant_id))
    demo = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "votacion"}).get_json()
    pulsed = client.post(f"/admin/encuestas/demos/{demo['survey_id']}/pulso", headers=headers, json={"count": 4})
    assert pulsed.status_code == 201 and pulsed.get_json()["added"] == 4
    with client.application.app_context():
        assert EncRespuesta.query.filter_by(encuesta_id=demo["survey_id"]).count() == 104
    other = client.post("/admin/encuestas", headers=headers, json={"titulo": "Consulta real", "preguntas": [
        {"orden": 1, "tipo": "opcion_unica", "texto": "¿?", "obligatoria": True,
         "opciones": [{"orden": 1, "texto": "Sí"}, {"orden": 2, "texto": "No"}]}]}).get_json()
    refused = client.post(f"/admin/encuestas/demos/{other['id']}/pulso", headers=headers, json={"count": 3})
    assert refused.status_code == 409


def test_a_real_client_staff_never_gets_showcases_even_if_allowlisted(client, monkeypatch, admin_user):  # noqa: F811
    """Junín or TDF can host demos for the platform's superadmin; their own admins never see them."""
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    tenant_id = _tenant_id(client, headers)
    _enable(client, monkeypatch, str(tenant_id))
    monkeypatch.setitem(client.application.config, "SURVEY_SHOWCASE_OPEN_TENANT_IDS", "48")
    assert client.get("/admin/encuestas/demos", headers=headers).get_json()["available"] is False
    assert client.post("/admin/encuestas/demos", headers=headers, json={"kind": "sondeo"}).status_code == 403


def test_a_failed_showcase_leaves_no_empty_draft(client, monkeypatch, admin_user):  # noqa: F811
    from services import encuestas_service
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    tenant_id = _tenant_id(client, headers)
    _enable(client, monkeypatch, str(tenant_id))
    with client.application.app_context():
        before = EncEncuesta.query.count()

    def boom(*args, **kwargs):
        raise encuestas_service.EncuestaError("No se pudo sembrar", status_code=409, payload={"reason_code": "x"})

    monkeypatch.setattr(encuestas_service, "seed_encuesta_respuestas_demo", boom)
    assert client.post("/admin/encuestas/demos", headers=headers, json={"kind": "sondeo"}).status_code == 409
    with client.application.app_context():
        assert EncEncuesta.query.count() == before


def test_an_admin_stored_under_a_legacy_alias_can_seed():
    from services.encuestas_service import _demo_seed_actor_is_authorized
    from types import SimpleNamespace
    assert _demo_seed_actor_is_authorized(SimpleNamespace(rol="admin_municipio")) is True
    assert _demo_seed_actor_is_authorized(SimpleNamespace(rol="empleado")) is False


def test_two_waves_of_a_demo_vote_can_be_compared(client, monkeypatch, admin_user):  # noqa: F811
    headers = _auth_headers(client, admin_user)
    _enable(client, monkeypatch, "")
    tenant_id = _tenant_id(client, headers)
    _enable(client, monkeypatch, str(tenant_id))
    first = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "votacion"}).get_json()
    second = client.post("/admin/encuestas/demos", headers=headers, json={"kind": "votacion"}).get_json()
    waves = client.get(f"/api/encuestas/{second['survey_id']}/analytics/inference/waves?con={first['survey_id']}"
                       "&data_mode=synthetic", headers=headers)
    assert waves.status_code == 200, waves.get_json()
    body = waves.get_json()
    assert body["matched_questions"] == 1 and len(body["questions"][0]["options"]) == 3
    assert body["previous"]["id"] == first["survey_id"] and body["certified"] is False
    same = client.get(f"/api/encuestas/{first['survey_id']}/analytics/inference/waves?con={first['survey_id']}", headers=headers)
    assert same.status_code == 422
