from flask import Flask

from routes import meta_whatsapp_callback as callback


def _app(**config):
    app = Flask(__name__)
    app.config.update(TESTING=True, **config)
    return app


def test_inline_drain_runs_the_durable_worker_once(monkeypatch):
    calls = []
    import services.whatsapp_inbound_worker as worker
    monkeypatch.setattr(worker, "run_whatsapp_durable_worker",
                        lambda app, **kw: calls.append(kw) or {"mode": "queue"})
    with _app(META_WHATSAPP_INLINE_DRAIN_IN_TESTS=True).app_context():
        callback._drain_now()
    assert calls and all(call["once"] is True and call["inbound_limit"] == 5 for call in calls)


def test_inline_drain_can_be_switched_off(monkeypatch):
    import services.whatsapp_inbound_worker as worker
    monkeypatch.setattr(worker, "run_whatsapp_durable_worker",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    with _app(META_WHATSAPP_INLINE_DRAIN_IN_TESTS=True, META_WHATSAPP_INLINE_DRAIN_DISABLED=True).app_context():
        callback._drain_now()


def test_inline_drain_failure_never_escapes(monkeypatch):
    import services.whatsapp_inbound_worker as worker
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(worker, "run_whatsapp_durable_worker", boom)
    with _app(META_WHATSAPP_INLINE_DRAIN_IN_TESTS=True).app_context():
        callback._drain_now()


def test_canary_drain_runs_inbound_then_effects_then_outbound(monkeypatch):
    import services.domain_effect_worker as effects
    import services.whatsapp_inbound_worker as worker
    from services.canary_drain import drain_canary_queues
    order = []
    monkeypatch.setattr(worker, "run_whatsapp_durable_worker",
                        lambda app, **kw: order.append("whatsapp") or {"mode": "queue", "inbound_processed": 1})
    monkeypatch.setattr(effects, "run_domain_effect_worker",
                        lambda app, **kw: order.append("effects") or {"processed": 2})
    report = drain_canary_queues(object(), seconds=10)
    assert order == ["whatsapp", "effects", "whatsapp"]
    assert report["errors"] == [] and report["whatsapp"]["inbound_processed"] == 1


def test_canary_drain_keeps_going_when_one_worker_fails(monkeypatch):
    import services.domain_effect_worker as effects
    import services.whatsapp_inbound_worker as worker
    from services.canary_drain import drain_canary_queues
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(worker, "run_whatsapp_durable_worker", lambda app, **kw: {"mode": "queue"})
    monkeypatch.setattr(effects, "run_domain_effect_worker", boom)
    report = drain_canary_queues(object(), seconds=10)
    assert report["errors"] == ["effects:RuntimeError"] and report["whatsapp_after_effects"] is not None
