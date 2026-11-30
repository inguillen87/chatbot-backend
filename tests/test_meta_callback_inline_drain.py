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
    assert len(calls) == 1 and calls[0]["once"] is True and calls[0]["inbound_limit"] == 5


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
