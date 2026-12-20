"""Evidence-based post-simulation AI Evaluator (Body Interact-style clinical debrief).

Key guarantees:
1. Evaluates EVERY action logged in the simulation session, explicitly including
   history questions, examinations, laboratory tests, imaging, treatments/management
   plan, reassessments, and the final diagnosis as a first-class action.
2. Uses case-specific blueprint + ground_truth (loaded securely from Supabase /
   PostgreSQL ``case_versions`` on the backend after completion) combined with
   pediatric textbook ("Clinical Cases in Paediatrics") and clinical guideline
   ("WHO IMCI Chart Booklet") evidence retrieved via RAG.
3. Assigns clinical priority (`critical`, `high`, `medium`, `low`) from the
   case-specific clinical importance, vitality/abnormality, and emergency danger
   signs — NEVER solely from action category.
4. Evaluates timing & clinical sequence (e.g. ordering non-urgent investigations
   before taking any history/exam -> `partially_approved` or `not_approved` with
   explicit timing note), while respecting emergency stabilization priority.
5. Zero hallucinated citations: every `EvidenceReference` comes directly from
   `RetrievedEvidence` metadata (`source_title`, `source_type`, `chapter`,
   `page_label` or `"page unavailable"`, and verbatim `passage`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.ai.rag.models import RetrievedEvidence
from app.simulation.engine import SimulationEvent, SimulationSession

from .diagnosis_terms import english_diagnosis_terms, matches_synonym
from .drug_safety import unsafe_drugs
from .history_topics import (
    items_asked_by_question,
    items_mentioned_in_reply,
    topics_in_question,
)
from .i18n_ar import localize_report
from .judge import (
    JUDGE_COMMUNICATION,
    TEACHING_POINTS_AR,
    JudgeInput,
    JudgeResult,
    cached_verdict,
    quote_in,
    remember_verdict,
    run_judge,
    translate_teaching_points,
    verdict_key,
)
from .labels import display_name, item_label
from .management_terms import (
    assessment_steps_done,
    is_assessment_step,
    management_concepts,
)
from .matrix import (
    COMMUNICATION_ADVICE,
    GENERIC_MANAGEMENT_FLAGS,
    PASS_MARK,
    communication_items,
    critical_errors,
    domain_scores,
    is_open_question,
    is_placeholder_step,
    review_flags,
    weighted_overall,
)
from .reference_library import (
    DIAGNOSIS_KEY,
    MANAGEMENT_KEY,
    LibrarySnapshot,
    diagnosis_key,
    item_key,
)

_EMERGENCY_KEYWORDS = (
    "lethargic",
    "unconscious",
    "convuls",
    "cyanosis",
    "central cyanosis",
    "stridor",
    "severe respiratory distress",
    "grunting",
    "apnea",
    "apnoea",
    "shock",
    "unable to drink",
    "not able to drink",
    "severe dehydration",
    "severe palmar pallor",
    "critical",
    "emergency",
    "resuscitat",
    "hypoxia",
    "status epilepticus",
    "status asthmaticus",
)


def detect_emergency_context(
    case_data: dict[str, Any], ground_truth: dict[str, Any] | None = None
) -> tuple[bool, list[str]]:
    """Identify time-critical / IMCI general danger signs in case presentation or vitals."""
    signals: list[str] = []
    meta = case_data.get("meta") if isinstance(case_data.get("meta"), dict) else {}
    patient = case_data.get("patient") if isinstance(case_data.get("patient"), dict) else {}
    brief_blob = " ".join(
        str(x or "")
        for x in (
            meta.get("short_brief"),
            meta.get("setting"),
            (ground_truth or {}).get("severity"),
        )
    ).lower()
    for kw in _EMERGENCY_KEYWORDS:
        if kw in brief_blob:
            signals.append(kw)

    age_months = patient.get("age_months")
    for item in case_data.get("exam_items") or []:
        if not isinstance(item, dict):
            continue
        label = re.sub(r"[^a-z0-9]+", " ", f"{item.get('id', '')} {item.get('label', '')}".lower()).strip()
        finding = str(item.get("finding") or "").lower()
        for kw in _EMERGENCY_KEYWORDS:
            if kw in finding and kw not in signals:
                signals.append(kw)
        val = item.get("value")
        num: float | None = None
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            num = float(val)
        elif isinstance(val, str):
            try:
                num = float(val.strip())
            except ValueError:
                num = None
        if num is not None:
            if ("spo2" in label or "oxygen" in label) and num < 90:
                signals.append(f"hypoxemia (SpO2 {num:g}%)")
            is_rr = ("respiratory rate" in label or label == "rr") and isinstance(age_months, (int, float))
            fast = is_rr and (
                (age_months < 2 and num >= 60) or (2 <= age_months < 12 and num >= 50) or (age_months >= 12 and num >= 40)
            )
            if fast and num >= 65:
                signals.append(f"severe tachypnea (RR {num:g}/min)")

    for h in case_data.get("history_items") or []:
        if not isinstance(h, dict) or not h.get("volunteer_on_open_question"):
            continue
        blob = " ".join(str(f) for f in (h.get("facts") or [])).lower()
        for kw in ("convuls", "lethargic", "unconscious", "unable to drink", "cyanosis"):
            if kw in blob and kw not in signals:
                signals.append(kw)

    return (len(signals) > 0), signals[:4]

from .contracts import (
    ActionCategory,
    CategoryBreakdown,
    CriticalError,
    DiagnosisEvaluation,
    DomainItem,
    EvaluatedAction,
    EvaluationStatus,
    EvidenceReference,
    MissedExpectedAction,
    PriorityLevel,
    SimulationEvaluationReport,
)

CATEGORY_LABELS: dict[ActionCategory, str] = {
    "history_taking": "History Taking (Dialogues)",
    "physical_examination": "Physical Examination",
    "laboratory_tests": "Laboratory Tests",
    "imaging": "Diagnostic Imaging",
    "treatments_and_management": "Interventions & Management Plan",
    "reassessment": "Reassessment & Follow-up",
    "final_diagnosis": "Final Diagnosis",
}


def _norm(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().replace("_", " ").split())


def _tokens(value: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", value.lower()) if t not in {
        "the", "and", "with", "for", "child", "patient", "acute", "chronic",
        "pediatric", "paediatric", "syndrome", "disease", "disorder", "give",
    }}


_RESPIRATORY = re.compile(r"pneumon|bronch|respirat|asthma|wheez|croup|cough|breath", re.IGNORECASE)

# Bump whenever scoring or feedback logic changes so cached reports are recomputed.
logger = logging.getLogger(__name__)

EVALUATOR_VERSION = "2026.12.20-ar24"

_FACT_SUFFIX = re.compile(r"__\d+$")


def history_item_id(fact_id: str) -> str:
    """Map a patient-chat fact citation (``onset__0``) to its blueprint item (``onset``).

    The patient agent cites individual facts as ``<history_item_id>__<index>``
    (see ``app.ai.f04.blueprint.project_history``); the evaluator scores items.
    """
    return _FACT_SUFFIX.sub("", str(fact_id))


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _to_refs(hits: list[RetrievedEvidence]) -> list[EvidenceReference]:
    refs: list[EvidenceReference] = []
    for hit in hits:
        cit = hit.citation
        refs.append(
            EvidenceReference(
                chunk_id=cit.chunk_id,
                source_id=cit.source_id,
                source_type=cit.source_type,
                source_title=cit.source_title,
                author=cit.author,
                edition=cit.edition,
                chapter=cit.chapter,
                chapter_confidence=cit.chapter_confidence,
                section=cit.section,
                page_start=cit.page_start,
                page_end=cit.page_end,
                page_label=cit.page_label,
                supporting_passage=cit.passage,
            )
        )
    return refs


def _extract_ground_truth(case_data: dict[str, Any], full_blueprint: dict[str, Any] | None) -> dict[str, Any]:
    src = full_blueprint if isinstance(full_blueprint, dict) and full_blueprint else case_data
    gt = src.get("ground_truth") if isinstance(src.get("ground_truth"), dict) else {}
    edu = src.get("educational_content") if isinstance(src.get("educational_content"), dict) else {}

    # Normalize across v3.2 and v4 blueprints
    diag_label: str | None = None
    diag_terms: list[str] = []
    fd = gt.get("final_diagnosis")
    if isinstance(fd, dict):
        diag_label = fd.get("label")
        diag_terms = [str(t) for t in fd.get("leak_terms") or [] if t]
    elif isinstance(fd, str):
        diag_label = fd

    differentials: list[str] = []
    for d in gt.get("distractors") or []:
        if isinstance(d, dict) and d.get("label"):
            differentials.append(str(d["label"]))
    for d in gt.get("recorded_differentials") or []:
        if isinstance(d, dict) and d.get("text"):
            differentials.append(str(d["text"]))
    for d in edu.get("differential_candidates") or []:
        if isinstance(d, dict) and d.get("label"):
            differentials.append(str(d["label"]))

    expected_mgmt: list[str] = []
    for m in gt.get("expected_management") or []:
        expected_mgmt.append(m.get("text") if isinstance(m, dict) else str(m))
    for m in gt.get("management_in_record") or []:
        expected_mgmt.append(m.get("text") if isinstance(m, dict) else str(m))
    for m in edu.get("expected_management") or []:
        if isinstance(m, dict) and m.get("text"):
            expected_mgmt.append(str(m["text"]))
    for m in gt.get("recommended_management_in_record") or []:
        if isinstance(m, dict) and m.get("text"):
            expected_mgmt.append(str(m["text"]))

    debrief_summary: str | None = None
    deb = gt.get("debrief") or edu.get("debrief")
    if isinstance(deb, dict):
        debrief_summary = deb.get("summary") or deb.get("text")

    return {
        "final_diagnosis": diag_label,
        # Accepted synonyms of the diagnosis (English and Arabic), from the blueprint.
        "diagnosis_terms": list(dict.fromkeys(diag_terms)),
        "differentials": list(dict.fromkeys(x for x in differentials if x)),
        "expected_management": list(dict.fromkeys(x for x in expected_mgmt if x)),
        # What a plan is graded against: placeholders such as "according to
        # clinician-approved guidance" can never be met, so they are not graded
        # (the review flag still asks a doctor to complete the case).
        "gradable_management": [
            x for x in dict.fromkeys(x for x in expected_mgmt if x) if not is_placeholder_step(x)
        ],
        "severity": (gt.get("severity") or {}).get("text") if isinstance(gt.get("severity"), dict) else gt.get("severity"),
        "debrief_summary": debrief_summary,
    }


def _index_case_items(case_data: dict[str, Any], full_blueprint: dict[str, Any] | None) -> dict[str, Any]:
    src = full_blueprint if isinstance(full_blueprint, dict) and full_blueprint else case_data
    relevance_override: dict[str, str] = {}
    edu = src.get("educational_content")
    if isinstance(edu, dict):
        for r in edu.get("relevance_by_item_id") or []:
            if isinstance(r, dict) and r.get("item_id") and r.get("relevance"):
                relevance_override[_norm(r["item_id"])] = str(r["relevance"])

    history_by_id: dict[str, dict[str, Any]] = {}
    for h in (src.get("history_items") or case_data.get("history_items") or []):
        if isinstance(h, dict) and h.get("id"):
            item = dict(h)
            if not item.get("relevance") and _norm(h["id"]) in relevance_override:
                item["relevance"] = relevance_override[_norm(h["id"])]
            history_by_id[str(h["id"])] = item
    # Blueprint v4 history facts
    hist_v4 = src.get("history")
    if isinstance(hist_v4, dict):
        for fact in hist_v4.get("facts") or []:
            if isinstance(fact, dict) and fact.get("id"):
                fid = str(fact["id"])
                history_by_id.setdefault(fid, {
                    "id": fid,
                    "category": fact.get("category", "history"),
                    "facts": [fact.get("text")] if fact.get("text") else [],
                    "relevance": relevance_override.get(_norm(fid), "helpful"),
                })

    exams: dict[str, dict[str, Any]] = {}
    raw_exams = src.get("exam_items") or case_data.get("exam_items") or []
    if not raw_exams and isinstance(src.get("examination"), dict):
        raw_exams = src["examination"].get("facts") or []
    for ex in raw_exams:
        if not isinstance(ex, dict):
            continue
        item = dict(ex)
        if not item.get("relevance") and _norm(ex.get("id")) in relevance_override:
            item["relevance"] = relevance_override[_norm(ex.get("id"))]
        for alias in (ex.get("id"), ex.get("label")):
            if alias:
                exams[_norm(alias)] = item

    labs: dict[str, dict[str, Any]] = {}
    raw_labs = (
        src.get("investigations")
        if isinstance(src.get("investigations"), list)
        else case_data.get("case_investigation_items") or []
    )
    if not raw_labs and isinstance(src.get("investigations"), dict):
        lab_grp = src["investigations"].get("laboratory")
        if isinstance(lab_grp, dict):
            raw_labs = lab_grp.get("items") or []
    for inv in raw_labs:
        if not isinstance(inv, dict):
            continue
        item = dict(inv)
        if not item.get("relevance") and _norm(inv.get("id")) in relevance_override:
            item["relevance"] = relevance_override[_norm(inv.get("id"))]
        for alias in (inv.get("id"), inv.get("label")):
            if alias:
                labs[_norm(alias)] = item

    imaging: dict[str, dict[str, Any]] = {}
    raw_img = src.get("imaging") or case_data.get("imaging") or []
    if not raw_img and isinstance(src.get("investigations"), dict):
        img_grp = src["investigations"].get("imaging")
        if isinstance(img_grp, dict):
            raw_img = img_grp.get("items") or []
    for img in raw_img:
        if not isinstance(img, dict):
            continue
        item = dict(img)
        if not item.get("relevance") and _norm(img.get("id")) in relevance_override:
            item["relevance"] = relevance_override[_norm(img.get("id"))]
        for alias in (img.get("id"), img.get("label")):
            if alias:
                imaging[_norm(alias)] = item

    return {
        "history_by_id": history_by_id,
        "exams": exams,
        "labs": labs,
        "imaging": imaging,
    }


def _priority_for_item(
    item: dict[str, Any] | None,
    *,
    category: ActionCategory,
    emergency: bool,
) -> PriorityLevel:
    if category == "final_diagnosis":
        return "critical"
    if item is None:
        return "low"
    rel = str(item.get("relevance") or "").lower()
    is_vital = str(item.get("type") or "").lower() == "vital" or str(item.get("system") or "").lower() in ("vitals", "vital_signs")
    abnormal = bool(item.get("abnormal")) or any(
        isinstance(r, dict) and r.get("flag") in ("high", "low", "positive", "abnormal")
        for r in (item.get("results") or [])
    )

    if rel == "essential":
        if emergency and (is_vital or abnormal or category in ("physical_examination", "treatments_and_management")):
            return "critical"
        if is_vital and abnormal:
            return "critical"
        return "critical" if category == "treatments_and_management" else "high"
    if rel == "helpful":
        return "high" if (emergency and abnormal) else "medium"
    if rel == "optional":
        return "low"
    if rel == "not_indicated":
        return "low"
    # Unrated items: infer conservatively from clinical findings
    if is_vital or abnormal:
        return "high"
    return "medium"


def _match_diagnosis(
    submitted: str | None,
    expected: str | None,
    differentials: list[str],
    synonyms: list[str] | tuple[str, ...] = (),
) -> tuple[EvaluationStatus, str]:
    if not submitted or not submitted.strip():
        return (
            "not_approved",
            "No final diagnosis was submitted before the simulation ended.",
        )
    english_terms = english_diagnosis_terms(submitted)
    if expected and (
        matches_synonym(submitted, list(synonyms))
        or matches_synonym(" ".join(english_terms), list(synonyms))
    ):
        return (
            "approved",
            f"Correctly identified the primary diagnosis ({expected}), matching the patient's presentation, examination signs, and diagnostic workup.",
        )
    # Arabic diagnosis names are matched through their English terms; the
    # better of the two readings counts.
    shown = submitted.strip()
    if english_terms:
        rank = {"approved": 0, "partially_approved": 1, "not_approved": 2}
        readings = [
            _match_english(submitted, shown, expected, differentials),
            _match_english(" ".join(english_terms), shown, expected, differentials),
        ]
        return min(readings, key=lambda r: rank.get(r[0], 3))
    return _match_english(submitted, shown, expected, differentials)


def _match_english(
    submitted: str, shown: str, expected: str | None, differentials: list[str]
) -> tuple[EvaluationStatus, str]:
    sub_norm = _norm(submitted)
    if not expected:
        return (
            "partially_approved",
            f"Recorded diagnosis '{shown}'. Case blueprint has no structured reference diagnosis label, so clinical reasoning was reviewed against case findings and pediatric guidelines.",
        )
    exp_norm = _norm(expected)
    if exp_norm in sub_norm or sub_norm in exp_norm:
        return (
            "approved",
            f"Correctly identified the primary diagnosis ({expected}), matching the patient's presentation, examination signs, and diagnostic workup.",
        )
    sub_tokens = _tokens(submitted)
    exp_tokens = _tokens(expected)
    if exp_tokens and len(sub_tokens & exp_tokens) / len(exp_tokens) >= 0.6:
        return (
            "approved",
            f"Submitted diagnosis ('{shown}') accurately captures the expected clinical diagnosis ({expected}).",
        )
    for diff in differentials:
        diff_tokens = _tokens(diff)
        if _norm(diff) in sub_norm or (diff_tokens and len(sub_tokens & diff_tokens) / len(diff_tokens) >= 0.6):
            return (
                "partially_approved",
                f"Submitted '{shown}', which is a plausible differential diagnosis ({diff}), whereas the primary case diagnosis is {expected}.",
            )
    if exp_tokens and (sub_tokens & exp_tokens):
        return (
            "partially_approved",
            f"Submitted '{shown}', which overlaps partially with the clinical picture but misses the specific diagnosis ({expected}).",
        )
    return (
        "not_approved",
        f"Submitted '{shown}', which does not match the case diagnosis ({expected}) supported by the history, physical signs, and investigations.",
    )


def _format_findings(result: Any) -> str | None:
    if result is None:
        return None
    if isinstance(result, str):
        return result[:240]
    if isinstance(result, dict):
        if result.get("report"):
            return str(result["report"])[:240]
        parts = []
        if result.get("value") is not None:
            parts.append(f"{result['value']} {result.get('unit') or ''}".strip())
        if result.get("finding"):
            parts.append(str(result["finding"]))
        return " — ".join(parts)[:240] if parts else None
    if isinstance(result, list):
        rows = [
            f"{r.get('label')}: {r.get('value')} {r.get('unit') or ''}".strip()
            for r in result[:4]
            if isinstance(r, dict) and r.get("label")
        ]
        return "; ".join(rows)[:240] if rows else None
    return None


# An essential history item the caregiver told on her own (the student did not
# ask) earns half credit: the open question worked, but the details were not explored.
VOLUNTEERED_CREDIT = 0.5
VOLUNTEERED_NOTE = "The caregiver mentioned this on her own; ask about its details."


def _volunteered_items(
    indexed: dict[str, Any], replies: list[str], reply_fact_items: set[str], covered: set[str],
) -> set[str]:
    """Essential history items the caregiver's replies told, that the student did not ask."""
    told = set(reply_fact_items)
    for reply in replies:
        told.update(items_mentioned_in_reply(reply, indexed["history_by_id"]))
    return {
        hid for hid in told
        if hid in indexed["history_by_id"] and hid not in covered
        and indexed["history_by_id"][hid].get("relevance") == "essential"
        and not indexed["history_by_id"][hid].get("volunteer_on_open_question")
    }


