"""The renewal and the waiting notices run with the cron credential alone; the purges keep their switch."""
import pytest
from flask import Flask

from routes import internal_cron

SECRET = "synthetic-cron-secret-of-more-than-32-bytes"


@pytest.fixture
def client(monkeypatch):
    app = Flask("cron-gate")
    app.config.update(CRON_SECRET=SECRET, VERCEL_MAINTENANCE_CRONS_ENABLED=False)
    monkeypatch.setattr(internal_cron, "cutover_writer_fence_enabled", lambda config: False)
    monkeypatch.setattr(internal_cron, "background_global_writer_authority_report", lambda *a: None)
    monkeypatch.setattr("services.organization_address_renewal.run_renewal", lambda *a, **k: [])
    monkeypatch.setattr("services.comunidades_envios.despachar_todo", lambda *a, **k: {"enviados": 0})
    app.register_blueprint(internal_cron.internal_cron_bp)
    return app.test_client()


@pytest.mark.parametrize("job", ["address-renewal", "community-notices"])
def test_runs_with_the_credential_only(client, job):
    path = "/api/internal/cron/" + job
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer otra"}).status_code == 401
    done = client.get(path, headers={"Authorization": "Bearer " + SECRET})
    assert (done.status_code, done.json["status"]) == (200, "completed")


def test_the_purges_still_need_their_switch(client):
    for job in ("survey-privacy-retention", "whatsapp-payload-retention"):
        assert client.get("/api/internal/cron/" + job, headers={"Authorization": "Bearer " + SECRET}).status_code == 503


def test_an_address_that_could_not_be_renewed_shows_as_a_failed_run(client, monkeypatch):
    monkeypatch.setattr("services.organization_address_renewal.run_renewal", lambda *a, **k: [
        {"host": "x.example.gob.ar", "kind": "custom", "state": "not_renewed", "reason": "txt_missing", "days_left": 5}])
    assert client.get("/api/internal/cron/address-renewal", headers={"Authorization": "Bearer " + SECRET}).status_code == 503
