import json
from pathlib import Path

import pytest

from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.v4_runtime_projection import project_v4_runtime
from app.services.v4_sandbox_runtime import project_synthetic_v4
from app.simulation.engine import create_session
from app.feature05.clinical_integration import clinical_options


def fixture():
    path = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_runtime_projection_equivalent():
    case = fixture()
    blueprint = CaseBlueprintV40.model_validate(case)

    assert project_v4_runtime(blueprint) == project_synthetic_v4(case)


def test_runtime_requires_validated_blueprint():
    with pytest.raises(TypeError):
        project_v4_runtime(fixture())


def test_v4_engine_session():
    runtime = project_synthetic_v4(fixture())
    session = create_session(runtime)

    assert session.case_data["schema_version"] == "4.0"
    assert session.case_data["patient"]["age"]["unit"] == "months"
    assert session.case_data["patient"]["age"]["value"] == 8
    assert session.session_id


def test_v4_engine_clinical_options():
    session = create_session(
        project_synthetic_v4(fixture())
    )

    options = clinical_options(session)

    assert options["examinations"]
    assert options["investigations"]

    for section in ("examinations", "investigations", "imaging"):
        for item in options[section]:
            assert "value" not in item
            assert "finding" not in item
            assert "results" not in item
            assert "report_text" not in item


def test_v4_public_session_privacy():
    session = create_session(
        project_synthetic_v4(fixture())
    )

    public = session.to_dict()

    assert "case_data" not in public
    assert "ground_truth" not in public
    assert "blueprint" not in public
    assert "educational_content" not in public
