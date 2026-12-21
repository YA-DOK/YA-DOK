"""Real Sentry SDK, real FastAPI app, in-memory transport: nothing private may reach the wire.

Every probe puts a unique marker into the place a leak could come from (exception
messages of Pydantic/FastAPI/SQLAlchemy and chained causes, our own f-strings, log
arguments, Referer/custom headers, concrete URL paths, query strings, incoming
sampled traces) and then searches every byte the SDK tried to send.
"""
from __future__ import annotations

import logging
from typing import Any

import pytest
import sentry_sdk
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sqlalchemy import create_engine, text

from app.core import observability

MARK = "SECRET-MARKER-7f3a"
SESSION_ID = "9d0b6c3e-1111-4c2b-8a77-5e5e5e5e5e5e"


class CapturingTransport(Transport):
    def __init__(self, options: dict[str, Any] | None = None) -> None:
        super().__init__(options)
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    def flush(self, timeout: float, callback: Any = None) -> None:
        return None

    def wire(self) -> str:
        chunks = []
        for envelope in self.envelopes:
            for item in envelope.items:
                chunks.append(item.get_bytes().decode("utf-8", "replace"))
        return "\n".join(chunks)

    def events(self) -> list[dict[str, Any]]:
        return [item.payload.json for envelope in self.envelopes for item in envelope.items
                if item.type == "event" and item.payload.json]


class PublicFailure(Exception):
    public_code = "judge_timeout"


class Reply(BaseModel):
    text: str
    turns: int


def _app() -> FastAPI:
    app = FastAPI()
    engine = create_engine("sqlite://", hide_parameters=True)

    @app.get("/api/v1/simulation/sessions/{session_id}/pydantic")
    def pydantic_error(session_id: str):
        Reply.model_validate({"text": MARK, "turns": f"not-a-number {MARK}"})

    @app.get("/api/v1/simulation/sessions/{session_id}/response", response_model=Reply)
    def response_error(session_id: str):
        return {"text": MARK, "turns": MARK}

    @app.get("/api/v1/simulation/sessions/{session_id}/database")
    def database_error(session_id: str):
        try:
            raise ValueError(f"value {MARK} rejected")
        except ValueError:
            with engine.connect() as conn:
                conn.execute(text("SELECT * FROM missing_table WHERE note = :n"), {"n": MARK})

    @app.get("/api/v1/simulation/sessions/{session_id}/fstring")
    def fstring_error(session_id: str):
        raise RuntimeError(f"student wrote {MARK}")

    @app.get("/api/v1/simulation/sessions/{session_id}/logged")
    def logged_error(session_id: str):
        logging.getLogger("app.test").error("turn failed for %s", MARK)
        return {"ok": True}

    @app.get("/api/v1/simulation/sessions/{session_id}/public")
    def public_error(session_id: str):
        raise PublicFailure(f"judge timed out on {MARK}")

    return app


@pytest.fixture
def sentry(monkeypatch: pytest.MonkeyPatch):
    def start(rate: float = 0.0) -> CapturingTransport:
        transport = CapturingTransport()
        real_init = sentry_sdk.init
        monkeypatch.setattr(observability.settings, "sentry_dsn", "https://public@o1.ingest.sentry.io/1")
        monkeypatch.setattr(observability.settings, "sentry_traces_sample_rate", rate)
        monkeypatch.setattr(sentry_sdk, "init", lambda **kw: real_init(transport=transport, **kw))
        assert observability.init_sentry() is True
        monkeypatch.setattr(sentry_sdk, "init", real_init)
        return transport

    yield start
    sentry_sdk.get_client().close()
    sentry_sdk.init()


HOSTILE_HEADERS = {
    "Referer": f"https://app.yadok/reset-password?code={MARK}",
    "X-Email": f"{MARK}@example.com",
    "Authorization": f"Bearer {MARK}",
    "Cookie": f"sb={MARK}",
    "X-Forwarded-For": "203.0.113.9",
    "User-Agent": f"probe {MARK}",
    "baggage": f"sentry-user_id={MARK}",
    "Content-Type": "application/json",
}


@pytest.mark.parametrize("probe", ["pydantic", "response", "database", "fstring", "logged", "public"])
def test_no_marker_reaches_the_transport(sentry, probe: str) -> None:
    transport = sentry()
    client = TestClient(_app(), raise_server_exceptions=False)
    client.get(f"/api/v1/simulation/sessions/{SESSION_ID}/{probe}?code={MARK}", headers=HOSTILE_HEADERS)
    sentry_sdk.flush()
    wire = transport.wire()
    assert transport.events(), f"{probe}: expected an error event"
    for leak in (MARK, SESSION_ID, "203.0.113.9", "example.com"):
        assert leak not in wire, f"{probe}: {leak} reached Sentry:\n{wire[:2000]}"


def test_event_keeps_what_debugging_needs(sentry) -> None:
    transport = sentry()
    client = TestClient(_app(), raise_server_exceptions=False)
    client.get(f"/api/v1/simulation/sessions/{SESSION_ID}/public", headers=HOSTILE_HEADERS)
    sentry_sdk.flush()
    event = transport.events()[0]
    exception = event["exception"]["values"][-1]
    assert exception["type"] == "PublicFailure"
    assert exception["value"] == "judge_timeout"
    assert any(frame.get("function") == "public_error" for frame in exception["stacktrace"]["frames"])
    assert event["transaction"] == "/api/v1/simulation/sessions/{session_id}/public"
    assert event["request"]["url"] == event["transaction"]
    assert event["request"]["method"] == "GET"
    assert set(event["request"]["headers"]) <= {"content-type", "accept", "content-length"}
    assert "content-type" in event["request"]["headers"]
    assert "user" not in event and "breadcrumbs" not in event and "extra" not in event


def test_logged_error_keeps_the_template_only(sentry) -> None:
    transport = sentry()
    TestClient(_app()).get(f"/api/v1/simulation/sessions/{SESSION_ID}/logged")
    sentry_sdk.flush()
    event = transport.events()[0]
    assert event["logentry"] == {"message": "turn failed for %s"}


def test_incoming_sampled_trace_does_not_switch_tracing_on(sentry) -> None:
    transport = sentry(rate=0.0)
    trace = "771a43a4192642f0b136d5159a501700-1234567890abcdef-1"
    TestClient(_app(), raise_server_exceptions=False).get(
        f"/api/v1/simulation/sessions/{SESSION_ID}/logged?code={MARK}",
        headers={"sentry-trace": trace, "baggage": "sentry-sampled=true,sentry-sample_rate=1"},
    )
    sentry_sdk.flush()
    types = {item.type for envelope in transport.envelopes for item in envelope.items}
    assert types <= {"event"}, f"tracing data sent with tracing off: {types}"
    assert MARK not in transport.wire()


def test_spans_carry_route_templates_only_when_tracing_is_on(sentry) -> None:
    transport = sentry(rate=1.0)
    TestClient(_app(), raise_server_exceptions=False).get(
        f"/api/v1/simulation/sessions/{SESSION_ID}/logged?code={MARK}", headers=HOSTILE_HEADERS,
    )
    sentry_sdk.flush()
    sentry_sdk.get_client().flush()
    wire = transport.wire()
    for leak in (MARK, SESSION_ID, "203.0.113.9"):
        assert leak not in wire, f"span leaked {leak}:\n{wire[:2000]}"
