"""Error monitoring with Sentry, privacy-first.

YA-DOK handles student conversations about (fictional) patients and, later,
de-identified hospital cases. None of that may leave the server through error
reports, so this keeps Sentry to stack traces and safe request metadata:

- no request or response bodies (patient chat, diagnoses, plans);
- no user identity, IP addresses, cookies or auth headers;
- no LLM prompts or completions;
- no database query parameters.

Disabled unless SENTRY_DSN is set, so local runs, tests and CI send nothing.
"""
from __future__ import annotations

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
    "url_query_params": {"mode": "denylist", "terms": ["token", "key", "code", "secret"]},
}


def scrub_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Last line of defence: drop anything body- or identity-shaped."""
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "env"):
            request.pop(key, None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {
                k: v
                for k, v in headers.items()
                if not any(term in k.lower() for term in _SENSITIVE_HEADER_TERMS)
            }
    event.pop("user", None)
    return event


def init_sentry() -> bool:
    """Start Sentry when a DSN is configured. Returns whether it is enabled."""
    dsn = settings.sentry_dsn.strip()
    if not dsn:
        return False
    import sentry_sdk

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.sentry_environment.strip() or settings.app_env,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        max_request_body_size="never",
        data_collection=DATA_COLLECTION,
        before_send=scrub_event,
    )
    return True
