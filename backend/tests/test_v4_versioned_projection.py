import json
from pathlib import Path

import pytest

from app.ai.f04.service import contains_hidden_answer
from app.ai.f04.versioned_projection import project_history_for_version
from app.services.v4_sandbox_patient import project_synthetic_history


def fixture():
    path = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"
    case = json.loads(path.read_text(encoding="utf-8"))
    case["persona"]["respondent_role"] = "mother"
    return case


def test_v4_dispatcher():
    projection = project_history_for_version(
        fixture(), screen_hidden=contains_hidden_answer
    )

    data = json.loads(projection.as_prompt_data())

    assert len(projection.facts) == 8
    assert data["age"]["value"] == 8
    assert data["age"]["unit"] == "months"
    assert "ground_truth" not in data
    assert "evidence" not in data["age"]


def test_sandbox_projection_unchanged():
    case = fixture()

    direct = project_history_for_version(
        case, screen_hidden=contains_hidden_answer
    )

    sandbox = project_synthetic_history(case)

    assert direct.as_prompt_data() == sandbox.as_prompt_data()
    assert direct.hidden_leak_terms == sandbox.hidden_leak_terms


def test_leakage_screening():
    with pytest.raises(ValueError):
        project_history_for_version(
            fixture(), screen_hidden=lambda *_: True
        )
