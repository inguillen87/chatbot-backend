"""Per-organization switch: register municipal claims from WhatsApp (Meta).

Turning it on writes the exact policy the native claim draft requires and the
minimum fields it accepts (category, description, location, phone — the phone
is the WhatsApp number). The previous required-fields list is kept so turning
it off restores it exactly.
"""
from __future__ import annotations

from copy import deepcopy

POLICY_KEY = "whatsapp_meta_native_claim"
FIELDS_KEY = "campos_requeridos_reclamo"
PREVIOUS_KEY = "campos_requeridos_reclamo_antes_meta"
POLICY = {"enabled": True, "domain_effects": "municipal_existing"}
FIELDS = ["categoria", "descripcion", "ubicacion", "telefono"]


def status(config) -> dict:
    config = config if isinstance(config, dict) else {}
    enabled = config.get(POLICY_KEY) == POLICY and config.get(FIELDS_KEY) == FIELDS
    return {"enabled": enabled, "required_fields": list(config.get(FIELDS_KEY) or []),
            "previous_required_fields": config.get(PREVIOUS_KEY)}


def apply(config, enabled: bool) -> dict:
    """A new configuration dict with the switch applied (the input is not mutated)."""
    result = deepcopy(config) if isinstance(config, dict) else {}
    if enabled:
        if result.get(FIELDS_KEY) != FIELDS and PREVIOUS_KEY not in result:
            result[PREVIOUS_KEY] = deepcopy(result.get(FIELDS_KEY))
        result[POLICY_KEY] = dict(POLICY)
        result[FIELDS_KEY] = list(FIELDS)
    else:
        result.pop(POLICY_KEY, None)
        if PREVIOUS_KEY in result:
            previous = result.pop(PREVIOUS_KEY)
            if previous is None:
                result.pop(FIELDS_KEY, None)
            else:
                result[FIELDS_KEY] = previous
    return result
