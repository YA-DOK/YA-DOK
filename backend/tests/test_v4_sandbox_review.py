"""Check the existing descriptive review with a synthetic v4 runtime snapshot."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.feature05.clinical_review import build_clinical_review
from app.services.v4_sandbox_runtime import project_synthetic_v4
from app.simulation.engine import (
    complete_session,
    create_session,
    request_examination,
    request_investigation,
    submit_diagnosis_and_plan,
)


@pytest.fixture
def session():
    path = Path(__file__).parent / "fixtures" / "blueprint_v4_synthetic.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    return create_session(project_synthetic_v4(payload))


def finish(session):
    submit_diagnosis_and_plan(session, "Synthetic learner answer", "Synthetic plan")
    complete_session(session)


def test_live_review_is_refused(session):
    with pytest.raises(ValueError, match="after session completion"):
        build_clinical_review(session)


def test_completed_review_counts_actual_orders(session):
    assert request_examination(session, "weight")["available"] is True
    assert request_examination(session, "heart_rate")["available"] is False
    assert request_investigation(session, "bilirubin")["available"] is True
    assert request_investigation(session, "bilirubin")["status"] == "already_requested"
    finish(session)

    review = build_clinical_review(session)
    assert review["session_id"] == session.session_id
    assert review["request_counts"] == {
        "examination": 2,
        "investigation_or_imaging": 2,
        "repeated": 1,
        "unavailable": 1,
        "not_indicated": 0,
        "unrated": 3,
    }
    timing = review["request_timing"]
    assert timing["recorded_request_count"] == 4
    assert 0 <= timing["first_request_seconds"] <= timing["last_request_seconds"]


def test_no_unsupported_clinical_grading(session):
    request_examination(session, "weight")
    request_investigation(session, "not_in_fixture")
    finish(session)
    review = build_clinical_review(session)
    assert review["status"] == "review_only_not_graded"
    assert review["penalty_points"] is None
    assert review["penalty_status"] == "requires_clinician_approved_rubric"
    assert review["essential_actions"] == {"total": 0, "attempted": 0, "not_requested": 0}
    assert review["request_counts"]["unrated"] == 2
    assert review["request_counts"]["not_indicated"] == 0


def test_review_is_read_only_and_excludes_private_content(session):
    request_investigation(session, "bilirubin")
    finish(session)
    before = deepcopy(session.case_data), deepcopy(session.to_dict())
    review = build_clinical_review(session)
    assert (session.case_data, session.to_dict()) == before
    assert review == build_clinical_review(session)
    assert set(review) == {
        "session_id", "status", "request_counts", "essential_actions",
        "request_timing", "result_release_delay", "penalty_points", "penalty_status",
    }
    serialized = json.dumps(review)
    for private in ("Neonatal jaundice", "Total bilirubin", "ground_truth", "educational_content",
                    "Synthetic learner answer", "Synthetic plan", "source_refs", "excerpt"):
        assert private not in serialized
