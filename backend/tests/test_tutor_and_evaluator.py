"""Comprehensive unit & integration tests for Pediatric RAG, AI Tutor, and AI Evaluator."""
from __future__ import annotations

import asyncio
from pathlib import Path

from app.ai.examiner import AIEvaluatorService
from app.ai.rag.retriever import LocalKnowledgeRetriever
from app.ai.tutor import AITutorService, TutorConfig, sanitize_hint_text
from app.simulation.engine import (
    SimulationPhase,
    advance_phase,
    ask_patient,
    complete_session,
    create_session,
    request_examination,
    request_investigation,
    submit_diagnosis_and_plan,
)

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


def _retriever() -> LocalKnowledgeRetriever:
    return LocalKnowledgeRetriever.from_directory(KNOWLEDGE_DIR)


ASTHMA_CASE = {
    "case_id": "PED-ASTHMA-01",
    "meta": {
        "title": "Child with Wheezing and Cough",
        "short_brief": "6-year-old boy presenting with acute cough, wheezing, and nocturnal dyspnea.",
        "specialty": "pediatrics",
    },
    "patient": {"display_name": "Omar", "age_months": 72, "sex": "male", "weight_kg": 20.0},
    "history_items": [
        {
            "id": "h_onset",
            "category": "present_history",
            "known": True,
            "facts": ["Recurrent nocturnal cough and wheeze triggered by viral URTI."],
            "relevance": "essential",
            "teaching_point": "Identify triggers, nocturnal pattern, and prior episodes.",
        },
        {
            "id": "h_family",
            "category": "family_history",
            "known": True,
            "facts": ["Father has allergic rhinitis."],
            "relevance": "essential",
        },
    ],
    "exam_items": [
        {
            "id": "rr",
            "system": "vitals",
            "label": "Respiratory Rate",
            "type": "vital",
            "value": 36,
            "unit": "/min",
            "abnormal": True,
            "relevance": "essential",
        },
        {
            "id": "chest_auscultation",
            "system": "respiratory",
            "label": "Chest Auscultation",
            "type": "exam",
            "finding": "Bilateral expiratory sibilant rhonchi (wheezes) with prolonged expiration.",
            "abnormal": True,
            "relevance": "essential",
        },
        {
            "id": "ear_exam",
            "system": "ent",
            "label": "Otoscopy",
            "type": "exam",
            "finding": "Normal tympanic membranes.",
            "abnormal": False,
            "relevance": "not_indicated",
        },
    ],
    "case_investigation_items": [
        {
            "id": "abg",
            "label": "Pulse Oximetry / Blood Gas",
            "relevance": "helpful",
            "results": [{"label": "SpO2", "value": 94, "unit": "%", "flag": "low"}],
        },
        {
            "id": "stool_analysis",
            "label": "Stool Analysis",
            "relevance": "not_indicated",
            "results": [],
        },
    ],
    "imaging": [
        {
            "id": "cxr",
            "label": "Chest X-ray",
            "modality": "xray",
            "report_text": "Hyperinflated lung fields without focal consolidation.",
            "relevance": "helpful",
        }
    ],
}

ASTHMA_BLUEPRINT_WITH_TRUTH = {
    **ASTHMA_CASE,
    "ground_truth": {
        "final_diagnosis": {
            "id": "dx_asthma",
            "label": "Acute Bronchial Asthma Exacerbation",
            "leak_terms": ["Bronchial Asthma", "Asthma"],
        },
        "distractors": [
            {"id": "dx_pneumonia", "label": "Bacterial Pneumonia"},
            {"id": "dx_fb", "label": "Foreign Body Aspiration"},
        ],
        "expected_management": [
            "Inhaled rapid-acting bronchodilator (salbutamol via spacer or nebulizer)",
            "Systemic oral corticosteroids",
            "Controlled oxygen supplementation if hypoxemic",
        ],
    },
}


