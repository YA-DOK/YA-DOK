import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes.case_approval import (
    ClinicalApprovalRequest,
    approve_case,
    settings,
)
from app.schemas.case_blueprint_v4 import CaseBlueprintV40


def make_request():
    path = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"
    case = json.loads(path.read_text(encoding="utf-8"))

    return ClinicalApprovalRequest(
        blueprint=case,
        evidence_reference="synthetic-test-only",
        medical_accuracy_confirmed=True,
        privacy_review_confirmed=True,
        source_review_confirmed=True,
    )


def test_v4_request_parsing():
    request = make_request()
    assert isinstance(request.blueprint, CaseBlueprintV40)
    assert request.blueprint.schema_version == "4.0"


def test_unverified_reviewer_blocked(monkeypatch):
    monkeypatch.setattr(
        settings, "clinical_reviewer_user_ids", ""
    )

    request = make_request()

    with pytest.raises(HTTPException) as error:
        approve_case(
            request.blueprint.case_id,
            request,
            None,
            {"id": str(uuid4())},
        )

    assert error.value.status_code == 403


def test_synthetic_approval_blocked(monkeypatch):
    reviewer_id = str(uuid4())

    monkeypatch.setattr(
        settings,
        "clinical_reviewer_user_ids",
        reviewer_id,
    )

    class TestDatabase:
        def rollback(self):
            pass

        def __getattr__(self, name):
            raise AssertionError(
                "Synthetic case must not reach database"
            )

    request = make_request()

    with pytest.raises(HTTPException) as error:
        approve_case(
            request.blueprint.case_id,
            request,
            TestDatabase(),
            {"id": reviewer_id},
        )

    assert error.value.status_code == 409
