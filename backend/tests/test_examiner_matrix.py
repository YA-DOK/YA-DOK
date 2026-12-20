"""Approved evaluation matrix (2026-12-11): 6 weighted domains, critical errors, review flags."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.contracts import (
    DiagnosisEvaluation,
    DomainScore,
    MissedExpectedAction,
)
from app.ai.examiner.matrix import (
    DOMAIN_WEIGHTS,
    UNNECESSARY_EVIDENCE,
    VOLUNTEERED_EVIDENCE,
    communication_items,
    critical_errors,
    review_flags,
    weighted_overall,
)
from app.simulation.engine import SimulationEvent, SimulationPhase
from tests.test_examiner_phase1 import load_session

MIXED = Path(__file__).parent / "fixtures" / "evaluator" / "syn_ped_resp_001_mixed_session.json"


def run(session, bp):
    return asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))


@pytest.fixture(scope="module")
def first_run():
    return run(*load_session())


@pytest.fixture(scope="module")
def mixed_run():
    session, bp = load_session()
    fx = json.loads(MIXED.read_text(encoding="utf-8"))
    session.diagnosis, session.treatment_plan = fx["diagnosis"], fx["treatment_plan"]
    session.events = [SimulationEvent(
        event_type=e["type"], phase=SimulationPhase(e["phase"]), details=e["details"],
        timestamp=datetime.fromisoformat(e["ts"]),
    ) for e in fx["events"]]
    return run(session, bp)


def test_weights_match_the_approved_matrix():
    assert DOMAIN_WEIGHTS == {"communication": 15, "history": 25, "examination": 15,
                              "investigations": 15, "diagnosis": 20, "management": 10}
    assert sum(DOMAIN_WEIGHTS.values()) == 100


def test_overall_is_the_weighted_domain_sum(first_run, mixed_run):
    for report in (first_run, mixed_run):
        assert [d.domain for d in report.domain_scores] == list(DOMAIN_WEIGHTS)
        assert report.overall_score_percent == weighted_overall(report.domain_scores)


def test_inapplicable_domain_weight_is_shared():
    domains = [
        DomainScore(domain="history", label="", weight=25, score_percent=80),
        DomainScore(domain="investigations", label="", weight=15, score_percent=0, applicable=False),
        DomainScore(domain="diagnosis", label="", weight=20, score_percent=100),
    ]
    assert weighted_overall(domains) == round((80 * 25 + 100 * 20) / 45, 1)


def test_communication_items_bilingual():
    items = {i.item_id: i for i in communication_items(
        ["السلام عليكم يا مدام، أنا الدكتور أحمد", "خير يا مدام، إيه اللي جابكم النهارده؟", "اسمها إيه وعندها كام سنة؟"])}
    assert all(i.done for i in items.values())
    assert items["identity"].evidence.startswith("اسمها")
    english = {i.item_id: i.done for i in communication_items(["Hello, I'm Dr Sara", "What brings you here today?"])}
    assert english == {"greeting": True, "open_question": True, "identity": False}
    late = {i.item_id: i.done for i in communication_items(["fever?", "cough?", "vomiting?", "what brings you here?"])}
    assert late["open_question"] is False


def test_bare_complaint_question_is_open():
    items = {i.item_id: i.done for i in communication_items(["صباح الخير بنتك بتشتكي ؟"])}
    assert items["greeting"] and items["open_question"]
    # Naming the symptom makes it a closed question.
    assert not {i.item_id: i.done for i in communication_items(["بتشتكي من كحه؟"])}["open_question"]


def test_first_run_fails_on_oxygen_only(first_run):
    assert [c.code for c in first_run.critical_errors] == ["oxygen_not_measured"]
    assert first_run.passed is False
    assert first_run.areas_for_improvement[0].startswith("Oxygen saturation was never measured")
    assert "not passed" in first_run.summary_feedback
    # The headline never calls a failed, unsafe attempt good performance.
    assert first_run.clinical_competency_band == "Not Passed — Safety-Critical Error"


def test_mixed_run_passes(mixed_run):
    assert mixed_run.critical_errors == []
    assert mixed_run.passed is True
    identity = next(i for d in mixed_run.domain_scores if d.domain == "communication"
                    for i in d.items if i.item_id == "identity")
    assert identity.done and "اسمها" in identity.evidence


def test_every_done_item_has_evidence(first_run, mixed_run):
    for report in (first_run, mixed_run):
        for d in report.domain_scores:
            for item in d.items:
                if item.done:
                    assert item.evidence, (d.domain, item)
                else:  # only a marker: an unindicated order or what the caregiver told unasked
                    assert item.evidence in ("", UNNECESSARY_EVIDENCE, VOLUNTEERED_EVIDENCE), (d.domain, item)


def test_generic_management_is_flagged_for_doctor_review(first_run):
    assert "generic_expected_management" in [f.code for f in first_run.review_flags]
    specific = {"expected_management": ["Give oral amoxicillin 40 mg/kg twice daily for 5 days.",
                                        "Give oxygen if SpO2 < 90%."], "final_diagnosis": "Pneumonia"}
    assert review_flags(specific, {}) == []


def test_no_diagnosis_is_critical_and_setting_is_not_a_danger_sign():
    diag = DiagnosisEvaluation(submitted_diagnosis="", evaluation_status="not_approved", explanation="")
    missed = [MissedExpectedAction(item_id="temperature", action_name="Body Temperature",
                                   action_category="physical_examination", priority_level="critical",
                                   clinical_rationale="")]
    indexed = {"exams": {"temperature": {"id": "temperature", "label": "Body Temperature",
                                         "finding": "Elevated temperature."}}}
    errors = critical_errors(diagnosis=diag, missed=missed, indexed=indexed, emergency=True,
                             emergency_signals=["emergency"], respiratory_case=False)
    assert [e.code for e in errors] == ["no_diagnosis"]
    indexed["exams"]["temperature"]["finding"] = "Lethargic, hypothermic."
    errors = critical_errors(diagnosis=diag, missed=missed, indexed=indexed, emergency=True,
                             emergency_signals=["lethargic"], respiratory_case=False)
    assert "danger_sign_assessment_missed" in [e.code for e in errors]


def test_blueprint_critical_if_missed():
    diag = DiagnosisEvaluation(submitted_diagnosis="x", evaluation_status="approved", explanation="")
    missed = [MissedExpectedAction(item_id="glucose", action_name="Blood glucose",
                                   action_category="laboratory_tests", priority_level="high",
                                   clinical_rationale="")]
    indexed = {"labs": {"glucose": {"id": "glucose", "critical_if_missed": True}}}
    errors = critical_errors(diagnosis=diag, missed=missed, indexed=indexed, emergency=False,
                             emergency_signals=[], respiratory_case=False)
    assert [e.code for e in errors] == ["case_critical_item"]


def test_domains_quote_the_same_essential_counts_as_the_summary():
    from app.ai.examiner.matrix import domain_scores

    domains = domain_scores(
        raw={"physical_examination": (3.0, 6.0), "laboratory_tests": (1.0, 1.0)},
        actions=[], missed=[], communication=[], history_evidence={},
        coverage={"physical_examination": (4, 5), "laboratory_tests": (1, 1), "imaging": (0, 1)},
    )
    by = {d.domain: d for d in domains}
    assert (by["examination"].essential_done, by["examination"].essential_total) == (4, 5)
    assert (by["investigations"].essential_done, by["investigations"].essential_total) == (1, 2)
    assert by["examination"].categories == ["physical_examination", "reassessment"]
    assert by["communication"].essential_total is None
