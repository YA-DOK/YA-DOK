"""Fixes from the full Arabic simulation round (2026-12-20)."""
from __future__ import annotations

import asyncio
import json

from app.ai.examiner.history_topics import items_mentioned_in_reply
from app.ai.examiner.judge import _quotes_a_score
from app.ai.examiner.management_terms import assessment_steps_done
from app.ai.examiner.matrix import communication_items
from app.ai.examiner.service import AIEvaluatorService
from tests.test_examiner_phase1 import load_session

STEPS = [
    "Promptly assess breathing effort, oxygenation and overall clinical stability.",
    "Assess hydration and ability to tolerate oral fluids.",
    "Escalate care promptly if respiratory effort or oxygenation worsens.",
]


class CapturingJudge:
    def __init__(self, reply: dict):
        self.reply = reply
        self.messages: list = []

    async def generate(self, messages, **kwargs):
        self.messages = messages
        return json.dumps(self.reply, ensure_ascii=False)


def test_open_question_in_its_egyptian_forms():
    for q in ("صباح الخير بنتك بتشتكي بايه؟", "بنتك بتشتكي ب ايه", "بتشتكي من إيه؟", "بتشتكي بإيه يا مدام؟"):
        assert communication_items([q])[1].done, q
    assert not communication_items(["بتشتكي من كحه؟"])[1].done


def test_caregiver_reply_topics_include_onset_from_a_time_span():
    _session, bp = load_session()
    items = {h["id"]: h for h in bp["history_items"]}
    reply = "صباح النور، عندها سخونية وكحة بقالهم ٣ أيام، ومن امبارح بالليل نفسها بقى أسرع."
    assert set(items_mentioned_in_reply(reply, items)) == {"onset_duration", "fever", "cough", "breathing_difficulty"}
    assert items_mentioned_in_reply("على حد علمي مفيش حساسية معروفة من أدوية.", items) == ["allergies"]


def test_assessment_steps_are_done_by_the_examination():
    exams = ["Respiratory rate", "Heart rate", "Oxygen saturation (SpO2)", "Work of breathing"]
    assert assessment_steps_done(STEPS, exams) == [STEPS[0]]
    assert assessment_steps_done(STEPS, ["Heart rate"]) == []
    # Hydration from the history needs both intake and urine output.
    assert assessment_steps_done(STEPS, [*exams, "feeding"]) == [STEPS[0]]
    assert assessment_steps_done(STEPS, [*exams, "feeding", "urine output"]) == STEPS[:2]
    # "Escalate" is an action, never done by examining.
    assert STEPS[2] not in assessment_steps_done(STEPS, [*exams, "feeding", "urine output"])


def test_coaching_keeps_oxygen_values_but_not_scores():
    assert not _quotes_a_score("نسبة الأكسجين 93% يعني الأكسجين مش لازم")
    assert not _quotes_a_score("SpO2 is below 90%, so oxygen is not needed")
    assert _quotes_a_score("You scored 45%, try harder.")
    assert _quotes_a_score("غطيت 3 من 6")


def _open_question_only_session():
    """First turn only (open question; the caregiver tells onset, cough and breathing),
    then the exam, the orders and an admission + oxygen plan."""
    session, bp = load_session()
    keep, questions = [], 0
    for ev in session.events:
        if ev.event_type == "patient_question":
            questions += 1
        if ev.event_type in ("patient_question", "patient_response") and questions > 1:
            continue
        keep.append(ev)
    session.events[:] = keep
    session.diagnosis = "التهاب رئوي"
    session.treatment_plan = "حجز - اكسجين"
    return session, bp


VERDICT = {
    "history": [{"item_id": "chief_complaint", "asked": True, "turn": 1, "quote": "What brings you here today?"}],
    "communication": [],
    "diagnosis": {"verdict": "correct", "reason": "Same condition."},
    "management": [{"step": s, "covered": False, "quote": ""} for s in STEPS],
    "plan_appropriateness": {
        "verdict": "partly_appropriate",
        "reason": "SpO2 is 93% and the pneumonia is not severe, so admission and oxygen are not needed",
        "appropriate_items": [{"quote": "حجز", "why": "safe"}],
        "expected_plan": "Oral amoxicillin twice daily for 5 days at home, with follow-up in 3 days",
    },
    "unsafe_management": {"present": False},
    "coaching": "Ask about the details of what the mother told you.",
}


