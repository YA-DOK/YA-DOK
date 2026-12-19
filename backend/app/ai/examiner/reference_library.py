"""Reference library: reviewed citations per (diagnosis, case item).

The evaluator report never searches the books.  Every case item ("allergies",
"respiratory_rate", the final diagnosis, the plan) is looked up in a library
of reviewed quotes, keyed by the case's diagnosis and the item, so the same
item always shows the same passage and all cases of one diagnosis share one
review.  An item whose reference does not depend on the diagnosis can be
reviewed once under ``*`` (generic) for every diagnosis.

Lookup per item: an approved quote for this diagnosis, else an approved
generic quote, else no reference at all (never a guess).

Where quotes come from (offline, before any student sees them):
1. the hybrid search (keywords + bge-m3 meaning, references.ReferenceFinder)
   collects candidate passages for each item of a case;
2. optionally a model picks, per item, the candidate and the exact lines that
   support it, or none; it answers with line numbers, so the quote is always
   text of the book;
3. every quote is stored ``proposed`` and a doctor / admin approves, rejects
   or edits it on the review page.
Each quote's lines are checked verbatim against its chunk when it is written
and again after every re-import of the books (changed quotes become ``stale``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.ai.rag.models import KnowledgeChunk, citation_for
from app.models.reference_library import GENERIC_DIAGNOSIS, ReferenceLibraryEntry

from .contracts import EvidenceReference

logger = logging.getLogger(__name__)

GENERIC = GENERIC_DIAGNOSIS
# Item keys besides the blueprint items.
DIAGNOSIS_KEY = "final_diagnosis"
MANAGEMENT_KEY = "management"

# One name per item across cases: blueprints spell the same item differently.
_ITEM_ALIASES: dict[str, str] = {
    "allergy": "allergies",
    "drug_allergies": "allergies",
    "onset": "onset_duration",
    "duration": "onset_duration",
    "breathing": "breathing_difficulty",
    "difficulty_breathing": "breathing_difficulty",
    "dyspnea": "breathing_difficulty",
    "vaccination": "immunization",
    "vaccinations": "immunization",
    "immunisation": "immunization",
    "past_history": "past_medical_history",
    "pmh": "past_medical_history",
    "medication": "medications",
    "drug_history": "medications",
    "temp": "temperature",
    "body_temperature": "temperature",
    "rr": "respiratory_rate",
    "hr": "heart_rate",
    "pulse": "heart_rate",
    "spo2": "oxygen_saturation",
    "pulse_oximetry": "oxygen_saturation",
    "auscultation": "chest_auscultation",
    "lung_auscultation": "chest_auscultation",
    "complete_blood_count": "cbc",
    "c_reactive_protein": "crp",
    "cxr": "chest_xray",
    "chest_x_ray": "chest_xray",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def item_key(item_id: str | None, item: Mapping[str, Any] | None = None) -> str:
    """The library key of a case item: its id, or its category, in one spelling."""
    for raw in (item_id, (item or {}).get("category")):
        key = _slug(str(raw or ""))
        if key:
            return _ITEM_ALIASES.get(key, key)
    return ""


def diagnosis_key(blueprint: Mapping[str, Any] | None) -> str:
    """The library key of a case's diagnosis: the id of its final diagnosis."""
    gt = (blueprint or {}).get("ground_truth") or {}
    fd = gt.get("final_diagnosis") if isinstance(gt, Mapping) else None
    if isinstance(fd, Mapping):
        return _slug(str(fd.get("id") or fd.get("label") or ""))
    return _slug(str(fd or ""))


def lines_hash(lines: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(ln.strip() for ln in lines).encode()).hexdigest()


def clean_lines(lines: Iterable[str]) -> list[str]:
    return [ln.strip() for ln in lines if ln and ln.strip()]


def lines_in_chunk(lines: Sequence[str], chunk_text: str) -> bool:
    """Every quoted line is a whole line of the chunk text, verbatim."""
    chunk_lines = {ln.strip() for ln in chunk_text.split("\n")}
    wanted = clean_lines(lines)
    return bool(wanted) and all(ln in chunk_lines for ln in wanted)


