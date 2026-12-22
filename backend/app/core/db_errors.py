"""Recognise the database's own integrity rules so routes can answer 409, not 500.

The publication-integrity triggers (migration ``f11_0001``) raise ``check_violation``
with a stable constraint name starting with ``yadok_``. The error text can quote
case codes, so callers answer with a fixed message and never echo the driver text.
"""
from __future__ import annotations

from sqlalchemy.exc import DBAPIError

INTEGRITY_RULES = frozenset({
    "yadok_live_case_requires_certified_version",
    "yadok_approval_receipt_mismatch",
    "yadok_approvals_append_only",
    "yadok_approved_version_frozen",
})


def integrity_rule(exc: BaseException) -> str | None:
    """The violated YA-DOK rule's name, or None if ``exc`` is anything else."""
    if not isinstance(exc, DBAPIError):
        return None
    diag = getattr(exc.orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return name if name in INTEGRITY_RULES else None
