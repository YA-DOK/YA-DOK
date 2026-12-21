import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.case_blueprint_v5 import CaseBlueprintV5

FIXTURE = Path(__file__).parent / "fixtures" / "blueprint_v5" / "synthetic_peds_opd_gastro_001.json"


@pytest.fixture
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_synthetic_fixture_validates(raw):
    case = CaseBlueprintV5.model_validate(raw)
    assert case.case_id == "PEDS_OPD_GASTRO_SYNTH_001"
    assert case.physiology is not None
    assert case.physiology.initial_state == "some_dehydration"


def test_learner_safe_view_hides_answer_key_and_findings(raw):
    case = CaseBlueprintV5.model_validate(raw)
    view = json.dumps(case.learner_safe_view(), ensure_ascii=False)
    for secret in [
        case.assessment.final_diagnosis.label,
        *[d.label for d in case.assessment.differentials],
        "Sunken",  # exam finding
        "teaching_point",
        "relevance",
        "evidence",
        "not_indicated",
    ]:
        assert secret not in view
    assert "Skin pinch" in view  # catalogue labels stay visible
    assert case.persona.opening_line in view


def test_duplicate_ids_rejected(raw):
    bad = copy.deepcopy(raw)
    bad["examination"][0]["id"] = bad["history"][0]["id"]
    with pytest.raises(ValidationError, match="duplicate"):
        CaseBlueprintV5.model_validate(bad)


def test_differential_must_cite_existing_facts(raw):
    bad = copy.deepcopy(raw)
    bad["assessment"]["differentials"][0]["fact_ids"] = ["hx_missing"]
    with pytest.raises(ValidationError, match="unknown fact ids"):
        CaseBlueprintV5.model_validate(bad)


def test_not_indicated_reserved_for_investigations(raw):
    bad = copy.deepcopy(raw)
    bad["history"][0]["relevance"] = "not_indicated"
    with pytest.raises(ValidationError, match="investigations only"):
        CaseBlueprintV5.model_validate(bad)


def test_state_overrides_only_target_exam_findings(raw):
    bad = copy.deepcopy(raw)
    bad["physiology"]["states"][1]["exam_overrides"]["hx_vomiting"] = "yes"
    with pytest.raises(ValidationError, match="overrides unknown exam ids"):
        CaseBlueprintV5.model_validate(bad)


def test_trigger_shape_enforced(raw):
    bad = copy.deepcopy(raw)
    bad["physiology"]["transitions"][0]["trigger"].pop("minutes")
    with pytest.raises(ValidationError, match="minutes mismatch"):
        CaseBlueprintV5.model_validate(bad)


def test_trigger_action_must_exist(raw):
    bad = copy.deepcopy(raw)
    bad["physiology"]["transitions"][1]["trigger"]["action_id"] = "mgmt_unknown"
    with pytest.raises(ValidationError, match="unknown action"):
        CaseBlueprintV5.model_validate(bad)


def test_clinician_evidence_needs_author(raw):
    bad = copy.deepcopy(raw)
    bad["history"][0]["evidence"] = [{"origin": "clinician_authored"}]
    with pytest.raises(ValidationError, match="authored_by"):
        CaseBlueprintV5.model_validate(bad)


def _approve(data: dict) -> dict:
    data["meta"]["review"] = {
        "status": "approved",
        "approved_by": "Reviewing clinician",
        "approved_at": "2026-12-11T10:00:00Z",
    }
    return data


def test_synthetic_case_cannot_be_approved(raw):
    with pytest.raises(ValidationError, match="synthetic cases cannot be approved"):
        CaseBlueprintV5.model_validate(_approve(copy.deepcopy(raw)))


def test_approval_blocks_ai_proposed_and_unrated(raw):
    data = _approve(copy.deepcopy(raw))
    data["meta"]["sources"] = [{"id": "synthetic_fixture", "kind": "clinician_notes", "label": "Notes"}]
    data["history"][1]["evidence"] = [{"origin": "ai_proposed"}]
    data["history"][2]["relevance"] = None
    with pytest.raises(ValidationError) as exc:
        CaseBlueprintV5.model_validate(data)
    message = str(exc.value)
    assert "ai_proposed evidence remains" in message
    assert "unrated items" in message


def test_clean_case_can_be_approved(raw):
    data = _approve(copy.deepcopy(raw))
    data["meta"]["sources"] = [{"id": "synthetic_fixture", "kind": "clinician_notes", "label": "Notes"}]
    case = CaseBlueprintV5.model_validate(data)
    assert case.meta.review.status == "approved"
