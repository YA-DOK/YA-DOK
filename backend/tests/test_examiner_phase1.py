"""AI Evaluator regressions from the first local run (2026-12-18, SYN-PED-RESP-001).

The fixture is that run's real event log on a fully synthetic case: the student
asked history in Arabic (some bundled), did 1 of 5 essential exams, ordered an
unneeded fasting glucose, submitted no plan and a wrong diagnosis on purpose.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.service import EVALUATOR_VERSION, history_item_id
from app.simulation.engine import SimulationEvent, SimulationPhase, SimulationSession

FIXTURE = Path(__file__).parent / "fixtures" / "evaluator" / "syn_ped_resp_001_arabic_session.json"


class NoEvidence:
    def retrieve(self, query, **kwargs):
        return []


def load_session() -> tuple[SimulationSession, dict]:
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    session = SimulationSession(
        case_data=fx["blueprint"], diagnosis=fx["diagnosis"],
        treatment_plan=fx["treatment_plan"], is_completed=True,
    )
    for e in fx["events"]:
        session.events.append(SimulationEvent(
            event_type=e["type"], phase=SimulationPhase(e["phase"]),
            details=e["details"], timestamp=datetime.fromisoformat(e["ts"]),
        ))
    return session, fx["blueprint"]


@pytest.fixture(scope="module")
def report():
    session, bp = load_session()
    return asyncio.run(
        AIEvaluatorService().evaluate_session(session, full_blueprint=bp)
    )


@pytest.mark.parametrize("fact_id,item_id", [
    ("onset_duration__0", "onset_duration"),
    ("allergies__12", "allergies"),
    ("cough", "cough"),
    ("demographic_age__0", "demographic_age"),
])
def test_history_item_id(fact_id, item_id):
    assert history_item_id(fact_id) == item_id


def test_history_asked_in_arabic_is_not_missed(report):
    missed_history = [m.item_id for m in report.missed_critical_and_high_actions
                      if m.action_category == "history_taking"]
    assert missed_history == []
    history = next(b for b in report.category_breakdown if b.category == "history_taking")
    assert history.score_percent == 100.0


def test_missed_exams_are_exactly_the_four_not_done(report):
    missed = sorted(m.item_id for m in report.missed_critical_and_high_actions)
    assert missed == ["chest_auscultation", "oxygen_saturation", "temperature", "work_of_breathing"]


def test_takeaways_do_not_contradict_the_counts(report):
    text = " ".join(report.strengths + report.areas_for_improvement + [report.summary_feedback])
    assert "Completed high-priority physical examination" not in text
    assert not any("examination" in s.lower() for s in report.strengths)
    assert "Missed 4 of 5 essential examination items" in text
    assert "examination 1/5" in report.summary_feedback
    assert "history 6/6" in report.summary_feedback


def test_missing_plan_is_not_called_an_unnecessary_order(report):
    unnecessary = next(s for s in report.areas_for_improvement if s.startswith("Avoid unnecessary"))
    assert "Fasting glucose" in unnecessary
    assert "Management" not in unnecessary
    assert any(s.startswith("No management plan was submitted") for s in report.areas_for_improvement)


def test_wrong_diagnosis_and_unneeded_test_still_caught(report):
    assert report.diagnosis_evaluation.evaluation_status == "not_approved"
    glucose = next(a for a in report.evaluated_actions if a.action_name == "Fasting glucose")
    assert glucose.evaluation_status == "unnecessary"


def test_report_carries_evaluator_version(report):
    assert report.evaluator_version == EVALUATOR_VERSION


# --- Second local run (after the first patch): mixed Arabic/English history -------

MIXED = Path(__file__).parent / "fixtures" / "evaluator" / "syn_ped_resp_001_mixed_session.json"


def load_mixed(extra_events: list[dict] | None = None) -> tuple[SimulationSession, dict]:
    bp = json.loads(FIXTURE.read_text(encoding="utf-8"))["blueprint"]
    fx = json.loads(MIXED.read_text(encoding="utf-8"))
    session = SimulationSession(
        case_data=bp, diagnosis=fx["diagnosis"], treatment_plan=fx["treatment_plan"], is_completed=True,
    )
    events = fx["events"][:7] + (extra_events or []) + fx["events"][7:]
    for e in events:
        session.events.append(SimulationEvent(
            event_type=e["type"], phase=SimulationPhase(e["phase"]),
            details=e["details"], timestamp=datetime.fromisoformat(e["ts"]),
        ))
    return session, bp


def evaluate(session, bp):
    return asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))


@pytest.fixture(scope="module")
def mixed_report():
    return evaluate(*load_mixed())


def test_mixed_language_fever_question_counts_for_fever(mixed_report):
    missed = sorted(m.item_id for m in mixed_report.missed_critical_and_high_actions)
    assert "fever" not in missed
    assert missed == ["allergies", "breathing_difficulty", "cough"]


def test_card_and_summary_use_the_same_history_count(mixed_report):
    history = next(b for b in mixed_report.category_breakdown if b.category == "history_taking")
    assert (history.essential_done, history.essential_total) == (3, 6)
    assert history.missed_essential_count == history.essential_total - history.essential_done
    # 3 asked + half credit for cough and breathing, which the caregiver told unasked.
    assert history.score_percent == 66.7
    assert "history 3/6" in mixed_report.summary_feedback
    assert any(s.startswith("The caregiver mentioned on her own:") for s in mixed_report.areas_for_improvement)
    assert any(s.startswith("Missed 1 of 6 essential history items") for s in mixed_report.areas_for_improvement)


def test_repeating_a_question_does_not_change_the_history_score(mixed_report):
    repeat = [
        {"type": "patient_question", "phase": "introduction", "ts": "2026-12-18T13:22:40+00:00",
         "details": {"question": "What brings you here today?"}},
        {"type": "patient_response", "phase": "introduction", "ts": "2026-12-18T13:22:40+00:00",
         "details": {"intent": "history_question", "answerability": "answered",
                     "fact_ids": ["chief_complaint__0"], "response": "Fever and cough."}},
    ] * 3
    repeated = evaluate(*load_mixed(repeat))
    def hist(r):
        return next(b for b in r.category_breakdown if b.category == "history_taking")
    assert hist(repeated).score_percent == hist(mixed_report).score_percent
    assert (hist(repeated).essential_done, hist(repeated).essential_total) == (3, 6)
    assert repeated.overall_score_percent == mixed_report.overall_score_percent