def _communication(questions: list[str], judged: JudgeResult | None) -> list[DomainItem]:
    """The judge decides every communication item it answered (any wording or
    dialect); the word rules only fill in what it did not answer."""
    judged_items = {i.item_id: i for i in (judged.communication if judged else [])}
    rules = [i for i in communication_items(questions) if i.item_id not in judged_items]
    merged = {i.item_id: i for i in [*rules, *judged_items.values()]}
    order = list(JUDGE_COMMUNICATION)
    return sorted(merged.values(), key=lambda i: order.index(i.item_id) if i.item_id in order else len(order))


def _assessed_steps(
    steps: list[str], findings: list[dict[str, str]], covered: set[str], indexed: dict[str, Any],
) -> list[str]:
    """Expected "assess ..." steps the student already did by examining before the plan."""
    done = [f.get("name", "") for f in findings if f.get("kind") == "examination"]
    done += [f.get("id", "").replace("_", " ") for f in findings if f.get("kind") == "examination"]
    for hid in covered:
        item = indexed["history_by_id"].get(hid) or {}
        done.append(f"{hid} {item.get('category') or ''}".replace("_", " "))
    return assessment_steps_done(steps, [d for d in done if d.strip()])


def _essential_coverage(
    indexed: dict[str, Any],
    covered_history_ids: set[str],
    missed: list[MissedExpectedAction],
) -> dict[str, tuple[int, int]]:
    """(done, total) essential items per category; consistent with the missed list."""
    result: dict[str, tuple[int, int]] = {}
    hist_total = [
        hid for hid, it in indexed["history_by_id"].items() if it.get("relevance") == "essential"
    ]
    if hist_total:
        done = sum(
            1 for hid in hist_total
            if hid in covered_history_ids or indexed["history_by_id"][hid].get("volunteer_on_open_question")
        )
        result["history_taking"] = (done, len(hist_total))
    for bucket, cat in (("exams", "physical_examination"), ("labs", "laboratory_tests"), ("imaging", "imaging")):
        ids = {
            str(it.get("id")) for it in indexed[bucket].values()
            if it.get("id") and it.get("relevance") == "essential"
        }
        if ids:
            missed_n = sum(1 for m in missed if m.action_category == cat and m.item_id in ids)
            result[cat] = (len(ids) - missed_n, len(ids))
    return result


