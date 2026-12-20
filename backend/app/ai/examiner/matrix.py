"""The approved evaluation matrix (Ashraf, 2026-12-11).

Six domains with fixed weights, critical errors that fail the attempt whatever
the score, and review flags that say when the case itself needs a clinician
before its grade can be trusted.  Every domain score is computed here, in code;
the optional LLM judge (judge.py) only marks items done/missed with a quote that
is checked against the transcript before it counts.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .contracts import (
    CriticalError,
    DiagnosisEvaluation,
    DomainItem,
    DomainScore,
    EvaluatedAction,
    MissedExpectedAction,
    ReviewFlag,
)
from .history_topics import _normalize, topics_in_question

DOMAIN_WEIGHTS: dict[str, float] = {
    "communication": 15.0,
    "history": 25.0,
    "examination": 15.0,
    "investigations": 15.0,
    "diagnosis": 20.0,
    "management": 10.0,
}
DOMAIN_LABELS: dict[str, str] = {
    "communication": "Communication",
    "history": "History Taking",
    "examination": "Physical Examination",
    "investigations": "Investigations",
    "diagnosis": "Diagnosis & Clinical Reasoning",
    "management": "Management Plan",
}
DOMAIN_CATEGORIES: dict[str, tuple[str, ...]] = {
    "history": ("history_taking",),
    "examination": ("physical_examination", "reassessment"),
    "investigations": ("laboratory_tests", "imaging"),
    "diagnosis": ("final_diagnosis",),
    "management": ("treatments_and_management",),
}
# Score needed to pass when there is no critical error.  Provisional: to be
# confirmed by the clinical supervisors together with the critical-error list.
PASS_MARK = 60.0

# --- Communication (deterministic part) -------------------------------------

_GREETING = re.compile(
    r"\b(hello|hi|hey|good (morning|afternoon|evening)|welcome|my name is|i am dr|i'm dr|i'm the doctor"
    r"|i am the doctor)\b"
    r"|(السلام عليكم|سلام عليكم|اهلا|أهلا|مرحبا|صباح الخير|مساء الخير|ازيك|إزيك|ازيكم|انا الدكتور|انا دكتور"
    r"|معاكي الدكتور|معاك الدكتور|اتفضلي|اتفضل)"
)
_OPEN_QUESTION = re.compile(
    r"\b(what brings|what brought|how can i help|what can i do for you|tell me what"
    # "tell me about her" opens; "tell me about the cough" names a symptom (focused, not the opening).
    r"|tell me about (her|him|your (daughter|son|child|baby|kid))(?=\s*[?.!]|\s*$)"
    r"|what (is|seems to be) the (problem|matter|issue)|what happened|what's wrong|how is she|how is he)\b"
    r"|(ايه اللي جابك|ايه اللي جابكم|ايه اللي جابها|ايه اللي جابه|ايه المشكله|مالها|ماله|مالك|خير ان شاء الله"
    r"|خير يا|احكيلي|احكي لي|قوليلي|قولي ايه|بتشتكي من ايه|بيشتكي من ايه|بتشتكي من إيه|شكوتها|الشكوى|ايه الحكايه"
    r"|حصل ايه|اقدر اساعدك|ازاي اقدر اساعد"
    # Modern Standard Arabic.
    r"|ما (?:الذي|اللذي|الي) (?:اتى|اتي|جاء|احضر)\s*(?:بكم|بك|بها|به|كم)|ما المشكله|مم تشكو|مما تشكو|ماذا تشكو|ماذا حدث"
    r"|ما الامر|كيف يمكنني مساعدتك|كيف استطيع مساعدتك)"
    # Arabizi / Franco-Arabic.
    r"|\b(malha|maleha|malhash|eh el ?moshkela|eih el ?moshkela|eh elly gabko|eh elli gabko|gabkom eh"
    r"|bteshteki (men|b) ?eh|btshteki (men|b) ?eh|e7kili|ehkili|7aslaha eh|7asal eh)\b"
    # "بنتك بتشتكي؟" with nothing after the verb asks for the complaint itself;
    # "بتشتكي من كحه؟" names a symptom and is a closed question.
    # "بتشتكي بايه / ب ايه / من ايه / من إيه" asks the same thing.
    r"|(بتشتكي|بيشتكي|بتشتكو|بتشتكوا|شاكيه|شاكي)\s*(?:(?:من|ب)\s*)?(?:ايه|ايش|اي)?\s*(?:يا\s+\S+\s*)?(?:[؟?]|$)"
)
_IDENTITY = re.compile(
    r"\b(name|how old|age|years old|months old)\b"
    r"|(اسمها|اسمه|اسمك|اسم البنت|اسم الولد|اسم الطفل|عندها كام|عنده كام|عمرها|عمره|سنها|سنه كام|سنها كام)"
    r"|\b(esmaha|esmo|esmak|esmek|3ndaha kam|3andaha kam|3ando kam|3ndo kam|3omraha|3omro|sinaha|sennaha)\b"
)
COMMUNICATION_ADVICE: dict[str, str] = {
    "greeting": "greet the caregiver and introduce yourself",
    "open_question": "start with an open question (e.g. \"What brings you here today?\")",
    "identity": "confirm the child's name and age",
    # Judge-only items (judge.JUDGE_COMMUNICATION).
    "empathy": "acknowledge the caregiver's worry",
    "plain_language": "use plain words the caregiver understands",
    "explained_next_steps": "tell the caregiver what happens next",
}
_OPEN_WINDOW = 3  # the open question should come among the first student turns


def _norm(text: str) -> str:
    return _normalize(text or "")


def names_a_topic(question: str) -> bool:
    """A question that names a symptom or history topic ("how is the cough?") is
    focused, however open its form: it is never the opening open question."""
    return bool(topics_in_question(question or ""))


def is_open_question(question: str) -> bool:
    if names_a_topic(question):
        return False
    return bool(_OPEN_QUESTION.search(_norm(question)) or _OPEN_QUESTION.search(question or ""))


def communication_items(questions: list[str]) -> list[DomainItem]:
    """Deterministic communication checks on the student's own turns, in order."""
    norm = [_norm(q) for q in questions]

    def first(pattern: re.Pattern[str], window: int | None = None) -> str:
        for raw, text in list(zip(questions, norm, strict=True))[: window or len(norm)]:
            if pattern.search(text) or pattern.search(_norm(raw)):
                return raw.strip()[:160]
        return ""

    greeting = first(_GREETING, 2)
    opened = first(_OPEN_QUESTION, _OPEN_WINDOW)
    identity = first(_IDENTITY)
    return [
        DomainItem(item_id="greeting", label="Greeted the caregiver / introduced self",
                   done=bool(greeting), evidence=greeting),
        DomainItem(item_id="open_question", label="Opened with an open-ended question",
                   done=bool(opened), evidence=opened),
        DomainItem(item_id="identity", label="Confirmed the child's identity (name / age)",
                   done=bool(identity), evidence=identity),
    ]


