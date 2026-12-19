"""Reference library from the command line (run from backend/).

    python -m app.ai.examiner.library_cli seed ../data/knowledge/reference-seeds/community_acquired_pneumonia.json
    python -m app.ai.examiner.library_cli propose SYN-PED-RESP-001 [--no-llm]
    python -m app.ai.examiner.library_cli list community_acquired_pneumonia
    python -m app.ai.examiner.library_cli revalidate
    python -m app.ai.examiner.library_cli measure SYN-PED-RESP-001      # AI reviewer vs your reviews
    python -m app.ai.examiner.library_cli auto-review SYN-PED-RESP-001  # AI reviews what is still proposed

Everything written here is ``proposed``: a reviewer approves it on the admin
References page before any student sees it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import reference_library as lib


def _db():
    from app.core.database import SessionLocal

    if SessionLocal is None:
        sys.exit("DATABASE_URL is not set.")
    return SessionLocal()


def published_blueprint(db: Any, case_code: str) -> dict[str, Any]:
    from sqlalchemy import select

    from app.models.case import CaseVersion, ClinicalCase

    case = db.scalar(select(ClinicalCase).where(ClinicalCase.case_code == case_code))
    if case is None:
        raise LookupError(f"case {case_code} not found")
    number = case.published_version_number or db.scalar(
        select(CaseVersion.version_number).where(CaseVersion.case_id == case.id)
        .order_by(CaseVersion.version_number.desc()))
    version = db.scalar(select(CaseVersion).where(
        CaseVersion.case_id == case.id, CaseVersion.version_number == number))
    if version is None or not isinstance(version.blueprint, dict):
        raise LookupError(f"case {case_code} has no blueprint")
    return dict(version.blueprint)


def selector_llm() -> Any | None:
    from app.ai.llm.openrouter import OpenRouterProvider
    from app.core.config import settings

    model = (settings.reference_selector_model or settings.evaluator_judge_model).strip()
    if not (settings.openrouter_api_key.strip() and model):
        return None
    return OpenRouterProvider(model=model, timeout=settings.reference_selector_timeout_seconds)


_SEARCH: tuple[float, Any] | None = None
_SEARCH_TTL_SECONDS = 600.0


def search_retriever() -> Any:
    """Hybrid search with the vectors left in the database (fast on any link).

    Raises ``KnowledgeSearchUnavailable``; never searches the seed files.
    Kept for 10 minutes so a reviewer's next suggestion does not reload it.
    """
    import time

    from app.ai.rag.db_search import build_database_search

    global _SEARCH
    now = time.monotonic()
    if _SEARCH is None or now - _SEARCH[0] > _SEARCH_TTL_SECONDS:
        _SEARCH = (now, build_database_search())
    return _SEARCH[1]


def propose_for_case(db: Any, case_code: str, *, use_llm: bool = True) -> tuple[str, list[str]]:
    blueprint = published_blueprint(db, case_code)
    llm = selector_llm() if use_llm else None
    from app.core.config import settings

    drafts = lib.propose(blueprint, search_retriever(), llm=llm, model=getattr(llm, "model", ""))
    dk = lib.diagnosis_key(blueprint)
    added = lib.add_drafts(db, drafts, auto_approve_min_sources=settings.reference_auto_approve_min_sources)
    if settings.reference_auto_review and added:
        auto_review_case(db, case_code)
    return dk, added


def auto_review_case(db: Any, case_code: str) -> dict[str, int]:
    from app.core.config import settings

    from . import reference_review as review

    llm = review.reviewer_llm()
    if llm is None:
        raise RuntimeError("No reviewer model: set OPENROUTER_API_KEY (and REFERENCE_REVIEWER_MODEL).")
    blueprint = published_blueprint(db, case_code)
    return review.apply(db, lib.diagnosis_key(blueprint), blueprint, llm,
                        min_confidence=settings.reference_auto_review_min_confidence,
                        model=getattr(llm, "model", "llm"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed").add_argument("file")
    p = sub.add_parser("propose")
    p.add_argument("case_code")
    p.add_argument("--no-llm", action="store_true")
    sub.add_parser("list").add_argument("diagnosis_key")
    sub.add_parser("revalidate")
    sub.add_parser("measure").add_argument("case_code")
    sub.add_parser("auto-review").add_argument("case_code")
    args = parser.parse_args(argv)
    with _db() as db:
        if args.cmd == "seed":
            seed = json.loads(Path(args.file).read_text(encoding="utf-8"))
            chunks = {}
            for cid in {q["chunk_id"] for quotes in seed["items"].values() for q in quotes}:
                chunk = lib.chunk_from_db(db, cid)
                if chunk is None:
                    sys.exit(f"chunk {cid} is not in the knowledge base: run the ingest first")
                chunks[cid] = chunk
            added = lib.add_drafts(db, lib.seed_drafts(seed, chunks))
            print(f"{seed['diagnosis_key']}: {len(added)} proposed quotes added")
        elif args.cmd == "propose":
            from app.ai.rag.db_search import KnowledgeSearchUnavailable

            try:
                dk, added = propose_for_case(db, args.case_code, use_llm=not args.no_llm)
            except KnowledgeSearchUnavailable as exc:
                sys.exit(f"Book search is not available: {exc}\nNothing was added. Try again when the connection is stable.")
            print(f"{dk}: {len(added)} proposed quotes added")
        elif args.cmd == "list":
            from sqlalchemy import select

            from app.models.reference_library import ReferenceLibraryEntry as E

            for e in db.scalars(select(E).where(E.diagnosis_key.in_([args.diagnosis_key, lib.GENERIC]))
                                .order_by(E.item_key, E.position)):
                print(f"{e.status:9} {e.diagnosis_key[:30]:30} {e.item_key:22} {e.chunk_id} | {e.lines[0][:70]}")
        elif args.cmd == "measure":
            from . import reference_review as review

            llm = review.reviewer_llm()
            if llm is None:
                sys.exit("No reviewer model: set OPENROUTER_API_KEY (and REFERENCE_REVIEWER_MODEL).")
            blueprint = published_blueprint(db, args.case_code)
            result = review.measure(db, lib.diagnosis_key(blueprint), blueprint, llm)
            for r in result["rows"]:
                mark = "OK  " if r["ai"] == r["human"] else "DIFF"
                conf = "-" if r["confidence"] is None else f"{r['confidence']:.2f}"
                print(f"{mark} {r['item']:22} you={r['human']:8} ai={r['ai'] or '-':8} conf={conf} | "
                      f"{r['line']} | {r['reason'] or ''}")
            print(f"model={getattr(llm, 'model', '')} decisions={result['human_decisions']} "
                  f"answered={result['answered']} agree={result['agree']} agreement={result['agreement']}")
        elif args.cmd == "auto-review":
            print(auto_review_case(db, args.case_code))
        else:
            print(lib.revalidate(db))


if __name__ == "__main__":
    main()