def test_rag_contains_both_textbook_and_imci_guideline_with_real_pages():
    rag = _retriever()
    sources = rag.sources()
    assert "clinical-cases-paediatrics" in sources
    assert "who-imci-chart-booklet" in sources
    assert sources["clinical-cases-paediatrics"][1] == "textbook"
    assert sources["who-imci-chart-booklet"][1] == "guideline"

    asthma_hits = rag.retrieve("bronchial asthma wheezes cough history", limit=2, min_coverage=0.3)
    assert asthma_hits, "Expected textbook hit for bronchial asthma"
    cit = asthma_hits[0].citation
    assert cit.source_type == "textbook"
    assert cit.page_start is not None and 4 <= cit.page_start <= 18
    assert cit.passage in asthma_hits[0].chunk.text

    imci_hits = rag.retrieve("general danger signs lethargic unconscious convulsing", limit=2, min_coverage=0.3)
    assert imci_hits
    assert any(h.citation.source_type == "guideline" and h.citation.page_start == 5 for h in imci_hits)


def test_tutor_flags_premature_chest_xray_without_citations_or_diagnosis_leak():
    rag = _retriever()
    tutor = AITutorService(retriever=rag, config=TutorConfig())
    session = create_session(ASTHMA_CASE)
    request_investigation(session, "Chest X-ray")

    decision = asyncio.run(
        tutor.evaluate(
            session,
            ground_truth=ASTHMA_BLUEPRINT_WITH_TRUTH["ground_truth"],
            idle_seconds=2.0,
        )
    )
    assert decision.should_notify is True
    assert decision.hint_type == "incorrect_action"
    assert decision.hint_message is not None
    assert "asthma" not in decision.hint_message.lower()
    assert "page" not in decision.hint_message.lower()
    assert "chapter" not in decision.hint_message.lower()

    # Deduplication: passing the shown hint_id suppresses duplicate notification
    repeat = asyncio.run(
        tutor.evaluate(
            session,
            ground_truth=ASTHMA_BLUEPRINT_WITH_TRUTH["ground_truth"],
            shown_hint_ids={decision.hint_id or ""},
            idle_seconds=3.0,
        )
    )
    assert repeat.should_notify is False


def test_tutor_inactivity_triggers_next_step_after_history():
    rag = _retriever()
    tutor = AITutorService(
        retriever=rag,
        config=TutorConfig(history_to_exam_inactivity_seconds=30.0, min_history_turns_for_completion=3),
    )
    session = create_session(ASTHMA_CASE)
    for q in ("What is the main complaint?", "When did the cough start?", "Is it worse at night?"):
        ask_patient(session, q, responder=lambda **_: "He has been coughing at night.")

    # Thinking briefly (10s) -> must NOT interrupt
    early = asyncio.run(tutor.evaluate(session, idle_seconds=10.0))
    assert early.should_notify is False

    # Inactive past threshold (35s) -> prompts transition to physical examination
    overdue = asyncio.run(tutor.evaluate(session, idle_seconds=35.0))
    assert overdue.should_notify is True
    assert overdue.hint_type == "next_step"
    assert "examination" in (overdue.hint_message or "").lower()


def test_tutor_emergency_safety_rule_never_delays_stabilization():
    emergency_case = {
        **ASTHMA_CASE,
        "meta": {
            "short_brief": "10-month-old infant lethargic, cyanosis, severe respiratory distress, SpO2 84%.",
        },
        "exam_items": [
            {"id": "spo2", "system": "vitals", "label": "Oxygen Saturation", "type": "vital", "value": 84, "unit": "%", "abnormal": True, "relevance": "essential"}
        ],
    }
    tutor = AITutorService(retriever=_retriever())
    session = create_session(emergency_case)
    # Ordering urgent investigation immediately in an emergency must NOT trigger "complete history first"
    request_investigation(session, "Pulse Oximetry / Blood Gas")
    decision = asyncio.run(tutor.evaluate(session, idle_seconds=2.0))
    if decision.should_notify and decision.hint_message:
        assert "complete the history" not in decision.hint_message.lower()


