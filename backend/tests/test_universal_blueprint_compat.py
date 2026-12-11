"""End-to-end tests for Universal Blueprint Compatibility (v3.2, v4.0, and future/custom templates)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.ai.examiner import AIEvaluatorService
from app.ai.f04.blueprint import project_history
from app.ai.rag.retriever import LocalKnowledgeRetriever
from app.ai.tutor import AITutorService
from app.feature05.clinical_integration import clinical_options
from app.feature05.clinical_review import build_clinical_review
from app.feature05.session_api import build_baseline_vitals, build_patient_summary
from app.services.blueprint_compat import (
    adapt_blueprint,
    adapt_for_session_snapshot,
    public_metadata_leak_issues,
)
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
TEMPLATE_V4_PATH = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "case_builder"
    / "assets"
    / "case_blueprint_v4.0_template.json"
)


def _rag() -> LocalKnowledgeRetriever:
    return LocalKnowledgeRetriever.from_directory(KNOWLEDGE_DIR)


def test_v4_template_neonatal_jaundice_runs_full_simulation_tutor_and_evaluator():
    """Verify a v4.0 blueprint (modeled on YA-DOK V2 form data) works across F03, F04, F05, Tutor & Evaluator."""
    base_v4 = json.loads(TEMPLATE_V4_PATH.read_text(encoding="utf-8"))
    # Leave case_id=null inside JSON just like raw template; Supabase case_code supplies it.
    base_v4["meta"].update({
        "title": "Newborn with Yellowish Skin and Poor Feeding",
        "short_brief": "10-day-old male neonate presenting with yellowish discoloration and reduced feeding.",
        "specialty": "Neonatology",
        "setting": "Inpatient",
        "difficulty": "easy",
        "estimated_duration_minutes": "15 min",
        "anonymized": True,
        "review_status": "approved",
    })
    base_v4["patient"].update({
        "display_name": "Yassin",
        "age": {"value": 10, "unit": "days", "precision": "as_recorded", "evidence": []},
        "sex": "Male",
        "weight_kg": "2 kllio 250 g ",
        "height_cm": "31. 5",
    })
    base_v4["persona"].update({
        "respondent_role": "mother",
        "speech_language": "ar-EG",
        "opening_line": "ابني بقاله تلات أيام لون جلده مصفر ومش بيرضع كويس.",
    })
    base_v4["clinical_history"] = [
        {
            "id": "h_jaundice",
            "category": "chief_complaint",
            "text": "Yellowish skin discoloration and decreased breastfeeding.",
            "status": "present",
            "timing": "3 days",
        },
        {
            "id": "h_seizures",
            "category": "negative_symptoms",
            "text": "Abnormal movements or convulsions",
            "status": "absent",
        },
        {
            "id": "h_unknown",
            "category": "family_history",
            "text": None,
            "status": "not_documented",
        },
    ]
    base_v4["physical_examination"] = [
        {
            "id": "temp",
            "system": "vitals",
            "label": "Temperature",
            "type": "vital",
            "value": 37.0,
            "unit": "°C",
            "status": "documented",
        },
        {
            "id": "hr",
            "system": "vitals",
            "label": "Heart Rate",
            "type": "vital",
            "value": 150,
            "unit": "bpm",
            "status": "documented",
        },
        {
            "id": "rr",
            "system": "vitals",
            "label": "Respiratory Rate",
            "type": "vital",
            "value": 50,
            "unit": "breaths/min",
            "status": "documented",
        },
        {
            "id": "bp",
            "system": "vitals",
            "label": "Blood Pressure",
            "type": "vital",
            "value": {"systolic": 80, "diastolic": 50, "unit": "mmHg"},
            "unit": "mmHg",
            "status": "documented",
        },
        {
            "id": "spo2",
            "system": "vitals",
            "label": "SpO₂",
            "type": "vital",
            "value": 0.98,
            "unit": "%",
            "status": "documented",
        },
        {
            "id": "skin_exam",
            "system": "skin",
            "label": "Skin Examination",
            "type": "exam",
            "finding": "Icteric colour over head, neck, and chest.",
            "status": "documented",
            "abnormal": True,
        },
    ]
    base_v4["investigations"]["laboratory"]["items"] = [
        {
            "id": "tsb_panel",
            "label": "Total & Direct Serum Bilirubin",
            "status": "performed",
            "result_status": "available",
            "results": [
                {"id": "tsb", "label": "TSB", "status": "available", "value": 18.0, "unit": "mg/dL", "flag": "high"},
                {"id": "dsb", "label": "Direct Bilirubin", "status": "available", "value": 0.2, "unit": "mg/dL", "flag": "normal"},
            ],
        },
        {
            "id": "unindicated_stool",
            "label": "Stool Culture",
            "status": "not_performed",
            "result_status": "not_available",
            "results": [],
        },
    ]
    base_v4["investigations"]["imaging"]["items"] = [
        {
            "id": "abd_us",
            "label": "Abdominal Ultrasound",
            "status": "performed",
            "result_status": "available",
            "modality": "ultrasound",
            "report_text": "Normal hepatobiliary tree.",
            "asset_ref": None,
            "results": [],
        }
    ]
    base_v4["ground_truth"]["final_diagnosis"] = {
        "id": "dx_jaundice",
        "label": "Neonatal Hyperbilirubinemia (Breastfeeding Jaundice)",
        "certainty": "confirmed",
    }
    base_v4["ground_truth"]["recommended_management_in_record"] = [
        {"id": "m1", "text": "Intensive phototherapy and frequent breastfeeding"},
        {"id": "m2", "text": "Serial serum bilirubin monitoring every 4-6 hours"},
    ]
    base_v4["educational_content"]["diagnosis_leak_terms"] = [
        "Hyperbilirubinemia",
        "Breastfeeding Jaundice",
    ]
    base_v4["educational_content"]["differential_candidates"] = [
        {"id": "d1", "label": "Neonatal Sepsis", "rationale": "Poor feeding in neonate"},
    ]
    base_v4["educational_content"]["relevance_by_item_id"] = [
        {"item_id": "h_jaundice", "relevance": "essential"},
        {"item_id": "skin_exam", "relevance": "essential"},
        {"item_id": "tsb_panel", "relevance": "essential"},
        {"item_id": "unindicated_stool", "relevance": "not_indicated"},
    ]

    # 1) Student snapshot must strip ground_truth & educational_content
    snapshot = adapt_for_session_snapshot(base_v4, expected_case_id="NEO-JAUNDICE-V4")
    assert snapshot["case_id"] == "NEO-JAUNDICE-V4"
    assert "ground_truth" not in snapshot
    assert "educational_content" not in snapshot
    assert snapshot["patient"]["weight_kg"] == 2.25
    assert snapshot["patient"]["height_cm"] == 31.5
    assert snapshot["patient"]["age_months"] == 0
    assert snapshot["patient"]["age_display"] == "10 days"
    assert snapshot["meta"]["estimated_duration_minutes"] == 15

    # 2) F04 Patient Chat projection works on both snapshot AND raw v4.0 blueprint
    proj_from_raw = project_history(base_v4)
    assert "10 days" in proj_from_raw.patient_description
    assert "Hyperbilirubinemia" in proj_from_raw.hidden_leak_terms
    prompt_json = proj_from_raw.as_prompt_data()
    assert "Timing: 3 days" in prompt_json
    assert "Negative / absent: Abnormal movements" in prompt_json
    assert "Hyperbilirubinemia" not in prompt_json

    # 3) F05 Patient Summary, Baseline Vitals, Options, Orders
    session = create_session(snapshot)
    summary = build_patient_summary(session)
    assert summary["display_name"] == "Yassin"
    assert summary["age_months"] == 0
    assert summary["weight_kg"] == 2.25

    vitals = build_baseline_vitals(session)
    assert vitals["BP"]["value"] == "80/50"
    assert vitals["SpO₂"]["value"] == "98.0" or vitals["SpO₂"]["value"] == "98"
    assert vitals["HR"]["value"] == "150"

    opts = clinical_options(session)
    assert any(e["id"] == "skin_exam" for e in opts["examinations"])
    assert any(i["id"] == "tsb_panel" for i in opts["investigations"])
    assert any(im["id"] == "abd_us" for im in opts["imaging"])

    # 4) AI Tutor flags premature TSB order before history/exam without leaking v4 diagnosis
    request_investigation(session, "Total & Direct Serum Bilirubin")
    tutor = AITutorService(retriever=_rag())
    adapted_truth = adapt_blueprint(base_v4, fallback_case_id="NEO-JAUNDICE-V4")["ground_truth"]
    hint = asyncio.run(tutor.evaluate(session, ground_truth=adapted_truth, idle_seconds=2.0))
    assert hint.should_notify is True
    assert hint.hint_type == "incorrect_action"
    assert "hyperbilirubinemia" not in (hint.hint_message or "").lower()

    # 5) Complete encounter and verify F05 Clinical Review + F07 AI Evaluator
    ask_patient(session, "متى بدأ الاصفرار؟", responder=lambda **_: "من تلات أيام يا دكتور.")
    session.events[-1].details["fact_ids"] = ["h_jaundice"]
    assert request_examination(session, "Skin Examination")["status"] == "completed"
    assert request_investigation(session, "Abdominal Ultrasound")["status"] == "completed"
    submit_diagnosis_and_plan(
        session,
        "Neonatal Hyperbilirubinemia (Breastfeeding Jaundice)",
        "Intensive phototherapy, frequent breastfeeding, and serial serum bilirubin monitoring",
    )
    advance_phase(session, SimulationPhase.HISTORY_TAKING)
    complete_session(session)

    f05_rev = build_clinical_review(session)
    assert f05_rev["essential_actions"]["total"] == 2  # skin_exam + tsb_panel
    assert f05_rev["essential_actions"]["attempted"] == 2

    evaluator = AIEvaluatorService(retriever=_rag())
    report = asyncio.run(evaluator.evaluate_session(session, full_blueprint=base_v4))
    assert report.diagnosis_evaluation.evaluation_status == "approved"
    mgmt = next(a for a in report.evaluated_actions if a.action_category == "treatments_and_management")
    assert mgmt.evaluation_status == "approved"


def test_future_v5_custom_template_with_extra_fields_works_without_code_changes():
    """Simulate a future schema_version 5.0 with renamed/flat keys and extra fields."""
    future_v5 = {
        "schema_version": "5.0-future",
        "id": "PED-FUTURE-50",
        "title": "Child with Fever and Fast Breathing",
        "summary": "2-year-old girl with fever, cough, and chest indrawing.",
        "department": "Pediatric Pulmonology",
        "complexity": "moderate",
        "brand_new_future_ai_avatar_config": {"pose": "sitting", "lighting": "warm"},
        "demographics": {
            "name": "Salma",
            "age": "2 years",
            "gender": "أنثى",
            "weight": "12.4 kg",
        },
        "vitals": {
            "temp": 38.9,
            "hr": 136,
            "rr": 48,
            "bp": "95/60",
            "spo2": "94%",
        },
        "history": {
            "chief_complaint": "High fever and cough with fast breathing for 3 days.",
            "feeding": "Able to drink fluids; no vomiting.",
        },
        "examination": {
            "chest": "Lower chest wall indrawing and bilateral crepitations.",
        },
        "investigations": {
            "laboratory": {
                "items": [
                    {"id": "cbc_future", "name": "CBC", "report_text": "WBC 17,500 /uL (neutrophilia)"}
                ]
            },
            "microbiology_future_group": {
                "items": [
                    {"id": "blood_cx", "name": "Blood Culture", "finding": "Pending at 24h"}
                ]
            },
            "radiology": {
                "items": [
                    {"id": "cxr_future", "name": "Chest Radiograph", "finding": "Right lower lobe consolidation."}
                ]
            },
        },
        "final_diagnosis": "Pneumonia",
        "diagnosis_leak_terms": ["Pneumonia", "التهاب رئوي"],
        "expected_management": ["Oral Amoxicillin for 5 days", "Follow-up in 2 days"],
        "relevance_map": {
            "chest": "essential",
            "cxr_future": "helpful",
        },
    }

    assert public_metadata_leak_issues(future_v5) == []
    # Passing raw future_v5 directly into create_session ALSO works without even calling from-case!
    raw_Safe = adapt_for_session_snapshot(future_v5)
    assert "Pneumonia" not in json.dumps(raw_Safe)
    assert raw_Safe["patient"]["sex"] == "female"
    assert raw_Safe["patient"]["age_months"] == 24

    proj = project_history(future_v5)
    assert len(proj.facts) == 2
    assert "Pneumonia" in proj.hidden_leak_terms

    session = create_session(future_v5)
    vitals = build_baseline_vitals(session)
    assert vitals["Temp"]["value"] == "38.9"
    assert vitals["RR"]["value"] == "48"

    ask_patient(session, "What is the problem?", responder=lambda **_: "Fever and cough for 3 days.")
    assert request_examination(session, "Chest")["status"] == "completed"
    cbc_res = request_investigation(session, "CBC")
    assert cbc_res["status"] == "completed"
    assert "17,500" in json.dumps(cbc_res["result"])
    assert request_investigation(session, "Chest Radiograph")["status"] == "completed"

    submit_diagnosis_and_plan(session, "Pneumonia", "Oral Amoxicillin for 5 days and follow-up")
    advance_phase(session, SimulationPhase.HISTORY_TAKING)
    complete_session(session)

    report = asyncio.run(AIEvaluatorService(retriever=_rag()).evaluate_session(session, full_blueprint=future_v5))
    assert report.diagnosis_evaluation.evaluation_status == "approved"
    assert report.overall_score_percent >= 75.0


def test_blank_v4_template_with_only_brief_does_not_crash_runtime():
    blank_v4 = json.loads(TEMPLATE_V4_PATH.read_text(encoding="utf-8"))
    blank_v4["meta"]["short_brief"] = "Infant presenting with acute watery diarrhea."
    snap = adapt_for_session_snapshot(blank_v4, expected_case_id="MINIMAL-V4")
    assert snap["case_id"] == "MINIMAL-V4"
    proj = project_history(snap)
    assert len(proj.facts) == 1