# --- Domain scores -----------------------------------------------------------

VOLUNTEERED_EVIDENCE = "(mentioned by the caregiver, not explored)"
UNNECESSARY_EVIDENCE = "(not indicated for this case)"


def _items_for(domain: str, actions: list[EvaluatedAction], missed: list[MissedExpectedAction],
               history_evidence: dict[str, str], history_labels: dict[str, str]) -> list[DomainItem]:
    cats = DOMAIN_CATEGORIES[domain]
    items: list[DomainItem] = []
    if domain == "history":
        for item_id, question in history_evidence.items():
            items.append(DomainItem(item_id=item_id, label=history_labels.get(item_id) or item_id.replace("_", " "), done=True,
                                    evidence=question[:160]))
    else:
        for a in actions:
            if a.action_category not in cats or a.evaluation_status == "not_applicable":
                continue
            if a.evaluation_status == "unnecessary":
                # Shown, so a low score is explained (e.g. only unindicated tests ordered).
                items.append(DomainItem(item_id=a.item_id or a.action_id, label=a.action_name, done=False,
                                        evidence=UNNECESSARY_EVIDENCE))
                continue
            done = a.evaluation_status in ("approved", "partially_approved")
            evidence = ""
            if done:
                evidence = (a.related_findings or a.action_name)[:160]
            items.append(DomainItem(item_id=a.item_id or a.action_id, label=a.action_name, done=done,
                                    partial=a.evaluation_status == "partially_approved",
                                    evidence=evidence))
    for m in missed:
        if m.action_category in cats:
            items.append(DomainItem(item_id=m.item_id, label=m.action_name, done=False, partial=m.volunteered,
                                    evidence=VOLUNTEERED_EVIDENCE if m.volunteered else ""))
    return items


