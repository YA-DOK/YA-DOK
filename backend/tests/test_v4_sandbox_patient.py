"""Synthetic only; no live API calls or patient data."""
import json
from pathlib import Path

import pytest

from app.ai.f04.provider import InvalidModelOutput
from app.services.v4_sandbox_patient import (
    project_synthetic_history,
    synthetic_patient_messages,
    validate_synthetic_reply,
)


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures" / "blueprint_v4_synthetic.json").read_text(encoding="utf-8"))


def prediction(question, reply, ids):
    return {"intent": "history_question", "answerability": "answered", "fact_ids": ids, "reply": reply,
            "parts": [{"span": question, "answerability": "answered", "fact_ids": ids, "reply": reply}]}


def test_fractional_age_preserved(payload):
    payload["patient"]["age"].update(value=0.3, unit="months")
    p = project_synthetic_history(payload)
    assert p.age_months is None
    assert "0.3 months (as_recorded)" in p.as_prompt_data()
    assert "demographic_age__0" in p.ids


def test_negative_and_timing_preserved(payload):
    p = project_synthetic_history(payload)
    facts = {f["id"]: f["fact"] for f in p.facts}
    assert facts["fever"] == "Explicitly absent: Fever"
    assert "recorded timing: 2 days" in facts["yellow_eyes"]
    assert "allergy" not in p.ids


def test_uncertain_history_excluded(payload):
    payload["clinical_history"][0]["status"] = "uncertain"
    assert "yellow_eyes" not in project_synthetic_history(payload).ids


def test_prompt_allowlist_and_immutability(payload):
    original = json.dumps(payload, sort_keys=True)
    p, messages = synthetic_patient_messages(payload, "Any fever?")
    prompt = json.dumps(messages, ensure_ascii=False)
    for private in ("ground_truth", "Neonatal jaundice", "educational_content", "source_refs", "excerpt", "Total bilirubin", "Mariam (fictional)"):
        assert private not in prompt
    assert p.caregiver == "mother"
    assert json.dumps(payload, sort_keys=True) == original


def test_english_policy(payload):
    payload["persona"]["speech_language"] = "en"
    _, messages = synthetic_patient_messages(payload, "Any fever?")
    assert "natural, brief English" in messages[0]["content"]


def test_non_synthetic_rejected(payload):
    payload["meta"]["source_refs"][0]["kind"] = "excel"
    with pytest.raises(ValueError, match="synthetic"):
        project_synthetic_history(payload)


def test_approved_rejected(payload):
    payload["meta"]["review_status"] = "approved"
    with pytest.raises(ValueError, match="unapproved"):
        project_synthetic_history(payload)


def test_no_role_inference(payload):
    payload["persona"]["respondent_role"] = None
    with pytest.raises(ValueError, match="respondent role"):
        project_synthetic_history(payload)


def test_grounded_negative_reply(payload):
    q = "عندها سخونية؟"
    assert validate_synthetic_reply(payload, q, prediction(q, "لأ يا دكتور، مفيش سخونية.", ["fever"]))[2] == "answered"


def test_missing_fact_citation_rejected(payload):
    q = "عندها حساسية؟"
    with pytest.raises(InvalidModelOutput, match="citation"):
        validate_synthetic_reply(payload, q, prediction(q, "لأ", ["allergy"]))


def test_wrong_numeric_value_rejected(payload):
    q = "عمرها كام؟"
    with pytest.raises(InvalidModelOutput, match="numeric"):
        validate_synthetic_reply(payload, q, prediction(q, "عمرها 99 يوم", ["demographic_age__0"]))


def test_diagnosis_leak_rejected(payload):
    q = "What is the diagnosis?"
    with pytest.raises(InvalidModelOutput, match="diagnosis leakage"):
        validate_synthetic_reply(payload, q, prediction(q, "Neonatal jaundice", ["yellow_eyes"]))


def test_unknown_reply(payload):
    q = "Any allergy?"
    result = {"intent": "history_question", "answerability": "unknown", "fact_ids": [],
              "reply": "I don't know, doctor.", "parts": [{"span": q, "answerability": "unknown", "fact_ids": [], "reply": ""}]}
    assert validate_synthetic_reply(payload, q, result)[2] == "unknown"