def test_volunteered_history_earns_half_and_is_shown_as_partial():
    session, bp = _open_question_only_session()
    judge = CapturingJudge(VERDICT)
    report = asyncio.run(AIEvaluatorService(judge_llm=judge).evaluate_session(session, full_blueprint=bp))

    told = {m.item_id for m in report.missed_critical_and_high_actions if m.volunteered}
    assert {"onset_duration", "cough"} <= told
    assert "chief_complaint" not in told
    history = next(d for d in report.domain_scores if d.domain == "history")
    partial = {i.item_id for i in history.items if i.partial}
    assert told <= partial
    assert any(i.startswith("The caregiver mentioned on her own:") for i in report.areas_for_improvement)
    # Half credit: better than not told at all, worse than asked.
    hist = next(b for b in report.category_breakdown if b.category == "history_taking")
    done, total = hist.essential_done, hist.essential_total
    assert hist.score_percent > round(100 * done / total, 1)

    # The judge saw what was examined, with results, and the reviewed management quote slot.
    payload = json.loads(judge.messages[1]["content"])
    names = {f["name"] for f in payload["examinations_and_tests_done_before_plan"]}
    assert "Respiratory rate" in names or "Respiratory Rate" in names
    assert "guideline_reference" in payload["management"]
    assert any(it["essential"] for it in payload["history_items"])

    mgmt = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert "Plan review: SpO2 is 93%" in mgmt.explanation
    assert "Expected for this child: Oral amoxicillin" in mgmt.explanation


def test_arabic_report_translates_the_new_sentences():
    session, bp = _open_question_only_session()
    report = asyncio.run(AIEvaluatorService(judge_llm=CapturingJudge(VERDICT)).evaluate_session(
        session, full_blueprint=bp, language="ar"))
    assert any(i.startswith("ذكرت الأم/المرافق من نفسها:") for i in report.areas_for_improvement)
    history = next(d for d in report.domain_scores if d.domain == "history")
    assert any(i.evidence == "(ذكرته الأم/المرافق، ولم تسأل عن تفاصيله)" for i in history.items if i.partial)
    mgmt = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert "المتوقع لهذا الطفل:" in mgmt.explanation


class FakeLibrary:
    """Every library key has one quote whose chunk id is the key itself."""

    fingerprint = "fake"

    def available(self) -> bool:
        return True

    def for_item(self, key):
        from app.ai.examiner.contracts import EvidenceReference

        return [EvidenceReference(chunk_id=str(key), source_id="who", source_type="guideline",
                                  source_title="WHO", supporting_passage=f"quote for {key}")]

    def for_items(self, *keys):
        out = []
        for k in dict.fromkeys(k for k in keys if k):
            out += self.for_item(k)
        return out[:2]


def _run(verdict, *, session=None, library=None, language="en"):
    if session is None:
        session, bp = _open_question_only_session()
    else:
        _, bp = load_session()
    service = AIEvaluatorService(judge_llm=CapturingJudge(verdict))
    return asyncio.run(service.evaluate_session(session, full_blueprint=bp, language=language,
                                                references=library))


def _plan(report):
    return next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")


def test_plan_text_never_covers_an_assessment_step():
    verdict = {**VERDICT, "management": [
        {"step": STEPS[0], "covered": True, "quote": "اكسجين"},
        {"step": STEPS[2], "covered": True, "quote": "حجز"},
    ]}
    mgmt = _plan(_run(verdict))
    assert "Plan covers: Escalate care" in mgmt.explanation
    assert "Plan covers: Promptly assess" not in mgmt.explanation
    assert "Not covered: Promptly assess breathing" in mgmt.explanation


def test_plan_grade_follows_the_guideline_review_when_expected_steps_are_generic():
    wrong = {**VERDICT, "plan_appropriateness": {**VERDICT["plan_appropriateness"], "verdict": "inappropriate"}}
    partly = _plan(_run(VERDICT))
    bad = _plan(_run(wrong))
    # 70% review + 30% steps (none of the steps done here).
    assert partly.credit_share == 0.42
    assert bad.credit_share == 0.0
    assert bad.evaluation_status == "not_approved"
    report = _run(wrong)
    assert next(d for d in report.domain_scores if d.domain == "management").score_percent == 0.0


def test_respiratory_rate_never_counted_is_a_critical_error():
    session, _ = _open_question_only_session()
    session.events[:] = [e for e in session.events if e.event_type != "examination_requested"]
    report = _run(VERDICT, session=session)
    codes = {c.code for c in report.critical_errors}
    assert "respiratory_rate_not_counted" in codes
    assert report.passed is False
    with_rr = _run(VERDICT)
    assert "respiratory_rate_not_counted" not in {c.code for c in with_rr.critical_errors}


def test_history_reference_follows_the_question_not_the_reply():
    report = _run(VERDICT, library=FakeLibrary())
    first = next(a for a in report.evaluated_actions if a.action_category == "history_taking")
    # The caregiver's answer also told onset, cough and breathing: not cited here.
    assert [r.chunk_id for r in first.references] == ["chief_complaint"]


def test_generic_management_flag_is_softer_with_a_reviewed_reference():
    plain = {f.code for f in _run(VERDICT).review_flags}
    with_ref = {f.code for f in _run(VERDICT, library=FakeLibrary()).review_flags}
    assert "generic_expected_management" in plain
    assert "generic_expected_management_with_reference" in with_ref
    assert "generic_expected_management" not in with_ref
    ar = _run(VERDICT, library=FakeLibrary(), language="ar")
    assert any(f.message.startswith("الخطة اتقيّمت بمرجع") for f in ar.review_flags)
