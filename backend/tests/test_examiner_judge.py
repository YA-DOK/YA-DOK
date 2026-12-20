"""LLM judge (Phase 3): quotes are verified in code, scores computed in code."""
from __future__ import annotations

import asyncio
import json

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.judge import JudgeInput, parse_and_verify, quote_in
from tests.test_examiner_phase1 import load_session


class FakeJudge:
    def __init__(self, reply: dict | str | Exception):
        self.reply = reply
        self.calls = 0

    async def generate(self, messages, **kwargs):
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)


FIRST_RUN_VERDICT = {
    "history": [
        {"item_id": "chief_complaint", "asked": True, "turn": 1, "quote": "What brings you here today?"},
        {"item_id": "onset_duration", "asked": True, "turn": 2, "quote": "بدأت إمتى وبتزيد ولا لأ"},
        {"item_id": "fever", "asked": True, "turn": 3, "quote": "سخونية"},
        # Fabricated quote: never said by the student -> must be dropped.
        {"item_id": "cough", "asked": True, "turn": 3, "quote": "how long has she been coughing"},
        {"item_id": "not_an_item", "asked": True, "turn": 1, "quote": "What brings you"},
    ],
    "communication": [
        {"item_id": "empathy", "done": True, "turn": 1, "quote": "I understand you are worried"},
        {"item_id": "plain_language", "done": True, "turn": 2, "quote": "بدأت إمتى"},
    ],
    "diagnosis": {"verdict": "incorrect", "reason": "Meningitis is not pneumonia."},
    "management": [],
    "unsafe_management": {"present": False},
}


def run(judge, *, plan: str | None = None, diagnosis: str | None = None):
    session, bp = load_session()
    if plan is not None:
        session.treatment_plan = plan
    if diagnosis is not None:
        session.diagnosis = diagnosis
    service = AIEvaluatorService(judge_llm=judge)
    return asyncio.run(service.evaluate_session(session, full_blueprint=bp))


def domain(report, name):
    return next(d for d in report.domain_scores if d.domain == name)


def test_quote_matching_ignores_punctuation_and_alef_forms():
    assert quote_in("بدأت امتى", "بدأت إمتى وبتزيد ولا لأ؟")
    assert quote_in("what brings you", "What brings you here today?")
    assert not quote_in("ok", "ok then")  # too short to be evidence
    assert not quote_in("coughing", "What brings you here today?")


def test_judge_credits_only_what_the_student_asked():
    report = run(FakeJudge(FIRST_RUN_VERDICT))
    assert report.scoring_method == "rules+judge"
    history = {i.item_id: i for i in domain(report, "history").items}
    assert history["onset_duration"].evidence == "بدأت إمتى وبتزيد ولا لأ"
    # Cough is still credited: turn 3 names it ("كحة"), via the glossary.
    assert history["cough"].done
    comm = {i.item_id: i for i in domain(report, "communication").items}
    assert comm["empathy"].done is False  # fabricated quote dropped
    assert comm["plain_language"].done and comm["plain_language"].method == "judge"


def test_volunteered_fact_is_not_credited_with_the_judge():
    # Rules alone credit onset because the caregiver's answer cited it.
    rules = run(None)
    assert "onset_duration" not in [m.item_id for m in rules.missed_critical_and_high_actions]
    verdict = {**FIRST_RUN_VERDICT, "history": [
        {"item_id": "chief_complaint", "asked": True, "turn": 1, "quote": "What brings you here today?"}]}
    judged = run(FakeJudge(verdict))
    # Turn 2 does ask about onset, but the judge did not confirm it and no glossary
    # word names it, so the judged run marks it missed: the judge is authoritative.
    assert "onset_duration" in [m.item_id for m in judged.missed_critical_and_high_actions]


def test_rules_only_when_judge_fails():
    judge = FakeJudge(RuntimeError("network down"))
    report = run(judge)
    assert judge.calls == 2  # json mode, then one plain retry
    assert report.scoring_method == "rules"
    assert len(domain(report, "communication").items) == 3


def test_unparseable_judge_reply_falls_back():
    assert run(FakeJudge("Sorry, I cannot help with that.")).scoring_method == "rules"


