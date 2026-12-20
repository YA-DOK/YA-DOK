"""Automatic review of proposed reference quotes (an AI reviewer, measured first).

The reviewer reads each proposed quote against its item the way a person does:
is it about this item, for this diagnosis itself (not a complication), and a
complete statement a student can read?  It answers approve/reject with a
confidence and a reason.

Two uses:

* ``measure``: compare the reviewer with the human decisions already made
  (approved/rejected by a person); nothing is written.  Turn automatic review
  on only when it agrees with them.
* ``apply``: for quotes still ``proposed``, an approve (or reject) with
  confidence >= the threshold is recorded as a review by "AI reviewer (<model>)"
  with its reason; anything less sure stays for a person.  Quotes are verbatim
  book lines either way (checked when stored), so the reviewer only judges
  relevance.  A person can reopen any automatic decision on the review page.

Settings: REFERENCE_REVIEWER_MODEL (openai/gpt-6.3-astra; empty = EVALUATOR_JUDGE_MODEL),
REFERENCE_AUTO_REVIEW (on), REFERENCE_AUTO_REVIEW_MIN_CONFIDENCE (0.9).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.models.reference_library import ReferenceLibraryEntry

from . import reference_library as lib

logger = logging.getLogger(__name__)

AI_REVIEWER = "AI reviewer"

REVIEWER_SYSTEM = (
    "You review evidence quotes for a pediatric clinical-skills evaluator. After a simulated case the "
    "student sees, under each item, one quote from a medical book as its reference. Judge each QUOTE as an "
    "experienced pediatrician would, using its CONTEXT (the book lines around it and its chapter/section) "
    "only to understand what the quote is about.\n"
    "APPROVE when the quote is a correct, relevant reference for the item for a child with this diagnosis: "
    "it states what to ask, look for, find, order, conclude or do for that item. It does NOT have to cover "
    "everything in the item description (that text is background); one clear relevant point is enough. A "
    "heading followed by its list (\"Chest X-ray: ... opacity ...\") or a short guideline question "
    "(\"Does the child have fever?\") is a complete, readable reference. Ordinary wording differences "
    "between books (\"> 40/min\" vs \"40 or more\") are not errors.\n"
    "REJECT when: the quote is about another item (e.g. symptom onset quoted for fever severity; an "
    "assessment or referral step quoted for the treatment plan, which must be treatment actions such as "
    "antibiotics, oxygen, fluids, supportive care); or, judged with its context, it describes a complication, "
    "a differential or another condition rather than this diagnosis (e.g. empyema or effusion signs for "
    "pneumonia); or it is unreadable: a figure caption, a table fragment, a cut sentence, a heading with no "
    "content; or it repeats the same lines as another quote of the same item; or it is wrong for the "
    "child's age.\n"
    "Give a calibrated confidence from 0 to 1 (use < 0.8 whenever a reasonable pediatrician could decide "
    "differently) and one short reason. Return JSON only."
)


@dataclass
class Verdict:
    approve: bool
    confidence: float
    reason: str


def reviewer_llm(model: str | None = None) -> Any | None:
    from app.ai.llm.openrouter import OpenRouterProvider
    from app.core.config import settings

    model = (model or settings.reference_reviewer_model or settings.evaluator_judge_model).strip()
    if not (settings.openrouter_api_key.strip() and model):
        return None
    return OpenRouterProvider(model=model, timeout=settings.reference_selector_timeout_seconds)


def _context(entry: ReferenceLibraryEntry, chunk_text: str | None, before: int = 4, after: int = 2) -> list[str]:
    """Book lines around the quote (same chunk), so "Distant bronchial breathing"
    is seen under its "Empyema" heading."""
    if not chunk_text:
        return []
    lines = [ln.strip() for ln in chunk_text.split("\n") if ln.strip()]
    wanted = [ln.strip() for ln in entry.lines]
    try:
        first = lines.index(wanted[0])
        last = lines.index(wanted[-1], first)
    except (ValueError, IndexError):
        return []
    return [*lines[max(0, first - before):first], "[QUOTE]", *lines[last + 1:last + 1 + after]]


def review_prompt(diagnosis: str, age_months: Any, entries: Sequence[ReferenceLibraryEntry],
                  descriptions: dict[str, str], chunk_texts: dict[str, str] | None = None) -> str:
    parts = [f"Diagnosis: {diagnosis}. Child age (months): {age_months}.", ""]
    for i, e in enumerate(entries, 1):
        where = f"{e.source_title}; chapter: {e.chapter or '-'}; section: {e.section or '-'}; p.{e.page_start}"
        parts.append(f"QUOTE {i} for ITEM {e.item_key}: {descriptions.get(e.item_key, e.item_key)}")
        parts.append(f"  from {where}")
        parts.extend(f"    | {ln}" for ln in e.lines)
        context = _context(e, (chunk_texts or {}).get(e.chunk_id))
        if context:
            parts.append("  CONTEXT:")
            parts.extend(f"    : {ln}" for ln in context)
        parts.append("")
    parts.append('Answer: {"quotes": {"<n>": {"verdict": "approve" or "reject", "confidence": <0-1>, '
                 '"reason": "<short>"}}}')
    return "\n".join(parts)


def parse_review(text: str, count: int) -> dict[int, Verdict]:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        return {}
    quotes = data.get("quotes") if isinstance(data, dict) else None
    verdicts: dict[int, Verdict] = {}
    for key, value in (quotes or {}).items():
        try:
            n = int(key)
            confidence = float(value.get("confidence"))
        except (TypeError, ValueError, AttributeError):
            continue
        verdict = str(value.get("verdict", "")).lower()
        if 1 <= n <= count and verdict in ("approve", "reject") and 0 <= confidence <= 1:
            verdicts[n] = Verdict(verdict == "approve", confidence, str(value.get("reason") or "")[:300])
    return verdicts


def item_descriptions(blueprint: dict[str, Any]) -> dict[str, str]:
    from .labels import item_label

    gt = blueprint.get("ground_truth") or {}
    fd = gt.get("final_diagnosis") or {}
    diagnosis = str(fd.get("label") if isinstance(fd, dict) else fd or "")
    out = {
        lib.DIAGNOSIS_KEY: f"Final diagnosis: {diagnosis}",
        lib.MANAGEMENT_KEY: f"Treatment and management of {diagnosis}",
    }
    for key, _category, item in lib.case_items(blueprint):
        teaching = str(item.get("teaching_point") or "")
        out[key] = f"{item_label(str(item['id']), item)}. {teaching}".strip()
    return out


def review_entries(entries: Sequence[ReferenceLibraryEntry], blueprint: dict[str, Any], llm: Any,
                   *, batch: int = 25, chunk_texts: dict[str, str] | None = None) -> dict[str, Verdict]:
    """Verdict per entry id (entries the model skipped are left out)."""
    gt = blueprint.get("ground_truth") or {}
    fd = gt.get("final_diagnosis") or {}
    diagnosis = str(fd.get("label") if isinstance(fd, dict) else fd or "")
    age = (blueprint.get("patient") or {}).get("age_months")
    descriptions = item_descriptions(blueprint)
    out: dict[str, Verdict] = {}
    for start in range(0, len(entries), batch):
        part = list(entries[start:start + batch])
        prompt = review_prompt(diagnosis, age, part, descriptions, chunk_texts)
        text = asyncio.run(llm.generate(
            [{"role": "system", "content": REVIEWER_SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0, max_tokens=200 + 120 * len(part)))
        for n, verdict in parse_review(text, len(part)).items():
            out[part[n - 1].id] = verdict
    return out


def _human_reviewed(e: ReferenceLibraryEntry) -> bool:
    return e.status in ("approved", "rejected") and bool(e.reviewer_name) \
        and not str(e.reviewer_name).startswith((AI_REVIEWER, "automatic"))


def _chunk_texts(db: Any, entries: Sequence[ReferenceLibraryEntry]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for cid in {e.chunk_id for e in entries}:
        chunk = lib.chunk_from_db(db, cid)
        if chunk is not None:
            texts[cid] = chunk.text
    return texts


# Automatic review may be turned on only when the reviewer reaches this against
# human decisions and never approved a quote a person rejected.
READY_AGREEMENT = 0.95


def measure(db: Any, diagnosis_key: str, blueprint: dict[str, Any], llm: Any) -> dict[str, Any]:
    """The reviewer against the human decisions; writes nothing.

    A quote a person rejected only because it repeats an approved quote of the
    same item is left out (that is not a judgement of its content)."""
    from sqlalchemy import select

    reviewed = [e for e in db.scalars(select(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key == diagnosis_key)) if _human_reviewed(e)]
    approved_lines: dict[str, set[str]] = {}
    for e in reviewed:
        if e.status == "approved":
            approved_lines.setdefault(e.item_key, set()).update(lib.clean_lines(e.lines))
    entries = [e for e in reviewed if not (
        e.status == "rejected" and lib._repeats(lib.clean_lines(e.lines), approved_lines.get(e.item_key, set())))]
    verdicts = review_entries(entries, blueprint, llm, chunk_texts=_chunk_texts(db, entries))
    rows = []
    for e in entries:
        v = verdicts.get(e.id)
        rows.append({
            "item": e.item_key, "human": e.status, "ai": None if v is None else ("approved" if v.approve else "rejected"),
            "confidence": None if v is None else v.confidence, "reason": None if v is None else v.reason,
            "line": e.lines[0][:70],
        })
    answered = [r for r in rows if r["ai"] is not None]
    agree = sum(r["ai"] == r["human"] for r in answered)
    false_approvals = sum(r["ai"] == "approved" and r["human"] == "rejected" for r in answered)
    agreement = round(agree / len(answered), 3) if answered else None
    return {"human_decisions": len(rows), "duplicates_skipped": len(reviewed) - len(entries),
            "answered": len(answered), "agree": agree, "agreement": agreement,
            "false_approvals": false_approvals,
            "false_rejections": sum(r["ai"] == "rejected" and r["human"] == "approved" for r in answered),
            "ready": agreement is not None and agreement >= READY_AGREEMENT and false_approvals == 0
            and len(answered) == len(rows),
            "rows": rows}


def apply(db: Any, diagnosis_key: str, blueprint: dict[str, Any], llm: Any, *,
          min_confidence: float, model: str) -> dict[str, int]:
    """Review the quotes still ``proposed``; sure verdicts are recorded."""
    from sqlalchemy import select

    entries = list(db.scalars(select(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key.in_([diagnosis_key, lib.GENERIC_DIAGNOSIS]),
        ReferenceLibraryEntry.status == "proposed")))
    items = set(item_descriptions(blueprint))
    # An item that already has an approved quote keeps it; extra suggestions wait for a person.
    approved = {e.item_key for e in db.scalars(select(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key.in_([diagnosis_key, lib.GENERIC_DIAGNOSIS]),
        ReferenceLibraryEntry.status == "approved"))}
    entries = [e for e in entries if e.item_key in items and e.item_key not in approved]
    verdicts = review_entries(entries, blueprint, llm, chunk_texts=_chunk_texts(db, entries))
    # One automatic approval per item: the surest; other approvable ones wait.
    best: dict[str, str] = {}
    for e in entries:
        v = verdicts.get(e.id)
        if v is not None and v.approve and v.confidence >= min_confidence:
            current = best.get(e.item_key)
            if current is None or v.confidence > verdicts[current].confidence:
                best[e.item_key] = e.id
    counts = {"approved": 0, "rejected": 0, "left_for_a_person": 0}
    for e in entries:
        v = verdicts.get(e.id)
        if v is not None and v.approve and best.get(e.item_key) not in (None, e.id):
            counts["left_for_a_person"] += 1  # a surer quote of this item was approved
            continue
        if v is None or v.confidence < min_confidence:
            counts["left_for_a_person"] += 1
            if v is not None:
                e.note = f"AI reviewer unsure ({v.confidence:.2f}): {v.reason}"[:500]
            continue
        e.status = "approved" if v.approve else "rejected"
        e.reviewer_user_id = None
        e.reviewer_name = f"{AI_REVIEWER} ({model}, {v.confidence:.2f})"[:200]
        e.reviewed_at = datetime.now(UTC)
        e.note = v.reason or e.note
        counts[e.status] += 1
    db.commit()
    lib.clear_cache()
    return counts