def _reference(entry: ReferenceLibraryEntry) -> EvidenceReference:
    chunk = KnowledgeChunk(
        chunk_id=entry.chunk_id, source_id=entry.source_id, source_title=entry.source_title,
        source_type=entry.source_type, author=entry.author, edition=entry.edition,
        chapter=entry.chapter, section=entry.section, page_start=entry.page_start,
        page_end=entry.page_end, text="\n".join(entry.lines),
        chapter_confidence="curated",  # a reviewer checked this citation
    )
    cit = citation_for(chunk, "\n".join(entry.lines), 1.0, 1.0)
    return EvidenceReference(
        chunk_id=cit.chunk_id, source_id=cit.source_id, source_type=cit.source_type,
        source_title=cit.source_title, author=cit.author, edition=cit.edition,
        chapter=cit.chapter, chapter_confidence=cit.chapter_confidence, section=cit.section,
        page_start=cit.page_start, page_end=cit.page_end, page_label=cit.page_label,
        supporting_passage=cit.passage,
    )


# --- Report-time lookup ------------------------------------------------------

UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class LibrarySnapshot:
    """The approved quotes a report may show, for one diagnosis."""

    diagnosis_key: str
    specific: Mapping[str, tuple[EvidenceReference, ...]] = field(default_factory=dict)
    generic: Mapping[str, tuple[EvidenceReference, ...]] = field(default_factory=dict)
    # Changes whenever an approved quote changes: cached reports are rebuilt.
    # "unavailable" = the library could not be read (report shows no references).
    fingerprint: str = ""

    @property
    def available(self) -> bool:
        return self.fingerprint != UNAVAILABLE

    def for_item(self, key: str | None) -> list[EvidenceReference]:
        if not key:
            return []
        return list(self.specific.get(key) or self.generic.get(key) or ())

    def for_items(self, *keys: str | None) -> list[EvidenceReference]:
        refs: list[EvidenceReference] = []
        seen: set[tuple[str, str]] = set()
        for key in keys:
            for ref in self.for_item(key):
                marker = (ref.chunk_id, ref.supporting_passage)
                if marker not in seen:
                    seen.add(marker)
                    refs.append(ref)
        return refs


def snapshot_from_entries(diagnosis: str, entries: Iterable[ReferenceLibraryEntry]) -> LibrarySnapshot:
    specific: dict[str, list[EvidenceReference]] = {}
    generic: dict[str, list[EvidenceReference]] = {}
    digest = hashlib.sha256()
    for e in sorted(entries, key=lambda e: (e.diagnosis_key, e.item_key, e.position, e.id)):
        if e.status != "approved" or e.diagnosis_key not in (diagnosis, GENERIC):
            continue
        target = specific if e.diagnosis_key == diagnosis else generic
        target.setdefault(e.item_key, []).append(_reference(e))
        digest.update(f"{e.id}|{e.diagnosis_key}|{e.item_key}|{e.position}|{e.lines_hash}|"
                      f"{e.section}|{e.page_start}|{e.page_end}\n".encode())
    has_any = bool(specific or generic)
    return LibrarySnapshot(
        diagnosis,
        {k: tuple(v) for k, v in specific.items()},
        {k: tuple(v) for k, v in generic.items()},
        digest.hexdigest()[:16] if has_any else "",
    )


def load_snapshot(db: Any, diagnosis: str) -> LibrarySnapshot:
    from sqlalchemy import select

    rows = db.scalars(
        select(ReferenceLibraryEntry).where(
            ReferenceLibraryEntry.diagnosis_key.in_([diagnosis, GENERIC]),
            ReferenceLibraryEntry.status == "approved",
        )
    ).all()
    return snapshot_from_entries(diagnosis, rows)


_CACHE: dict[str, tuple[float, LibrarySnapshot]] = {}
_CACHE_LOCK = threading.Lock()
CACHE_SECONDS = 30.0


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def snapshot_for(diagnosis: str, session_factory: Callable[[], Any] | None = None) -> LibrarySnapshot:
    """Approved quotes for a diagnosis from the database (cached 30 s; blocking).

    Without a database, or when it cannot be read, the snapshot is
    ``unavailable``: the report shows no references and is rebuilt later.
    """
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(diagnosis)
        if hit is not None and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    if session_factory is None:
        from app.core.database import SessionLocal

        session_factory = SessionLocal
    if session_factory is None:
        return LibrarySnapshot(diagnosis, fingerprint=UNAVAILABLE)
    try:
        with session_factory() as db:
            snap = load_snapshot(db, diagnosis)
    except Exception as exc:  # noqa: BLE001 - no references beats a failed report
        logger.warning("reference_library_unavailable diagnosis=%s error=%s", diagnosis, type(exc).__name__)
        return LibrarySnapshot(diagnosis, fingerprint=UNAVAILABLE)
    with _CACHE_LOCK:
        _CACHE[diagnosis] = (now, snap)
    return snap