def domain_scores(
    *,
    raw: dict[str, tuple[float, float]],
    actions: list[EvaluatedAction],
    missed: list[MissedExpectedAction],
    communication: list[DomainItem],
    history_evidence: dict[str, str],
    coverage: dict[str, tuple[int, int]] | None = None,
    history_labels: dict[str, str] | None = None,
) -> list[DomainScore]:
    """Weighted domains; ``raw`` is earned/possible per action category.

    ``coverage`` is essential (done, total) per action category, as the
    summary reports it, so the matrix and the summary quote the same numbers.
    """
    coverage = coverage or {}
    domains: list[DomainScore] = []
    comm_done = sum(i.done for i in communication)
    domains.append(DomainScore(
        domain="communication", label=DOMAIN_LABELS["communication"],
        weight=DOMAIN_WEIGHTS["communication"],
        score_percent=round(100.0 * comm_done / len(communication), 1) if communication else 0.0,
        applicable=bool(communication), items=communication,
    ))
    for domain, cats in DOMAIN_CATEGORIES.items():
        earned = sum(raw.get(c, (0.0, 0.0))[0] for c in cats)
        possible = sum(raw.get(c, (0.0, 0.0))[1] for c in cats)
        applicable = possible > 0
        cov = [coverage[c] for c in cats if c in coverage]
        domains.append(DomainScore(
            domain=domain, label=DOMAIN_LABELS[domain], weight=DOMAIN_WEIGHTS[domain],
            score_percent=round(100.0 * earned / possible, 1) if applicable else 0.0,
            applicable=applicable,
            items=_items_for(domain, actions, missed, history_evidence, history_labels or {}),
            categories=list(cats),
            essential_done=sum(d for d, _ in cov) if cov else None,
            essential_total=sum(t for _, t in cov) if cov else None,
        ))
    return domains


def weighted_overall(domains: list[DomainScore]) -> float:
    used = [d for d in domains if d.applicable]
    total = sum(d.weight for d in used)
    if total <= 0:
        return 0.0
    return round(sum(d.score_percent * d.weight for d in used) / total, 1)


# --- Critical errors ---------------------------------------------------------

# detect_emergency_context also fires on the setting ("emergency department");
# that alone is not a danger sign.
_SETTING_WORDS = frozenset({"emergency", "critical"})


def _shows_danger_sign(item: dict[str, Any] | None, danger: list[str]) -> bool:
    """True when this exam's own finding or value carries one of the danger signs."""
    if not item:
        return False
    text = f"{item.get('id', '')} {item.get('label', '')} {item.get('finding', '')}".lower()
    for sign in danger:
        sign = sign.lower()
        if sign.split(" (")[0] in text:
            return True
        if sign.startswith("hypoxemia") and ("spo2" in text or "oxygen" in text):
            return True
        if sign.startswith("severe tachypnea") and "respiratory rate" in text:
            return True
    return False


def _is_respiratory_rate(item: dict[str, Any] | None, name: str) -> bool:
    text = f"{(item or {}).get('id', '')} {(item or {}).get('label', '')} {name}".lower().replace("_", " ")
    return "respiratory rate" in text or re.search(r"\brr\b", text) is not None


def _is_oxygen(item: dict[str, Any] | None, name: str) -> bool:
    text = f"{(item or {}).get('id', '')} {(item or {}).get('label', '')} {name}".lower()
    return "spo2" in text or "oxygen" in text or "saturation" in text or "pulse ox" in text


