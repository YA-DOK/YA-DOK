"""Error monitoring with Sentry, privacy-first, built on allowlists.

YA-DOK handles student conversations about (fictional) patients and, later,
de-identified hospital cases. None of that may leave the server through error
reports. So nothing is removed from an outgoing report: every report is REBUILT
from a short list of fields, each checked against the only shape it may have, and
anything else is never sent. No free text is sent at all.

What a report carries:

- the exception TYPE and a stack trace (file, function, line and the source code
  around it). Exception messages are always replaced, because any library may
  quote input values in them. An exception class may opt in to a fixed, public
  message with a class-level ``public_code`` ("judge_timeout");
- for ``logger.error``: WHERE it was logged (logger, function, line), never the
  text, which may already contain formatted values;
- the route TEMPLATE (``/api/v1/simulation/sessions/{session_id}``) and the HTTP
  method, never the concrete URL, query string, path values or any header;
- Python and OS versions, environment, release.

Two layers: ``scrub_event`` builds the report, and ``PrivacyTransport`` is the last
stop before the network. It sends only reports built by ``scrub_event``, in an
envelope whose headers it writes itself. Sessions, traces, logs, metrics,
attachments, client reports and whatever a future SDK adds stop there.

No performance tracing. Disabled unless SENTRY_DSN is set, so local runs, tests
and CI send nothing.
"""
from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterator, Mapping
from typing import Any

from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import HttpTransport

from app.core.config import settings

REDACTED = "[redacted]"

# Collect as little as possible in the first place; the rebuild below is the guarantee.
DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "http_bodies": [],
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "http_headers": {"request": {"mode": "off"}},
    "cookies": {"mode": "off"},
    "url_query_params": {"mode": "off"},
    "stack_frame_variables": False,
}

# The only shape each text field may have. None of them admits a sentence, an e-mail
# address, a UUID or non-ASCII text; a value of another shape is left out.
_NAME = re.compile(r"[A-Za-z_]\w{0,99}(\.[A-Za-z_]\w{0,99}){0,9}", re.ASCII)
_FUNCTION = re.compile(r"(<(module|lambda|listcomp|setcomp|dictcomp|genexpr)>|[A-Za-z_]\w{0,99})"
                       r"(\.(<(locals|lambda)>|[A-Za-z_]\w{0,99})){0,9}", re.ASCII)
_ROUTE = re.compile(r"(/([a-z0-9_.-]{1,40}|\{[a-z_]{1,40}(:[a-z]+)?\})){1,15}/?")
_PUBLIC_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_VERSION = re.compile(r"[\w.+@/ -]{1,100}", re.ASCII)
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_TIMESTAMP = re.compile(r"[0-9TZ:.+-]{10,40}")
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_LEVELS = frozenset({"fatal", "critical", "error", "warning", "info", "debug"})
_SENT_KEYS = frozenset({
    "event_id", "timestamp", "level", "platform", "environment", "release", "logger", "sdk",
    "exception", "logentry", "transaction", "transaction_info", "request", "contexts",
})


class CleanEvent(dict[str, Any]):
    """An event built by ``scrub_event``; the transport sends nothing else."""


