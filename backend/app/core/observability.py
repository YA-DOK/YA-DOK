"""Error monitoring with Sentry, privacy-first, built on allowlists.

YA-DOK handles student conversations about (fictional) patients and, later,
de-identified hospital cases. None of that may leave the server through error
reports. So nothing is removed from an outgoing report: every report is REBUILT
from a short list of fields known to be safe, and anything not on the list is
never sent. That holds for fields future SDK versions add, too.

What a report can carry:

- the exception TYPE and a sanitised stack trace (file, function, line, code);
  exception messages are always replaced, because any library may quote input
  values in them (Pydantic, FastAPI, database drivers, our own f-strings). An
  exception class may opt in to a fixed, public message with a class-level
  ``public_code`` string;
- the route TEMPLATE (``/api/v1/simulation/sessions/{session_id}``), never the
  concrete URL, query string or path values;
- the HTTP method and three harmless request headers;
- the log message TEMPLATE (ruff rule G forbids formatting values into it);
- runtime/OS versions, environment, release, trace ids.

Never: bodies, cookies, auth or forwarding headers, Referer, user identity, IP
addresses, local variables, breadcrumbs, log arguments, LLM content, SQL
parameters, span data outside the allowlist.

Performance tracing is off unless SENTRY_TRACES_SAMPLE_RATE > 0, and our own
sampler decides even when a caller sends a "sampled" trace header.

Disabled unless SENTRY_DSN is set, so local runs, tests and CI send nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from typing import Any

from app.core.config import settings

REDACTED = "[redacted]"

SAFE_REQUEST_HEADERS = frozenset({"content-type", "content-length", "accept"})

# Collect as little as possible in the first place; the rebuild below is the guarantee.
DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "http_bodies": [],
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "http_headers": {"request": {"mode": "allowlist", "terms": sorted(SAFE_REQUEST_HEADERS)}},
    "cookies": {"mode": "off"},
    "url_query_params": {"mode": "off"},
    "stack_frame_variables": False,
}

_EVENT_KEYS = frozenset({
    "event_id", "timestamp", "level", "logger", "platform", "environment", "release", "dist",
    "server_name", "sdk", "fingerprint",
})
_FRAME_KEYS = frozenset({
    "filename", "abs_path", "function", "module", "lineno", "colno", "in_app",
    "context_line", "pre_context", "post_context",
})
_MECHANISM_KEYS = frozenset({"type", "handled", "synthetic", "exception_id", "parent_id", "is_exception_group", "source"})
_CONTEXT_KEYS: Mapping[str, frozenset[str]] = {
    "runtime": frozenset({"name", "version", "build"}),
    "os": frozenset({"name", "version", "build", "kernel_version"}),
    "trace": frozenset({"trace_id", "span_id", "parent_span_id", "op", "status", "origin"}),
}
# Transaction names that are templates written in our code, never a concrete URL.
_SAFE_NAME_SOURCES = frozenset({"route", "component", "task", "custom"})


def _public_codes(hint: Mapping[str, Any] | None) -> dict[tuple[str, str], str]:
    """(module, class name) -> class-level ``public_code`` for every exception in the chain."""
    codes: dict[tuple[str, str], str] = {}
    exc_info = (hint or {}).get("exc_info")
    error = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) == 3 else None
    seen: set[int] = set()
    while isinstance(error, BaseException) and id(error) not in seen:
        seen.add(id(error))
        code = vars(type(error)).get("public_code")
        if isinstance(code, str):
            codes[(type(error).__module__, type(error).__name__)] = code
        error = error.__cause__ or error.__context__
    return codes


def _frames(stacktrace: Any) -> dict[str, Any] | None:
    if not isinstance(stacktrace, Mapping):
        return None
    frames = [
        {key: frame[key] for key in _FRAME_KEYS if key in frame}
        for frame in stacktrace.get("frames") or []
        if isinstance(frame, Mapping)
    ]
    return {"frames": frames}


def _exception_values(values: Any, codes: Mapping[tuple[str, str], str]) -> Iterator[dict[str, Any]]:
    for value in values or []:
        if not isinstance(value, Mapping):
            continue
        module, name = str(value.get("module") or ""), str(value.get("type") or "Exception")
        clean: dict[str, Any] = {"type": name, "value": codes.get((module, name), REDACTED)}
        if module:
            clean["module"] = module
        stack = _frames(value.get("stacktrace"))
        if stack is not None:
            clean["stacktrace"] = stack
        mechanism = value.get("mechanism")
        if isinstance(mechanism, Mapping):
            clean["mechanism"] = {key: mechanism[key] for key in _MECHANISM_KEYS if key in mechanism}
        yield clean


def _safe_transaction(event: Mapping[str, Any]) -> str | None:
    info = event.get("transaction_info")
    source = info.get("source") if isinstance(info, Mapping) else None
    name = event.get("transaction")
    if isinstance(name, str) and source in _SAFE_NAME_SOURCES:
        return name
    return None


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Rebuild an error event from the allowlist. Nothing outside it is ever sent."""
    clean: dict[str, Any] = {key: event[key] for key in _EVENT_KEYS if key in event}

    exception = event.get("exception")
    if isinstance(exception, Mapping):
        clean["exception"] = {"values": list(_exception_values(exception.get("values"), _public_codes(hint)))}

    threads = event.get("threads")
    if isinstance(threads, Mapping):
        clean["threads"] = {"values": [
            {"id": t.get("id"), "crashed": t.get("crashed"), "current": t.get("current"),
             **({"stacktrace": _frames(t.get("stacktrace"))} if t.get("stacktrace") else {})}
            for t in threads.get("values") or [] if isinstance(t, Mapping)
        ]}

    logentry = event.get("logentry")
    if isinstance(logentry, Mapping) and isinstance(logentry.get("message"), str):
        # The template only: arguments and the formatted string are never sent.
        clean["logentry"] = {"message": logentry["message"]}

    transaction = _safe_transaction(event)
    if transaction is not None:
        clean["transaction"] = transaction
        clean["transaction_info"] = {"source": event["transaction_info"]["source"]}

    request = event.get("request")
    if isinstance(request, Mapping):
        safe_request: dict[str, Any] = {}
        if isinstance(request.get("method"), str):
            safe_request["method"] = request["method"]
        headers = request.get("headers")
        if isinstance(headers, Mapping):
            safe_request["headers"] = {
                name: value for name, value in headers.items()
                if isinstance(name, str) and name.lower() in SAFE_REQUEST_HEADERS
            }
        if transaction is not None:
            safe_request["url"] = transaction
        clean["request"] = safe_request

    contexts = event.get("contexts")
    if isinstance(contexts, Mapping):
        safe_contexts = {
            name: {key: ctx[key] for key in keys if key in ctx}
            for name, keys in _CONTEXT_KEYS.items()
            if isinstance(ctx := contexts.get(name), Mapping)
        }
        if safe_contexts:
            clean["contexts"] = safe_contexts
    return clean