# --- Writing quotes (offline proposals, review) ------------------------------

class ReferenceError(ValueError):
    """A quote that cannot be stored (lines not in the chunk, unknown chunk...)."""


@dataclass
class QuoteDraft:
    diagnosis_key: str
    item_key: str
    chunk: KnowledgeChunk
    lines: list[str]
    proposed_by: str = "manual"
    note: str | None = None
    section: str | None = None
    position: int = 0
    # Sources that say the same thing (the quote's own source included).
    agreeing_sources: list[str] = field(default_factory=list)


def _entry_from_draft(d: QuoteDraft, status: str = "proposed") -> ReferenceLibraryEntry:
    lines = clean_lines(d.lines)
    if not lines_in_chunk(lines, d.chunk.text):
        raise ReferenceError(f"{d.item_key}: lines are not verbatim in {d.chunk.chunk_id}")
    return ReferenceLibraryEntry(
        id=str(uuid.uuid4()), diagnosis_key=d.diagnosis_key, item_key=d.item_key,
        position=d.position, status=status, source_id=d.chunk.source_id,
        source_title=d.chunk.source_title, source_type=d.chunk.source_type,
        author=d.chunk.author, edition=d.chunk.edition, chunk_id=d.chunk.chunk_id,
        chapter=d.chunk.chapter, section=d.section or d.chunk.section,
        page_start=d.chunk.page_start, page_end=d.chunk.page_end,
        lines=lines, lines_hash=lines_hash(lines), proposed_by=d.proposed_by, note=d.note,
        agreeing_sources=sorted(set(d.agreeing_sources) | {d.chunk.source_id}),
    )


_HEADING_ONLY = re.compile(r"^[A-Za-z][A-Za-z ()/-]{0,40}:?$")


def _repeats(lines: list[str], known: set[str]) -> bool:
    """Every line is already stored, apart from short heading lines ("Diagnosis")."""
    content = [ln for ln in lines if not (_HEADING_ONLY.match(ln) and len(ln.split()) <= 3)]
    return bool(known) and bool(content) and all(ln in known for ln in content)


def add_drafts(db: Any, drafts: Iterable[QuoteDraft], *, skip_reviewed_items: bool = True,
               auto_approve_min_sources: int = 0) -> list[str]:
    """Store drafts as ``proposed``; the same quote is never stored twice.

    With ``skip_reviewed_items`` an item that already has an approved quote
    for its diagnosis gets no new proposals (a review is final).  With
    ``auto_approve_min_sources`` > 0 a draft that many independent sources
    agree on is approved at once (recorded as an automatic review).
    """
    from sqlalchemy import select

    drafts = list(drafts)
    keys = {(d.diagnosis_key, d.item_key) for d in drafts}
    existing = db.scalars(select(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key.in_({k[0] for k in keys}))).all()
    quotes = {(e.diagnosis_key, e.item_key, e.chunk_id, e.lines_hash) for e in existing}
    # Lines already stored for an item (any status): a draft repeating them adds
    # nothing to review ("Diagnosis" + an approved line is the same quote).
    stored_lines: dict[tuple[str, str], set[str]] = {}
    for e in existing:
        stored_lines.setdefault((e.diagnosis_key, e.item_key), set()).update(clean_lines(e.lines))
    reviewed = {(e.diagnosis_key, e.item_key) for e in existing if e.status == "approved"}
    added: list[str] = []
    for d in drafts:
        if skip_reviewed_items and (d.diagnosis_key, d.item_key) in reviewed:
            continue
        entry = _entry_from_draft(d)
        marker = (entry.diagnosis_key, entry.item_key, entry.chunk_id, entry.lines_hash)
        if marker in quotes:
            continue
        known = stored_lines.setdefault((entry.diagnosis_key, entry.item_key), set())
        if _repeats(clean_lines(entry.lines), known):
            continue
        quotes.add(marker)
        known.update(clean_lines(entry.lines))
        if auto_approve_min_sources > 0 and len(entry.agreeing_sources) >= auto_approve_min_sources \
                and (d.diagnosis_key, d.item_key) not in reviewed:
            entry.status = "approved"
            entry.reviewer_name = f"automatic ({len(entry.agreeing_sources)} sources agree)"
            entry.reviewed_at = datetime.now(UTC)
            reviewed.add((d.diagnosis_key, d.item_key))
        db.add(entry)
        added.append(entry.id)
    db.commit()
    clear_cache()
    return added