def _shaped(value: Any, shape: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _put(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        target[key] = value


def _public_codes(hint: Mapping[str, Any] | None) -> dict[tuple[str, str], str]:
    """(module, class name) -> class-level ``public_code`` for every exception in the chain."""
    codes: dict[tuple[str, str], str] = {}
    exc_info = (hint or {}).get("exc_info")
    error = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) == 3 else None
    seen: set[int] = set()
    pending = [error]
    while pending:
        error = pending.pop()
        if not isinstance(error, BaseException) or id(error) in seen:
            continue
        seen.add(id(error))
        code = _shaped(vars(type(error)).get("public_code"), _PUBLIC_CODE)
        if code is not None:
            codes[(type(error).__module__, type(error).__name__)] = code
        pending += [error.__cause__, error.__context__]
        if isinstance(error, BaseExceptionGroup):
            pending += error.exceptions
    return codes


def _frame(frame: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {"function": _shaped(frame.get("function"), _FUNCTION) or "?"}
    if isinstance(frame.get("in_app"), bool):
        clean["in_app"] = frame["in_app"]
    # File, line and source only for a real loaded module read from its own file: that is our
    # code or a library's. Code made at run time (exec) could be named after anything.
    # Absolute paths (user names, server layout) are never sent.
    module, filename = frame.get("module"), frame.get("filename")
    if not isinstance(module, str) or module not in sys.modules or not isinstance(filename, str):
        return clean
    if re.sub(r"(/__init__)?\.py$", "", filename.replace("\\", "/")) != module.replace(".", "/"):
        return clean
    clean["module"], clean["filename"] = module, filename
    if isinstance(frame.get("lineno"), int):
        clean["lineno"] = frame["lineno"]
    for key in ("context_line", "pre_context", "post_context"):
        _put(clean, key, frame.get(key))
    return clean


def _exception_values(values: Any, codes: Mapping[tuple[str, str], str]) -> Iterator[dict[str, Any]]:
    for value in values or []:
        if not isinstance(value, Mapping):
            continue
        name = _shaped(value.get("type"), _NAME) or "Exception"
        module = _shaped(value.get("module"), _NAME)
        clean: dict[str, Any] = {"type": name, "value": codes.get((module or "", name), REDACTED)}
        _put(clean, "module", module)
        stacktrace = value.get("stacktrace")
        if isinstance(stacktrace, Mapping):
            clean["stacktrace"] = {"frames": [
                _frame(frame) for frame in stacktrace.get("frames") or [] if isinstance(frame, Mapping)
            ]}
        mechanism = value.get("mechanism")
        if isinstance(mechanism, Mapping):
            clean["mechanism"] = {"type": _shaped(mechanism.get("type"), _NAME) or "generic"}
            clean["mechanism"].update({
                key: mechanism[key] for key in ("handled", "exception_id", "parent_id", "is_exception_group")
                if isinstance(mechanism.get(key), int)  # bool is an int
            })
        yield clean


def _logged_at(hint: Mapping[str, Any] | None) -> str | None:
    """Where ``logger.error`` was called: enough to find and group it, no text."""
    record = (hint or {}).get("log_record")
    if not isinstance(record, logging.LogRecord):
        return None
    logger = _shaped(record.name, _NAME) or "?"
    module = _shaped(record.module, _NAME) or "?"
    function = _shaped(record.funcName, _FUNCTION) or "?"
    return f"logged by {logger} at {module}.{function}:{int(record.lineno)}"


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> CleanEvent:
    """Build the report from the allowlist. If this fails, the SDK sends nothing."""
    clean = CleanEvent(platform="python")
    _put(clean, "event_id", _shaped(event.get("event_id"), _EVENT_ID))
    _put(clean, "timestamp", _shaped(event.get("timestamp"), _TIMESTAMP))
    if event.get("level") in _LEVELS:
        clean["level"] = event["level"]
    # Ours: set at start-up, not by a request.
    _put(clean, "environment", _shaped(event.get("environment"), _VERSION))
    _put(clean, "release", _shaped(event.get("release"), _VERSION))
    _put(clean, "logger", _shaped(event.get("logger"), _NAME))
    sdk = event.get("sdk")
    if isinstance(sdk, Mapping):
        clean["sdk"] = {"name": _shaped(sdk.get("name"), _NAME) or "sentry.python",
                        "version": _shaped(sdk.get("version"), _VERSION) or "0"}

    exception = event.get("exception")
    if isinstance(exception, Mapping):
        clean["exception"] = {"values": list(_exception_values(exception.get("values"), _public_codes(hint)))}
    if "logentry" in event or "message" in event:
        clean["logentry"] = {"message": _logged_at(hint) or REDACTED}

    # "route" is the only source the framework integration uses for a matched template.
    info = event.get("transaction_info")
    route = None
    if isinstance(info, Mapping) and info.get("source") == "route":
        route = _shaped(event.get("transaction"), _ROUTE)
    if route is not None:
        clean["transaction"] = route
        clean["transaction_info"] = {"source": "route"}
    request = event.get("request")
    if isinstance(request, Mapping):
        safe_request: dict[str, Any] = {}
        if request.get("method") in _METHODS:
            safe_request["method"] = request["method"]
        _put(safe_request, "url", route)
        clean["request"] = safe_request

    contexts = event.get("contexts")
    if isinstance(contexts, Mapping):
        clean["contexts"] = {
            name: {key: context[key] for key in ("name", "version") if _shaped(context.get(key), _VERSION)}
            for name in ("runtime", "os") if isinstance(context := contexts.get(name), Mapping)
        }
    return clean


class PrivacyTransport(HttpTransport):
    """The last stop: only clean error reports, in an envelope with our own headers.

    The SDK's envelope headers can repeat an incoming ``baggage`` header, and envelopes
    also carry sessions, spans, logs, attachments and check-ins.
    """

    def capture_envelope(self, envelope: Envelope) -> None:
        for item in envelope.items:
            event = item.payload.json
            if item.type != "event" or not isinstance(event, CleanEvent):
                continue
            headers = {key: envelope.headers[key] for key in ("sent_at",) if key in envelope.headers}
            _put(headers, "event_id", event.get("event_id"))
            safe = Envelope(headers=headers)
            safe.add_event({key: event[key] for key in _SENT_KEYS if key in event})  # type: ignore[arg-type]
            super().capture_envelope(safe)


def _drop(*_args: Any) -> None:
    return None


def init_sentry() -> bool:
    """Start Sentry when a DSN is configured. Returns whether it is enabled."""
    dsn = settings.sentry_dsn.strip()
    if not dsn:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.sentry_environment.strip() or settings.app_env,
        transport=PrivacyTransport,
        before_send=scrub_event,
        # Never traced, whatever an incoming "sampled" header says; and our trace ids are
        # not sent to third-party APIs (OpenRouter, ElevenLabs, Supabase).
        traces_sampler=lambda _context: 0.0,
        trace_propagation_targets=[],
        auto_session_tracking=False,
        send_client_reports=False,
        spotlight=False,
        max_request_body_size="never",
        data_collection=DATA_COLLECTION,
        before_breadcrumb=_drop,
        before_send_log=_drop,
        before_send_metric=_drop,
        integrations=[
            # Errors logged with logger.error still become events; INFO logs never become breadcrumbs.
            LoggingIntegration(level=None, event_level=logging.ERROR),
        ],
    )
    return True
