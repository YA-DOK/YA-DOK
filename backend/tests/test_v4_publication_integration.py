import json
from pathlib import Path

import pytest

from app.api.routes.published_simulation import engine_case_data
from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.case_lifecycle import (
    PublicationBlocked,
    validate_publication_candidate,
)
from app.simulation.engine import create_session


def fixture():
    return json.loads(
        (Path(__file__).parent / "fixtures" /
         "sandbox_complete_v4.json").read_text(encoding="utf-8")
    )


def test_v4_private_engine_adapter():
    bp = CaseBlueprintV40.model_validate(fixture())

    data = engine_case_data(bp)

    assert data["schema_version"] == "4.0"
    assert data["runtime_scope"] == "private_prepublication"
    assert data["patient"]["age"]["unit"] == "months"
    assert data["exam_items"]


def test_v4_adapter_does_not_expose_answer_key():
    bp = CaseBlueprintV40.model_validate(fixture())

    data = engine_case_data(bp)

    assert "ground_truth" not in data
    assert "educational_content" not in data
    assert "source_refs" not in data

    session = create_session(data)
    public = session.to_dict()

    assert "case_data" not in public
    assert "ground_truth" not in public


def test_v4_publication_remains_disabled():
    bp = CaseBlueprintV40.model_validate(fixture())

    with pytest.raises(PublicationBlocked) as error:
        validate_publication_candidate(
            fixture(), bp.case_id
        )

    assert any(
        "v4 publication and runtime integration disabled" in issue
        for issue in error.value.issues
    )


def test_wrong_case_identity_blocked():
    with pytest.raises(PublicationBlocked) as error:
        validate_publication_candidate(
            fixture(), "wrong-case-id"
        )

    assert any(
        "case ID" in issue
        for issue in error.value.issues
    )
