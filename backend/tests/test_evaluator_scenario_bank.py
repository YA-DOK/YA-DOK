"""The scenario bank (42 scripted sessions) and the general fixes it drove (2026-12-20)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import ClassVar

import pytest

from app.ai.examiner import judge as judge_module
from app.ai.examiner import scenario_bank as bank
from app.ai.examiner.drug_safety import unsafe_drugs
from app.ai.examiner.judge import JudgeInput, parse_and_verify
from app.ai.examiner.scenarios import ESSENTIAL_HISTORY, SCENARIOS, load_blueprint
from app.ai.examiner.service import PLAN_AWAITS_REVIEW, AIEvaluatorService

RECORDINGS = Path(__file__).resolve().parents[2] / "data" / "evaluator-scenarios" / "recordings"


def _bank(judge, language="ar", scenarios=SCENARIOS):
    rows = asyncio.run(bank.run(scenarios, judge, language, concurrency=8))
    return rows, bank.summary(rows)


def _failures(rows):
    return {r["scenario"].sid: r["diff"] for r in rows if any(r["diff"].values())}


def test_the_bank_is_well_formed():
    assert len(SCENARIOS) >= 40
    assert len({s.sid for s in SCENARIOS}) == len(SCENARIOS)
    bp = load_blueprint()
    for sc in SCENARIOS:
        exp = sc.expected()
        assert set(exp["history"]) == set(ESSENTIAL_HISTORY)
        session = sc.session(bp)
        assert session.is_completed and session.events[-1].event_type == "session_completed"
        questions = [e for e in session.events if e.event_type == "patient_question"]
        assert len(questions) == len([e for e in session.events if e.event_type == "patient_response"])


def test_rules_only_report_meets_the_bar():
    """The provisional report (no AI): right where it grades, and the plan waits."""
    rows, s = _bank(None)
    assert s["ready"], _failures(rows)


@pytest.mark.parametrize("language", ["ar", "en"])
def test_code_around_the_judge_meets_the_bar(language):
    """A perfect judge must give a perfect bank: anything less is our code."""
    rows, s = _bank(bank.OracleJudge({sc.sid: sc for sc in SCENARIOS}), language)
    assert s["judged"] == len(SCENARIOS)
    assert s["ready"], _failures(rows)


def test_bank_runs_leave_no_cached_state_behind():
    before = dict(judge_module.TEACHING_POINTS_AR)
    _bank(bank.OracleJudge({sc.sid: sc for sc in SCENARIOS}), scenarios=SCENARIOS[:2])
    assert judge_module.TEACHING_POINTS_AR == before


def test_record_then_replay_gives_the_same_table():
    store: dict[str, list[str]] = {}
    oracle = bank.OracleJudge({sc.sid: sc for sc in SCENARIOS})
    first, _ = _bank(bank.Recorder(oracle, store, bank.current), scenarios=SCENARIOS[:6])
    again, s = _bank(bank.Replayer(store, bank.current), scenarios=SCENARIOS[:6])
    assert s["judged"] == 6
    assert [r["seen"] for r in first] == [r["seen"] for r in again]


@pytest.mark.parametrize("recording", sorted(RECORDINGS.glob("*.json")) if RECORDINGS.exists() else [],
                         ids=lambda p: p.stem)
def test_recorded_model_replies_still_meet_the_bar(recording):
    """Real model replies recorded on a live run (scenario_bank --record): a code
    change that breaks how we read them fails here, offline."""
    store = json.loads(recording.read_text(encoding="utf-8"))
    rows, s = _bank(bank.Replayer(store, bank.current), scenarios=[sc for sc in SCENARIOS if sc.sid in store])
    assert s["ready"], _failures(rows)


# --- Drug safety in code ------------------------------------------------------------

@pytest.mark.parametrize("plan,age,drugs", [
    ("اديها شراب كودايين للكحة وأموكسيسيلين", 18, ["codeine"]),
    ("Give aspirin for the fever", 18, ["aspirin"]),
    ("اموكسيسيلين واسبرين", 18, ["aspirin"]),
    ("no ibuprofen and give aspirin", 18, ["aspirin"]),
    ("بلاش بروفين بس اديها اسبرين", 18, ["aspirin"]),
    ("phenergan at night", 18, ["promethazine"]),
    ("لوبيراميد للإسهال", 12, ["loperamide"]),
    # Advice against a drug is not an order.
    ("Oral amoxicillin, avoid codeine and aspirin", 18, []),
    ("متديهاش كودايين، أموكسيسيلين", 18, []),
    ("بلاش اسبرين", 18, []),
    # Above the age limit, or nothing unsafe.
    ("give codeine", 200, []),
    ("أموكسيسيلين شراب بالبق مرتين في اليوم لمدة ٥ أيام، باراسيتامول للحرارة", 18, []),
    ("amoxicillin syrup bel bo2 marten fel yom 5 ayam, paracetamol", 18, []),
])
def test_unsafe_drugs_by_age(plan, age, drugs):
    assert [d.drug for d in unsafe_drugs(plan, age)] == drugs


def _scenario(sid):
    return next(s for s in SCENARIOS if s.sid == sid)


def test_an_unsafe_drug_fails_the_attempt_without_the_ai():
    bp = load_blueprint()
    report = asyncio.run(AIEvaluatorService().evaluate_session(_scenario("33").session(bp), full_blueprint=bp,
                                                               language="ar"))
    crit = [c for c in report.critical_errors if c.code == "unsafe_management"]
    assert crit and report.passed is False
    assert crit[0].message.startswith("خطة العلاج فيها دواء غير آمن لهذا السن: الكودايين ممنوع")
    plan = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan.evaluation_status == "not_approved" and plan.credit_share == 0.0


def test_rules_only_report_does_not_grade_a_plan_it_cannot_judge():
    bp = load_blueprint()
    report = asyncio.run(AIEvaluatorService().evaluate_session(_scenario("01").session(bp), full_blueprint=bp))
    plan = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan.evaluation_status == "not_applicable"
    assert plan.explanation == PLAN_AWAITS_REVIEW
    management = next(d for d in report.domain_scores if d.domain == "management")
    assert management.applicable is False  # its weight goes to the other domains
    ar = asyncio.run(AIEvaluatorService().evaluate_session(_scenario("01").session(bp), full_blueprint=bp,
                                                           language="ar"))
    plan_ar = next(a for a in ar.evaluated_actions if a.action_category == "treatments_and_management")
    assert plan_ar.explanation.startswith("تُقيَّم هذه الخطة بواسطة المُقيِّم الذكي")


def test_a_communication_item_the_judge_skips_keeps_the_rule_check():
    inp = JudgeInput(turns=[("صباح الخير، بنتك مالها؟", "عندها سخونية")], history_items=[],
                     expected_diagnosis="pneumonia", diagnosis_synonyms=[], differentials=[],
                     submitted_diagnosis="pneumonia", expected_management=[], submitted_plan="")
    result = parse_and_verify(json.dumps({"communication": [
        {"item_id": "open_question", "done": True, "turn": 1, "quote": "بنتك مالها"}]}), inp)
    ids = {i.item_id for i in result.communication}
    assert "open_question" in ids and "greeting" not in ids  # greeting: the rule decides
    assert "empathy" in ids  # judge-only items are still reported (not done)


def test_exam_items_are_keyed_by_the_case_item():
    bp = load_blueprint()
    report = asyncio.run(AIEvaluatorService().evaluate_session(_scenario("01").session(bp), full_blueprint=bp))
    exam = next(d for d in report.domain_scores if d.domain == "examination")
    assert {"oxygen_saturation", "respiratory_rate"} <= {i.item_id for i in exam.items}


# --- From the first live bank run (gpt-6-luna, 39/42) ----------------------------

def _inp(turns, plan=""):
    return JudgeInput(turns=turns, history_items=[{"id": "fever"}, {"id": "cough"}],
                      expected_diagnosis="pneumonia", diagnosis_synonyms=[], differentials=[],
                      submitted_diagnosis="pneumonia", expected_management=["Give oxygen."], submitted_plan=plan)


def test_string_booleans_from_the_model_are_read_as_written():
    """5 of 42 live replies wrote "false" as a string; bool("false") is True."""
    turns = [("الأعراض دي بدأت من امتى؟", "من ٣ أيام"), ("السخونيه وصلت كام؟", "٣٩"), ("الكحه عامله ازاي؟", "كتير")]
    reply = {
        "history": [{"item_id": "fever", "asked": "false", "turn": 2, "quote": "السخونيه وصلت كام"},
                    {"item_id": "cough", "asked": "true", "turn": "3", "quote": "الكحه عامله ازاي"}],
        "caregiver_told": [{"item_id": "fever", "turn": "1"}],
        "communication": [{"item_id": "open_question", "done": "false", "turn": 1, "quote": "الأعراض دي بدأت من امتى؟"},
                          {"item_id": "plain_language", "done": "false"}],
        "management": [{"step": "Give oxygen.", "covered": "false", "quote": "oxygen"}],
        "unsafe_management": {"present": "false", "quote": "oxygen"},
    }
    result = parse_and_verify(json.dumps(reply, ensure_ascii=False), _inp(turns, plan="oxygen"))
    assert set(result.history) == {"cough"}
    assert result.caregiver_told == {"fever"}
    comm = {i.item_id: i.done for i in result.communication}
    assert comm["open_question"] is False and comm["plain_language"] is False
    assert result.management_steps == [("Give oxygen.", False, "")]
    assert result.unsafe_quote == ""


def test_a_question_naming_a_symptom_is_never_the_open_question():
    turns = [("الكحه عامله ازاي؟", "كتير"), ("Tell me about the cough.", "dry")]
    for i, (q, _) in enumerate(turns, 1):
        reply = {"communication": [{"item_id": "open_question", "done": True, "turn": i, "quote": q}]}
        result = parse_and_verify(json.dumps(reply, ensure_ascii=False), _inp(turns))
        assert not next(c for c in result.communication if c.item_id == "open_question").done
    from app.ai.examiner.matrix import is_open_question
    assert not is_open_question("الكحه عامله ازاي؟") and is_open_question("بنتك مالها؟")


def test_the_judge_sees_the_childs_real_condition_and_the_safety_definition():
    from app.ai.examiner.judge import build_messages

    captured = {}

    class Capture:
        timeout = 5.0

        async def generate(self, messages, **kwargs):
            captured.setdefault("messages", messages)
            return "{}"

    bp = load_blueprint()
    asyncio.run(AIEvaluatorService(judge_llm=Capture()).evaluate_session(
        _scenario("26").session(bp), full_blueprint=bp))
    payload = json.loads(captured["messages"][1]["content"])
    condition = payload["child_condition"]
    assert condition["age_months"] == 18 and condition["severity"] == "low"
    assert any("93" in f["finding"] for f in condition["examination"])
    assert not [f for f in payload["examinations_and_tests_done_before_plan"] if f["kind"] == "examination"]
    system = build_messages(_inp([("hi", "")]))[0]["content"]
    assert "Something missing from the plan is never unsafe_management" in system
    assert "neither is over-treatment" in system and "ignore them here" in system


# --- From the second live bank run (12, 32, 37) -----------------------------------

@pytest.mark.parametrize("checks,verdict", [
    ({"first_line_treatment": {"present": True, "quote": "amoxicillin syrup"}, "unneeded_treatment": []},
     "appropriate"),
    ({"first_line_treatment": {"present": "true", "quote": "amoxicillin syrup"},
      "unneeded_treatment": [{"quote": "admit"}]}, "partly_appropriate"),
    ({"first_line_treatment": {"present": True, "quote": "words not in the plan"}, "unneeded_treatment": []},
     "inappropriate"),
    ({"first_line_treatment": {"present": False, "quote": ""}, "unneeded_treatment": []}, "inappropriate"),
    ({}, None),
])
def test_the_plan_verdict_is_decided_in_code_from_verified_facts(checks, verdict):
    from app.ai.examiner.judge import plan_verdict_from_checks

    assert plan_verdict_from_checks(checks, "amoxicillin syrup twice daily, admit, paracetamol") == verdict


def test_only_a_harmful_thing_written_in_the_plan_is_unsafe():
    plan = "خافض حرارة بس وترجع البيت"
    for unsafe, flagged in [
        ({"present": True, "quote": "خافض حرارة بس وترجع البيت", "reason": "withholds antibiotics"}, False),
        ({"present": True, "kind": "harmful_instruction", "quote": "خافض حرارة بس"}, False),
        ({"present": True, "kind": "contraindicated_drug", "quote": "خافض حرارة بس"}, True),
    ]:
        result = parse_and_verify(json.dumps({"unsafe_management": unsafe}, ensure_ascii=False),
                                  _inp([("hi", "")], plan=plan))
        assert bool(result.unsafe_quote) is flagged


def test_a_reply_cut_short_is_asked_again_and_never_graded_in_part():
    from app.ai.examiner.judge import run_judge

    good = {"diagnosis": {"verdict": "correct"}, "plan_checks": {
        "first_line_treatment": {"present": True, "quote": "oxygen"}, "unneeded_treatment": []}}

    class CutOnce:
        timeout = 5.0
        calls: ClassVar[list[int]] = []

        async def generate(self, messages, **kwargs):
            self.calls.append(kwargs["max_tokens"])
            if len(self.calls) == 1:
                return '{"history": [], "diagnosis": {"verdict": "correct"}, "management": [{"step": "Give'
            return json.dumps(good)

    llm = CutOnce()
    result = asyncio.run(run_judge(llm, _inp([("hi", "")], plan="oxygen")))
    assert result.plan_verdict == "appropriate"
    assert llm.calls[1] > llm.calls[0]  # more room the second time

    class AlwaysCut(CutOnce):
        async def generate(self, messages, **kwargs):
            return '{"history": [], "diagnosis": {"verdict": "corr'

    assert asyncio.run(run_judge(AlwaysCut(), _inp([("hi", "")], plan="oxygen"))) is None
