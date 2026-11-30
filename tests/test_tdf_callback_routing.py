"""One Meta app, one callback URL: other numbers' messages reach the production pipeline."""
import json

import routes.meta_whatsapp_callback as production
from routes.tdf_meta_sandbox import _for_other_numbers
from services import tdf_meta_sandbox as pilot


def _batch(*phone_ids):
    return json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [
        {"field": "messages", "value": {"metadata": {"phone_number_id": pid}, "messages": []}}]} for pid in phone_ids]}).encode()


def test_only_batches_without_the_tdf_number_leave_the_pilot():
    assert _for_other_numbers(_batch("999000111")) is True
    assert _for_other_numbers(_batch(pilot.TEST_PHONE)) is False
    assert _for_other_numbers(_batch(pilot.TEST_PHONE, "999000111")) is False
    assert _for_other_numbers(json.dumps({"entry": [{"changes": [{"field": "account_update", "value": {}}]}]}).encode()) is False
    assert _for_other_numbers(b"not json") is False


def test_a_junin_message_on_the_shared_callback_goes_to_production(app, monkeypatch):
    calls = []
    monkeypatch.setattr(production, "process_signed_post",
                        lambda app_id, raw, signature, **kw: (calls.append((app_id, raw, signature)) or ("", 200)))
    response = app.test_client().post("/webhook/meta/tdf-sandbox", data=_batch("999000111"),
                                      content_type="application/json", headers={"X-Hub-Signature-256": "sha256=abc"})
    assert response.status_code == 200
    assert calls and calls[0][0] == pilot.TEST_APP and calls[0][2] == "sha256=abc"
