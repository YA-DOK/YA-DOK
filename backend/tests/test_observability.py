"""Sentry stays off without a DSN, and a report has only fields of a known shape."""
from __future__ import annotations

import logging

import pytest
import sentry_sdk

from app.core import observability
from app.core.observability import (
    _ROUTE,
    DATA_COLLECTION,
    REDACTED,
    CleanEvent,
    PrivacyTransport,
    init_sentry,
    scrub_event,
)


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
    assert captured["transport"] is PrivacyTransport
    assert captured["before_send"] is scrub_event
    assert captured["traces_sampler"]({"parent_sampled": True}) == 0.0
    assert captured["max_request_body_size"] == "never"
    assert captured["auto_session_tracking"] is captured["send_client_reports"] is captured["spotlight"] is False
    assert captured["before_send_log"]({}, {}) is None


def test_collection_is_off_at_the_source():
    assert DATA_COLLECTION["user_info"] is False and DATA_COLLECTION["http_bodies"] == []
    assert DATA_COLLECTION["gen_ai"] == {"inputs": False, "outputs": False}
    assert DATA_COLLECTION["database_query_data"] is DATA_COLLECTION["stack_frame_variables"] is False
    for part in (DATA_COLLECTION["cookies"], DATA_COLLECTION["url_query_params"],
                 DATA_COLLECTION["http_headers"]["request"]):
        assert part == {"mode": "off"}


HOSTILE = "Ahmed, 3 years, fever since 2 days"


def _strings(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def test_no_field_accepts_free_text():
    """Free text in EVERY field of a full event: none of it survives, wherever it was."""
    t = HOSTILE
    event = {
        **dict.fromkeys(("event_id", "timestamp", "level", "platform", "environment", "release", "dist", "logger",
                         "server_name", "transaction", "message", "culprit", t), t),
        "fingerprint": [t], "tags": {t: t}, "extra": {t: t}, "user": {"email": t}, "modules": {t: t},
        "breadcrumbs": {"values": [{"message": t}]}, "debug_meta": {"images": [{"code_file": t}]},
        "sdk": {"name": t, "version": t, "integrations": [t], "packages": [{"name": t}]},
        "transaction_info": {"source": "route"},
        "logentry": {"message": t, "formatted": t, "params": [t]},
        "request": {"method": t, "url": t, "query_string": t, "data": t, "cookies": {t: t}, "env": {"REMOTE_ADDR": t},
                    "headers": {"Content-Type": t, "Accept": t, "Content-Length": t, "Referer": t}},
        "contexts": {"trace": {"trace_id": t, "op": t, "data": {t: t}}, "runtime": {"name": t, "version": t, "build": t},
                     "os": {"name": t, "kernel_version": t}, t: {t: t}},
        "threads": {"values": [{"name": t, "stacktrace": {"frames": [{"function": t}]}}]},
        "exception": {"values": [{
            "type": t, "module": t, "value": t,
            "mechanism": {"type": t, "handled": t, "source": t, "data": {t: t}, "help_link": t},
            "stacktrace": {"frames": [{"filename": t, "abs_path": t, "function": t, "module": t, "vars": {t: t},
                                       "context_line": t, "pre_context": [t], "post_context": [t], "lineno": t,
                                       "in_app": t}]},
        }]},
    }
    # The one character class shared with versions ("Ahmed 3") must not let the sentence through.
    assert [s for s in _strings(scrub_event(event)) if "Ahmed" in s or "fever" in s] == []


def test_useful_fields_survive():
    import app.main  # noqa: F401 - only loaded modules are named in a stack trace

    out = scrub_event({
        "event_id": "a" * 32, "level": "error", "transaction": "/api/v1/cases/{case_code}",
        "transaction_info": {"source": "route"}, "request": {"method": "POST", "url": "https://x/api/v1/cases/A?c=1"},
        "exception": {"values": [{"type": "KeyError", "value": "'x'", "stacktrace": {"frames": [
            {"filename": "app/main.py", "abs_path": "/home/someone/app/main.py", "function": "f.<locals>.<lambda>",
             "module": "app.main", "lineno": 3, "context_line": "x[1]", "in_app": True},
            {"filename": "<string>", "function": "f", "module": "app.main", "lineno": 1, "context_line": HOSTILE}]}}]},
    })
    assert isinstance(out, CleanEvent)
    assert out["request"] == {"method": "POST", "url": "/api/v1/cases/{case_code}"}
    exception = out["exception"]["values"][0]
    assert exception["type"] == "KeyError" and exception["value"] == REDACTED
    assert exception["stacktrace"]["frames"] == [{
        "function": "f.<locals>.<lambda>", "in_app": True, "module": "app.main", "filename": "app/main.py", "lineno": 3,
        "context_line": "x[1]"}, {"function": "f"}]


def test_a_log_report_says_where_not_what():
    record = logging.LogRecord("app.voice", logging.ERROR, "/srv/app/voice.py", 12, f"turn failed: {HOSTILE}", (), None,
                               func="transcribe")
    out = scrub_event({"logentry": {"message": record.msg}, "logger": "app.voice"}, {"log_record": record})
    assert out["logentry"] == {"message": "logged by app.voice at voice.transcribe:12"}


@pytest.mark.parametrize("source", ["url", "component", "custom", "task", None])
def test_only_matched_route_templates_are_named(source):
    out = scrub_event({"transaction": "/reset/abc", "transaction_info": {"source": source}, "request": {"method": "GET"}})
    assert "transaction" not in out and out["request"] == {"method": "GET"}


def test_every_route_of_the_app_is_reportable():
    from app.main import app

    paths = list(app.openapi()["paths"])
    assert len(paths) > 30
    assert [p for p in paths if not _ROUTE.fullmatch(p)] == []


def test_public_codes_are_found_inside_exception_groups():
    class Timeout(Exception):
        public_code = "judge_timeout"

    group = ExceptionGroup("g", [ValueError("x"), ExceptionGroup("h", [Timeout("private")])])
    codes = observability._public_codes({"exc_info": (type(group), group, None)})
    assert list(codes.values()) == ["judge_timeout"]
