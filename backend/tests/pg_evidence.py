"""Test-only helpers for the append-only clinical approvals (migration f11_0001).

Approvals can never be edited or deleted by normal writers. Tests clean up (and
simulate legacy, uncertified rows) with triggers switched off for one transaction
via ``session_replication_role = replica``, which needs the superuser that the
isolated test database runs as. Never use this outside tests.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import text


def receipt(blueprint: Any) -> str:
    """The application's approval hash (app.services.case_review.blueprint_hash)."""
    canonical = json.dumps(blueprint, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def bypass_triggers(conn) -> None:
    conn.execute(text("SET LOCAL session_replication_role = replica"))


def purge_approvals(conn, version_ids) -> None:
    bypass_triggers(conn)
    for version_id in version_ids:
        conn.execute(text("DELETE FROM case_review_approvals WHERE case_version_id = :v"), {"v": version_id})
