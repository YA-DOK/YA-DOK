import json
from pathlib import Path

from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.case_lifecycle import _public_metadata_issues


def fixture():
    path = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_v4_diagnosis_leak():
    case = fixture()

    diagnosis = case["ground_truth"]["final_diagnosis"]["label"]
    case["meta"]["title"] = diagnosis

    bp = CaseBlueprintV40.model_validate(case)

    assert _public_metadata_issues(bp)


def test_v4_educational_leak_term():
    case = fixture()

    case["educational_content"]["diagnosis_leak_terms"] = [
        "private-answer-marker"
    ]
    case["meta"]["short_brief"] = "private-answer-marker"

    bp = CaseBlueprintV40.model_validate(case)

    assert _public_metadata_issues(bp)


def test_v4_safe_metadata():
    case = fixture()

    case["meta"]["title"] = "Clinical practice case"
    case["meta"]["subtitle"] = "History taking"
    case["meta"]["short_brief"] = "Assess the patient"

    bp = CaseBlueprintV40.model_validate(case)

    assert not _public_metadata_issues(bp)
