"""Explicit database boundary for synthetic admin builder operations."""
from __future__ import annotations

import os

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url

from app.core.config import settings

FIXTURE_HASHES = frozenset({
    "aa9045a5bbb336baf7eb89470d9ddc14958b43042d085825f26748de96109798",
    "594fdff541b43412f547e751e895e2a0b1aac4281347a42e978099291ef56094",
})


def flag(name: str) -> bool:
    return os.getenv(name, getattr(settings, name.lower(), "0")) == "1"


def builder_enabled() -> bool:
    return (
        os.getenv("APP_ENV", settings.app_env) == "local"
        and flag("YA_DOK_CASE_BUILDER_LOCAL")
    )


def shared_enabled() -> bool:
    return builder_enabled() and flag("YA_DOK_CASE_BUILDER_SHARED")


def shared_url_allowed(url: URL | None) -> bool:
    if not shared_enabled() or not url or not settings.database_url:
        return False
    configured = make_url(settings.database_url)
    host = url.host or ""
    return bool(
        url == configured
        and url.drivername == "postgresql+psycopg"
        and (host.endswith(".pooler.supabase.com") or (
            host.startswith("db.") and host.endswith(".supabase.co")
        ))
        and url.port in (None, 5432)
        and url.database == "postgres"
        and all(k == "sslmode" and v == "require" for k, v in url.query.items())
    )


def local_url_allowed(url: URL | None) -> bool:
    return bool(
        url and url.drivername == "postgresql+psycopg"
        and url.host == "127.0.0.1" and url.port == 25432
        and url.database == "yadok_f03_test" and not url.query
    )


def bind_url(db):
    bind = db.get_bind()
    return getattr(bind, "url", None) or getattr(getattr(bind, "engine", None), "url", None)


def builder_url_allowed(url: URL | None) -> bool:
    if not builder_enabled():
        return False
    if shared_enabled():
        return shared_url_allowed(url)
    return local_url_allowed(url)


def require_shared_database(db) -> None:
    if not shared_url_allowed(bind_url(db)):
        raise ValueError("Shared builder database not enabled or not configured runtime database")
    if db.scalar(text("SELECT current_database()")) != "postgres":
        raise ValueError("Wrong shared database")
