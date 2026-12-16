import json
from pathlib import Path

import pytest

from app.services.case_review import blueprint_hash
from app.services.v4_live_guard import verify_v4_chat_blueprint


def fixture():
    return json.loads(
        (Path(__file__).parent / "fixtures" /
         "sandbox_complete_v4.json").read_text(encoding="utf-8")
    )


def snapshot(case):
    return {
        "schema_version": "4.0",
        "runtime_scope": "approved_live",
        "case_id": case["case_id"],
    }


def test_missing_approval_rejected():
    case = fixture()
    with pytest.raises(ValueError, match="Approval audit"):
        verify_v4_chat_blueprint(case, None, snapshot(case))


def test_hash_mismatch_rejected():
    case = fixture()
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_v4_chat_blueprint(case, "invalid", snapshot(case))


def test_synthetic_runtime_rejected():
    case = fixture()
    runtime = snapshot(case)
    runtime["runtime_scope"] = "synthetic_local_only"

    with pytest.raises(ValueError, match="Live runtime scope"):
        verify_v4_chat_blueprint(
            case, blueprint_hash(case), runtime
        )


def test_synthetic_case_rejected_even_with_matching_hash():
    case = fixture()

    with pytest.raises(ValueError, match="publication checks"):
        verify_v4_chat_blueprint(
            case, blueprint_hash(case), snapshot(case)
        )
