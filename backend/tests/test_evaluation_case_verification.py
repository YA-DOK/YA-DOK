"""Tests for historical case snapshot verification."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.ai.evaluation_agent import case_verification as module
from app.ai.evaluation_agent.case_verification import (
    EvaluationCaseVerificationError,
    VerifiedEvaluationCase,
    load_verified_evaluation_case,
)
from app.models.case import CaseVersion, ClinicalCase
from app.services.case_review import blueprint_hash
from scripts.test_structured_evaluation_agent import make_blueprint


@pytest.fixture
def case_inputs(monkeypatch):
    blueprint = make_blueprint()

    blueprint["meta"]["review_status"] = "approved"
    blueprint["meta"]["reviewed_by"] = "Synthetic reviewer"

    case = SimpleNamespace(
        id=uuid4(),
        case_code=blueprint["case_id"],
        published_version_number=2,
        archived_at=None,
    )

    version = SimpleNamespace(
        id=uuid4(),
        case_id=case.id,
        version_number=2,
        published_at=datetime.now(UTC),
        blueprint=blueprint,
    )

    approval = SimpleNamespace(
        case_version_id=version.id,
        blueprint_sha256=blueprint_hash(blueprint),
    )

    def get_record(model, record_id):
        if model is CaseVersion and record_id == version.id:
            return version

        if model is ClinicalCase and record_id == case.id:
            return case

        return None

    db = Mock()
    db.get.side_effect = get_record
    db.scalar.return_value = approval

    publication_check = Mock(return_value=[])
    metadata_check = Mock(return_value=[])

    monkeypatch.setattr(
        module,
        "publication_issues",
        publication_check,
    )

    monkeypatch.setattr(
        module,
        "_public_metadata_issues",
        metadata_check,
    )

    return {
        "db": db,
        "case": case,
        "version": version,
        "approval": approval,
        "publication_check": publication_check,
        "metadata_check": metadata_check,
    }


def verify(inputs):
    return load_verified_evaluation_case(
        inputs["db"],
        case_version_id=inputs["version"].id,
        expected_case_id=inputs["case"].case_code,
    )


def test_valid_published_case(case_inputs):
    result = verify(case_inputs)

    assert isinstance(result, VerifiedEvaluationCase)
    assert result.clinical_approval_verified
    assert result.case_id == case_inputs["case"].case_code
    assert result.case_version_id == str(
        case_inputs["version"].id
    )
    assert result.version_number == 2

    assert result.blueprint_sha256 == blueprint_hash(
        result.blueprint
    )


def test_historical_version_supported(case_inputs):
    case_inputs["case"].published_version_number = 5

    result = verify(case_inputs)

    assert result.version_number == 2
    assert result.clinical_approval_verified


def test_archived_case_supported(case_inputs):
    case_inputs["case"].archived_at = datetime.now(UTC)

    result = verify(case_inputs)

    assert result.clinical_approval_verified


def test_no_current_publication_supported(case_inputs):
    case_inputs["case"].published_version_number = None

    result = verify(case_inputs)

    assert result.version_number == 2


def test_missing_version_id_rejected(case_inputs):
    with pytest.raises(
        EvaluationCaseVerificationError,
        match="version is missing",
    ):
        load_verified_evaluation_case(
            case_inputs["db"],
            case_version_id=None,
            expected_case_id=case_inputs["case"].case_code,
        )

    case_inputs["db"].get.assert_not_called()


def test_invalid_version_id_rejected(case_inputs):
    with pytest.raises(
        EvaluationCaseVerificationError,
        match="version ID is invalid",
    ):
        load_verified_evaluation_case(
            case_inputs["db"],
            case_version_id="invalid-id",
            expected_case_id=case_inputs["case"].case_code,
        )

    case_inputs["db"].get.assert_not_called()


def test_missing_version_rejected(case_inputs):
    with pytest.raises(
        EvaluationCaseVerificationError,
        match="version was not found",
    ):
        load_verified_evaluation_case(
            case_inputs["db"],
            case_version_id=uuid4(),
            expected_case_id=case_inputs["case"].case_code,
        )


def test_unpublished_version_rejected(case_inputs):
    case_inputs["version"].published_at = None

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="never published",
    ):
        verify(case_inputs)


def test_missing_parent_case_rejected(case_inputs):
    case_inputs["version"].case_id = uuid4()

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="clinical case was not found",
    ):
        verify(case_inputs)


def test_session_case_identity_mismatch(case_inputs):
    with pytest.raises(
        EvaluationCaseVerificationError,
        match="Clinical case identity mismatch",
    ):
        load_verified_evaluation_case(
            case_inputs["db"],
            case_version_id=case_inputs["version"].id,
            expected_case_id="DIFFERENT-CASE",
        )


def test_blueprint_case_identity_mismatch(case_inputs):
    case_inputs["version"].blueprint["case_id"] = (
        "DIFFERENT-CASE"
    )

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="Blueprint case identity mismatch",
    ):
        verify(case_inputs)


def test_invalid_blueprint_structure_rejected(case_inputs):
    case_inputs["version"].blueprint["patient"] = (
        "invalid-patient"
    )

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="structural validation",
    ):
        verify(case_inputs)


def test_publication_requirements_enforced(case_inputs):
    case_inputs["publication_check"].return_value = [
        "Synthetic publication issue"
    ]

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="publication requirements",
    ):
        verify(case_inputs)


def test_metadata_requirements_enforced(case_inputs):
    case_inputs["metadata_check"].return_value = [
        "Synthetic metadata issue"
    ]

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="publication requirements",
    ):
        verify(case_inputs)


def test_missing_independent_approval_rejected(case_inputs):
    case_inputs["db"].scalar.return_value = None

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="Independent clinical approval is missing",
    ):
        verify(case_inputs)


def test_modified_blueprint_rejected(case_inputs):
    case_inputs["version"].blueprint[
        "ground_truth"
    ]["final_diagnosis"]["label"] = "Bronchiolitis"

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="integrity verification failed",
    ):
        verify(case_inputs)


def test_invalid_approval_hash_rejected(case_inputs):
    case_inputs["approval"].blueprint_sha256 = "0" * 64

    with pytest.raises(
        EvaluationCaseVerificationError,
        match="integrity verification failed",
    ):
        verify(case_inputs)


def test_returned_blueprint_is_independent_copy(case_inputs):
    original = deepcopy(
        case_inputs["version"].blueprint
    )

    result = verify(case_inputs)

    result.blueprint["ground_truth"][
        "final_diagnosis"
    ]["label"] = "Modified test diagnosis"

    assert case_inputs["version"].blueprint == original


def test_exact_version_is_loaded(case_inputs):
    verify(case_inputs)

    first_call = case_inputs["db"].get.call_args_list[0]

    assert first_call.args == (
        CaseVersion,
        case_inputs["version"].id,
    )


def test_verification_has_no_database_writes(case_inputs):
    verify(case_inputs)

    db = case_inputs["db"]

    db.add.assert_not_called()
    db.delete.assert_not_called()
    db.flush.assert_not_called()
    db.commit.assert_not_called()
    db.execute.assert_not_called()


def test_database_failure_propagates(case_inputs):
    case_inputs["db"].get.side_effect = RuntimeError(
        "Synthetic database failure"
    )

    with pytest.raises(
        RuntimeError,
        match="Synthetic database failure",
    ):
        verify(case_inputs)
