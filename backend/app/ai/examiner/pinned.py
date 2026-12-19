"""Pinned references: one reviewed textbook / guideline passage per case item.

A report never searches the books.  Each item of a case (a history question,
an exam sign, an investigation, the diagnosis, the plan) carries the passage
that was chosen for it once, reviewed by a person and stored with the case.
The report looks the pin up, so the same item always shows the same
reference, whatever else the student did; an item without an approved pin
shows none.

Search (references.ReferenceFinder) is only used offline, to propose pins
(``python -m app.ai.examiner.pinned propose``).

A pin names a chunk and the exact lines quoted from it.  At load time every
line is checked against the chunk text of the knowledge base; a pin whose
lines are not in its chunk (the book was re-imported and changed) is dropped
and logged, never shown.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.ai.rag.models import KnowledgeChunk, citation_for

from .contracts import EvidenceReference

logger = logging.getLogger(__name__)

PinStatus = Literal["proposed", "approved", "rejected"]
# Item keys besides the blueprint ids: the final diagnosis and the plan.
DIAGNOSIS_KEY = "final_diagnosis"
MANAGEMENT_KEY = "management"


class Pin(BaseModel):
    chunk_id: str
    lines: list[str] = Field(min_length=1)
    section: str | None = None  # the chunk's section when omitted
    status: PinStatus = "proposed"
    note: str | None = None  # why this passage (for the reviewer)


class CasePins(BaseModel):
    case_code: str
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    items: dict[str, list[Pin]] = Field(default_factory=dict)


def default_pins_dir() -> Path:
    return Path(__file__).resolve().parents[4] / "data" / "knowledge" / "pins"


@dataclass(frozen=True)
class ResolvedPins:
    """A case's approved pins, checked against the knowledge base."""

    case_code: str
    references: dict[str, tuple[EvidenceReference, ...]]
    dropped: tuple[str, ...] = ()
    # Changes whenever an approved pin changes, so cached reports are rebuilt.
    fingerprint: str = ""

    def for_item(self, key: str | None) -> list[EvidenceReference]:
        return list(self.references.get(key or "", ()))


def _verbatim(lines: Iterable[str], chunk: KnowledgeChunk) -> bool:
    chunk_lines = {ln.strip() for ln in chunk.text.split("\n")}
    return all(ln.strip() in chunk_lines for ln in lines)


def resolve(pins: CasePins, chunks: Iterable[KnowledgeChunk]) -> ResolvedPins:
    by_id = {c.chunk_id: c for c in chunks}
    refs: dict[str, tuple[EvidenceReference, ...]] = {}
    dropped: list[str] = []
    for key, item_pins in pins.items.items():
        found: list[EvidenceReference] = []
        for pin in item_pins:
            if pin.status != "approved":
                continue
            chunk = by_id.get(pin.chunk_id)
            if chunk is None or not _verbatim(pin.lines, chunk):
                dropped.append(f"{key}:{pin.chunk_id}")
                continue
            if pin.section:
                chunk = chunk.model_copy(update={"section": pin.section})
            cit = citation_for(chunk, "\n".join(ln.strip() for ln in pin.lines), 1.0, 1.0)
            found.append(EvidenceReference(
                chunk_id=cit.chunk_id, source_id=cit.source_id, source_type=cit.source_type,
                source_title=cit.source_title, author=cit.author, edition=cit.edition,
                chapter=cit.chapter, chapter_confidence=cit.chapter_confidence, section=cit.section,
                page_start=cit.page_start, page_end=cit.page_end, page_label=cit.page_label,
                supporting_passage=cit.passage,
            ))
        if found:
            refs[key] = tuple(found)
    if dropped:
        logger.warning("pinned_references case=%s dropped=%s (lines not in chunk)", pins.case_code, dropped)
    digest = hashlib.sha256(json.dumps(
        {k: [r.model_dump() for r in v] for k, v in sorted(refs.items())}, sort_keys=True,
    ).encode()).hexdigest()[:12] if refs else ""
    return ResolvedPins(pins.case_code, refs, tuple(dropped), digest)


def load_case_pins(case_code: str, directory: Path | None = None) -> CasePins | None:
    path = (directory or default_pins_dir()) / f"{case_code}.json"
    if not path.is_file():
        return None
    return CasePins.model_validate_json(path.read_text(encoding="utf-8"))


@cache
def _resolved_from_files(case_code: str, mtime: float) -> ResolvedPins | None:
    from app.ai.rag.retriever import default_knowledge_dir, load_chunks

    pins = load_case_pins(case_code)
    if pins is None:
        return None
    return resolve(pins, load_chunks(default_knowledge_dir()))