def critical_errors(
    *,
    diagnosis: DiagnosisEvaluation,
    missed: list[MissedExpectedAction],
    indexed: dict[str, Any],
    emergency: bool,
    emergency_signals: list[str],
    respiratory_case: bool,
) -> list[CriticalError]:
    """Patient-safety errors (provisional list, for clinician confirmation).

    1. No final diagnosis submitted.
    2. The case has a real danger sign (not just an emergency setting) and the
       student skipped the essential examination whose finding shows it.
    3. Oxygen saturation never measured when the case expects it in a child
       with a respiratory illness (hypoxaemia is the main killer in pneumonia).
    4. Respiratory rate never counted in a child with a respiratory illness
       (IMCI classifies pneumonia by the breathing rate).
    5. Any blueprint item marked ``critical_if_missed: true`` left undone.
    """
    errors: list[CriticalError] = []
    danger = [s for s in emergency_signals if s.lower() not in _SETTING_WORDS]
    if not (diagnosis.submitted_diagnosis or "").strip():
        errors.append(CriticalError(code="no_diagnosis",
                                    message="No final diagnosis was submitted."))
    buckets = {**indexed.get("history_by_id", {})}
    for key in ("exams", "labs", "imaging"):
        for item in (indexed.get(key) or {}).values():
            buckets.setdefault(str(item.get("id") or ""), item)
    seen: set[str] = set()
    for m in missed:
        item = buckets.get(m.item_id)
        if m.item_id in seen:
            continue
        if item and item.get("critical_if_missed"):
            seen.add(m.item_id)
            errors.append(CriticalError(code="case_critical_item",
                                        message=f"Missed a step the case marks as critical: {m.action_name}."))
        elif respiratory_case and _is_oxygen(item, m.action_name):
            seen.add(m.item_id)
            errors.append(CriticalError(
                code="oxygen_not_measured",
                message="Oxygen saturation was never measured in a child with a respiratory illness."))
        elif respiratory_case and m.action_category == "physical_examination" and _is_respiratory_rate(
                item, m.action_name):
            seen.add(m.item_id)
            errors.append(CriticalError(
                code="respiratory_rate_not_counted",
                message="The respiratory rate was never counted in a child with a respiratory illness."))
        elif (
            emergency and danger and m.action_category == "physical_examination"
            and _shows_danger_sign(item, danger)
        ):
            seen.add(m.item_id)
            errors.append(CriticalError(
                code="danger_sign_assessment_missed",
                message=f"Missed an essential assessment in a child with danger signs: {m.action_name}.",
                evidence=", ".join(danger)))
    return errors


# --- Review flags ------------------------------------------------------------

_SPECIFIC_MANAGEMENT = re.compile(
    r"\b(oxygen|antibiotic|amoxicillin|ampicillin|gentamicin|ceftriaxone|penicillin|salbutamol|"
    r"paracetamol|acetaminophen|ibuprofen|ors|zinc|fluids?|iv |intravenous|admit|admission|"
    r"discharge|refer|referral|follow[- ]up in|nebuli[sz]|steroid|dexamethasone|prednisolone|"
    r"\d+\s?(mg|ml|mg/kg|days?|hours?))\b",
    re.IGNORECASE,
)
_GENERIC_MANAGEMENT = re.compile(
    r"according to (clinician|local|approved)|clinician-approved|as appropriate|per (local )?guidance",
    re.IGNORECASE,
)


def is_placeholder_step(step: str) -> bool:
    """A step no plan can satisfy ("according to clinician-approved guidance"): not graded, not shown."""
    return bool(_GENERIC_MANAGEMENT.search(step or "")) and len(_SPECIFIC_MANAGEMENT.findall(step or "")) == 0


GENERIC_MANAGEMENT_FLAGS = ("generic_expected_management", "generic_expected_management_with_reference")


def review_flags(gt: dict[str, Any], blueprint: dict[str, Any] | None, *,
                 management_reference: bool = False) -> list[ReviewFlag]:
    """``management_reference``: an approved guideline quote for the management exists."""
    flags: list[ReviewFlag] = []
    management = gt.get("expected_management") or []
    joined = " ".join(management)
    if not management:
        flags.append(ReviewFlag(code="no_expected_management",
                                message="The case has no expected management, so the plan cannot be graded."))
    elif (_GENERIC_MANAGEMENT.search(joined) or len(_SPECIFIC_MANAGEMENT.findall(joined)) < 2) \
            and management_reference:
        flags.append(ReviewFlag(
            code="generic_expected_management_with_reference",
            message="The plan was graded against the reviewed guideline reference; the case's own expected "
                    "management steps are generic and still need a doctor's confirmation."))
    elif _GENERIC_MANAGEMENT.search(joined) or len(_SPECIFIC_MANAGEMENT.findall(joined)) < 2:
        flags.append(ReviewFlag(
            code="generic_expected_management",
            message="The case's expected management is generic (no concrete treatment, e.g. oxygen or "
                    "antibiotics); a doctor should review it before the management score is trusted."))
    if not gt.get("final_diagnosis"):
        flags.append(ReviewFlag(code="no_reference_diagnosis",
                                message="The case has no reference diagnosis label."))
    blob = json.dumps(blueprint or {}, ensure_ascii=False).lower()
    if "unreviewed" in blob or "synthetic draft" in blob:
        flags.append(ReviewFlag(code="case_unreviewed",
                                message="The case content is marked as an unreviewed draft."))
    return flags