_SPAN_ATTRIBUTES = frozenset({
    "sentry.op", "sentry.origin", "sentry.source", "sentry.status", "sentry.environment",
    "sentry.release", "sentry.sdk.name", "sentry.sdk.version", "sentry.segment.id",
    "http.request.method", "http.response.status_code", "http.route",
    "db.system", "db.system.name", "thread.id", "thread.name",
})


def scrub_span(span: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Spans (only when tracing is on): the route template and timing metadata only."""
    attributes = span.get("attributes")
    attributes = attributes if isinstance(attributes, Mapping) else {}
    clean_attributes = {key: value for key, value in attributes.items() if key in _SPAN_ATTRIBUTES}
    route = attributes.get("http.route")
    op = attributes.get("sentry.op") or span.get("op")
    name = route if isinstance(route, str) else (op if isinstance(op, str) else "span")
    keep = {key: span[key] for key in (
        "trace_id", "span_id", "parent_span_id", "start_timestamp", "end_timestamp", "timestamp",
        "status", "is_segment", "is_remote", "kind",
    ) if key in span}
    return {**keep, "name": name, "attributes": clean_attributes}


def traces_sampler(_context: Mapping[str, Any]) -> float:
    """Our rate decides, never the caller: a "sampled" trace header cannot switch tracing on."""
    rate = float(settings.sentry_traces_sample_rate or 0.0)
    return min(max(rate, 0.0), 1.0)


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
        # Always our sampler: it ignores the caller's "sampled" flag, so 0 means no spans at all.
        traces_sampler=traces_sampler,
        # Our trace ids are not sent to third-party APIs (OpenRouter, ElevenLabs, Supabase).
        trace_propagation_targets=[],
        # Release-health sessions can carry user ids and IP addresses; we do not need them.
        auto_session_tracking=False,
        max_request_body_size="never",
        data_collection=DATA_COLLECTION,
        before_send=scrub_event,
        before_send_span=scrub_span,
        before_breadcrumb=_drop,
        before_send_log=_drop,
        before_send_metric=_drop,
        integrations=[
            # Errors logged with logger.error still become events; INFO logs never become breadcrumbs.
            LoggingIntegration(level=None, event_level=logging.ERROR),
        ],
    )
    return True
