"""V3: baseline vital readings are learner-safe, case-derived, no clinical writes."""
from types import SimpleNamespace

from app.feature05.session_api import build_baseline_vitals


def test_vitals_use_only_case_values_and_allowlisted_units():
    case = {"exam_items": [
        {"id": "heart_rate", "system": "vitals", "type": "vital", "value": 104, "unit": "bpm"},
        {"id": "respiratory_rate", "system": "vitals", "type": "vital", "value": 24},
        {"id": "temperature", "system": "vitals", "type": "vital", "value": 38.4},
        {"id": "blood_pressure", "system": "vitals", "type": "vital", "value": "108/66"},
        {"id": "oxygen_saturation", "system": "vitals", "type": "vital", "value": 97},
        {"id": "chest", "system": "chest", "type": "physical", "finding": "SECRET"},
    ], "ground_truth": {"diagnosis": "SECRET"}}
    result = build_baseline_vitals(SimpleNamespace(case_data=case))
    assert result == {
        "HR": {"value": "104", "unit": "bpm"},
        "RR": {"value": "24", "unit": "/min"},
        "Temp": {"value": "38.4", "unit": "°C"},
        "BP": {"value": "108/66", "unit": "mmHg"},
        "SpO₂": {"value": "97", "unit": "%"},
    }
    assert "SECRET" not in str(result)


def test_vitals_never_fabricate_missing_data():
    result = build_baseline_vitals(SimpleNamespace(case_data={"exam_items": [
        {"id": "heart_rate", "type": "vital", "value": None},
        {"id": "temperature", "type": "vital", "value": "high fever", "finding": "SECRET"},
        {"id": "blood_pressure", "type": "vital", "value": "108/66; SECRET"},
    ]}))
    assert result == {}


def test_vitals_ignores_other_blueprint_sections():
    result = build_baseline_vitals(SimpleNamespace(case_data={
        "patient": {"age_months": 18},
        "investigations": [{"value": "SECRET"}],
        "ground_truth": {"diagnosis": "SECRET"},
        "exam_items": "not a list",
    }))
    assert result == {}
