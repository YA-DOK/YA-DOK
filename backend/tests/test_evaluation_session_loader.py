from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.ai.evaluation_agent import session_loader as loader
from app.ai.evaluation_agent.case_verification import (
    EvaluationCaseVerificationError,
)
from app.ai.evaluation_agent.repository import (
    EvaluationIntegrityError,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)


@pytest.fixture
def sample(monkeypatch):
    db = MagicMock()

    row = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        case_version_id=uuid4(),
        is_completed=True,
    )

    session = SimpleNamespace(
        session_id=str(row.id),
        is_completed=True,
        case_code="SYN-LOADER-001",
        case_version_id=str(row.case_version_id),
        case_data={"case_id": "SYN-LOADER-001"},
    )

    verified = SimpleNamespace(
        case_id=session.case_code,
        case_version_id=str(row.case_version_id),
        clinical_approval_verified=True,
        blueprint={"schema_version": "3.2"},
    )

    db.scalar.return_value = row

    events = MagicMock(return_value=[])
    hydrate = MagicMock(return_value=session)
    verify = MagicMock(return_value=verified)

    monkeypatch.setattr(
        loader.PostgresSimulationService,
        "_events",
        events,
    )
    monkeypatch.setattr(loader, "_hydrate", hydrate)
    monkeypatch.setattr(
        loader,
        "load_verified_evaluation_case",
        verify,
    )

    return SimpleNamespace(
        db=db,
        row=row,
        session=session,
        verified=verified,
        events=events,
        hydrate=hydrate,
        verify=verify,
        args={
            "session_id": row.id,
            "user_id": row.user_id,
        },
    )


def test_load_completed_owned_session(sample):
    result = loader.load_evaluation_session(
        sample.db, **sample.args
    )

    assert result.session is sample.session
    assert result.verified_case is sample.verified

    sample.events.assert_called_once_with(
        sample.db, sample.row.id
    )

    sample.hydrate.assert_called_once_with(
        sample.row, []
    )

    sample.verify.assert_called_once_with(
        sample.db,
        case_version_id=sample.row.case_version_id,
        expected_case_id="SYN-LOADER-001",
    )


def test_loader_queries_session_and_owner(sample):
    loader.load_evaluation_session(
        sample.db, **sample.args
    )

    statement = sample.db.scalar.call_args.args[0]
    params = statement.compile().params

    assert sample.row.id in params.values()
    assert sample.row.user_id in params.values()
    assert "FOR UPDATE" not in str(statement).upper()


def test_missing_or_unowned_session(sample):
    sample.db.scalar.return_value = None

    with pytest.raises(EvaluationSessionNotFound):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )

    sample.hydrate.assert_not_called()
    sample.verify.assert_not_called()


@pytest.mark.parametrize(
    "field",
    ["session_id", "user_id"],
)
def test_invalid_uuid(sample, field):
    sample.args[field] = "invalid-uuid"

    with pytest.raises(EvaluationSessionNotFound):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )

    sample.db.scalar.assert_not_called()


def test_incomplete_session(sample):
    sample.row.is_completed = False

    with pytest.raises(EvaluationSessionIncomplete):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )

    sample.events.assert_not_called()
    sample.verify.assert_not_called()


def test_missing_case_version(sample):
    sample.row.case_version_id = None

    with pytest.raises(EvaluationIntegrityError):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )


def test_inconsistent_completion_state(sample):
    sample.session.is_completed = False

    with pytest.raises(EvaluationIntegrityError):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )


def test_missing_case_identity(sample):
    sample.session.case_code = None
    sample.session.case_data = {}

    with pytest.raises(EvaluationIntegrityError):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )


def test_case_version_mismatch(sample):
    sample.session.case_version_id = str(uuid4())

    with pytest.raises(EvaluationIntegrityError):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )

    sample.verify.assert_not_called()


def test_restore_authoritative_case_version(sample):
    sample.session.case_version_id = None

    result = loader.load_evaluation_session(
        sample.db, **sample.args
    )

    assert result.session.case_version_id == str(
        sample.row.case_version_id
    )


def test_case_identity_fallback(sample):
    sample.session.case_code = None

    loader.load_evaluation_session(
        sample.db, **sample.args
    )

    assert (
        sample.verify.call_args.kwargs["expected_case_id"]
        == "SYN-LOADER-001"
    )


def test_reject_unverified_case(sample):
    sample.verify.side_effect = EvaluationCaseVerificationError(
        "Case approval verification failed."
    )

    with pytest.raises(EvaluationCaseVerificationError):
        loader.load_evaluation_session(
            sample.db, **sample.args
        )


def test_loader_has_no_database_writes(sample):
    loader.load_evaluation_session(
        sample.db, **sample.args
    )

    sample.db.add.assert_not_called()
    sample.db.delete.assert_not_called()
    sample.db.execute.assert_not_called()
    sample.db.flush.assert_not_called()
    sample.db.commit.assert_not_called()
    sample.db.rollback.assert_not_called()
