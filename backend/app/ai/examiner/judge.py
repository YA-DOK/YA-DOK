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
* management: which expected steps the submitted plan covers, whether the plan
  is right for the diagnosis by standard guidance (credited with verified
  quotes, so a concrete correct plan counts even when the case's own expected
  steps are generic), and whether it contains anything unsafe.

The same call also writes a short coaching note in the report language (this
replaces the separate summary call: one LLM call per evaluation) and, for an
Arabic report, translates the case's teaching points.  Translations are cached
per text and verdicts per session, so switching the report language does not
re-run the judge.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .contracts import DomainItem
from .history_topics import _normalize, topics_in_question

logger = logging.getLogger(__name__)

JUDGE_COMMUNICATION: dict[str, str] = {
    # Same ids and labels as the rules (matrix.communication_items), which are
    # only the fallback: the judge understands any wording or dialect.
    "greeting": "Greeted the caregiver / introduced self",
    "open_question": "Opened with an open-ended question",
    "identity": "Confirmed the child's identity (name / age)",
    "empathy": "Acknowledged the caregiver's worry or feelings",
    "plain_language": "Used plain language the caregiver could follow (no unexplained jargon)",
    "explained_next_steps": "Explained to the caregiver what happens next (examination, tests or plan)",
}
# Items the rules also check (matrix.communication_items).
RULE_CHECKED_COMMUNICATION = ("greeting", "open_question", "identity")
_VERDICTS = ("correct", "partially_correct", "incorrect")
_PLAN_VERDICTS = ("appropriate", "partly_appropriate", "inappropriate")
# plain_language needs this many student turns to be judged at all.
PLAIN_LANGUAGE_MIN_TURNS = 3
# The open question should come among the first student turns.
OPEN_QUESTION_WINDOW = 3
WHOLE_CONVERSATION = "(whole conversation)"
# Process-wide caches.  Teaching points are fixed per case, so each is
# translated once; verdicts are kept per session so a language switch reuses them.
TEACHING_POINTS_AR: dict[str, str] = {}
_VERDICT_CACHE: dict[str, JudgeResult] = {}
_VERDICT_CACHE_SIZE = 256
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
    language: str = "en"
    # English teaching points still needing an Arabic translation (Arabic report only).
    teaching_points: list[str] = field(default_factory=list)
    # What the student examined / ordered before the plan, with the results
    # ({"name", "result", "kind"}), so feedback never asks for what was done.
    findings: list[dict[str, str]] = field(default_factory=list)
    # Reviewed guideline quote(s) for the case's management (reference library).
    management_reference: list[str] = field(default_factory=list)
    # The child's real examination findings and severity (from the case), so the
    # plan is judged against the child, not against what the student happened to examine.
    child_condition: dict[str, Any] = field(default_factory=dict)


