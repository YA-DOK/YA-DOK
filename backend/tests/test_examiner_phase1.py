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
        AIEvaluatorService(retriever=NoEvidence()).evaluate_session(session, full_blueprint=bp)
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
    assert "fasting_glucose" in unnecessary
    assert "Management" not in unnecessary
    assert any(s.startswith("No management plan was submitted") for s in report.areas_for_improvement)


def test_wrong_diagnosis_and_unneeded_test_still_caught(report):
    assert report.diagnosis_evaluation.evaluation_status == "not_approved"
    glucose = next(a for a in report.evaluated_actions if a.action_name == "fasting_glucose")
    assert glucose.evaluation_status == "unnecessary"


def test_report_carries_evaluator_version(report):
    assert report.evaluator_version == EVALUATOR_VERSION
