import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.v4_sandbox_runtime import (
    project_synthetic_v4,
    project_synthetic_v4_review,
)

from app.feature05.clinical_integration import (
    exam_result,
    investigation_result,
)

from app.feature05.clinical_review import (
    build_clinical_review,
)


def fixture():
    path = (
        Path(__file__).parent
        / "fixtures"
        / "sandbox_complete_v4.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_v4_exam_compatibility():
    runtime = project_synthetic_v4(fixture())

    item = next(
        i for i in runtime["exam_items"]
        if i.get("value") is not None or i.get("finding")
    )

    result, matched = exam_result(runtime, item["id"])

    assert result is not None
    assert matched["id"] == item["id"]


def test_v4_investigation_compatibility():
    runtime = project_synthetic_v4(fixture())

    item = next(
        i for i in runtime["case_investigation_items"]
        if i["results"]
    )

    result, matched, kind = investigation_result(
        runtime, item["id"]
    )

    assert result
    assert matched["id"] == item["id"]
    assert kind == "investigation"


def test_private_relevance_mapping():
    case = fixture()
    exam = case["physical_examination"][0]

    case["educational_content"]["relevance_by_item_id"] = [
        {
            "item_id": exam["id"],
            "relevance": "essential",
            "evidence": exam["evidence"],
        }
    ]

    runtime = project_synthetic_v4(case)
    review = project_synthetic_v4_review(case)

    assert "relevance" not in runtime["exam_items"][0]
    assert review["exam_items"][0]["relevance"] == "essential"

    session = SimpleNamespace(
        case_data=review,
        is_completed=True,
        events=[],
        session_id="synthetic-test",
    )

    result = build_clinical_review(session)

    assert result["essential_actions"]["total"] == 1
    assert result["essential_actions"]["not_requested"] == 1


def test_review_blocked_during_simulation():
    session = SimpleNamespace(
        is_completed=False
    )

    with pytest.raises(ValueError):
        build_clinical_review(session)