def _deterministic_summary(
    *,
    overall_score: float,
    band: str,
    diagnosis_eval: DiagnosisEvaluation,
    coverage: dict[str, tuple[int, int]],
    management: EvaluatedAction | None,
    critical: list[CriticalError] | None = None,
    passed: bool | None = None,
) -> str:
    diag_text = {
        "approved": "correct",
        "partially_approved": "partially correct",
    }.get(diagnosis_eval.evaluation_status, "incorrect" if diagnosis_eval.submitted_diagnosis else "not submitted")
    parts = [f"Overall clinical score: {overall_score:.1f}% ({band})."]
    if passed is not None:
        parts.append("Result: pass." if passed else "Result: not passed.")
    if critical:
        parts.append("Critical safety error: " + " ".join(c.message for c in critical))
    parts.append(f"Final diagnosis: {diag_text}.")
    labels = {"history_taking": "history", "physical_examination": "examination",
              "laboratory_tests": "laboratory", "imaging": "imaging"}
    cov = [f"{labels[k]} {d}/{t}" for k, (d, t) in coverage.items() if k in labels]
    if cov:
        parts.append("Essential items covered: " + ", ".join(cov) + ".")
    if management is not None:
        if management.actual_status == "not_submitted":
            parts.append("No management plan was submitted.")
        elif management.evaluation_status == "approved":
            parts.append("Management plan covers the expected steps.")
        else:
            parts.append("Management plan is incomplete.")
    return " ".join(parts)


def _case_teaching_points(indexed: dict[str, Any]) -> list[str]:
    """Distinct teaching points of the case, in a stable order."""
    seen: dict[str, None] = {}
    for key in ("history_by_id", "exams", "labs", "imaging"):
        for item in (indexed.get(key) or {}).values():
            tp = str(item.get("teaching_point") or "").strip()
            if tp:
                seen.setdefault(tp, None)
    return list(seen)


_HISTORY_ADDRESSING = "Relevant pediatric history question addressing "
_HISTORY_GENERAL = "Focused history question exploring the presenting illness."


def _history_explanation(items: list[dict[str, Any]], best_item: dict[str, Any] | None) -> str:
    """Explanation of a history turn, naming only the items it is credited with."""
    if items:
        topics = ", ".join(dict.fromkeys(item_label(str(it.get("id") or ""), it) for it in items))
        text = f"{_HISTORY_ADDRESSING}{topics}."
    else:
        text = _HISTORY_GENERAL
    tp = best_item.get("teaching_point") if best_item else None
    return f"{text} {tp}" if tp else text


def _explain_credited_history(
    actions: list[EvaluatedAction],
    turn_items: dict[str, tuple[str, list[str]]],
    keyword_ids: dict[str, str],
    judged: JudgeResult,
    history_by_id: dict[str, Any],
    refs_for: Any = None,
) -> list[EvaluatedAction]:
    """With the judge, a turn is explained by what it was credited with.

    The caregiver's answer can mention a topic the student never asked about;
    that topic is not credited (it may then be listed as missed), so the turn
    must not claim to have addressed it.
    """
    out: list[EvaluatedAction] = []
    for a in actions:
        turn = turn_items.get(a.action_id)
        if turn is None or not (a.explanation or "").startswith((_HISTORY_ADDRESSING, _HISTORY_GENERAL)):
            out.append(a)
            continue
        q_text, item_ids = turn
        credited = [
            iid for iid in dict.fromkeys([*item_ids, *judged.history])
            if iid in history_by_id and (
                keyword_ids.get(iid) == q_text
                or (iid in judged.history and quote_in(judged.history[iid], q_text))
            )
        ]
        items = [history_by_id[iid] for iid in credited]
        best = next((it for it in items if it.get("relevance") == "essential"), items[0] if items else None)
        update: dict[str, Any] = {"explanation": _history_explanation(items, best)}
        if refs_for is not None:
            # The quote supports what the student asked, not what the caregiver added.
            update["references"] = refs_for(items) if items else []
        out.append(a.model_copy(update=update))
    return out


_VERDICT_STATUS: dict[str, EvaluationStatus] = {
    "correct": "approved", "partially_correct": "partially_approved", "incorrect": "not_approved",
}


def _judged_diagnosis_explanation(
    rules_status: str, rules_expl: str, verdict: str, reason: str, submitted: str, expected: str | None,
) -> str:
    """One consistent explanation: when the judge's verdict differs from the
    word match, the sentence follows the verdict (no "does not match ... correct")."""
    status = _VERDICT_STATUS[verdict]
    shown = (submitted or "").strip()
    if status == rules_status or not expected:
        base = rules_expl
    elif status == "approved":
        base = f"Submitted diagnosis ('{shown}') accurately captures the expected clinical diagnosis ({expected})."
    elif status == "partially_approved":
        base = (f"Submitted '{shown}', which overlaps partially with the clinical picture but misses "
                f"the specific diagnosis ({expected}).")
    else:
        base = (f"Submitted '{shown}', which does not match the case diagnosis ({expected}) supported "
                "by the history, physical signs, and investigations.")
    return f"{base} Semantic check: {verdict.replace('_', ' ')}" + (f" ({reason.rstrip('.')})." if reason else ".")


CRITICAL_BAND = "Not Passed — Safety-Critical Error"

_PLAN_CREDIT = {"appropriate": 1.0, "partly_appropriate": 0.6, "inappropriate": 0.0}
# With generic expected steps: share of the plan grade from the guideline review.
PLAN_REVIEW_WEIGHT = 0.7


def _apply_judge_to_actions(
    actions: list[EvaluatedAction], judged: JudgeResult, *, generic_expected: bool = False,
    assessed_steps: list[str] | None = None,
) -> list[EvaluatedAction]:
    """Semantic diagnosis and management verdicts replace the token matching."""
    status_for: dict[str, EvaluationStatus] = {
        "correct": "approved", "partially_correct": "partially_approved", "incorrect": "not_approved",
    }
    out: list[EvaluatedAction] = []
    for a in actions:
        if a.action_category == "final_diagnosis" and judged.diagnosis_verdict:
            status = status_for[judged.diagnosis_verdict]
            explanation = _judged_diagnosis_explanation(
                a.evaluation_status, a.explanation, judged.diagnosis_verdict, judged.diagnosis_reason,
                a.action_name.removeprefix("Final Diagnosis: "), a.expected_status)
            if a.timing_note and status == "approved":
                status = "partially_approved"
            a = a.model_copy(update={"evaluation_status": status, "explanation": explanation})
        elif (
            a.action_category == "treatments_and_management"
            and a.actual_status != "not_submitted"
            and (judged.management_steps or judged.plan_verdict)
        ):
            # Assessment steps come from the examination only, whatever the plan says.
            assessed = [s for s, _, _ in judged.management_steps
                        if is_assessment_step(s) and s in (assessed_steps or [])]
            covered = [s for s, ok, _ in judged.management_steps if ok and not is_assessment_step(s)]
            missing = [s for s, _, _ in judged.management_steps if s not in assessed and s not in covered]
            step_share = ((len(covered) + len(assessed)) / len(judged.management_steps)
                          if judged.management_steps else None)
            plan_share = _PLAN_CREDIT.get(judged.plan_verdict or "")
            if step_share is None:
                share = plan_share or 0.0
            elif plan_share is not None and generic_expected:
                # The case's expected steps are generic (doctor review pending): the
                # review against the guideline decides most of the grade.
                share = PLAN_REVIEW_WEIGHT * plan_share + (1 - PLAN_REVIEW_WEIGHT) * step_share
            else:
                share = step_share
            status = "approved" if share >= 0.75 else "partially_approved" if share >= 0.34 else "not_approved"
            parts = []
            if covered:
                parts.append(f"Plan covers: {'; '.join(x.rstrip('.') for x in covered[:3])}.")
            if assessed:
                parts.append(f"Already assessed in your examination: {'; '.join(x.rstrip('.') for x in assessed[:3])}.")
            if missing and status != "approved":
                parts.append(f"Not covered: {'; '.join(x.rstrip('.') for x in missing[:3])}.")
            if judged.plan_items:
                parts.append("Correct for the diagnosis: " + "; ".join(
                    f"{q} ({why})" if why else q for q, why in judged.plan_items[:4]) + ".")
            if judged.plan_verdict in ("partly_appropriate", "inappropriate") and judged.plan_reason:
                parts.append(f"Plan review: {judged.plan_reason.rstrip('.。 ')}.")
            if judged.plan_expected and judged.plan_verdict != "appropriate":
                parts.append(f"Expected for this child: {judged.plan_expected.rstrip('.。 ')}.")
            a = a.model_copy(update={"evaluation_status": status, "explanation": " ".join(parts),
                                     "credit_share": round(share, 3)})
        out.append(a)
    return out