@dataclass
class JudgeResult:
    history: dict[str, str] = field(default_factory=dict)  # item id -> verified quote
    communication: list[DomainItem] = field(default_factory=list)
    diagnosis_verdict: str | None = None
    diagnosis_reason: str = ""
    management_steps: list[tuple[str, bool, str]] = field(default_factory=list)
    # Is the plan right for the reference diagnosis by standard paediatric
    # guidance (WHO/IMCI), whatever the case's own expected steps say?
    plan_verdict: str | None = None  # appropriate | partly_appropriate | inappropriate
    plan_reason: str = ""
    plan_items: list[tuple[str, str]] = field(default_factory=list)  # (verified plan quote, why)
    # The plan standard guidance recommends for this child's findings (report language).
    plan_expected: str = ""
    unsafe_quote: str = ""
    unsafe_reason: str = ""
    dropped_quotes: int = 0
    # History items whose information the caregiver gave without being asked.
    caregiver_told: set[str] = field(default_factory=set)
    coaching: dict[str, str] = field(default_factory=dict)  # language -> note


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
             "what_to_ask": it.get("teaching_point") or "", "essential": it.get("relevance") == "essential"}
            for it in inp.history_items
        ],
        "communication_items": JUDGE_COMMUNICATION,
        "student_turn_count": len(inp.turns),
        "examinations_and_tests_done_before_plan": inp.findings[:30],
        "child_condition": inp.child_condition,
        "diagnosis": {
            "reference": inp.expected_diagnosis,
            "accepted_synonyms": inp.diagnosis_synonyms,
            "differentials": inp.differentials[:6],
            "submitted": inp.submitted_diagnosis,
        },
        "management": {"expected_steps": inp.expected_management, "submitted_plan": inp.submitted_plan,
                       "reference_diagnosis": inp.expected_diagnosis,
                       "guideline_reference": inp.management_reference[:3]},
        "report_language": "Arabic (simple Modern Standard Arabic)" if inp.language == "ar" else "English",
    }
    if inp.teaching_points:
        payload["teaching_points_to_translate"] = inp.teaching_points
    schema = {
        "history": [{"item_id": "str", "asked": True, "turn": 1, "quote": "student's exact words"}],
        "caregiver_told": [{"item_id": "str", "turn": 1}],
        "communication": [{"item_id": "str", "done": True, "turn": 1, "quote": "student's exact words"}],
        "diagnosis": {"verdict": "correct|partially_correct|incorrect", "reason": "one short sentence"},
        "management": [{"step": "expected step, copied", "covered": True, "quote": "exact words from the plan"}],
        "unsafe_management": {"present": False, "quote": "exact words from the plan", "reason": "str"},
        "plan_appropriateness": {
            "verdict": "appropriate|partly_appropriate|inappropriate",
            "appropriate_items": [{"quote": "exact words from the plan", "why": "short reason, report_language"}],
            "reason": "one short sentence in report_language",
            "expected_plan": "one sentence in report_language: the plan guidance recommends for THIS child",
        },
        "coaching": "1-2 sentences of feedback for the student, in report_language, no numbers or scores",
    }
    if inp.teaching_points:
        schema["teaching_points_ar"] = ["Arabic translation of each teaching_points_to_translate, same order"]
    system = (
        "You grade a medical student's simulated paediatric encounter. The student may write English, "
        "Arabic, Egyptian Arabic, Arabizi or a mix; judge meaning, not language.\n"
        "Rules:\n"
        "- history: asked=true ONLY if the student's own question explicitly asks about that item. "
        "Information the caregiver volunteered does not count. A broad opening question "
        "('what brings you here?') counts only for the chief complaint.\n"
        "- caregiver_told: every history item whose information the caregiver's answer gave although "
        "the student's question of that turn did not ask about it (e.g. onset and cough told in "
        "answer to 'what is wrong?').\n"
        "- communication greeting / open_question / identity: judge meaning in any dialect or language. "
        "open_question = within the first three turns, a question inviting the caregiver to describe the "
        "problem in her own words ('ايه المشكلة؟', 'بنتك مالها؟', 'بتشتكي من ايه؟', 'خير؟', "
        "'what brings you in?'); a question naming a symptom ('عندها كحة؟') is closed. identity = the "
        "student asked or confirmed the child's name or age.\n"
        "- Every true item needs 'turn' and a 'quote' copied character-for-character from that "
        "student turn (not from the caregiver). No quote, no credit.\n"
        "- communication plain_language is about the WHOLE conversation, not one turn: done=true if no "
        "student turn uses unexplained medical jargon with the caregiver (no quote needed); if done=false, "
        "quote the turn with the jargon.\n"
        "- diagnosis: 'correct' if the submitted diagnosis names the same condition as the reference "
        "(any language or wording); 'partially_correct' if it is a listed differential or a broader/"
        "narrower form; otherwise 'incorrect'. Empty submission is 'incorrect'.\n"
        "- management: for each expected step, covered=true only if the plan contains that intervention, "
        "in any language or wording (Arabic 'أوكسجين' covers giving oxygen; 'حجز' (admission) covers "
        "escalating care); quote the plan's own words. Steps that are assessments ('assess', 'evaluate', "
        "'check', 'measure') are graded from the examination, not the plan: set covered=false for them. "
        "unsafe_management.present=true only for an instruction that directly harms this child: a "
        "contraindicated drug, a dangerous dose or route, or withholding care the child needs now. "
        "Over-treatment (ICU, broader or IV antibiotics, extra tests, admission when not needed) is NOT "
        "unsafe_management: grade it in plan_appropriateness as 'inappropriate'.\n"
        "- plan_appropriateness: judge the submitted plan on its own merits for reference_diagnosis in this "
        "child, by standard paediatric guidance (WHO pocket book / IMCI), against child_condition (the "
        "child's real findings). Examinations the student skipped are graded elsewhere: do not lower the "
        "plan for them, and do not ask the plan to describe assessments: 'appropriate' if its concrete "
        "steps are correct first-line care (e.g. oxygen for low SpO2, an indicated antibiotic, admission "
        "when indicated), 'partly_appropriate' if some are correct and something important is missing, "
        "'inappropriate' if it is wrong for the diagnosis. Judge it against THIS child's results in "
        "examinations_and_tests_done_before_plan and against management.guideline_reference: a treatment "
        "the findings do not call for (e.g. oxygen when SpO2 is 90% or above, admission for non-severe "
        "disease) is not 'appropriate', and the reason says so plainly. A plan that leaves out the indicated "
        "first-line treatment (e.g. the antibiotic for pneumonia) is 'inappropriate', even if it contains a "
        "safe element. A plan built for severe disease when this child's findings are not severe (intensive "
        "care, intubation, IV broad-spectrum antibiotics) exposes the child to harm and is 'inappropriate'. "
        "List each correct concrete "
        "intervention in appropriate_items with the plan's exact words. expected_plan states, in one "
        "sentence, what guidance recommends for this child (drug, route, setting, follow-up). "
        "Empty plan: 'inappropriate'.\n"
        "- coaching: the single most useful advice about how the student talked to the caregiver and "
        "reasoned, written in report_language; never mention scores, percentages or counts. Base it only "
        "on the transcript, examinations_and_tests_done_before_plan and the plan: never tell the student "
        "to do something those show was done. For history, name only essential items the student did not "
        "ask. Write reasons in report_language too.\n"
        "- teaching_points_ar (only if teaching_points_to_translate is given): simple Modern Standard "
        "Arabic, keep drug names, units and medical abbreviations in English.\n"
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
    if start < 0:
        return None
    if end <= start:
        data = _close_truncated(text[start:])
        return data if isinstance(data, dict) else None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        data = _close_truncated(text[start:])
    return data if isinstance(data, dict) else None


def _close_truncated(text: str) -> dict[str, Any] | None:
    """A reply cut off by max_tokens: keep every complete value, close the brackets.

    The verdict keys come first in the schema, so a cut usually loses only the
    coaching note; parse_and_verify treats missing keys as "not given".
    """
    stack: list[str] = []
    in_str = escaped = False
    cut = -1  # end of the last complete value inside a container
    for i, ch in enumerate(text):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack:
                break
            stack.pop()
            cut = i
            if not stack:
                break
        elif ch == ",":
            cut = i - 1
    if not stack or cut < 0:
        return None
    head = text[:cut + 1].rstrip().rstrip(",")
    # Re-count what is still open at the cut and close it.
    opened: list[str] = []
    in_str = escaped = False
    for ch in head:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            opened.append("}" if ch == "{" else "]")
        elif ch in "}]" and opened:
            opened.pop()
    try:
        data = json.loads(head + "".join(reversed(opened)))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _flag(value: Any) -> bool:
    """A JSON boolean as models write it: true, "true", "yes", 1. Anything else is false
    (a plain bool() would read the string "false" as true)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return isinstance(value, (int, float)) and value == 1


def _turn(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _turn_text(inp: JudgeInput, turn: Any) -> str | None:
    turn = _turn(turn)
    if turn is not None and 1 <= turn <= len(inp.turns):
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


_OXYGEN_WORDS = re.compile(r"(spo2|saturation|sat|oxygen|أكسجين|الأكسجين|اكسجين|الاكسجين|تشبع)\W*$", re.IGNORECASE)


def _quotes_a_score(text: str) -> bool:
    """Scores, percentages or counts ("45%", "3 of 6"); an oxygen value ("SpO2 93%") is clinical."""
    if re.search(r"\bscores?\b|\bpercent|[\d٠-٩]+\s*(?:of|/|من)\s*[\d٠-٩]+", text, re.IGNORECASE):
        return True
    for m in re.finditer(r"(?:[\d٠-٩]+(?:[.,][\d٠-٩]+)?)\s*[%٪]", text):
        before = text[max(0, m.start() - 40):m.start()]
        for _ in range(2):  # "is below 90%"
            before = re.sub(r"(?:less than|below|above|over|under|of|is|was|at|:|=|>=?|<=?|كانت|كان|أقل من|أكثر من|فوق|تحت|اقل من|اكثر من|حوالي)\W*$",
                            "", before.rstrip(), flags=re.IGNORECASE).rstrip()
        if not _OXYGEN_WORDS.search(before):
            return True
    return False


def parse_and_verify(raw: str, inp: JudgeInput) -> JudgeResult | None:
    data = _extract_json(raw)
    if data is None:
        return None
    result = JudgeResult()
    known = {str(it.get("id")) for it in inp.history_items}
    for entry in data.get("history") or []:
        if not isinstance(entry, dict) or not _flag(entry.get("asked")):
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
        if not entry and item_id in RULE_CHECKED_COMMUNICATION:
            continue  # not answered: the rule's check of the same item stands
        if item_id == "plain_language":
            # Whole-conversation judgement: one greeting is no evidence of plain
            # language, so it needs a real conversation and quotes no single turn.
            if len(inp.turns) < PLAIN_LANGUAGE_MIN_TURNS or "done" not in entry:
                continue
            result.communication.append(DomainItem(
                item_id=item_id, label=label, done=_flag(entry.get("done")),
                evidence=WHOLE_CONVERSATION if _flag(entry.get("done")) else "", method="judge"))
            continue
        done = _flag(entry.get("done"))
        quote = _verified_student_quote(inp, entry.get("turn"), entry.get("quote")) if done else ""
        if done and not quote:
            result.dropped_quotes += 1
        if item_id == "open_question" and quote and (
                topics_in_question(quote)
                or not any(quote_in(quote, q) for q, _ in inp.turns[:OPEN_QUESTION_WINDOW])):
            # A late open question is not an opening; one that names a symptom
            # ("how is the cough?") is a focused question, whatever its form.
            quote = ""
        result.communication.append(DomainItem(
            item_id=item_id, label=label, done=bool(quote), evidence=quote[:160], method="judge"))
    for entry in data.get("caregiver_told") or []:
        if not isinstance(entry, dict):
            continue
        item_id, turn = str(entry.get("item_id") or ""), _turn(entry.get("turn"))
        if item_id in known and turn is not None and 1 <= turn <= len(inp.turns):
            result.caregiver_told.add(item_id)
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
        covered = _flag(entry.get("covered")) and quote_in(quote, inp.submitted_plan)
        result.management_steps.append((step, covered, quote if covered else ""))
    for step in inp.expected_management:
        if step not in seen:
            result.management_steps.append((step, False, ""))
    coaching = re.sub(r"\s+", " ", str(data.get("coaching") or "")).strip()
    # The score comes from code: drop a note that quotes a score (clinical values
    # such as "SpO2" or "93" are fine).
    if coaching and not _quotes_a_score(coaching):
        result.coaching[inp.language] = coaching[:400]
    translated = data.get("teaching_points_ar")
    if isinstance(translated, list) and len(translated) == len(inp.teaching_points):
        for en, ar in zip(inp.teaching_points, translated, strict=True):
            ar = str(ar or "").strip()
            if ar and re.search(r"[\u0600-\u06FF]", ar):
                TEACHING_POINTS_AR[en] = ar[:400]
    plan = data.get("plan_appropriateness") if isinstance(data.get("plan_appropriateness"), dict) else {}
    plan_verdict = str(plan.get("verdict") or "").strip().lower()
    if plan_verdict in _PLAN_VERDICTS and inp.submitted_plan.strip():
        result.plan_verdict = plan_verdict
        result.plan_reason = str(plan.get("reason") or "")[:240]
        result.plan_expected = re.sub(r"\s+", " ", str(plan.get("expected_plan") or "")).strip()[:240]
        for entry in plan.get("appropriate_items") or []:
            if not isinstance(entry, dict):
                continue
            quote = str(entry.get("quote") or "")
            if quote_in(quote, inp.submitted_plan):
                result.plan_items.append((quote[:120], str(entry.get("why") or "")[:160]))
            else:
                result.dropped_quotes += 1
        if plan_verdict != "inappropriate" and not result.plan_items:
            result.plan_verdict = None  # "appropriate" with nothing verifiable is not credited
    unsafe = data.get("unsafe_management") if isinstance(data.get("unsafe_management"), dict) else {}
    if _flag(unsafe.get("present")) and quote_in(str(unsafe.get("quote") or ""), inp.submitted_plan):
        result.unsafe_quote = str(unsafe.get("quote"))[:200]
        result.unsafe_reason = str(unsafe.get("reason") or "")[:240]
    return result


def verdict_key(session_id: str, version: str, inp: JudgeInput) -> str:
    blob = json.dumps([inp.turns, inp.submitted_diagnosis, inp.submitted_plan], ensure_ascii=False)
    return f"{session_id}:{version}:{hashlib.sha256(blob.encode()).hexdigest()[:16]}"


def cached_verdict(key: str) -> JudgeResult | None:
    return _VERDICT_CACHE.get(key)


def remember_verdict(key: str, result: JudgeResult) -> None:
    if len(_VERDICT_CACHE) >= _VERDICT_CACHE_SIZE:
        _VERDICT_CACHE.pop(next(iter(_VERDICT_CACHE)))
    _VERDICT_CACHE[key] = result


async def translate_teaching_points(llm: Any, texts: list[str]) -> None:
    """Translation-only call, run beside the judge (and alone when a cached verdict is reused)."""
    if llm is None or not texts:
        return
    messages = [
        {"role": "system", "content": (
            "Translate each paediatric teaching point into simple Modern Standard Arabic. Keep drug "
            "names, units and medical abbreviations in English. Reply with JSON only: "
            '{"teaching_points_ar": ["...", ...]} in the same order.')},
        {"role": "user", "content": json.dumps(texts, ensure_ascii=False)},
    ]
    budget = float(getattr(llm, "timeout", None) or 30.0) * 1.2 + 1.0
    try:
        raw = await asyncio.wait_for(
            llm.generate(messages, temperature=0, max_tokens=90 * len(texts) + 200), timeout=budget)
    except Exception as exc:  # noqa: BLE001 - optional: English teaching points remain
        logger.warning("evaluator_translation_failed error=%s", type(exc).__name__)
        return
    data = _extract_json(raw) or {}
    translated = data.get("teaching_points_ar")
    if isinstance(translated, list) and len(translated) == len(texts):
        for en, ar in zip(texts, translated, strict=True):
            ar = str(ar or "").strip()
            if ar and re.search(r"[\u0600-\u06FF]", ar):
                TEACHING_POINTS_AR[en] = ar[:400]


async def run_judge(llm: Any, inp: JudgeInput, *, max_tokens: int = 3200) -> JudgeResult | None:
    """One structured call; None on any failure (the evaluator then uses rules only).

    Teaching-point translation is a separate call (translate_teaching_points), run
    at the same time by the evaluator, so this reply stays short and fast.
    """
    if llm is None or not (inp.turns or inp.submitted_diagnosis or inp.submitted_plan):
        return None
    max_tokens += 60 * len(inp.teaching_points)
    messages = build_messages(inp)

    async def call() -> str:
        try:
            return await llm.generate(messages, temperature=0, max_tokens=max_tokens,
                                      response_format={"type": "json_object"})
        except (TimeoutError, httpx.TimeoutException, httpx.TransportError):
            raise  # slow or unreachable: a second try would only double the wait
        except Exception:  # noqa: BLE001 - some models reject response_format; retry plain once
            return await llm.generate(messages, temperature=0, max_tokens=max_tokens)

    # One budget for the whole judge step, retry included: the student never
    # waits more than this for the AI layer (the rules report needs no LLM).
    budget = float(getattr(llm, "timeout", None) or 30.0) * 1.2 + 1.0
    started = time.monotonic()
    try:
        raw = await asyncio.wait_for(call(), timeout=budget)
    except Exception as exc:  # noqa: BLE001 - the judge is optional by design
        logger.warning("evaluator_judge_failed error=%s seconds=%.1f",
                       type(exc).__name__, time.monotonic() - started)
        return None
    logger.info("evaluator_judge_ok seconds=%.1f", time.monotonic() - started)
    usage = getattr(llm, "last_usage", None) or {}
    finish = getattr(llm, "last_finish_reason", None)
    logger.info("evaluator_judge_reply finish=%s chars=%d completion_tokens=%s reasoning_tokens=%s",
                finish, len(raw or ""), usage.get("completion_tokens"),
                (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"))
    result = parse_and_verify(raw, inp)
    if result is None:
        # The reply holds case text and the student's words, no secrets: a short
        # head and tail are enough to see why it could not be read.
        text = (raw or "").replace("\n", " ")
        logger.warning("evaluator_judge_unparseable finish=%s head=%r tail=%r", finish, text[:160], text[-160:])
    elif result.dropped_quotes:
        logger.info("evaluator_judge_dropped_quotes count=%d", result.dropped_quotes)
    return result


def judge_from_settings(model: str | None = None) -> Any | None:
    """The configured judge (OpenRouter); None (rules only) without a key, a model, or when disabled."""
    from app.ai.llm.openrouter import OpenRouterProvider
    from app.core.config import settings

    model = (model or settings.evaluator_judge_model).strip()
    if settings.evaluator_judge_enabled and settings.openrouter_api_key.strip() and model:
        return OpenRouterProvider(model=model, timeout=settings.evaluator_judge_timeout_seconds)
    return None
