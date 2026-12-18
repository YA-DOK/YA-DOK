"""Unit tests for clinical evaluation report persistence."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from test_evaluation_report import report_inputs as report_fixture  # noqa: F401

from app.ai.evaluation_agent import repository as repo_module
from app.ai.evaluation_agent.report_builder import (
    build_final_evaluation_report,
)
from app.ai.evaluation_agent.repository import (
    EVALUATOR_VERSION,
    EvaluationIntegrityError,
    EvaluationRepository,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)
from app.ai.evaluation_agent.scoring_contracts import ScoreStatus


@pytest.fixture
def setup(report_fixture):  # noqa: F811
    db = MagicMock()

    session = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        case_version_id=uuid4(),
        is_completed=True,
        diagnosis="Pneumonia",
        treatment_plan=None,
    )

    report = build_final_evaluation_report(
        **report_fixture
    ).model_copy(
        update={
            "simulation_id": str(session.id),
            "case_version_id": str(session.case_version_id),
        }
    )

    row = SimpleNamespace(
        id=repo_module.UUID(report.evaluation_id),
        session_id=session.id,
        user_id=session.user_id,
        case_version_id=session.case_version_id,
        case_id=report.case_id,
        evaluator_version=EVALUATOR_VERSION,
        report_version=report.report_version,
        overall_score_percent=report.overall.score_percent,
        official_score_available=report.official_score_available,
        report_json=report.model_dump(mode="json"),
    )

    return SimpleNamespace(
        db=db,
        session=session,
        report=report,
        row=row,
        repo=EvaluationRepository(db),
        args={
            "session_id": session.id,
            "user_id": session.user_id,
        },
    )


def test_get_missing_report(setup):
    setup.db.scalar.side_effect = [
        setup.session,
        None,
    ]

    assert setup.repo.get(**setup.args) is None


def test_get_legacy_report_without_reasoning(setup):
    del setup.row.report_json["clinical_reasoning"]
    setup.db.scalar.side_effect = [setup.session, setup.row, setup.report.case_id]

    report = setup.repo.get(**setup.args)

    assert report.clinical_reasoning is None
    assert report.overall == setup.report.overall


def test_get_existing_report(setup):
    setup.db.scalar.side_effect = [
        setup.session,
        setup.row,
        setup.report.case_id,
    ]

    result = setup.repo.get(**setup.args)

    assert result == setup.report
    setup.db.execute.assert_not_called()
    setup.db.commit.assert_not_called()


def test_reject_unowned_session(setup):
    setup.db.scalar.return_value = None

    with pytest.raises(EvaluationSessionNotFound):
        setup.repo.get(
            session_id=setup.session.id,
            user_id=uuid4(),
        )


def test_reject_incomplete_session(setup):
    setup.session.is_completed = False
    setup.db.scalar.return_value = setup.session

    with pytest.raises(EvaluationSessionIncomplete):
        setup.repo.get(**setup.args)


def test_reject_missing_case_version(setup):
    setup.session.case_version_id = None
    setup.db.scalar.return_value = setup.session

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.get(**setup.args)


def test_reject_invalid_identifier(setup):
    with pytest.raises(EvaluationIntegrityError):
        setup.repo.get(
            session_id="invalid-uuid",
            user_id=setup.session.user_id,
        )

    setup.db.scalar.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("simulation_id", str(uuid4())),
        ("case_version_id", str(uuid4())),
        ("case_version_id", None),
        ("case_id", "WRONG-CASE"),
        ("submitted_diagnosis", "Wrong diagnosis"),
        ("submitted_management_plan", "Wrong plan"),
        ("scoring_policy_approved", True),
        ("official_score_available", True),
    ],
)
def test_reject_invalid_report(setup, field, value):
    setup.db.scalar.side_effect = [
        setup.session,
        setup.report.case_id,
    ]

    report = setup.report.model_copy(
        update={field: value}
    )

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.save(
            **setup.args,
            report=report,
        )

    setup.db.execute.assert_not_called()


def test_save_valid_report(setup, monkeypatch):
    verifier = MagicMock(
        return_value=SimpleNamespace(
            clinical_approval_verified=True,
        )
    )

    monkeypatch.setattr(
        repo_module,
        "load_verified_evaluation_case",
        verifier,
    )

    setup.db.scalar.side_effect = [
        setup.session,
        setup.report.case_id,
        None,
        setup.row,
        setup.report.case_id,
    ]

    result = setup.repo.save(
        **setup.args,
        report=setup.report,
    )

    assert result == setup.report

    verifier.assert_called_once_with(
        setup.db,
        case_version_id=setup.session.case_version_id,
        expected_case_id=setup.report.case_id,
    )

    setup.db.execute.assert_called_once()
    setup.db.flush.assert_called_once()
    setup.db.commit.assert_not_called()


def test_duplicate_returns_original_report(setup):
    setup.db.scalar.side_effect = [
        setup.session,
        setup.report.case_id,
        setup.row,
        setup.report.case_id,
    ]

    replacement = setup.report.model_copy(
        update={"evaluation_id": str(uuid4())}
    )

    result = setup.repo.save(
        **setup.args,
        report=replacement,
    )

    assert result == setup.report
    setup.db.execute.assert_not_called()


def test_reject_approval_mismatch(setup, monkeypatch):
    monkeypatch.setattr(
        repo_module,
        "load_verified_evaluation_case",
        MagicMock(
            return_value=SimpleNamespace(
                clinical_approval_verified=True,
            )
        ),
    )

    setup.db.scalar.side_effect = [
        setup.session,
        setup.report.case_id,
        None,
    ]

    report = setup.report.model_copy(
        update={"clinical_approval_verified": False}
    )

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.save(
            **setup.args,
            report=report,
        )

    setup.db.execute.assert_not_called()


def test_reject_corrupted_json(setup):
    setup.row.report_json = {"invalid": True}

    setup.db.scalar.side_effect = [
        setup.session,
        setup.row,
    ]

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.get(**setup.args)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", uuid4()),
        ("session_id", uuid4()),
        ("user_id", uuid4()),
        ("case_version_id", uuid4()),
        ("case_id", "WRONG-CASE"),
        ("evaluator_version", "wrong_version"),
        ("report_version", "9.9.9"),
        ("overall_score_percent", 99.99),
        ("official_score_available", True),
    ],
)
def test_reject_corrupted_metadata(setup, field, value):
    setattr(setup.row, field, value)

    setup.db.scalar.side_effect = [
        setup.session,
        setup.row,
        setup.report.case_id,
    ]

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.get(**setup.args)


def test_preserve_unavailable_score(setup):
    report = setup.report.model_copy(
        update={
            "overall": setup.report.overall.model_copy(
                update={
                    "status": ScoreStatus("unavailable"),
                    "possible_points": 0,
                    "earned_points": 0,
                    "unresolved_points": 0,
                    "score_percent": None,
                    "lower_bound_percent": None,
                    "upper_bound_percent": None,
                    "coverage_percent": None,
                }
            ),
            "official_score_available": False,
        }
    )

    setup.row.report_json = report.model_dump(mode="json")
    setup.row.overall_score_percent = None
    setup.row.official_score_available = False

    setup.db.scalar.side_effect = [
        setup.session,
        setup.row,
        report.case_id,
    ]

    result = setup.repo.get(**setup.args)

    assert result.overall.score_percent is None
    assert result.official_score_available is False


def test_failed_persistence_verification(setup, monkeypatch):
    monkeypatch.setattr(
        repo_module,
        "load_verified_evaluation_case",
        MagicMock(
            return_value=SimpleNamespace(
                clinical_approval_verified=True,
            )
        ),
    )

    setup.db.scalar.side_effect = [
        setup.session,
        setup.report.case_id,
        None,
        None,
    ]

    with pytest.raises(EvaluationIntegrityError):
        setup.repo.save(
            **setup.args,
            report=setup.report,
        )

    setup.db.commit.assert_not_called()
