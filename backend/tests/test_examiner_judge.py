"""LLM judge (Phase 3): quotes are verified in code, scores computed in code."""
from __future__ import annotations

import asyncio
import json

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.judge import JudgeInput, parse_and_verify, quote_in
from tests.test_examiner_phase1 import NoEvidence, load_session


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
    service = AIEvaluatorService(retriever=NoEvidence(), judge_llm=judge)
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


def test_semantic_diagnosis_and_management():
    plan = "Admit to the ward, give oxygen to keep SpO2 above 92%, start IV ampicillin, monitor breathing."
    verdict = {
        **FIRST_RUN_VERDICT,
        "diagnosis": {"verdict": "correct", "reason": "Lobar pneumonia is community-acquired pneumonia."},
        "management": [
            {"step": "Promptly assess breathing effort, oxygenation and overall clinical stability.",
             "covered": True, "quote": "give oxygen to keep SpO2 above 92%"},
            {"step": "Determine treatment and disposition according to clinician-approved pediatric guidance.",
             "covered": True, "quote": "Admit to the ward"},
            {"step": "Escalate care promptly if respiratory effort or oxygenation worsens.",
             "covered": True, "quote": "this text is not in the plan"},
        ],
    }
    report = run(FakeJudge(verdict), plan=plan, diagnosis="lobar pneumonia RLL")
    assert report.diagnosis_evaluation.evaluation_status == "approved"
    mgmt = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert mgmt.evaluation_status == "partially_approved"  # 2 of 4 verified
    assert "Not covered" in mgmt.explanation


def test_unsafe_plan_is_a_critical_error_only_with_a_real_quote():
    plan = "Give aspirin 100 mg for the fever and send home."
    unsafe = {**FIRST_RUN_VERDICT, "unsafe_management": {
        "present": True, "quote": "Give aspirin 100 mg", "reason": "aspirin is contraindicated in children"}}
    report = run(FakeJudge(unsafe), plan=plan)
    assert "unsafe_management" in [c.code for c in report.critical_errors]
    assert report.passed is False
    invented = {**FIRST_RUN_VERDICT, "unsafe_management": {"present": True, "quote": "give codeine"}}
    report = run(FakeJudge(invented), plan=plan)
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
    report = asyncio.run(AIEvaluatorService(retriever=NoEvidence(), llm=summary_llm, judge_llm=judge)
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
    service = AIEvaluatorService(retriever=NoEvidence())
    points = []
    for item in bp["history_items"] + bp["exam_items"] + bp.get("investigations", []) + bp.get("imaging", []):
        tp = item.get("teaching_point")
        if tp and tp not in points:
            points.append(tp)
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
    report = run(None, plan="حجز، أوكسجين، أموكسيسيلين")
    plan = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan.evaluation_status in ("approved", "partially_approved")
    assert domain(report, "management").score_percent > 0