PLAN = "Admit to the ward, give oxygen to keep SpO2 above 92%, start IV ampicillin, monitor breathing."
MANAGEMENT_VERDICT = {
    **FIRST_RUN_VERDICT,
    "diagnosis": {"verdict": "correct", "reason": "Lobar pneumonia is community-acquired pneumonia."},
    "management": [
        {"step": "Promptly assess breathing effort, oxygenation and overall clinical stability.",
         "covered": True, "quote": "give oxygen to keep SpO2 above 92%"},
        # A placeholder step: not graded, whatever the judge says.
        {"step": "Determine treatment and disposition according to clinician-approved pediatric guidance.",
         "covered": True, "quote": "Admit to the ward"},
        {"step": "Escalate care promptly if respiratory effort or oxygenation worsens.",
         "covered": True, "quote": "this text is not in the plan"},
    ],
    "plan_checks": {"first_line_treatment": {"present": False, "quote": ""}, "unneeded_treatment": []},
}


def _mgmt(report):
    return next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")


def test_semantic_diagnosis_and_management():
    report = run(FakeJudge(MANAGEMENT_VERDICT), plan=PLAN, diagnosis="lobar pneumonia RLL")
    assert report.diagnosis_evaluation.evaluation_status == "approved"
    mgmt = _mgmt(report)
    # The placeholder is not graded. "Assess breathing ... oxygenation" is an assessment:
    # the plan's oxygen does not cover it, and SpO2 was never measured. The hydration
    # assessment was done in the history (feeding + urine). The escalate quote is fake.
    assert mgmt.evaluation_status == "not_approved"
    assert "Plan covers" not in mgmt.explanation
    assert "Already assessed in your examination: Assess hydration" in mgmt.explanation
    assert "Not covered: Promptly assess breathing" in mgmt.explanation
    assert "clinician-approved" not in mgmt.explanation + mgmt.expected_status


def test_correct_concrete_plan_is_credited_when_expected_steps_are_generic():
    verdict = {**MANAGEMENT_VERDICT, "plan_checks": {
        "first_line_treatment": {"present": True, "quote": "start IV ampicillin"}, "unneeded_treatment": []},
        "plan_appropriateness": {
        "reason": "First-line care for pneumonia with hypoxia.",
        "appropriate_items": [
            {"quote": "give oxygen to keep SpO2 above 92%", "why": "SpO2 is low"},
            {"quote": "start IV ampicillin", "why": "first-line antibiotic"},
            {"quote": "made up words", "why": "not in the plan"},
        ]}}
    report = run(FakeJudge(verdict), plan=PLAN, diagnosis="lobar pneumonia RLL")
    mgmt = _mgmt(report)
    assert mgmt.evaluation_status == "approved"
    assert "Correct for the diagnosis: give oxygen" in mgmt.explanation
    assert "made up words" not in mgmt.explanation
    assert any(f.code == "generic_expected_management" for f in report.review_flags)  # flag kept


def test_partly_right_plan_is_a_partial_item_in_the_matrix():
    verdict = {**MANAGEMENT_VERDICT, "plan_checks": {
        "first_line_treatment": {"present": True, "quote": "start IV ampicillin"},
        "unneeded_treatment": [{"quote": "Admit to the ward", "why": "not severe"}]},
        "plan_appropriateness": {
        "reason": "Admission is not needed.",
        "appropriate_items": [{"quote": "start IV ampicillin", "why": "antibiotic"}]}}
    report = run(FakeJudge(verdict), plan=PLAN, diagnosis="lobar pneumonia RLL")
    assert _mgmt(report).evaluation_status == "partially_approved"
    item = next(i for i in domain(report, "management").items)
    assert item.done and item.partial


def test_diagnosis_evidence_is_the_students_answer():
    report = run(FakeJudge(MANAGEMENT_VERDICT))
    diag = next(a for a in report.evaluated_actions if a.action_category == "final_diagnosis")
    submitted = diag.action_name.removeprefix("Final Diagnosis: ")
    assert diag.related_findings == submitted and "Expected" not in submitted
    assert domain(report, "diagnosis").items[0].evidence == submitted


def test_plain_language_is_judged_on_the_whole_conversation():
    from app.ai.examiner.judge import WHOLE_CONVERSATION

    report = run(FakeJudge(FIRST_RUN_VERDICT))
    comm = {i.item_id: i for i in domain(report, "communication").items}
    assert comm["plain_language"].done and comm["plain_language"].evidence == WHOLE_CONVERSATION
    session, bp = load_session()
    ar = asyncio.run(AIEvaluatorService(judge_llm=FakeJudge(FIRST_RUN_VERDICT))
                     .evaluate_session(session, full_blueprint=bp, language="ar"))
    comm_ar = {i.item_id: i for i in domain(ar, "communication").items}
    assert comm_ar["plain_language"].evidence == "(طوال المحادثة)"