def chunk_from_db(db: Any, chunk_id: str) -> KnowledgeChunk | None:
    """A chunk of the imported knowledge base, as the retriever sees it."""
    from app.models.knowledge import KnowledgeChunkModel, KnowledgeSourceModel

    row = db.get(KnowledgeChunkModel, chunk_id)
    if row is None:
        return None
    src = db.get(KnowledgeSourceModel, row.source_id)
    return KnowledgeChunk(
        chunk_id=row.id, source_id=row.source_id, source_title=src.title if src else row.source_id,
        source_type=src.source_type if src else "textbook", author=src.author if src else None,
        edition=src.edition if src else None, chapter=row.chapter, section=row.section,
        page_start=row.page_start, page_end=row.page_end, text=row.text,
    )


def review(
    db: Any,
    entry_id: str,
    *,
    action: str,
    reviewer_id: str | None,
    reviewer_name: str | None,
    lines: Sequence[str] | None = None,
    generic: bool | None = None,
    note: str | None = None,
    chunk_lookup: Callable[[str], KnowledgeChunk | None] | None = None,
) -> ReferenceLibraryEntry:
    """Approve or reject a quote; on approval the lines may be narrowed or
    changed (verbatim lines of the same chunk) and the quote made generic."""
    entry = db.get(ReferenceLibraryEntry, entry_id)
    if entry is None:
        raise KeyError(entry_id)
    if action not in ("approve", "reject", "reopen"):
        raise ReferenceError(f"unknown action {action!r}")
    if action == "approve":
        chunk = (chunk_lookup or (lambda cid: chunk_from_db(db, cid)))(entry.chunk_id)
        if chunk is None:
            raise ReferenceError("the quoted chunk is no longer in the knowledge base")
        new_lines = clean_lines(lines) if lines is not None else list(entry.lines)
        if not lines_in_chunk(new_lines, chunk.text):
            raise ReferenceError("the lines are not verbatim in the chunk")
        entry.lines, entry.lines_hash = new_lines, lines_hash(new_lines)
        entry.page_start, entry.page_end, entry.chapter = chunk.page_start, chunk.page_end, chunk.chapter
        entry.status = "approved"
    elif action == "reject":
        entry.status = "rejected"
    else:
        entry.status = "proposed"
    if generic is not None and action == "approve":
        entry.diagnosis_key = GENERIC if generic else entry.diagnosis_key
    if note is not None:
        entry.note = note
    entry.reviewer_user_id = reviewer_id
    entry.reviewer_name = reviewer_name
    entry.reviewed_at = datetime.now(UTC)
    db.commit()
    clear_cache()
    return entry


def revalidate(db: Any, chunk_lookup: Callable[[str], KnowledgeChunk | None] | None = None) -> dict[str, int]:
    """After a re-import: quotes whose lines left their chunk become ``stale``
    (never shown); stale quotes whose lines are back return to ``proposed``."""
    from sqlalchemy import select

    lookup = chunk_lookup or (lambda cid: chunk_from_db(db, cid))
    counts = {"checked": 0, "stale": 0, "restored": 0}
    for entry in db.scalars(select(ReferenceLibraryEntry).where(
            ReferenceLibraryEntry.status.in_(["approved", "proposed", "stale"]))).all():
        counts["checked"] += 1
        chunk = lookup(entry.chunk_id)
        ok = chunk is not None and lines_in_chunk(entry.lines, chunk.text)
        if not ok and entry.status != "stale":
            entry.status = "stale"
            counts["stale"] += 1
        elif ok and entry.status == "stale":
            entry.status = "proposed"  # back, but needs a new look
            counts["restored"] += 1
    db.commit()
    clear_cache()
    if counts["stale"]:
        logger.warning("reference_library_stale count=%d", counts["stale"])
    return counts


# --- Proposals: search candidates, optional model selection ------------------

