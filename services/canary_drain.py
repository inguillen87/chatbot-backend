"""Bounded drain of the explicitly allow-listed (canary) durable queues.

The global outbox cron stays off. This only runs the two workers whose scope is
already restricted to explicit tenant allowlists:
- WhatsApp durable worker: META_WHATSAPP_QUEUE_TENANT_IDS (+ Twilio queue tenants,
  empty while Twilio stays in legacy mode).
- Domain-effect worker: DOMAIN_EFFECT_OUTBOX_TENANT_IDS.
Order: answer inbound turns, run the effects they created, then send what those
effects queued. Every step is best effort and bounded by one deadline.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


def drain_canary_queues(app, *, seconds: float, inbound_limit: int = 5,
                        outbound_limit: int = 10, effect_limit: int = 10) -> dict:
    from services.domain_effect_worker import run_domain_effect_worker
    from services.whatsapp_inbound_worker import run_whatsapp_durable_worker

    deadline = time.monotonic() + seconds
    report = {"whatsapp": None, "effects": None, "whatsapp_after_effects": None, "errors": []}

    def step(name, runner):
        if time.monotonic() >= deadline - 1:
            return
        try:
            result = runner()
            report[name] = {key: result.get(key) for key in (
                "mode", "status", "inbound_processed", "outbound_processed", "processed",
                "cycle_failures", "reason_code") if key in result}
        except Exception as exc:  # never escape into the caller
            report["errors"].append(f"{name}:{type(exc).__name__}")

    step("whatsapp", lambda: run_whatsapp_durable_worker(
        app, once=True, standby_when_legacy=True, inbound_limit=inbound_limit,
        outbound_limit=outbound_limit, deadline_monotonic=deadline))
    step("effects", lambda: run_domain_effect_worker(
        app, once=True, batch_limit=effect_limit, deadline_monotonic=deadline))
    step("whatsapp_after_effects", lambda: run_whatsapp_durable_worker(
        app, once=True, standby_when_legacy=True, inbound_limit=inbound_limit,
        outbound_limit=outbound_limit, deadline_monotonic=deadline))
    return report