def test_unsafe_plan_is_a_critical_error_only_with_a_real_quote():
    plan = "Give aspirin 100 mg for the fever and send home."
    unsafe = {**FIRST_RUN_VERDICT, "unsafe_management": {
        "present": True, "quote": "Give aspirin 100 mg", "reason": "aspirin is contraindicated in children"}}
    report = run(FakeJudge(unsafe), plan=plan)
    assert "unsafe_management" in [c.code for c in report.critical_errors]
    assert report.passed is False
    # The age limit is checked in code too, whatever the judge says.
    report = run(FakeJudge(FIRST_RUN_VERDICT), plan=plan)
    assert "unsafe_management" in [c.code for c in report.critical_errors]
    # A quote the plan does not contain is not trusted.
    invented = {**FIRST_RUN_VERDICT, "unsafe_management": {"present": True, "quote": "give codeine"}}
    report = run(FakeJudge(invented), plan="Give paracetamol for the fever and send home.")
    assert "unsafe_management" not in [c.code for c in report.critical_errors]


def test_parse_handles_fenced_json():
    inp = JudgeInput(turns=[("What brings you here today?", "")], history_items=[{"id": "chief_complaint"}],
                     expected_diagnosis="x", diagnosis_synonyms=[], differentials=[],
                     submitted_diagnosis="", expected_management=[], submitted_plan="")
    raw = "```json\n" + json.dumps({"history": [{"item_id": "chief_complaint", "asked": True, "turn": 1,
                                                  "quote": "What brings you here today?"}],
                                     "diagnosis": {"verdict": "correct"}}) + "\n```"
    result = parse_and_verify(raw, inp)
    assert result.history == {"chief_complaint": "What brings you here today?"}
    assert result.diagnosis_verdict is None  # no diagnosis submitted -> no verdict


class RecordingLLM(FakeJudge):
    def __init__(self, replies):
        super().__init__({})
        self.replies = list(replies)
        self.systems: list[str] = []

    async def generate(self, messages, **kwargs):
        self.calls += 1
        self.systems.append(messages[0]["content"])
        reply = self.replies.pop(0)
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)


def test_one_llm_call_per_evaluation_with_coaching():
    summary_llm = FakeJudge("should not be called")
    judge = FakeJudge({**FIRST_RUN_VERDICT, "coaching": "Ask about danger signs before ordering tests."})
    session, bp = load_session()
    report = asyncio.run(AIEvaluatorService(llm=summary_llm, judge_llm=judge)
                         .evaluate_session(session, full_blueprint=bp))
    assert (judge.calls, summary_llm.calls) == (1, 0)
    assert report.summary_feedback.endswith("Ask about danger signs before ordering tests.")
    assert report.summary_feedback.startswith("Overall clinical score")  # deterministic facts kept


def test_coaching_with_numbers_is_dropped():
    report = run(FakeJudge({**FIRST_RUN_VERDICT, "coaching": "You scored 45%, try harder."}))
    assert "try harder" not in report.summary_feedback


def test_teaching_points_follow_the_ui_language_and_switch_reuses_verdicts():
    from app.ai.examiner import judge as judge_module

    judge_module.TEACHING_POINTS_AR.clear()
    session, bp = load_session()
    service = AIEvaluatorService()
    points = []
    for item in bp["history_items"] + bp["exam_items"] + bp.get("investigations", []) + bp.get("imaging", []):
        tp = item.get("teaching_point")
        if tp and tp not in points:
            points.append(tp)
    from app.ai.examiner.service import _extract_ground_truth

    points += [m for m in _extract_ground_truth(bp, bp)["gradable_management"] if m not in points]
    llm = RecordingLLM([
        {**FIRST_RUN_VERDICT, "coaching": "Good structure."},           # English run: full judge
        {"teaching_points_ar": [f"نقطة تعليمية {i}" for i in range(len(points))]},  # Arabic: translate only
    ])
    service.judge_llm = llm
    en = asyncio.run(service.evaluate_session(session, full_blueprint=bp, language="en"))
    ar = asyncio.run(service.evaluate_session(session, full_blueprint=bp, language="ar"))
    assert llm.calls == 2 and llm.systems[1].startswith("Translate")
    assert en.overall_score_percent == ar.overall_score_percent
    rationales = [m.clinical_rationale for m in ar.missed_critical_and_high_actions]
    assert rationales and all("نقطة تعليمية" in r for r in rationales)
    assert not any("Measure and document temperature" in r for r in rationales)


