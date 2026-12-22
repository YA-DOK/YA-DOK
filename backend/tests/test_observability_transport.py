"""Real Sentry SDK, real FastAPI app, real HTTP: what reaches the "Sentry server" is searched.

A local HTTP server plays Sentry, so the check covers everything on the wire: request
line and headers, envelope headers, item headers and payloads. Every probe puts a marker
into a place a leak could come from.
"""
from __future__ import annotations

import gzip
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import sentry_sdk
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine, text

from app.core import observability

MARK = "SECRET-MARKER-" + "7f3a"
SESSION_ID = "9d0b6c3e-1111-4c2b-8a77-" + "5e5e5e5e5e5e"
LEAKS = (MARK, SESSION_ID, "203.0.113.9", "example.com", "771a43a4192642f0b136d5159a501700")


class Wire:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []  # (request line + headers, decoded body)

    def everything(self) -> str:
        return "\n".join(head + "\n" + body for head, body in self.requests)

    def items(self) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        """(envelope headers, item header, payload) for every item received."""
        found = []
        for _, body in self.requests:
            lines = body.strip().split("\n")
            envelope = json.loads(lines[0])
            for header, payload in zip(lines[1::2], lines[2::2], strict=True):
                found.append((envelope, json.loads(header), json.loads(payload)))
        return found

    def events(self) -> list[dict[str, Any]]:
        return [payload for _, header, payload in self.items() if header["type"] == "event"]


