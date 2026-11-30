from services import meta_native_claims_setting as setting


def test_enable_sets_policy_and_minimum_fields_and_keeps_previous():
    before = {"campos_requeridos_reclamo": ["descripcion", "ubicacion", "nombre", "telefono", "email"], "x": 1}
    after = setting.apply(before, True)
    assert after["whatsapp_meta_native_claim"] == {"enabled": True, "domain_effects": "municipal_existing"}
    assert after["campos_requeridos_reclamo"] == ["categoria", "descripcion", "ubicacion", "telefono"]
    assert after["campos_requeridos_reclamo_antes_meta"] == before["campos_requeridos_reclamo"]
    assert setting.status(after)["enabled"] is True and before["x"] == after["x"]
    assert "whatsapp_meta_native_claim" not in before  # input untouched


def test_disable_restores_exactly_what_there_was():
    original = {"campos_requeridos_reclamo": ["descripcion", "nombre"]}
    restored = setting.apply(setting.apply(original, True), False)
    assert restored == original
    empty = setting.apply(setting.apply({}, True), False)
    assert empty == {}


def test_enabling_twice_does_not_lose_the_original_list():
    original = {"campos_requeridos_reclamo": ["nombre"]}
    twice = setting.apply(setting.apply(original, True), True)
    assert setting.apply(twice, False) == original


def test_the_claim_draft_accepts_the_enabled_configuration():
    from services.municipio_responder import _native_meta_claim_policy_enabled
    config = setting.apply({}, True)
    required = config["campos_requeridos_reclamo"]
    assert _native_meta_claim_policy_enabled(config)
    assert {"descripcion", "ubicacion", "telefono"}.issubset(required)
    assert all(field in {"categoria", "descripcion", "ubicacion", "telefono"} for field in required)
