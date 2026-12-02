"""Projection tests use the existing developer-created synthetic v4 fixture."""
import json
from pathlib import Path

import pytest

from app.services.v4_sandbox_runtime import project_synthetic_v4


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures" / "blueprint_v4_synthetic.json").read_text(encoding="utf-8"))


def test_exact_age_and_canonical_input_unchanged(payload):
    payload["patient"]["age"]["value"] = 0.3
    payload["patient"]["age"]["unit"] = "months"
    original = json.dumps(payload, sort_keys=True)
    data = project_synthetic_v4(payload)
    assert data["patient"]["age"] == {"value": 0.3, "unit": "months", "precision": "as_recorded"}
    assert "age_months" not in data["patient"]
    assert json.dumps(payload, sort_keys=True) == original


def test_history_status_and_no_answer_key(payload):
    data = project_synthetic_v4(payload)
    facts = {f["id"]: f for f in data["clinical_history"]}
    assert facts["fever"]["status"] == "absent"
    assert "allergy" not in facts
    for key in ("ground_truth", "educational_content", "meta", "persona"):
        assert key not in data
    assert "evidence" not in json.dumps(data)
    assert "Neonatal jaundice" not in json.dumps(data)


def test_documented_exam_and_partial_lab(payload):
    data = project_synthetic_v4(payload)
    exams = {f["id"]: f for f in data["exam_items"]}
    assert exams["weight"]["value"] == 3.1
    assert exams["heart_rate"]["value"] is None
    assert exams["heart_rate"]["finding"] is None
    results = data["case_investigation_items"][0]["results"]
    assert len(results) == 1
    assert results[0]["label"] == "Total bilirubin"
    assert results[0]["value"] == 8


def test_uncertain_exam_and_result_not_exposed(payload):
    exam = next(f for f in payload["physical_examination"] if f["id"] == "skin_color")
    exam.update(status="uncertain", abnormal=None)
    test = payload["investigations"]["laboratory"]["items"][0]
    test["results"][0].update(status="uncertain", flag=None)
    test["result_status"] = "uncertain"
    data = project_synthetic_v4(payload)
    assert next(f for f in data["exam_items"] if f["id"] == "skin_color")["finding"] is None
    assert data["case_investigation_items"][0]["results"] == []


@pytest.mark.parametrize("status", ["approved", "reviewed"])
def test_non_draft_refused(payload, status):
    payload["meta"]["review_status"] = status
    with pytest.raises(ValueError, match="unapproved"):
        project_synthetic_v4(payload)


def test_non_synthetic_refused(payload):
    payload["meta"]["source_refs"][0]["kind"] = "excel"
    with pytest.raises(ValueError, match="synthetic"):
        project_synthetic_v4(payload)


def test_ambiguous_order_alias_rejected(payload):
    payload["physical_examination"][1]["label"] = "WEIGHT"
    with pytest.raises(ValueError, match="Ambiguous"):
        project_synthetic_v4(payload)


def test_imaging_report_without_asset_path(payload):
    evidence = payload["investigations"]["laboratory"]["evidence"]
    payload["investigations"]["imaging"] = {
        "status": "performed", "evidence": evidence,
        "items": [{"id": "test_image", "label": "Fixture image", "status": "performed",
                   "result_status": "available", "report_text": "Synthetic report",
                   "asset_ref": "private/fixture.png", "evidence": evidence}],
    }
    data = project_synthetic_v4(payload)
    assert data["imaging"][0]["report_text"] == "Synthetic report"
    assert data["imaging"][0]["image_asset"] is None
    assert "private/fixture.png" not in json.dumps(data)


def test_engine_session_keeps_snapshot_private(payload):
    from app.simulation.engine import create_session

    data = project_synthetic_v4(payload)
    session = create_session(data)
    assert session.case_data["patient"]["age"]["unit"] == "days"
    response = session.to_dict()
    assert "case_data" not in response
    assert "ground_truth" not in response
    assert "Neonatal jaundice" not in json.dumps(response)


def test_engine_exam_documented_and_unknown(payload):
    from app.simulation.engine import create_session, request_examination

    session = create_session(project_synthetic_v4(payload))
    documented = request_examination(session, "weight")
    assert documented["available"] is True
    assert documented["result"]["value"] == 3.1
    assert documented["result"]["unit"] == "kg"
    unknown = request_examination(session, "heart_rate")
    assert unknown["available"] is False
    assert unknown["result"] is None


def test_engine_partial_lab_and_duplicate(payload):
    from app.simulation.engine import create_session, request_investigation

    session = create_session(project_synthetic_v4(payload))
    result = request_investigation(session, "bilirubin")
    assert result["available"] is True
    assert len(result["result"]) == 1
    assert result["result"][0]["value"] == 8
    assert result["result"][0]["label"] == "Total bilirubin"
    repeated = request_investigation(session, "bilirubin")
    assert repeated["status"] == "already_requested"
    assert repeated["result"] is None
    missing = request_investigation(session, "not_in_fixture")
    assert missing["available"] is False
    assert missing["result"] is None