def pinned_references(case_code: str) -> ResolvedPins:
    """The case's approved references; empty when the case has none yet.

    Pins are checked against the knowledge files in data/knowledge (the same
    chunks the database is imported from), so a lookup never needs the
    network.  Cached until the pin file changes.
    """
    path = default_pins_dir() / f"{case_code}.json"
    mtime = path.stat().st_mtime if path.is_file() else 0.0
    return _resolved_from_files(case_code, mtime) or ResolvedPins(case_code, {})


# --- Offline: propose pins with the search, write a review list -------------

def _items(blueprint: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    for bucket, category in (("history_items", "history_taking"), ("exam_items", "physical_examination"),
                             ("investigations", "laboratory_tests"), ("imaging", "imaging")):
        for item in blueprint.get(bucket) or []:
            if item.get("id"):
                out.append((str(item["id"]), category, item))
    return out


def propose(blueprint: dict[str, Any], retriever: Any, *, per_item: int = 2) -> CasePins:
    """Candidate pins from the search, all ``proposed`` (a person approves)."""
    import asyncio

    from .labels import item_label
    from .references import (
        ReferenceFinder,
        diagnosis_semantic_text,
        item_query,
        management_semantic_text,
        semantic_text,
    )

    gt = blueprint.get("ground_truth") or {}
    fd = gt.get("final_diagnosis") or {}
    diagnosis = fd.get("label") if isinstance(fd, dict) else str(fd or "")
    terms = fd.get("leak_terms", []) if isinstance(fd, dict) else []
    finder = ReferenceFinder(retriever, " ".join(filter(None, [diagnosis, *terms])),
                             age_months=(blueprint.get("patient") or {}).get("age_months"))
    queries: list[tuple[str, str, str, str]] = []
    for item_id, category, item in _items(blueprint):
        if category == "history_taking":
            queries.append((item_id, category, f"history {item_query(item, teaching=True)}",
                            semantic_text(item, "history")))
        else:
            label = item_label(item_id, item)
            queries.append((item_id, category, item_query(item, label), semantic_text(item, label, category)))
    queries.append((DIAGNOSIS_KEY, "final_diagnosis", f"diagnosis {finder.diagnosis_words}",
                    diagnosis_semantic_text(diagnosis)))
    queries.append((MANAGEMENT_KEY, "treatments_and_management", f"treatment {finder.diagnosis_words}",
                    management_semantic_text(diagnosis)))
    asyncio.run(finder.prefetch([q[3] for q in queries]))
    pins = CasePins(case_code=str(blueprint.get("case_id") or ""))
    for key, category, query, sem in queries:
        hits = finder.find(query, category, limit=per_item, semantic_text=sem)
        pins.items[key] = [
            Pin(chunk_id=h.chunk.chunk_id, lines=[ln for ln in h.passage.split("\n") if ln.strip()],
                section=h.chunk.section, note=f"search candidate (semantic={h.semantic})")
            for h in hits
        ]
    return pins


def review_list(pins: CasePins, chunks: Iterable[KnowledgeChunk]) -> str:
    """Markdown list for the reviewer: item, status, source, page, quoted lines."""
    by_id = {c.chunk_id: c for c in chunks}
    out = [f"# References for {pins.case_code}", ""]
    for key, item_pins in pins.items.items():
        out.append(f"## {key}")
        if not item_pins:
            out.append("_No reference (none in the books fits this item)._")
        for pin in item_pins:
            chunk = by_id.get(pin.chunk_id)
            where = (f"{chunk.source_title} — {chunk.chapter} — {pin.section or chunk.section} — "
                     f"p. {chunk.page_start}" if chunk else pin.chunk_id)
            ok = "" if chunk and _verbatim(pin.lines, chunk) else " **(lines not found in chunk)**"
            out.append(f"- **{pin.status}** · {where}{ok}")
            out.extend(f"  > {ln}" for ln in pin.lines)
            if pin.note:
                out.append(f"  _{pin.note}_")
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose", help="search candidates for every item of a blueprint")
    p.add_argument("blueprint", help="blueprint JSON file")
    p.add_argument("--out", required=True)
    r = sub.add_parser("review", help="print the review list of a pin file")
    r.add_argument("pins")
    args = parser.parse_args(argv)
    from app.ai.rag.retriever import default_knowledge_dir, get_retriever, load_chunks

    if args.cmd == "propose":
        bp = json.loads(Path(args.blueprint).read_text(encoding="utf-8"))
        pins = propose(bp.get("blueprint", bp), get_retriever())
        Path(args.out).write_text(pins.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    else:
        pins = CasePins.model_validate_json(Path(args.pins).read_text(encoding="utf-8"))
        print(review_list(pins, load_chunks(default_knowledge_dir())))


if __name__ == "__main__":
    main()