def test_sanitize_hint_blocks_citations_and_leaks():
    assert sanitize_hint_text("According to Nelson Chapter 4 page 12, check vitals.", []) is None
    assert sanitize_hint_text("Suspect Bronchial Asthma and examine the chest.", ["Bronchial Asthma"]) is None
    clean = sanitize_hint_text("Complete the history before ordering imaging.", ["Bronchial Asthma"])
    assert clean == "Complete the history before ordering imaging."


def test_evaluator_grades_all_actions_including_final_diagnosis_and_attaches_real_citations():
    rag = _retriever()
    evaluator = AIEvaluatorService(retriever=rag)
    session = create_session(ASTHMA_CASE)

    # 1. Premature investigation before history/exam -> timing issue!
    request_investigation(session, "Chest X-ray")
    # 2. History question
    ask_patient(session, "When did the cough and wheezes start?", responder=lambda **_: "Two days ago at night.")
    # Seed F04-style fact_ids on the patient_response event
    session.events[-1].details["fact_ids"] = ["h_onset"]
    session.events[-1].details["intent"] = "history_question"
    session.events[-1].details["answerability"] = "answered"
    # 3. Essential examination (Chest Auscultation) -> approved
    request_examination(session, "Chest Auscultation")
    # 4. Unindicated investigation (Stool Analysis) -> unnecessary / not_approved
    request_investigation(session, "Stool Analysis")
    # 5. Submit diagnosis + management plan & complete
    submit_diagnosis_and_plan(
        session,
        "Acute Bronchial Asthma Exacerbation",
        "Inhaled salbutamol via spacer and oral corticosteroids",
    )
    advance_phase(session, SimulationPhase.HISTORY_TAKING)
    complete_session(session)

    report = asyncio.run(
        evaluator.evaluate_session(session, full_blueprint=ASTHMA_BLUEPRINT_WITH_TRUTH)
    )

    assert report.simulation_id == session.session_id
    assert 0.0 <= report.overall_score_percent <= 100.0
    assert report.diagnosis_evaluation.evaluation_status == "approved"

    categories = [a.action_category for a in report.evaluated_actions]
    assert "imaging" in categories
    assert "history_taking" in categories
    assert "physical_examination" in categories
    assert "laboratory_tests" in categories
    assert "treatments_and_management" in categories
    assert "final_diagnosis" in categories

    # Premature CXR flagged with timing_appropriate=False
    cxr_eval = next(a for a in report.evaluated_actions if a.action_name == "Chest X-ray")
    assert cxr_eval.timing_appropriate is False
    assert cxr_eval.evaluation_status in ("partially_approved", "not_approved")

    # Stool analysis flagged as unnecessary/not_approved
    stool_eval = next(a for a in report.evaluated_actions if a.action_name == "Stool Analysis")
    assert stool_eval.evaluation_status in ("unnecessary", "not_approved")

    # Final diagnosis recorded as critical action and approved
    dx_eval = next(a for a in report.evaluated_actions if a.action_category == "final_diagnosis")
    assert dx_eval.priority_level == "critical"
    assert dx_eval.evaluation_status == "approved"
    assert len(dx_eval.references) >= 1
    for ref in dx_eval.references:
        assert ref.source_type in ("textbook", "guideline")
        assert ref.source_title in ("Clinical Cases in Paediatrics", "WHO IMCI Chart Booklet")
        assert ref.page_label.startswith("p") or ref.page_label == "page unavailable"
        assert len(ref.supporting_passage) > 20

    # Missed essential Respiratory Rate & family history detected
    missed_ids = {m.item_id for m in report.missed_critical_and_high_actions}
    assert "rr" in missed_ids
    assert "h_family" in missed_ids