@pytest.fixture
def wire():
    received = Wire()

    class Sentry(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            received.requests.append((f"{self.requestline}\n{self.headers}", body.decode("utf-8")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Sentry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    received.dsn = f"http://public@127.0.0.1:{server.server_port}/1"  # type: ignore[attr-defined]
    yield received
    server.shutdown()
    server.server_close()


@pytest.fixture
def sentry(wire, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(observability.settings, "sentry_dsn", wire.dsn)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    assert observability.init_sentry() is True
    yield wire
    sentry_sdk.get_client().close()
    sentry_sdk.init()


class PublicFailure(Exception):
    public_code = "judge_timeout"


class Reply(BaseModel):
    text: str
    turns: int


def _app() -> FastAPI:
    app = FastAPI()
    router = APIRouter(prefix="/simulation/sessions")
    engine = create_engine("sqlite://", hide_parameters=True)
    log = logging.getLogger("app.test")

    @app.middleware("http")
    async def early(request: Request, call_next):
        if request.headers.get("x-fail-early"):
            raise RuntimeError(f"before routing {request.url}")
        return await call_next(request)

    @router.get("/{session_id}/pydantic")
    def pydantic_error(session_id: str):
        Reply.model_validate({"text": MARK, "turns": f"not-a-number {MARK}"})

    @router.get("/{session_id}/response", response_model=Reply)
    def response_error(session_id: str):
        return {"text": MARK, "turns": MARK}

    @router.get("/{session_id}/database")
    def database_error(session_id: str):
        try:
            raise ValueError(f"value {MARK} rejected")
        except ValueError:
            with engine.connect() as conn:
                conn.execute(text("SELECT * FROM missing_table WHERE note = :n"), {"n": MARK})

    @router.get("/{session_id}/fstring")
    def fstring_error(session_id: str):
        error = RuntimeError(f"student wrote {MARK}")
        error.add_note(MARK)
        raise error

    @router.get("/{session_id}/dynamic")
    def dynamic_names(session_id: str):
        code = compile("def f():\n    raise type(NAME, (Exception,), {})()\nf()", f"/tmp/{MARK}.py", "exec")
        exec(code, {"NAME": f"Error {MARK}", "__name__": MARK})  # noqa: S102 - our own test code

    @router.get("/{session_id}/logged")
    def logged_error(session_id: str):
        log.error("turn failed for %s", MARK)
        log.error(f"already formatted {MARK}")
        log.error("with extra", extra={"answer": MARK})
        logging.getLogger(f"app {MARK}").error(MARK)
        return {"ok": True}

    @router.get("/{session_id}/sdk")
    def sdk_calls(session_id: str):
        scope = sentry_sdk.get_isolation_scope()
        scope.set_user({"id": MARK})
        scope.set_tag("answer", MARK)
        scope.set_transaction_name(f"/x/{MARK}", source="route")
        scope.fingerprint = [MARK]
        scope.add_attachment(bytes=MARK.encode(), filename=f"{MARK}.txt")
        sentry_sdk.capture_message(MARK)
        sentry_sdk.capture_event({"message": MARK, "type": "check_in", "check_in_id": MARK, "monitor_slug": MARK})
        with sentry_sdk.start_span(name=MARK):
            pass
        return {"ok": True}

    @router.get("/{session_id}/public")
    def public_error(session_id: str):
        raise PublicFailure(f"judge timed out on {MARK}")

    app.include_router(router, prefix="/api/v1")
    return app


HOSTILE_HEADERS = {
    "Referer": f"https://app.yadok/reset-password?code={MARK}",
    "X-Email": f"{MARK}@example.com",
    "Authorization": f"Bearer {MARK}",
    "Cookie": f"sb={MARK}",
    "X-Forwarded-For": "203.0.113.9",
    "User-Agent": f"probe {MARK}",
    "Accept": MARK,
    "Content-Type": f"application/{MARK}",
    # A continued trace: its baggage would otherwise be copied into the envelope headers.
    "sentry-trace": "771a43a4192642f0b136d5159a501700-1234567890abcdef-1",
    "baggage": f"sentry-trace_id=771a43a4192642f0b136d5159a501700,sentry-sampled=true,sentry-sample_rate=1,"
               f"sentry-user_id={MARK},sentry-transaction={MARK}",
}


def _get(probe: str, **headers: str) -> None:
    TestClient(_app(), raise_server_exceptions=False).get(
        f"/api/v1/simulation/sessions/{SESSION_ID}/{probe}?code={MARK}", headers={**HOSTILE_HEADERS, **headers})
    sentry_sdk.flush()


@pytest.mark.parametrize("probe", [
    "pydantic", "response", "database", "fstring", "dynamic", "logged", "sdk", "public", "early"])
def test_nothing_private_is_on_the_wire(sentry: Wire, probe: str) -> None:
    _get(probe, **({"x-fail-early": "1"} if probe == "early" else {}))
    assert sentry.events(), f"{probe}: expected an error event"
    everything = sentry.everything()
    for leak in LEAKS:
        assert leak not in everything, f"{probe}: {leak} reached Sentry:\n{everything[:3000]}"
    for envelope, header, payload in sentry.items():
        assert header["type"] == "event"
        assert set(envelope) <= {"event_id", "sent_at"}
        assert set(payload) <= observability._SENT_KEYS


def test_an_unknown_address_sends_nothing(sentry: Wire) -> None:
    TestClient(_app()).get(f"/{MARK}", headers=HOSTILE_HEADERS)
    sentry_sdk.flush()
    assert sentry.requests == []


def test_event_keeps_what_debugging_needs(sentry: Wire) -> None:
    _get("public")
    event = sentry.events()[0]
    exception = event["exception"]["values"][-1]
    assert exception["type"] == "PublicFailure" and exception["value"] == "judge_timeout"
    frame = exception["stacktrace"]["frames"][-1]
    assert frame["function"].endswith("public_error")
    assert frame["filename"].endswith("test_observability_transport.py")
    assert "raise PublicFailure" in frame["context_line"] and frame["lineno"] > 0
    template = "/api/v1/simulation/sessions/{session_id}/public"
    assert event["transaction"] == template
    assert event["request"] == {"method": "GET", "url": template}


def test_logged_errors_say_where(sentry: Wire) -> None:
    _get("logged")
    messages = [event["logentry"]["message"] for event in sentry.events()]
    assert len(messages) == 4
    assert all(" at test_observability_transport." in m and "logged_error" in m for m in messages)
    assert messages[0].startswith("logged by app.test ") and messages[3].startswith("logged by ? ")


def test_a_failing_scrubber_sends_nothing(sentry: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError(MARK)

    monkeypatch.setattr(observability, "_exception_values", broken)
    _get("fstring")
    assert sentry.requests == []
