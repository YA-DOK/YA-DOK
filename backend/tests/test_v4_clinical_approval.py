import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.case_lifecycle import PublicationBlocked
from app.services.case_review import approve_new_snapshot


def fixture():
    path = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"
    return json.loads(path.read_text(encoding="utf-8"))


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError(
            "Invalid blueprint must be rejected before database access"
        )


def test_synthetic_v4_approval_blocked():
    bp = CaseBlueprintV40.model_validate(fixture())

    with pytest.raises(PublicationBlocked):
        approve_new_snapshot(
            NoDatabase(),
            bp.case_id,
            bp,
            uuid4(),
            "test-only",
        )


def test_forged_approval_metadata_blocked():
    case = fixture()

    case["meta"]["review_status"] = "approved"
    case["meta"]["reviewed_by"] = "Synthetic test reviewer"
    case["meta"]["anonymized"] = True

    bp = CaseBlueprintV40.model_validate(case)

    with pytest.raises(PublicationBlocked) as error:
        approve_new_snapshot(
            NoDatabase(),
            bp.case_id,
            bp,
            uuid4(),
            "test-only",
        )

    assert any(
        "synthetic" in issue.lower()
        for issue in error.value.issues
    )


def test_wrong_case_id_blocked():
    bp = CaseBlueprintV40.model_validate(fixture())

    with pytest.raises(PublicationBlocked) as error:
        approve_new_snapshot(
            NoDatabase(),
            "wrong-case-id",
            bp,
            uuid4(),
            "test-only",
        )

    assert any(
        "case_id" in issue
        for issue in error.value.issues
    )
