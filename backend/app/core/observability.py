"""Error monitoring with Sentry, privacy-first.

YA-DOK handles student conversations about (fictional) patients and, later,
de-identified hospital cases. None of that may leave the server through error
reports, so this keeps Sentry to stack traces and safe request metadata:

- no request or response bodies (patient chat, diagnoses, plans);
- no user identity, IP addresses, cookies or auth headers;
- no LLM prompts or completions;
- no database query parameters, and no driver error text (it can quote values);
- no local variables from stack frames (they hold chat text and user ids);
- no log message arguments and no breadcrumbs (only our own message templates);
- no query strings in URLs (OAuth and recovery codes travel there);
- no performance traces unless SENTRY_TRACES_SAMPLE_RATE is raised on purpose.

Disabled unless SENTRY_DSN is set, so local runs, tests and CI send nothing.
"""
from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings

_SENSITIVE_HEADER_TERMS = [
    "authorization",
    "cookie",
    "apikey",
    "x-api-key",
    "forwarded",
    "-ip",
    "remote-",
    "via",
    "-user",
    "x-yadok",
]

# Matches send_default_pii=False from SDK 2.x (3.x collects more by default),
# then removes bodies and AI content entirely.
DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "http_bodies": [],
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "http_headers": {"request": {"mode": "denylist", "terms": _SENSITIVE_HEADER_TERMS}},
    "cookies": {"mode": "off"},
    "url_query_params": {"mode": "off"},
    "stack_frame_variables": False,
}

# Exceptions raised by these libraries can quote stored values in their message
# (e.g. PostgreSQL "DETAIL: Key (user_id)=(...)"), so only their type is sent.
_VALUE_QUOTING_MODULES = ("sqlalchemy", "psycopg", "psycopg2", "asyncpg", "pydantic", "httpx", "openai")
_REDACTED = "[redacted]"


def _strip_query(url: Any) -> Any:
    if isinstance(url, str):
        return url.split("?", 1)[0].split("#", 1)[0]
    return url


def scrub_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Last line of defence: drop anything body- or identity-shaped."""
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "env", "query_string"):
            request.pop(key, None)
        if "url" in request:
            request["url"] = _strip_query(request["url"])
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {
                k: v
                for k, v in headers.items()
                if not any(term in k.lower() for term in _SENSITIVE_HEADER_TERMS)
            }
    event.pop("user", None)
    event.pop("breadcrumbs", None)
    event.pop("extra", None)

    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        logentry.pop("params", None)
        logentry.pop("formatted", None)

    exception = event.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    for exc in values or []:
        if not isinstance(exc, dict):
            continue
        module = str(exc.get("module") or "")
        if module.split(".", 1)[0] in _VALUE_QUOTING_MODULES:
            exc["value"] = _REDACTED
        stacktrace = exc.get("stacktrace")
        for frame in (stacktrace or {}).get("frames") or []:
            if isinstance(frame, dict):
                frame.pop("vars", None)
    return event


_SPAN_DROP_TERMS = ("user", "query", "header", "cookie", "client.address", "body", "db.query.parameter", "gen_ai")


def scrub_span(span: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Performance spans (only sent if tracing is turned on): route-level metadata only."""
    if "name" in span:
        span["name"] = _strip_query(span["name"])
    attributes = span.get("attributes")
    if isinstance(attributes, dict):
        span["attributes"] = {
            key: _strip_query(value)
            for key, value in attributes.items()
            if not any(term in key.lower() for term in _SPAN_DROP_TERMS)
        }
    return span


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
        traces_sample_rate=settings.sentry_traces_sample_rate,
        max_request_body_size="never",
        data_collection=DATA_COLLECTION,
        before_send=scrub_event,
        before_send_span=scrub_span,
        before_breadcrumb=lambda _crumb, _hint: None,
        # Errors logged with logger.error still become events; INFO logs never become breadcrumbs.
        integrations=[LoggingIntegration(level=None, event_level=logging.ERROR)],
    )
    return True
