"""Sentry stays off without a DSN and never ships bodies, identity or secrets."""
from __future__ import annotations

import sentry_sdk

from app.core import observability
from app.core.observability import DATA_COLLECTION, init_sentry, scrub_event


def test_disabled_without_dsn(monkeypatch):
    monkeypatch.setattr(observability.settings, "sentry_dsn", "")
    called = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: called.append(kw))
    assert init_sentry() is False
    assert called == []


def test_enabled_with_privacy_options(monkeypatch):
    monkeypatch.setattr(observability.settings, "sentry_dsn", "https://k@o1.ingest.sentry.io/1")
    monkeypatch.setattr(observability.settings, "sentry_environment", "")
    monkeypatch.setattr(observability.settings, "app_env", "staging")
    captured = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: captured.update(kw))
    assert init_sentry() is True
    assert captured["environment"] == "staging"
    assert captured["max_request_body_size"] == "never"
    assert captured["before_send"] is scrub_event
    dc = captured["data_collection"]
    assert dc["user_info"] is False and dc["http_bodies"] == []
    assert dc["gen_ai"] == {"inputs": False, "outputs": False}
    assert dc["database_query_data"] is False
    assert dc["cookies"] == {"mode": "off"}
    assert captured["traces_sampler"]({"parent_sampled": True}) == 0.0
    assert captured["auto_session_tracking"] is False
    assert captured["before_send_log"]({}, {}) is None


def test_scrub_removes_bodies_identity_and_auth_headers():
    event = {
        "user": {"id": "u1", "email": "s@example.com"},
        "request": {
            "data": {"content": "my child has a fever"},
            "cookies": {"sb": "x"},
            "env": {"REMOTE_ADDR": "1.2.3.4"},
            "headers": {
                "Authorization": "Bearer secret",
                "apikey": "k",
                "X-Forwarded-For": "1.2.3.4",
                "X-YADOK-Turn-ID": "t",
                "Content-Type": "application/json",
            },
        },
    }
    out = scrub_event(event)
    assert "user" not in out
    req = out["request"]
    assert "data" not in req and "cookies" not in req and "env" not in req
    assert req["headers"] == {"Content-Type": "application/json"}


def test_collection_never_includes_ai_content():
    assert DATA_COLLECTION["gen_ai"]["inputs"] is False
    assert DATA_COLLECTION["gen_ai"]["outputs"] is False


def test_scrub_strips_queries_logs_breadcrumbs_frame_vars_and_db_error_text():
    event = {
        "request": {"url": "https://api.yadok.app/auth/callback?code=abc", "query_string": "code=abc"},
        "breadcrumbs": {"values": [{"message": "student said: fever"}]},
        "extra": {"payload": "fever"},
        "logentry": {"message": "turn failed for %s", "params": ["fever"], "formatted": "turn failed for fever"},
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "module": "sqlalchemy.exc",
                    "value": "DETAIL: Key (user_id)=(1234) ... [parameters: ('fever',)]",
                    "stacktrace": {"frames": [{"function": "f", "vars": {"text": "fever"}}]},
                },
                {"type": "RuntimeError", "module": "builtins", "value": "judge timed out"},
            ]
        },
    }
    out = scrub_event(event)
    # No route template known for this event, so no URL at all (never the concrete one).
    assert "url" not in out["request"]
    assert "query_string" not in out["request"]
    assert "breadcrumbs" not in out and "extra" not in out
    assert out["logentry"] == {"message": "turn failed for %s"}
    db_error, own_error = out["exception"]["values"]
    assert db_error["value"] == "[redacted]"
    assert "vars" not in db_error["stacktrace"]["frames"][0]
    # Every message is redacted unless the exception class declares a public_code.
    assert own_error["value"] == "[redacted]"


def test_collection_turns_off_frame_variables_and_query_params():
    assert DATA_COLLECTION["stack_frame_variables"] is False
    assert DATA_COLLECTION["url_query_params"] == {"mode": "off"}


def test_span_scrub_keeps_route_only():
    span = {
        "name": "GET /auth/callback?code=abc",
        "attributes": {
            "url.full": "https://x/auth/callback?code=abc",
            "url.query": "code=abc",
            "user.id": "u1",
            "http.request.header.cookie": "sb=1",
            "http.route": "/auth/callback",
        },
    }
    out = observability.scrub_span(span)
    assert out["name"] == "/auth/callback"
    assert out["attributes"] == {"http.route": "/auth/callback"}


def test_real_sdk_payload_never_contains_chat_text(monkeypatch):
    """End to end through the real SDK: nothing sensitive reaches the transport."""
    import logging

    from sentry_sdk.transport import Transport
    from sqlalchemy.exc import IntegrityError

    sent: list[str] = []

    class Capture(Transport):
        def capture_envelope(self, envelope):
            for item in envelope.items:
                sent.append(item.get_bytes().decode("utf-8", "replace"))

    monkeypatch.setattr(observability.settings, "sentry_dsn", "https://k@o1.ingest.sentry.io/1")
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: real_init(transport=Capture(kw), **kw))
    assert init_sentry() is True
    try:
        # Built at runtime so the SDK's source-context lines cannot contain them.
        secret = "my child has a " + "fe" + "ver since yesterday"  # a frame local on purpose
        user_email = "student" + "@example.com"  # noqa: F841
        try:
            raise IntegrityError("INSERT ...", {"content": secret}, Exception(f"DETAIL: {secret}"))
        except IntegrityError:
            sentry_sdk.capture_exception()
        logging.getLogger("yadok.test").error("turn failed for %s", secret)
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()  # back to a disabled client
    payload = "\n".join(sent)
    assert sent, "expected the SDK to send events"
    assert "fever" not in payload
    assert "student@example.com" not in payload