def case_items(blueprint: Mapping[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """(library key, category, blueprint item) for every gradable item of a case."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for bucket, category in (("history_items", "history_taking"), ("exam_items", "physical_examination"),
                             ("investigations", "laboratory_tests"), ("imaging", "imaging")):
        for item in blueprint.get(bucket) or []:
            if isinstance(item, Mapping) and item.get("id"):
                out.append((item_key(str(item["id"]), item), category, dict(item)))
    return out


@dataclass
class Candidate:
    item_key: str
    category: str
    description: str  # what the item is, for the selector
    passages: list[tuple[KnowledgeChunk, list[str]]]  # chunk + readable lines


def search_candidates(blueprint: Mapping[str, Any], retriever: Any, *, per_item: int = 4) -> list[Candidate]:
    """Candidate passages for every item of a case, from the hybrid search."""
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
    diagnosis = str(fd.get("label") if isinstance(fd, Mapping) else fd or "")
    terms = fd.get("leak_terms", []) if isinstance(fd, Mapping) else []
    finder = ReferenceFinder(retriever, " ".join(filter(None, [diagnosis, *terms])),
                             age_months=(blueprint.get("patient") or {}).get("age_months"))
    queries: list[tuple[str, str, str, str, str]] = []
    for key, category, item in case_items(blueprint):
        label = item_label(str(item["id"]), item)
        teaching = str(item.get("teaching_point") or "")
        desc = f"{label}. {teaching}".strip()
        if category == "history_taking":
            queries.append((key, category, desc, f"history {item_query(item, teaching=True)}",
                            semantic_text(item, "history")))
        else:
            queries.append((key, category, desc, item_query(item, label), semantic_text(item, label, category)))
    queries.append((DIAGNOSIS_KEY, "final_diagnosis", f"Final diagnosis: {diagnosis}",
                    f"diagnosis {finder.diagnosis_words}", diagnosis_semantic_text(diagnosis)))
    queries.append((MANAGEMENT_KEY, "treatments_and_management", f"Treatment and management of {diagnosis}",
                    f"treatment {finder.diagnosis_words}", management_semantic_text(diagnosis)))
    asyncio.run(finder.prefetch([q[4] for q in queries]))
    out: list[Candidate] = []
    for key, category, desc, query, sem in queries:
        finder.quoted.clear()  # candidates of different items may overlap
        # Diagnosis and management span several pages of each book: more candidates.
        wanted = per_item + 2 if key in (DIAGNOSIS_KEY, MANAGEMENT_KEY) else per_item
        hits = _spread_sources(finder.find(query, category, limit=wanted * 3, semantic_text=sem), wanted)
        passages = [(h.chunk, quotable_lines(h.chunk, h.passage)) for h in hits]
        out.append(Candidate(key, category, desc, [(c, ls) for c, ls in passages if ls]))
    return out


def quotable_lines(chunk: KnowledgeChunk, passage: str) -> list[str]:
    """Lines a student can read as a sentence.  In a prose book a table row or
    figure caption (columns kept apart by " | ") is not quoted, and what is left
    of such a passage must still say something (>= 6 words)."""
    from app.ai.rag.passages import is_chart

    lines = clean_lines(passage.split("\n"))
    if is_chart(chunk) or not any(" | " in ln for ln in lines):
        return lines
    kept = [ln for ln in lines if " | " not in ln]
    return kept if sum(len(ln.split()) for ln in kept) >= 6 else []


def _spread_sources(hits: list[Any], limit: int) -> list[Any]:
    """Best hits, taking each source's best first, so the selector (and the
    agreement count) sees what every book says, not four pages of one book."""
    first: list[Any] = []
    rest: list[Any] = []
    seen: set[str] = set()
    for hit in hits:  # already best first
        (rest if hit.chunk.source_id in seen else first).append(hit)
        seen.add(hit.chunk.source_id)
    return (first + rest)[:limit]


SELECTOR_SYSTEM = (
    "You choose evidence quotes for a pediatric clinical-skills evaluator. For each case item you get "
    "numbered candidate passages from medical books (a textbook, WHO guidelines), each line numbered. "
    "Pick the passage lines that directly support what the item asks the student to do or know, for a "
    "child with the stated diagnosis itself: not its complications or another condition (for pneumonia, "
    "never empyema or effusion signs), not a figure caption or a table fragment. Use only line numbers you "
    "were given; choose the fewest lines that make a complete, readable statement; never pick a line that "
    "is cut off or about another topic. "
    "Then list in \"agree\" the other passages (any source) that state the same clinical point for this "
    "item and this diagnosis, so a reviewer sees how many sources agree; list none you are unsure of. "
    "If no candidate directly supports the item, answer none. Return JSON only."
)


def selector_prompt(diagnosis: str, age_months: Any, candidates: Sequence[Candidate]) -> str:
    parts = [f"Diagnosis: {diagnosis}. Child age (months): {age_months}.", ""]
    for c in candidates:
        if not c.passages:
            continue
        parts.append(f"ITEM {c.item_key}: {c.description}")
        for pi, (chunk, lines) in enumerate(c.passages, 1):
            where = f"{chunk.source_title}, {chunk.chapter or ''}, {chunk.section or ''}, p.{chunk.page_start}"
            parts.append(f"  PASSAGE {pi} ({where})")
            parts.extend(f"    {li}. {ln}" for li, ln in enumerate(lines, 1))
        parts.append("")
    parts.append('Answer: {"items": {"<item>": {"passage": <n>, "lines": [<n>, ...], "agree": [<n>, ...], '
                 '"why": "<short>"} or "none"}}')
    return "\n".join(parts)


def parse_selection(text: str, candidates: Sequence[Candidate], model: str) -> list[QuoteDraft]:
    """Turn the selector's line numbers back into verbatim lines (anything else is ignored)."""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        data = {}
    chosen = data.get("items") if isinstance(data, dict) else None
    drafts: list[QuoteDraft] = []
    by_key = {c.item_key: c for c in candidates}
    for key, pick in (chosen or {}).items():
        cand = by_key.get(key)
        if cand is None or not isinstance(pick, dict):
            continue
        try:
            chunk, lines = cand.passages[int(pick.get("passage")) - 1]
            nums = sorted({int(n) for n in pick.get("lines") or []})
        except (TypeError, ValueError, IndexError):
            continue
        quote = [lines[n - 1] for n in nums if 1 <= n <= len(lines)]
        agree: set[str] = {chunk.source_id}
        for n in pick.get("agree") or []:
            try:
                agree.add(cand.passages[int(n) - 1][0].source_id)
            except (TypeError, ValueError, IndexError):
                continue
        if quote:
            drafts.append(QuoteDraft("", key, chunk, quote, proposed_by=f"search+llm:{model}",
                                     note=str(pick.get("why") or "")[:500] or None,
                                     agreeing_sources=sorted(agree)))
    return drafts


def propose(
    blueprint: Mapping[str, Any],
    retriever: Any,
    *,
    llm: Any | None = None,
    model: str = "",
) -> list[QuoteDraft]:
    """Proposed quotes for every item of a case (nothing is approved here)."""
    import asyncio

    dk = diagnosis_key(blueprint)
    candidates = search_candidates(blueprint, retriever)
    drafts: list[QuoteDraft] = []
    if llm is not None:
        fd = ((blueprint.get("ground_truth") or {}).get("final_diagnosis") or {})
        diagnosis = fd.get("label") if isinstance(fd, Mapping) else str(fd)
        prompt = selector_prompt(str(diagnosis), (blueprint.get("patient") or {}).get("age_months"), candidates)
        try:
            text = asyncio.run(llm.generate(
                [{"role": "system", "content": SELECTOR_SYSTEM}, {"role": "user", "content": prompt}],
                temperature=0, max_tokens=2500))
            drafts = parse_selection(text, candidates, model or getattr(llm, "model", "llm"))
        except Exception as exc:  # noqa: BLE001 - fall back to the search's own pick
            logger.warning("reference_selector_failed error=%s", type(exc).__name__)
    if not drafts:
        drafts = [QuoteDraft("", c.item_key, c.passages[0][0], c.passages[0][1], proposed_by="search")
                  for c in candidates if c.passages]
    for d in drafts:
        d.diagnosis_key = dk
    return drafts


def seed_drafts(seed: Mapping[str, Any], chunks: Mapping[str, KnowledgeChunk]) -> list[QuoteDraft]:
    """Curated quotes from a seed file ({diagnosis_key, items: {item: [{chunk_id, lines,...}]}})."""
    dk = str(seed["diagnosis_key"])
    drafts: list[QuoteDraft] = []
    for key, quotes in (seed.get("items") or {}).items():
        for pos, q in enumerate(quotes):
            chunk = chunks.get(q["chunk_id"])
            if chunk is None:
                raise ReferenceError(f"{key}: unknown chunk {q['chunk_id']}")
            drafts.append(QuoteDraft(dk, key, chunk, list(q["lines"]), proposed_by="manual:curated",
                                     note=q.get("note"), section=q.get("section"), position=pos))
    return drafts