def test_history_turns_name_only_what_they_were_credited_with():
    # The caregiver's answer to turn 2 cites onset, but with this verdict onset is
    # not credited (listed as missed), so no turn may say it addressed onset.
    verdict = {**FIRST_RUN_VERDICT, "history": [
        {"item_id": "chief_complaint", "asked": True, "turn": 1, "quote": "What brings you here today?"}]}
    report = run(FakeJudge(verdict))
    assert "onset_duration" in {m.item_id for m in report.missed_critical_and_high_actions}
    addressed = " ".join(
        a.explanation.split(".")[0] for a in report.evaluated_actions if a.action_category == "history_taking"
    )
    assert "Chief complaint" in addressed
    assert "onset" not in addressed.lower()


def test_judge_timeout_is_not_retried():
    judge = FakeJudge(TimeoutError())
    report = run(judge)
    assert judge.calls == 1  # a slow model is not asked twice
    assert report.scoring_method == "rules"


def test_judge_has_one_total_time_budget():
    class Slow(FakeJudge):
        timeout = 0.05  # seconds

        async def generate(self, messages, **kwargs):
            self.calls += 1
            await asyncio.sleep(10)
            return "{}"

    judge = Slow({})
    import time
    started = time.monotonic()
    report = run(judge)
    assert report.scoring_method == "rules"
    assert time.monotonic() - started < 3  # budget = timeout x 1.2 + 1 s


def test_arabic_plan_gets_credit_without_the_judge():
    """With concrete expected steps the rules match an Arabic plan by meaning."""
    session, bp = load_session()
    bp = {**bp, "ground_truth": {**bp["ground_truth"], "expected_management": [
        "Give supplemental oxygen.", "Start oral amoxicillin.", "Admit to the ward."]}}
    session.case_data = bp
    session.treatment_plan = "حجز، أوكسجين، أموكسيسيلين"
    report = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))
    plan = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan.evaluation_status in ("approved", "partially_approved")
    assert domain(report, "management").score_percent > 0


def test_generic_expected_steps_leave_the_plan_to_the_ai_review():
    report = run(None, plan="حجز، أوكسجين، أموكسيسيلين")
    plan = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan.evaluation_status == "not_applicable"
    assert domain(report, "management").applicable is False


def test_arabic_punctuation_and_counts():
    from app.ai.examiner.i18n_ar import ar_punct, count_ar, translate

    assert ar_punct("بداية الأعراض ومدتها, صعوبة التنفس") == "بداية الأعراض ومدتها، صعوبة التنفس"
    assert ar_punct("38.7 C, elevated") == "38.7 C, elevated"  # English case text untouched
    assert count_ar(4, "سؤال", "سؤالان", "أسئلة", "سؤالًا") == "4 أسئلة"
    assert count_ar(1, "فحص", "فحصان", "فحوص", "فحصًا") == "فحص واحد"
    assert count_ar(12, "سؤال", "سؤالان", "أسئلة", "سؤالًا") == "12 سؤالًا"
    assert translate("Supporting workup: 4 history questions, 6 examinations") == (
        "الخطوات الداعمة: 4 أسئلة في التاريخ المرضي، 6 فحوص")


def test_management_steps_are_translated_in_arabic_lists():
    from app.ai.examiner.i18n_ar import _with_teaching_points

    table = {"Assess hydration and ability to tolerate oral fluids.": "قيّم الترطيب وقدرة الطفل على الشرب."}
    out = _with_teaching_points("لم تُغطَّ: Assess hydration and ability to tolerate oral fluids.", table)
    assert out == "لم تُغطَّ: قيّم الترطيب وقدرة الطفل على الشرب."


def test_diagnosis_with_one_typo_and_no_contradiction():
    from app.ai.examiner.service import _judged_diagnosis_explanation, _match_diagnosis

    status, _ = _match_diagnosis("لتهاب رئوي", "Community-acquired pneumonia", [],
                                 ["pneumonia", "التهاب رئوي"])
    assert status == "approved"  # one missing letter is still the right diagnosis
    text = _judged_diagnosis_explanation(
        "not_approved", "Submitted 'x', which does not match the case diagnosis (CAP) ...",
        "correct", "Same condition.", "x", "CAP")
    assert "does not match" not in text and text.startswith("Submitted diagnosis ('x') accurately captures")
    assert text.endswith("Semantic check: correct (Same condition).")
