"""F05 session-owned patient identity presentation — no private blueprint leakage."""
from types import SimpleNamespace

from app.feature05.session_api import build_patient_summary


def test_patient_summary_returns_only_safe_allowlist():
    session = SimpleNamespace(case_data={
        "patient": {"display_name": "Omar K.", "age_months": 72, "sex": "male", "weight_kg": 22.3},
        "persona": {"respondent_role": "mother", "opening_line": "SECRET"},
        "meta": {"short_brief": "Cough for two days", "title": "SECRET"},
        "ground_truth": {"diagnosis": "SECRET"},
        "exam_items": [{"finding": "SECRET"}],
    })
    result = build_patient_summary(session)
    assert result == {
        "display_name": "Omar K.",
        "age_months": 72,
        "sex": "male",
        "weight_kg": 22.3,
        "respondent_role": "mother",
        "short_brief": "Cough for two days",
    }
    assert "SECRET" not in str(result)


def test_patient_summary_handles_missing_fields_without_fabrication():
    result = build_patient_summary(SimpleNamespace(case_data={"patient": {}, "persona": {}}))
    assert set(result.values()) == {None}


def test_patient_summary_refuses_untrusted_or_unreasonable_values():
    result = build_patient_summary(SimpleNamespace(case_data={
        "patient": {"display_name": {"unexpected": True}, "age_months": -2, "weight_kg": True, "sex": ["x"]},
        "meta": {"short_brief": "a"*400},
    }))
    assert result["display_name"] is None
    assert result["age_months"] is None
    assert result["weight_kg"] is None
    assert result["sex"] is None
    assert len(result["short_brief"]) == 160