def _child_condition(indexed: dict[str, Any], gt: dict[str, Any], case_data: dict[str, Any],
                     full_blueprint: dict[str, Any] | None) -> dict[str, Any]:
    """The child's real findings (the case's examination items) for grading the plan."""
    seen: set[str] = set()
    findings = []
    for item in indexed["exams"].values():
        key = str(item.get("id") or item.get("label") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        text = _format_findings(item)
        if text:
            findings.append({"name": str(item.get("label") or key), "finding": text})
    return {"age_months": _age_months(case_data, full_blueprint), "severity": gt.get("severity"),
            "examination": findings[:20]}


def _age_months(case_data: dict[str, Any], full_blueprint: dict[str, Any] | None) -> float | None:
    for source in (full_blueprint or {}, case_data):
        patient = source.get("patient") if isinstance(source.get("patient"), dict) else {}
        age = patient.get("age_months")
        if isinstance(age, (int, float)):
            return float(age)
    return None


PLAN_AWAITS_REVIEW = ("This plan is graded by the AI reviewer against the guideline; "
                      "it is not graded in this provisional report.")


def _plan_awaits_review(actions: list[EvaluatedAction]) -> list[EvaluatedAction]:
    return [
        a.model_copy(update={"evaluation_status": "not_applicable", "credit_share": None,
                             "explanation": PLAN_AWAITS_REVIEW})
        if a.action_category == "treatments_and_management" and a.actual_status != "not_submitted" else a
        for a in actions
    ]


def _unsafe_plan_not_approved(actions: list[EvaluatedAction], reasons: list[str]) -> list[EvaluatedAction]:
    """A plan with a harmful instruction earns no credit, whatever else it gets right."""
    out = []
    for a in actions:
        if a.action_category == "treatments_and_management" and a.actual_status != "not_submitted":
            note = " ".join(f"Unsafe instruction in the plan: {r.rstrip('.')}." for r in reasons[:2])
            a = a.model_copy(update={"evaluation_status": "not_approved", "credit_share": 0.0,
                                     "explanation": f"{note} {a.explanation}".strip()})
        out.append(a)
    return out


# Score credit of an action by its status, when it has no finer credit_share.
STATUS_CREDIT: dict[EvaluationStatus, float] = {
    "approved": 1.0,
    "partially_approved": 0.55,
    "not_approved": 0.0,
    "unnecessary": 0.15,
    "not_applicable": 1.0,
}


def action_credit(action: EvaluatedAction) -> float:
    return action.credit_share if action.credit_share is not None else STATUS_CREDIT[action.evaluation_status]


class AIEvaluatorService:
    """Post-simulation clinical evaluator grounded in the case and its reviewed reference library."""

    def __init__(
        self,
        llm: Any | None = None,
        judge_llm: Any | None = None,
    ) -> None:
        self.llm = llm
        # Optional rubric judge (judge.py); None = rules only.
        self.judge_llm = judge_llm
        # Per-session state: a service instance evaluates one session at a time.
        self._library: LibrarySnapshot = LibrarySnapshot("")

    def _retrieve_for_action(self, *keys: str | None) -> list[EvidenceReference]:
        """Reviewed references of these library keys (see reference_library.py).

        No search at report time: the same item always shows the same
        passage, and an item without an approved quote shows none.
        """
        return self._library.for_items(*keys)

    @staticmethod
    def _key(item: dict[str, Any] | None, fallback: str | None = None) -> str:
        return item_key(str((item or {}).get("id") or fallback or ""), item)

    async def evaluate_session(
        self,
        session: SimulationSession,
        *,
        full_blueprint: dict[str, Any] | None = None,
        language: str = "en",
        references: LibrarySnapshot | None = None,
    ) -> SimulationEvaluationReport:
        """``language`` "ar" returns the report in simple Modern Standard Arabic.

        ``references`` are the reviewed quotes of the case's diagnosis (see
        reference_library.snapshot_for); without them the report cites nothing.
        """
        if not session.is_completed:
            raise ValueError("AI Evaluation is available only after simulation completion.")

        case_data = session.case_data or {}
        case_id = str(
            getattr(session, "case_code", None)
            or (full_blueprint or {}).get("case_id")
            or case_data.get("case_id")
            or "UNKNOWN-CASE"
        )
        gt = _extract_ground_truth(case_data, full_blueprint)
        indexed = _index_case_items(case_data, full_blueprint)
        emergency, emergency_signals = detect_emergency_context(case_data, gt)

        meta = (full_blueprint or case_data).get("meta") or {}
        case_topic = " ".join(
            filter(None, [gt.get("final_diagnosis"), meta.get("short_brief"), meta.get("specialty")])
        ).strip() or "pediatric clinical evaluation"
        self._library = references if references is not None else LibrarySnapshot(
            diagnosis_key(full_blueprint or case_data))

        created_ev = next((e for e in session.events if e.event_type == "session_created"), None)
        start_ts = _utc(created_ev.timestamp) if created_ev else None

        evaluated_actions: list[EvaluatedAction] = []
        history_count_so_far = 0
        exam_count_so_far = 0
        covered_history_ids: set[str] = set()
        # item id -> the student's question that first covered it (evidence line).
        history_evidence: dict[str, str] = {}
        student_questions: list[str] = []
        transcript: list[tuple[str, str]] = []
        # Items credited because the question named them (glossary), not because
        # the caregiver happened to mention them.
        keyword_history_ids: dict[str, str] = {}
        # action id -> (question, history item ids the turn touched)
        turn_items: dict[str, tuple[str, list[str]]] = {}
        attempted_exams: set[str] = set()
        attempted_labs: set[str] = set()
        attempted_imaging: set[str] = set()
        # History items the caregiver's answers cited (facts), asked or not.
        reply_fact_items: set[str] = set()
        # Examinations / tests done, with results, in order; and those done before the plan.
        findings: list[dict[str, str]] = []
        findings_at_plan: list[dict[str, str]] | None = None
        covered_at_plan: set[str] | None = None

        # Pair each patient_question with its immediately following patient_response (if any)
        events: list[SimulationEvent] = list(session.events)
        response_for_index: dict[int, SimulationEvent] = {}
        for idx, ev in enumerate(events):
            if ev.event_type == "patient_question":
                for nxt in events[idx + 1 : idx + 4]:
                    if nxt.event_type == "patient_response":
                        response_for_index[idx] = nxt
                        break
                    if nxt.event_type == "patient_question":
                        break

        diagnosis_event_seen = False

        for idx, ev in enumerate(events):
            elapsed = (
                round(max(0.0, (_utc(ev.timestamp) - start_ts).total_seconds()), 2)
                if start_ts is not None
                else None
            )
            details = ev.details or {}

            if ev.event_type == "patient_question":
                q_text = str(details.get("question") or "").strip()
                resp_ev = response_for_index.get(idx)
                resp_details = (resp_ev.details if resp_ev else {}) or {}
                intent = str(resp_details.get("intent") or "history_question")
                fact_ids = [str(f) for f in (resp_details.get("fact_ids") or []) if f]
                answerability = str(resp_details.get("answerability") or "answered")

                item_ids = list(dict.fromkeys(
                    iid for iid in (history_item_id(fid) for fid in fact_ids)
                    if iid in indexed["history_by_id"]
                ))
                reply_fact_items.update(item_ids)
                if is_open_question(q_text):
                    # An open question asks for the complaint: what else the caregiver
                    # tells is hers (half credit later), not asked by the student.
                    item_ids = [
                        iid for iid in item_ids
                        if indexed["history_by_id"][iid].get("volunteer_on_open_question")
                        or str(indexed["history_by_id"][iid].get("category") or iid) == "chief_complaint"
                    ]
                # The question itself is the skill: credit items whose topic the
                # student named (Arabic, English or mixed), even if the patient's
                # answer cited a different fact or none.
                turn_keyword_ids: list[str] = []
                if intent not in ("examination_request", "investigation_request",
                                  "diagnosis_attempt", "management_attempt"):
                    turn_keyword_ids = items_asked_by_question(q_text, indexed["history_by_id"])
                    for iid in turn_keyword_ids:
                        keyword_history_ids.setdefault(iid, q_text)
                        if iid not in item_ids:
                            item_ids.append(iid)
                matched_items = [indexed["history_by_id"][iid] for iid in item_ids]
                turn_items[ev.event_id] = (q_text, item_ids)
                covered_history_ids.update(item_ids)
                student_questions.append(q_text)
                transcript.append((q_text, str(resp_details.get("response") or "")))
                for iid in item_ids:
                    history_evidence.setdefault(iid, q_text)

                # Determine priority & status for this dialogue turn
                best_item = matched_items[0] if matched_items else None
                if any(it.get("relevance") == "essential" for it in matched_items):
                    best_item = next(it for it in matched_items if it.get("relevance") == "essential")

                if intent in ("examination_request", "investigation_request", "diagnosis_attempt", "management_attempt"):
                    status: EvaluationStatus = "not_approved"
                    priority: PriorityLevel = "medium"
                    expected_st = "Use dedicated clinical workspace tools"
                    explanation = (
                        f"Attempted a clinical order or diagnosis ('{intent.replace('_', ' ')}') via caregiver dialogue instead of using the structured clinical examination/investigation tools."
                    )
                    importance = "Separating caregiver communication from clinical orders ensures accurate findings and structured bedside care."
                elif intent == "other":
                    status = "approved"
                    priority = "low"
                    expected_st = "Rapport & communication"
                    explanation = "Appropriate professional communication/rapport with the child's caregiver."
                    importance = "Building rapport with the caregiver supports accurate pediatric history taking."
                    history_count_so_far += 1
                else:
                    history_count_so_far += 1
                    priority = _priority_for_item(best_item, category="history_taking", emergency=emergency)
                    if best_item and best_item.get("relevance") == "not_indicated":
                        status = "unnecessary"
                        expected_st = "Not indicated for presenting complaint"
                        explanation = "This question explored details unrelated to the child's acute presentation and differential diagnosis."
                    elif matched_items or not indexed["history_by_id"]:
                        status = "approved"
                        expected_st = (
                            "Essential history inquiry"
                            if best_item and best_item.get("relevance") == "essential"
                            else "Relevant history inquiry"
                        )
                        explanation = _history_explanation(matched_items, best_item)
                    elif answerability == "unknown":
                        status = "partially_approved"
                        expected_st = "Optional / undocumented history detail"
                        priority = "low"
                        explanation = "Asked a general screening question not documented as a key discriminator for this case."
                    else:
                        status = "approved"
                        expected_st = "History inquiry"
                        explanation = "Relevant clinical history question."
                    importance = "Focused caregiver history guides differential diagnosis and prevents indiscriminate testing."

                # The quote supports what the question asked: the items it names, or
                # (a question naming no topic) what the answer is about. A question that
                # names a topic the case has no item for ("medicines?") cites nothing.
                asked_items = [indexed["history_by_id"][iid] for iid in turn_keyword_ids]
                ref_items = asked_items or ([] if topics_in_question(q_text) else matched_items)
                refs = (
                    self._retrieve_for_action(*(self._key(it) for it in ref_items[:2]))
                    if intent != "other" else []
                )
                evaluated_actions.append(
                    EvaluatedAction(
                        action_id=ev.event_id,
                        simulation_id=session.session_id,
                        case_id=case_id,
                        sequence_index=len(evaluated_actions) + 1,
                        action_name=f"Asked caregiver: {q_text[:110]}",
                        action_category="history_taking",
                        timestamp=_utc(ev.timestamp).isoformat(),
                        elapsed_seconds=elapsed,
                        priority_level=priority,
                        expected_status=expected_st,
                        actual_status=answerability,
                        clinical_context=f"Phase: history_taking | History turn #{history_count_so_far}",
                        related_findings=str(resp_details.get("response") or "")[:200] or None,
                        evaluation_status=status,
                        timing_appropriate=True,
                        explanation=explanation,
                        clinical_importance=importance,
                        references=refs,
                    )
                )

            elif ev.event_type == "examination_requested":
                name = str(details.get("name") or "Physical examination")
                norm_name = _norm(name)
                repeated = bool(details.get("repeated")) or details.get("status") == "already_requested"
                item = indexed["exams"].get(norm_name)
                display = display_name(item, name)

                if repeated:
                    category: ActionCategory = "reassessment"
                    status = "unnecessary"
                    priority = "low"
                    timing_ok = True
                    timing_note = None
                    expected_st = "Already performed (saved in chart)"
                    explanation = f"Repeated '{display}' even though its baseline finding was already recorded in this encounter."
                    importance = "Avoid redundant bedside steps unless reassessing after an acute intervention."
                else:
                    category = "physical_examination"
                    attempted_exams.add(norm_name)
                    exam_count_so_far += 1
                    priority = _priority_for_item(item, category="physical_examination", emergency=emergency)
                    timing_ok = True
                    timing_note = None
                    if not emergency and history_count_so_far == 0:
                        timing_ok = False
                        timing_note = "Performed physical examination before taking an initial history from the caregiver."

                    rel = (item or {}).get("relevance")
                    if rel == "not_indicated" or (item is None and details.get("status") == "unavailable"):
                        status = "unnecessary"
                        expected_st = "Not indicated"
                        explanation = f"'{display}' is not indicated for this child's presenting problem and did not contribute diagnostic value."
                    elif not timing_ok:
                        status = "partially_approved"
                        expected_st = f"{(rel or 'relevant').title()} — after initial history"
                        explanation = (
                            f"'{display}' is clinically relevant, but it was performed before obtaining any history from the caregiver in a non-emergency presentation."
                        )
                    else:
                        status = "approved"
                        expected_st = f"{(rel or 'relevant').title()} examination"
                        tp = (item or {}).get("teaching_point")
                        explanation = f"Appropriate pediatric examination ('{display}') aligned with the patient's presentation."
                        if tp:
                            explanation = f"{explanation} {tp}"
                    importance = (
                        "Essential bedside sign required to classify severity and guide investigation/treatment."
                        if priority in ("critical", "high")
                        else "Supports systematic clinical examination."
                    )

                if category == "physical_examination":
                    findings.append({"name": display, "kind": "examination",
                                     "result": _format_findings(details.get("result")) or "",
                                     "id": str((item or {}).get("id") or "")})
                refs = self._retrieve_for_action(self._key(item))
                evaluated_actions.append(
                    EvaluatedAction(
                        action_id=ev.event_id,
                        item_id=str((item or {}).get("id") or "") or None,
                        simulation_id=session.session_id,
                        case_id=case_id,
                        sequence_index=len(evaluated_actions) + 1,
                        action_name=display,
                        action_category=category,
                        timestamp=_utc(ev.timestamp).isoformat(),
                        elapsed_seconds=elapsed,
                        priority_level=priority,
                        expected_status=expected_st,
                        actual_status=str(details.get("status") or "completed"),
                        clinical_context=f"Phase: examination | Prior history turns: {history_count_so_far}",
                        related_findings=_format_findings(details.get("result")),
                        evaluation_status=status,
                        timing_appropriate=timing_ok,
                        timing_note=timing_note,
                        explanation=explanation,
                        clinical_importance=importance,
                        references=refs,
                    )
                )

            elif ev.event_type == "investigation_requested":
                name = str(details.get("name") or "Investigation")
                norm_name = _norm(name)
                repeated = bool(details.get("repeated")) or details.get("status") == "already_requested"
                is_imaging = details.get("kind") == "imaging" or norm_name in indexed["imaging"]
                item = indexed["imaging"].get(norm_name) if is_imaging else indexed["labs"].get(norm_name)
                display = display_name(item, name)
                category = "imaging" if is_imaging else "laboratory_tests"

                if not repeated:
                    (attempted_imaging if is_imaging else attempted_labs).add(norm_name)

                priority = _priority_for_item(item, category=category, emergency=emergency)
                timing_ok = True
                timing_note = None
                if not emergency and (history_count_so_far == 0 or exam_count_so_far == 0):
                    timing_ok = False
                    missing_prereq = (
                        "history taking and physical examination"
                        if history_count_so_far == 0 and exam_count_so_far == 0
                        else ("history taking" if history_count_so_far == 0 else "physical examination")
                    )
                    timing_note = f"Ordered '{display}' prematurely before completing {missing_prereq}."

                rel = (item or {}).get("relevance")
                if repeated:
                    status = "unnecessary"
                    priority = "low"
                    expected_st = "Duplicate order"
                    explanation = f"'{display}' was ordered more than once without clinical justification."
                elif rel == "not_indicated":
                    status = "not_approved" if not timing_ok else "unnecessary"
                    expected_st = "Not indicated for this case"
                    explanation = (
                        f"'{display}' is not indicated for this child's condition and exposes the patient to unnecessary testing."
                    )
                elif item is None and details.get("status") == "unavailable":
                    status = "not_approved" if not timing_ok else "unnecessary"
                    expected_st = "Not indicated / unavailable in case workup"
                    explanation = (
                        f"'{display}' is not part of the targeted diagnostic workup for this pediatric presentation."
                    )
                elif not timing_ok:
                    status = "partially_approved" if rel in ("essential", "helpful") else "not_approved"
                    expected_st = f"{(rel or 'targeted').title()} — after clinical assessment"
                    explanation = (
                        f"While '{display}' can provide diagnostic information, ordering it before completing initial clinical assessment violates diagnostic stewardship."
                    )
                else:
                    status = "approved"
                    expected_st = f"{(rel or 'helpful').title()} diagnostic order"
                    tp = (item or {}).get("teaching_point")
                    explanation = f"Appropriate order ('{display}') justified by the history and physical examination findings."
                    if tp:
                        explanation = f"{explanation} {tp}"

                importance = (
                    "Key diagnostic investigation for confirming severity, etiology, or complications."
                    if priority in ("critical", "high")
                    else "Adjunctive investigation; should always follow clinical assessment."
                )
                if not repeated:
                    findings.append({"name": display, "kind": category.replace("_", " "),
                                     "result": _format_findings(details.get("result")) or ""})
                refs = self._retrieve_for_action(self._key(item))
                evaluated_actions.append(
                    EvaluatedAction(
                        action_id=ev.event_id,
                        item_id=str((item or {}).get("id") or "") or None,
                        simulation_id=session.session_id,
                        case_id=case_id,
                        sequence_index=len(evaluated_actions) + 1,
                        action_name=display,
                        action_category=category,
                        timestamp=_utc(ev.timestamp).isoformat(),
                        elapsed_seconds=elapsed,
                        priority_level=priority,
                        expected_status=expected_st,
                        actual_status=str(details.get("status") or "completed"),
                        clinical_context=f"Phase: investigations | Prior history: {history_count_so_far}, exams: {exam_count_so_far}",
                        related_findings=_format_findings(details.get("result")),
                        evaluation_status=status,
                        timing_appropriate=timing_ok,
                        timing_note=timing_note,
                        explanation=explanation,
                        clinical_importance=importance,
                        references=refs,
                    )
                )

            elif ev.event_type == "diagnosis_submitted":
                diagnosis_event_seen = True
                sub_diag = str(details.get("diagnosis") or session.diagnosis or "").strip()
                sub_plan = str(details.get("treatment_plan") or session.treatment_plan or "").strip()

                # Record treatment / management plan if provided
                findings_at_plan = list(findings)
                covered_at_plan = set(covered_history_ids)
                if sub_plan or gt["gradable_management"]:
                    mgmt_action = self._evaluate_management_action(
                        session=session,
                        case_id=case_id,
                        sequence_index=len(evaluated_actions) + 1,
                        timestamp=_utc(ev.timestamp).isoformat(),
                        elapsed_seconds=elapsed,
                        submitted_plan=sub_plan,
                        expected_management=gt["gradable_management"],
                        emergency=emergency,
                        case_topic=case_topic,
                        assessed_steps=_assessed_steps(
                            gt["gradable_management"], findings_at_plan, covered_at_plan, indexed),
                    )
                    evaluated_actions.append(mgmt_action)

                # Record Final Diagnosis as a mandatory evaluated action
                diag_action = self._build_final_diagnosis_action(
                    action_id=f"{ev.event_id}:diagnosis",
                    session=session,
                    case_id=case_id,
                    sequence_index=len(evaluated_actions) + 1,
                    timestamp=_utc(ev.timestamp).isoformat(),
                    elapsed_seconds=elapsed,
                    submitted_diagnosis=sub_diag,
                    expected_diagnosis=gt["final_diagnosis"],
                    differentials=gt["differentials"],
                    diagnosis_synonyms=gt["diagnosis_terms"],
                    history_count=history_count_so_far,
                    exam_count=exam_count_so_far,
                    case_topic=case_topic,
                )
                evaluated_actions.append(diag_action)

        # Even if the session timed out without a `diagnosis_submitted` event, record Final Diagnosis!
        if not diagnosis_event_seen:
            end_ts = _utc(events[-1].timestamp).isoformat() if events else datetime.now(UTC).isoformat()
            elapsed_end = (
                round(max(0.0, (_utc(events[-1].timestamp) - start_ts).total_seconds()), 2)
                if (events and start_ts is not None)
                else None
            )
            if (session.treatment_plan or "").strip() or gt["gradable_management"]:
                evaluated_actions.append(
                    self._evaluate_management_action(
                        session=session,
                        case_id=case_id,
                        sequence_index=len(evaluated_actions) + 1,
                        timestamp=end_ts,
                        elapsed_seconds=elapsed_end,
                        submitted_plan=(session.treatment_plan or "").strip(),
                        expected_management=gt["gradable_management"],
                        emergency=emergency,
                        case_topic=case_topic,
                        assessed_steps=_assessed_steps(
                            gt["gradable_management"], findings, covered_history_ids, indexed),
                    )
                )
            evaluated_actions.append(
                self._build_final_diagnosis_action(
                    action_id=f"{session.session_id}:final_diagnosis",
                    session=session,
                    case_id=case_id,
                    sequence_index=len(evaluated_actions) + 1,
                    timestamp=end_ts,
                    elapsed_seconds=elapsed_end,
                    submitted_diagnosis=session.diagnosis,
                    expected_diagnosis=gt["final_diagnosis"],
                    differentials=gt["differentials"],
                    diagnosis_synonyms=gt["diagnosis_terms"],
                    history_count=history_count_so_far,
                    exam_count=exam_count_so_far,
                    case_topic=case_topic,
                )
            )

        if findings_at_plan is None:
            findings_at_plan, covered_at_plan = list(findings), set(covered_history_ids)
        judged = None
        # Case teaching points and expected management steps are case text in
        # English; a translation call, run at the same time as the judge, puts them
        # into Arabic once (kept in memory), so the report stays Arabic even if the
        # judge fails and the judge's own reply stays short.
        teaching_points = list(dict.fromkeys([*_case_teaching_points(indexed), *gt["gradable_management"]]))
        if self.judge_llm is not None:
            untranslated = (
                [t for t in teaching_points if t not in TEACHING_POINTS_AR] if language == "ar" else []
            )
            judge_input = JudgeInput(
                turns=transcript,
                history_items=list(indexed["history_by_id"].values()),
                expected_diagnosis=gt["final_diagnosis"],
                diagnosis_synonyms=gt["diagnosis_terms"],
                differentials=gt["differentials"],
                submitted_diagnosis=(session.diagnosis or "").strip(),
                expected_management=gt["gradable_management"],
                submitted_plan=(session.treatment_plan or "").strip(),
                language=language,
                findings=[{k: f[k] for k in ("name", "kind", "result")} for f in findings_at_plan],
                management_reference=[r.supporting_passage for r in self._library.for_item(MANAGEMENT_KEY)],
                child_condition=_child_condition(indexed, gt, case_data, full_blueprint),
            )
            key = verdict_key(session.session_id, EVALUATOR_VERSION, judge_input)
            judged = cached_verdict(key)
            if judged is None:
                judged, _ = await asyncio.gather(
                    run_judge(self.judge_llm, judge_input),
                    translate_teaching_points(self.judge_llm, untranslated),
                )
                if judged is not None:
                    remember_verdict(key, judged)
            elif untranslated:
                # Same session, other language: reuse the verdicts, translate only.
                await translate_teaching_points(self.judge_llm, untranslated)
        volunteered: set[str] = set()
        if judged is None:
            # Rules only: the same half credit for what the caregiver told unasked.
            volunteered = _volunteered_items(
                indexed, [reply for _, reply in transcript], reply_fact_items, covered_history_ids)
        if judged is not None:
            # With the judge, an item counts only if the student asked it:
            # judge (quote verified) or the question named it (glossary).
            covered_history_ids = set(judged.history) | set(keyword_history_ids)
            history_evidence = {**keyword_history_ids, **judged.history}
            # What the caregiver told unasked: the judge's reading, plus the facts
            # the simulator cited for her answers.
            volunteered = _volunteered_items(
                indexed, [], reply_fact_items | judged.caregiver_told, covered_history_ids)
            generic_expected = not gt["gradable_management"] or any(
                f.code in GENERIC_MANAGEMENT_FLAGS for f in review_flags(gt, full_blueprint or case_data))
            evaluated_actions = _apply_judge_to_actions(
                evaluated_actions, judged, generic_expected=generic_expected,
                assessed_steps=_assessed_steps(
                    gt["gradable_management"], findings_at_plan, covered_at_plan or set(), indexed))
            evaluated_actions = _explain_credited_history(
                evaluated_actions, turn_items, keyword_history_ids, judged, indexed["history_by_id"],
                refs_for=lambda items: self._retrieve_for_action(*(self._key(it) for it in items[:2])),
            )

        # Patient safety: the code's age limits always apply; the judge adds what it finds.
        unsafe_found = unsafe_drugs(session.treatment_plan, _age_months(case_data, full_blueprint))
        unsafe_reasons = [d.reason for d in unsafe_found]
        if judged is not None and judged.unsafe_quote and not unsafe_found:
            unsafe_reasons.append(judged.unsafe_reason or judged.unsafe_quote)
        if unsafe_reasons:
            evaluated_actions = _unsafe_plan_not_approved(evaluated_actions, unsafe_reasons)
        elif (judged is None or not (judged.management_steps or judged.plan_verdict)) and (
                not gt["gradable_management"]
                or any(f.code in GENERIC_MANAGEMENT_FLAGS for f in review_flags(gt, full_blueprint or case_data))):
            # Without the guideline review a plan can only be matched to the case's
            # expected steps; when those are generic that would grade a correct
            # plan as wrong, so the plan waits for the review instead.
            evaluated_actions = _plan_awaits_review(evaluated_actions)

        missed = self._collect_missed_actions(
            indexed=indexed,
            covered_history_ids=covered_history_ids,
            attempted_exams=attempted_exams,
            attempted_labs=attempted_labs,
            attempted_imaging=attempted_imaging,
            emergency=emergency,
            case_topic=case_topic,
            volunteered=volunteered,
        )

        diag_status, diag_expl = _match_diagnosis(
            session.diagnosis, gt["final_diagnosis"], gt["differentials"], gt["diagnosis_terms"]
        )
        diag_refs = self._retrieve_for_action(DIAGNOSIS_KEY)
        if judged is not None and judged.diagnosis_verdict:
            diag_expl = _judged_diagnosis_explanation(
                diag_status, diag_expl, judged.diagnosis_verdict, judged.diagnosis_reason,
                session.diagnosis or "", gt["final_diagnosis"])
            diag_status = _VERDICT_STATUS[judged.diagnosis_verdict]
        diagnosis_eval = DiagnosisEvaluation(
            submitted_diagnosis=session.diagnosis,
            expected_diagnosis=gt["final_diagnosis"],
            evaluation_status=diag_status,
            priority_level="critical",
            explanation=diag_expl,
            differentials_to_consider=gt["differentials"][:5],
            references=diag_refs,
        )

        coverage = _essential_coverage(indexed, covered_history_ids, missed)
        breakdown, _flat_score, raw_scores = self._compute_scores(
            evaluated_actions, missed, coverage, history_partial=len(volunteered))
        domains = domain_scores(
            raw=raw_scores,
            actions=evaluated_actions,
            missed=missed,
            communication=_communication(student_questions, judged),
            history_evidence=history_evidence,
            coverage=coverage,
            history_labels={iid: item_label(iid, it) for iid, it in indexed["history_by_id"].items()},
        )
        overall_score = weighted_overall(domains)
        crit = critical_errors(
            diagnosis=diagnosis_eval,
            missed=missed,
            indexed=indexed,
            emergency=emergency,
            emergency_signals=emergency_signals,
            respiratory_case=bool(_RESPIRATORY.search(f"{case_topic} {' '.join(gt.get('diagnosis_terms', []))}")),
        )
        crit.extend(CriticalError(
            code="unsafe_management",
            message=f"The plan orders a drug that is unsafe at this age: {d.reason}.",
            evidence=d.quote,
        ) for d in unsafe_found)
        if judged is not None and judged.unsafe_quote and not unsafe_found:
            crit.append(CriticalError(
                code="unsafe_management",
                message=f"The management plan contains an unsafe instruction: {judged.unsafe_reason or 'see quote'}.",
                evidence=judged.unsafe_quote,
            ))
        passed = not crit and overall_score >= PASS_MARK
        flags = review_flags(gt, full_blueprint or case_data, management_reference=bool(
            judged is not None and judged.plan_verdict and self._library.for_item(MANAGEMENT_KEY)))
        band = (
            # A safety-critical error fails the attempt whatever the score: the
            # headline must not call it good performance.
            CRITICAL_BAND
            if crit
            else "Exemplary Clinical Performance"
            if overall_score >= 85
            else "Proficient Clinical Performance"
            if overall_score >= 70
            else "Developing — Needs Targeted Practice"
            if overall_score >= 50
            else "Unsatisfactory — Critical Gaps Identified"
        )
        strengths, improvements = self._build_takeaways(
            evaluated_actions, missed, diagnosis_eval, coverage, volunteered=volunteered
        )
        # Safety errors come first; the list is capped at 6 like before.
        improvements = [c.message for c in crit] + [
            i for i in improvements if not any(i.startswith(c.message[:20]) for c in crit)
        ]
        improvements = improvements[:6]
        comm = next(d for d in domains if d.domain == "communication")
        opening = [i for i in comm.items if i.item_id in ("greeting", "open_question", "identity")]
        if opening and all(i.done for i in opening):
            strengths.append("Opened the encounter well: greeted the caregiver, asked an open question and confirmed the child's identity.")
        if any(not i.done for i in comm.items) and len(improvements) < 6:
            missing = [COMMUNICATION_ADVICE.get(i.item_id, i.label.lower()) for i in comm.items if not i.done]
            improvements.append("Communication: " + "; ".join(missing) + ".")
        summary = _deterministic_summary(
            critical=crit,
            passed=passed,
            overall_score=overall_score,
            band=band,
            diagnosis_eval=diagnosis_eval,
            coverage=coverage,
            management=next(
                (a for a in evaluated_actions if a.action_category == "treatments_and_management"), None
            ),
        )
        llm_summary: str | None = None
        # With the judge, its coaching note replaces the separate summary call.
        if self.llm is not None and judged is None:
            llm_summary = await self._summarize_with_llm(
                case_topic=case_topic,
                overall_score=overall_score,
                diagnosis_eval=diagnosis_eval,
                strengths=strengths,
                improvements=improvements,
                coverage=coverage,
                critical=[c.message for c in crit],
                passed=passed,
                language=language,
            )

        sources_used = sorted(
            {
                f"{ref.source_title} ({ref.source_type})"
                for act in evaluated_actions
                for ref in act.references
            }
            | {
                f"{ref.source_title} ({ref.source_type})"
                for m in missed
                for ref in m.references
            }
        )

        report = SimulationEvaluationReport(
            evaluation_id=str(uuid4()),
            simulation_id=session.session_id,
            case_id=case_id,
            evaluated_at=datetime.now(UTC).isoformat(),
            overall_score_percent=overall_score,
            clinical_competency_band=band,
            summary_feedback=summary,
            strengths=strengths,
            areas_for_improvement=improvements,
            diagnosis_evaluation=diagnosis_eval,
            category_breakdown=breakdown,
            evaluated_actions=evaluated_actions,
            missed_critical_and_high_actions=missed,
            rag_sources_used=sources_used,
            evaluator_version=EVALUATOR_VERSION,
            domain_scores=domains,
            critical_errors=crit,
            passed=passed,
            pass_mark_percent=PASS_MARK,
            review_flags=flags,
            scoring_method="rules+judge" if judged is not None else "rules",
            knowledge_search="library",
            references_version=self._library.fingerprint,
        )
        if language == "ar":
            report = localize_report(report, teaching_points=TEACHING_POINTS_AR)
        if judged is not None and judged.coaching.get(language):
            report.summary_feedback = f"{report.summary_feedback} {judged.coaching[language]}"
        if llm_summary:
            # Written by the LLM in the requested language from the same facts.
            report.summary_feedback = llm_summary
        return report

    def _evaluate_management_action(
        self,
        *,
        session: SimulationSession,
        case_id: str,
        sequence_index: int,
        timestamp: str,
        elapsed_seconds: float | None,
        submitted_plan: str,
        expected_management: list[str],
        emergency: bool,
        case_topic: str,
        assessed_steps: list[str] | None = None,
    ) -> EvaluatedAction:
        priority: PriorityLevel = "critical" if emergency else "high"
        refs = self._retrieve_for_action(MANAGEMENT_KEY)
        if not submitted_plan:
            return EvaluatedAction(
                action_id=f"{session.session_id}:management_plan",
                simulation_id=session.session_id,
                case_id=case_id,
                sequence_index=sequence_index,
                action_name="Initial Treatment & Management Plan",
                action_category="treatments_and_management",
                timestamp=timestamp,
                elapsed_seconds=elapsed_seconds,
                priority_level=priority,
                expected_status="; ".join(expected_management[:3]) if expected_management else "Appropriate pediatric management plan",
                actual_status="not_submitted",
                clinical_context="Case disposition and management",
                related_findings=None,
                evaluation_status="not_approved",
                timing_appropriate=False,
                timing_note="Ended encounter without recording an initial management plan.",
                explanation="No treatment or management plan was recorded despite completing the encounter.",
                clinical_importance="Safe pediatric care requires translating the working diagnosis into concrete stabilization, treatment, and follow-up steps.",
                references=refs,
            )

        if not expected_management:
            return EvaluatedAction(
                action_id=f"{session.session_id}:management_plan",
                simulation_id=session.session_id,
                case_id=case_id,
                sequence_index=sequence_index,
                action_name=f"Management Plan: {submitted_plan[:110]}",
                action_category="treatments_and_management",
                timestamp=timestamp,
                elapsed_seconds=elapsed_seconds,
                priority_level=priority,
                expected_status="Evidence-aligned pediatric management",
                actual_status="submitted",
                clinical_context="Case disposition and management",
                related_findings=submitted_plan[:240],
                evaluation_status="approved",
                timing_appropriate=True,
                explanation="Submitted a structured initial management plan; compare against the supporting pediatric guideline/textbook recommendations below.",
                clinical_importance="Appropriate initial treatment and follow-up counseling prevent clinical deterioration.",
                references=refs,
            )

        plan_tokens = _tokens(submitted_plan)
        plan_concepts = management_concepts(submitted_plan)
        def step_done(step: str) -> bool:
            if is_assessment_step(step):
                # An assessment is done at the bedside: only the examination counts.
                return step in (assessed_steps or [])
            words = _tokens(step)
            return bool(
                (words and len(plan_tokens & words) / max(1, min(3, len(words))) >= 0.34)
                # Same intervention in other words or in Arabic ("أوكسجين" ~ "oxygen").
                or plan_concepts & management_concepts(step))

        matched_steps = [step for step in expected_management if step_done(step)]
        ratio = len(matched_steps) / len(expected_management)
        # Same thresholds as the judged path (_apply_judge_to_actions).
        if ratio >= 0.75:
            status: EvaluationStatus = "approved"
            expl = f"Management plan covers the key expected interventions ({'; '.join(x.rstrip('.') for x in matched_steps[:3])})."
        elif ratio >= 0.34:
            status = "partially_approved"
            missing = [s for s in expected_management if s not in matched_steps][:3]
            expl = (
                f"Management plan includes appropriate elements ({'; '.join(x.rstrip('.') for x in matched_steps[:2])}) "
                f"but omits expected steps: {'; '.join(x.rstrip('.') for x in missing)}."
            )
        else:
            status = "not_approved"
            expl = (
                f"Submitted plan ('{submitted_plan[:120]}') does not address the expected case management ({'; '.join(x.rstrip('.') for x in expected_management[:3])})."
            )

        return EvaluatedAction(
            action_id=f"{session.session_id}:management_plan",
            simulation_id=session.session_id,
            case_id=case_id,
            sequence_index=sequence_index,
            action_name=f"Management Plan: {submitted_plan[:110]}",
            action_category="treatments_and_management",
            timestamp=timestamp,
            elapsed_seconds=elapsed_seconds,
            priority_level=priority,
            expected_status="; ".join(x.rstrip(".") for x in expected_management[:3]),
            actual_status="submitted",
            clinical_context="Case disposition and management",
            related_findings=submitted_plan[:240],
            evaluation_status=status,
            timing_appropriate=True,
            explanation=expl,
            clinical_importance="Timely, evidence-based pediatric management reduces morbidity and prevents avoidable complications.",
            references=refs,
        )

    def _build_final_diagnosis_action(
        self,
        *,
        action_id: str,
        session: SimulationSession,
        case_id: str,
        sequence_index: int,
        timestamp: str,
        elapsed_seconds: float | None,
        submitted_diagnosis: str | None,
        expected_diagnosis: str | None,
        differentials: list[str],
        history_count: int,
        exam_count: int,
        case_topic: str,
        diagnosis_synonyms: list[str] | None = None,
    ) -> EvaluatedAction:
        status, expl = _match_diagnosis(
            submitted_diagnosis, expected_diagnosis, differentials, diagnosis_synonyms or []
        )
        timing_ok = history_count > 0 and exam_count > 0
        timing_note = None
        if submitted_diagnosis and not timing_ok:
            timing_note = "Formulated final diagnosis without completing both history taking and physical examination."
            if status == "approved":
                status = "partially_approved"
                expl = f"{expl} However, reaching a diagnosis without both history and physical examination risks anchoring bias."

        refs = self._retrieve_for_action(DIAGNOSIS_KEY)
        label = (
            f"Final Diagnosis: {submitted_diagnosis.strip()}"
            if submitted_diagnosis and submitted_diagnosis.strip()
            else "Final Diagnosis (Not Submitted)"
        )
        return EvaluatedAction(
            action_id=action_id,
            simulation_id=session.session_id,
            case_id=case_id,
            sequence_index=sequence_index,
            action_name=label,
            action_category="final_diagnosis",
            timestamp=timestamp,
            elapsed_seconds=elapsed_seconds,
            priority_level="critical",
            expected_status=expected_diagnosis or "Case-supported final diagnosis",
            actual_status="submitted" if (submitted_diagnosis and submitted_diagnosis.strip()) else "missing",
            clinical_context=f"Supporting workup: {history_count} history questions, {exam_count} examinations",
            # The evidence is the student's own answer; the reference is in expected_status.
            related_findings=(submitted_diagnosis or "").strip()[:240] or None,
            evaluation_status=status,
            timing_appropriate=timing_ok,
            timing_note=timing_note,
            explanation=expl,
            clinical_importance="Accurate diagnostic synthesis integrates pediatric history, physical signs, and targeted investigations to direct definitive therapy.",
            references=refs,
        )

    def _collect_missed_actions(
        self,
        *,
        indexed: dict[str, Any],
        covered_history_ids: set[str],
        attempted_exams: set[str],
        attempted_labs: set[str],
        attempted_imaging: set[str],
        emergency: bool,
        case_topic: str,
        volunteered: set[str] | None = None,
    ) -> list[MissedExpectedAction]:
        missed: list[MissedExpectedAction] = []
        seen_ids: set[str] = set()

        for hid, item in indexed["history_by_id"].items():
            if item.get("relevance") != "essential" or hid in covered_history_ids or item.get("volunteer_on_open_question"):
                continue
            seen_ids.add(hid)
            cat_label = str(item.get("category") or "history").replace("_", " ")
            rationale = item.get("teaching_point") or f"Essential history detail in '{cat_label}' was not explored."
            told = hid in (volunteered or set())
            if told:
                rationale = f"{VOLUNTEERED_NOTE} {rationale}"
            missed.append(
                MissedExpectedAction(
                    item_id=hid,
                    action_name=item_label(hid, item),
                    action_category="history_taking",
                    priority_level="high",
                    clinical_rationale=rationale,
                    volunteered=told,
                    references=self._retrieve_for_action(self._key(item, hid)),
                )
            )

        def check_dict(
            bucket: dict[str, dict[str, Any]],
            attempted: set[str],
            cat: ActionCategory,
        ) -> None:
            for item in bucket.values():
                iid = str(item.get("id") or "")
                if not iid or iid in seen_ids or item.get("relevance") != "essential":
                    continue
                if _norm(iid) in attempted or _norm(item.get("label")) in attempted:
                    continue
                seen_ids.add(iid)
                label = item_label(iid, item)
                prio = _priority_for_item(item, category=cat, emergency=emergency)
                rationale = (
                    item.get("teaching_point")
                    or f"Essential {cat.replace('_', ' ')} ('{label}') was required for complete assessment of this case."
                )
                missed.append(
                    MissedExpectedAction(
                        item_id=iid,
                        action_name=label,
                        action_category=cat,
                        priority_level=prio,
                        clinical_rationale=rationale,
                        references=self._retrieve_for_action(self._key(item, iid)),
                    )
                )

        check_dict(indexed["exams"], attempted_exams, "physical_examination")
        check_dict(indexed["labs"], attempted_labs, "laboratory_tests")
        check_dict(indexed["imaging"], attempted_imaging, "imaging")
        return missed

    def _compute_scores(
        self,
        actions: list[EvaluatedAction],
        missed: list[MissedExpectedAction],
        coverage: dict[str, tuple[int, int]] | None = None,
        *,
        history_partial: int = 0,
    ) -> tuple[list[CategoryBreakdown], float, dict[str, tuple[float, float]]]:
        """Per-category breakdown, the legacy flat score, and earned/possible per category."""
        weights: dict[PriorityLevel, float] = {
            "critical": 4.0,
            "high": 3.0,
            "medium": 2.0,
            "low": 1.0,
        }

        earned = 0.0
        possible = 0.0
        breakdown: list[CategoryBreakdown] = []
        raw: dict[str, tuple[float, float]] = {}

        for cat, label in CATEGORY_LABELS.items():
            cat_actions = [a for a in actions if a.action_category == cat]
            cat_missed = [m for m in missed if m.action_category == cat]
            if not cat_actions and not cat_missed:
                continue
            cat_earned = 0.0
            cat_possible = 0.0
            hist_cov = (coverage or {}).get("history_taking") if cat == "history_taking" else None
            if hist_cov is not None:
                # History is scored per essential item, not per question, so asking
                # the same thing twice neither inflates nor dilutes the score.
                # Questions about clearly unindicated topics still cost credit.
                done, total = hist_cov
                w = weights["high"]
                cat_earned = w * (done + VOLUNTEERED_CREDIT * history_partial)
                cat_possible = w * total + sum(
                    weights["low"] for a in cat_actions if a.evaluation_status == "unnecessary"
                )
            else:
                for a in cat_actions:
                    if a.evaluation_status == "not_applicable":
                        continue
                    w = weights[a.priority_level]
                    credit = action_credit(a)
                    cat_earned += w * credit
                    cat_possible += w
                for m in cat_missed:
                    cat_possible += weights[m.priority_level]

            earned += cat_earned
            possible += cat_possible
            raw[cat] = (cat_earned, cat_possible)
            pct = round((cat_earned / cat_possible) * 100.0, 1) if cat_possible > 0 else 100.0
            breakdown.append(
                CategoryBreakdown(
                    category=cat,
                    label=label,
                    performed_count=len(cat_actions),
                    approved_count=sum(1 for a in cat_actions if a.evaluation_status == "approved"),
                    partially_approved_count=sum(
                        1 for a in cat_actions if a.evaluation_status == "partially_approved"
                    ),
                    not_approved_count=sum(1 for a in cat_actions if a.evaluation_status == "not_approved"),
                    unnecessary_count=sum(1 for a in cat_actions if a.evaluation_status == "unnecessary"),
                    missed_essential_count=len(cat_missed),
                    essential_done=(coverage or {}).get(cat, (None, None))[0],
                    essential_total=(coverage or {}).get(cat, (None, None))[1],
                    score_percent=pct,
                )
            )

        overall = round((earned / possible) * 100.0, 1) if possible > 0 else 0.0
        return breakdown, overall, raw

    def _build_takeaways(
        self,
        actions: list[EvaluatedAction],
        missed: list[MissedExpectedAction],
        diag: DiagnosisEvaluation,
        coverage: dict[str, tuple[int, int]] | None = None,
        *,
        volunteered: set[str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Strengths/improvements derived from counts, so they cannot contradict the scores."""
        coverage = coverage or {}
        strengths: list[str] = []
        improvements: list[str] = []

        if diag.evaluation_status == "approved":
            strengths.append(f"Accurately established the final diagnosis ({diag.expected_diagnosis or diag.submitted_diagnosis}).")
        hist_done, hist_total = coverage.get("history_taking", (0, 0))
        if hist_total and hist_done / hist_total >= 0.8:
            strengths.append(f"Covered {hist_done} of {hist_total} essential history items.")
        exam_done, exam_total = coverage.get("physical_examination", (0, 0))
        if exam_total and exam_done == exam_total:
            strengths.append(f"Completed all {exam_total} essential examination items.")
        orders = [a for a in actions if a.action_category in ("laboratory_tests", "imaging")]
        wasteful_orders = [a for a in orders if a.evaluation_status in ("unnecessary", "not_approved")]
        if any(a.evaluation_status == "approved" for a in orders) and not wasteful_orders:
            strengths.append("Ordered targeted investigations without unnecessary tests.")

        if diag.evaluation_status != "approved":
            improvements.append(
                f"Review diagnostic criteria for {diag.expected_diagnosis or 'the primary pediatric condition'} and key differentials."
            )
        for cat, noun in (
            ("history_taking", "history"),
            ("physical_examination", "examination"),
            ("laboratory_tests", "laboratory"),
            ("imaging", "imaging"),
        ):
            cat_missed = [m for m in missed if m.action_category == cat]
            if not cat_missed:
                continue
            _done, total = coverage.get(cat, (0, len(cat_missed)))
            told = [m for m in cat_missed if m.item_id in (volunteered or set())]
            if told:
                improvements.append("The caregiver mentioned on her own: "
                                    f"{', '.join(m.action_name for m in told[:4])}; ask about their details.")
                cat_missed = [m for m in cat_missed if m not in told]
                if not cat_missed:
                    continue
            names = ", ".join(m.action_name for m in cat_missed[:4])
            improvements.append(f"Missed {len(cat_missed)} of {total} essential {noun} items: {names}.")
        mgmt = next((a for a in actions if a.action_category == "treatments_and_management"), None)
        if mgmt is not None and mgmt.actual_status == "not_submitted":
            improvements.append("No management plan was submitted; translate the working diagnosis into concrete treatment and follow-up steps.")
        elif mgmt is not None and mgmt.evaluation_status in ("not_approved", "partially_approved"):
            improvements.append("Management plan is incomplete compared with the expected case management.")
        unnecessary = [
            a for a in actions
            if a.action_category in ("physical_examination", "laboratory_tests", "imaging", "reassessment")
            and a.evaluation_status in ("unnecessary", "not_approved")
        ]
        if unnecessary:
            improvements.append(
                f"Avoid unnecessary or unindicated orders ({', '.join(a.action_name for a in unnecessary[:3])})."
            )
        timing_issues = [a for a in actions if not a.timing_appropriate and a.action_category != "treatments_and_management"]
        if timing_issues:
            improvements.append(
                f"Improve clinical sequencing: {len(timing_issues)} action(s) were performed before completing prerequisite history/examination."
            )

        return strengths[:4], improvements[:6]

    async def _summarize_with_llm(
        self,
        *,
        case_topic: str,
        overall_score: float,
        diagnosis_eval: DiagnosisEvaluation,
        strengths: list[str],
        improvements: list[str],
        coverage: dict[str, tuple[int, int]] | None = None,
        critical: list[str] | None = None,
        passed: bool | None = None,
        language: str = "en",
    ) -> str | None:
        messages = [
            {
                "role": "system",
                "content": (
                    "Write a concise 2-3 sentence pediatric clinical debrief summary for a medical student "
                    "based strictly on the supplied evaluation facts. Never contradict the counts in essential_items_done_of_total "
                    "(do not call an area complete unless done equals total). If critical_safety_errors is not empty, mention it first. "
                    + (
                        "Write in simple Modern Standard Arabic; keep medical terms and item names in English. "
                        if language == "ar"
                        else "Write in English. "
                    )
                    + "Do NOT invent book titles, chapters, or page numbers."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "case_topic": case_topic,
                        "overall_score_percent": overall_score,
                        "diagnosis_status": diagnosis_eval.evaluation_status,
                        "expected_diagnosis": diagnosis_eval.expected_diagnosis,
                        "submitted_diagnosis": diagnosis_eval.submitted_diagnosis,
                        "strengths": strengths,
                        "areas_for_improvement": improvements,
                        "passed": passed,
                        "critical_safety_errors": critical or [],
                        "essential_items_done_of_total": {
                            k: f"{d} of {t}" for k, (d, t) in (coverage or {}).items()
                        },
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            text = await self.llm.generate(
                messages, temperature=0.15, max_tokens=300 if language == "ar" else 160
            )
            cleaned = " ".join(text.split()).strip()
            return cleaned[:700] if cleaned else None
        except Exception as exc:  # noqa: BLE001 - the summary is optional; the rules summary stays
            logger.warning("evaluator_summary_failed error=%s", type(exc).__name__)
            return None
