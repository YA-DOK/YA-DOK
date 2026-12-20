"""References for a newly published case, without anyone pressing a button.

When an admin publishes a case version, the items of that case that have no
approved quote in the reference library are proposed (book search + selector
model) and then reviewed by the AI reviewer (``REFERENCE_AUTO_REVIEW``).  A
quote the reviewer is sure of is approved and shown to students; the others
stay on the admin review page, where an admin can approve, change or reject
any quote at any time.

The run is a background job after the publish has committed: it never blocks
or fails a publish.  It is skipped when every item already has an approved
quote, so republishing a case or publishing another case of a known diagnosis
costs nothing.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from . import reference_library as lib

logger = logging.getLogger(__name__)


def items_without_reference(db: Any, blueprint: dict[str, Any]) -> list[str]:
    """Library keys of the case's items (and its diagnosis and plan) that have no approved quote."""
    snapshot = lib.load_snapshot(db, lib.diagnosis_key(blueprint))
    keys = [key for key, _category, _item in lib.case_items(blueprint)]
    keys += [lib.DIAGNOSIS_KEY, lib.MANAGEMENT_KEY]
    return [key for key in dict.fromkeys(keys) if not snapshot.for_item(key)]


def references_for_published_case(case_code: str, session_factory: Any = None) -> dict[str, Any]:
    """Propose and AI-review quotes for the items of a published case that have none.

    Returns what happened, for the log and for tests; never raises."""
    from app.core.config import settings

    from .library_cli import propose_for_case, published_blueprint

    if not settings.reference_auto_propose_on_publish:
        return {"status": "off"}
    if session_factory is None:
        from app.core import database

        session_factory = database.SessionLocal
    if session_factory is None:
        return {"status": "no_database"}
    started = time.perf_counter()
    try:
        with session_factory() as db:
            blueprint = published_blueprint(db, case_code)
            missing = items_without_reference(db, blueprint)
            if not missing:
                outcome: dict[str, Any] = {"status": "complete"}
            else:
                diagnosis, added, review = propose_for_case(db, case_code, use_llm=True)
                db.commit()
                lib.clear_cache()  # students see newly approved quotes at once
                # "no_new_quotes": the books have nothing new for those items (lines
                # already suggested or rejected are never suggested again).
                outcome = {"status": "proposed" if added else "no_new_quotes", "diagnosis": diagnosis,
                           "missing": len(missing), "missing_items": missing,
                           "proposed": len(added), "review": review}
    except Exception as exc:  # noqa: BLE001 - a failed run leaves the admin page as it was
        from .library_cli import describe_error

        outcome = {"status": "failed", "error": describe_error(exc)}
    seconds = time.perf_counter() - started
    level = logging.WARNING if outcome["status"] == "failed" else logging.INFO
    logger.log(level, "reference_auto_propose case=%s status=%s seconds=%.1f detail=%s",
               case_code, outcome["status"], seconds,
               {k: v for k, v in outcome.items() if k != "status"})
    return outcome
