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
