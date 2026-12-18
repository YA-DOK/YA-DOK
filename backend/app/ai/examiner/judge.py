"""Optional LLM judge for the parts rules cannot read (Phase 3, 2026-12-18).

One call per session with a cheap model.  The judge never gives a score: it
marks rubric items done/missed and must quote the student's own words for each
one.  Code checks every quote against the transcript (or the submitted plan)
and drops any item whose quote is not found, then the matrix scores the result.
With no API key, or on any error, the evaluator runs on rules alone.

What it judges:
* history: was each blueprint history item explicitly asked by the student
  (a fact the caregiver volunteered does not count; this closes the
  "What brings you here?" gap);
* communication: empathy, plain language, explaining next steps;
* diagnosis: is the submitted diagnosis the same condition as the reference,
  in any language or wording;
* management: which expected steps the submitted plan covers, and whether it
  contains anything unsafe.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .contracts import DomainItem
from .history_topics import _normalize

logger = logging.getLogger(__name__)

JUDGE_COMMUNICATION: dict[str, str] = {
    "empathy": "Acknowledged the caregiver's worry or feelings",
    "plain_language": "Used plain language the caregiver could follow (no unexplained jargon)",
    "explained_next_steps": "Explained to the caregiver what happens next (examination, tests or plan)",
}
_VERDICTS = ("correct", "partially_correct", "incorrect")
_MAX_TURNS = 60


@dataclass
class JudgeInput:
    turns: list[tuple[str, str]]  # (student question, caregiver answer)
    history_items: list[dict[str, Any]]
    expected_diagnosis: str | None
    diagnosis_synonyms: list[str]
    differentials: list[str]
    submitted_diagnosis: str
    expected_management: list[str]
    submitted_plan: str


@dataclass
class JudgeResult:
    history: dict[str, str] = field(default_factory=dict)  # item id -> verified quote
    communication: list[DomainItem] = field(default_factory=list)
    diagnosis_verdict: str | None = None
    diagnosis_reason: str = ""
    management_steps: list[tuple[str, bool, str]] = field(default_factory=list)
    unsafe_quote: str = ""
    unsafe_reason: str = ""
    dropped_quotes: int = 0


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", " ", _normalize(text or "")).strip()


def quote_in(quote: str, text: str) -> bool:
    q = _squash(quote)
    return len(q) >= 3 and q in _squash(text)


def build_messages(inp: JudgeInput) -> list[dict[str, str]]:
    payload = {
        "transcript": [
            {"turn": i + 1, "student": q, "caregiver": a[:300]}
            for i, (q, a) in enumerate(inp.turns[:_MAX_TURNS])
        ],
        "history_items": [
            {"item_id": it.get("id"), "topic": str(it.get("category") or "").replace("_", " "),
             "what_to_ask": it.get("teaching_point") or ""}
            for it in inp.history_items
        ],
        "communication_items": JUDGE_COMMUNICATION,
        "diagnosis": {
            "reference": inp.expected_diagnosis,
            "accepted_synonyms": inp.diagnosis_synonyms,
            "differentials": inp.differentials[:6],
            "submitted": inp.submitted_diagnosis,
        },
        "management": {"expected_steps": inp.expected_management, "submitted_plan": inp.submitted_plan},
    }
    schema = {
        "history": [{"item_id": "str", "asked": "bool", "turn": "int", "quote": "student's exact words"}],
        "communication": [{"item_id": "str", "done": "bool", "turn": "int", "quote": "student's exact words"}],
        "diagnosis": {"verdict": "correct|partially_correct|incorrect", "reason": "one short sentence"},
        "management": [{"step": "expected step, copied", "covered": "bool", "quote": "exact words from the plan"}],
        "unsafe_management": {"present": "bool", "quote": "exact words from the plan", "reason": "str"},
    }
    system = (
        "You grade a medical student's simulated paediatric encounter. The student may write English, "
        "Arabic, Egyptian Arabic, Arabizi or a mix; judge meaning, not language.\n"
        "Rules:\n"
        "- history: asked=true ONLY if the student's own question explicitly asks about that item. "
        "Information the caregiver volunteered does not count. A broad opening question "
        "('what brings you here?') counts only for the chief complaint.\n"
        "- Every true item needs 'turn' and a 'quote' copied character-for-character from that "
        "student turn (not from the caregiver). No quote, no credit.\n"
        "- diagnosis: 'correct' if the submitted diagnosis names the same condition as the reference "
        "(any language or wording); 'partially_correct' if it is a listed differential or a broader/"
        "narrower form; otherwise 'incorrect'. Empty submission is 'incorrect'.\n"
        "- management: for each expected step, covered=true only if the plan contains it; quote the plan. "
        "unsafe_management.present=true only for a clearly harmful or contraindicated instruction.\n"
        "- Do not grade anything else and do not give scores. Reply with JSON only, matching this shape: "
        + json.dumps(schema)
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _extract_json(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _turn_text(inp: JudgeInput, turn: Any) -> str | None:
    if isinstance(turn, int) and 1 <= turn <= len(inp.turns):
        return inp.turns[turn - 1][0]
    return None


def _verified_student_quote(inp: JudgeInput, turn: Any, quote: Any) -> str:
    quote = str(quote or "")
    own = _turn_text(inp, turn)
    if own is not None and quote_in(quote, own):
        return quote
    # Wrong turn number but the words are the student's: accept.
    for q, _ in inp.turns:
        if quote_in(quote, q):
            return quote
    return ""


def parse_and_verify(raw: str, inp: JudgeInput) -> JudgeResult | None:
    data = _extract_json(raw)
    if data is None:
        return None
    result = JudgeResult()
    known = {str(it.get("id")) for it in inp.history_items}
    for entry in data.get("history") or []:
        if not isinstance(entry, dict) or not entry.get("asked"):
            continue
        item_id = str(entry.get("item_id") or "")
        if item_id not in known:
            continue
        quote = _verified_student_quote(inp, entry.get("turn"), entry.get("quote"))
        if quote:
            result.history.setdefault(item_id, quote)
        else:
            result.dropped_quotes += 1
    comm = {str(e.get("item_id")): e for e in data.get("communication") or [] if isinstance(e, dict)}
    for item_id, label in JUDGE_COMMUNICATION.items():
        entry = comm.get(item_id) or {}
        quote = _verified_student_quote(inp, entry.get("turn"), entry.get("quote")) if entry.get("done") else ""
        if entry.get("done") and not quote:
            result.dropped_quotes += 1
        result.communication.append(DomainItem(
            item_id=item_id, label=label, done=bool(quote), evidence=quote[:160], method="judge"))
    diag = data.get("diagnosis") if isinstance(data.get("diagnosis"), dict) else {}
    verdict = str(diag.get("verdict") or "").strip().lower()
    if verdict in _VERDICTS and inp.submitted_diagnosis.strip():
        result.diagnosis_verdict = verdict
        result.diagnosis_reason = str(diag.get("reason") or "")[:240]
    expected = {_squash(s): s for s in inp.expected_management}
    seen: set[str] = set()
    for entry in data.get("management") or []:
        if not isinstance(entry, dict):
            continue
        step = expected.get(_squash(str(entry.get("step") or "")))
        if step is None or step in seen:
            continue
        seen.add(step)
        quote = str(entry.get("quote") or "")
        covered = bool(entry.get("covered")) and quote_in(quote, inp.submitted_plan)
        result.management_steps.append((step, covered, quote if covered else ""))
    for step in inp.expected_management:
        if step not in seen:
            result.management_steps.append((step, False, ""))
    unsafe = data.get("unsafe_management") if isinstance(data.get("unsafe_management"), dict) else {}
    if unsafe.get("present") and quote_in(str(unsafe.get("quote") or ""), inp.submitted_plan):
        result.unsafe_quote = str(unsafe.get("quote"))[:200]
        result.unsafe_reason = str(unsafe.get("reason") or "")[:240]
    return result


async def run_judge(llm: Any, inp: JudgeInput, *, max_tokens: int = 1400) -> JudgeResult | None:
    """One structured call; None on any failure (the evaluator then uses rules only)."""
    if llm is None or not (inp.turns or inp.submitted_diagnosis or inp.submitted_plan):
        return None
    messages = build_messages(inp)
    try:
        try:
            raw = await llm.generate(messages, temperature=0, max_tokens=max_tokens,
                                     response_format={"type": "json_object"})
        except Exception:  # noqa: BLE001 - some models reject response_format; retry plain once
            raw = await llm.generate(messages, temperature=0, max_tokens=max_tokens)
    except Exception as exc:  # noqa: BLE001 - the judge is optional by design
        logger.warning("evaluator_judge_failed error=%s", type(exc).__name__)
        return None
    result = parse_and_verify(raw, inp)
    if result is None:
        logger.warning("evaluator_judge_unparseable")
    elif result.dropped_quotes:
        logger.info("evaluator_judge_dropped_quotes count=%d", result.dropped_quotes)
    return result
