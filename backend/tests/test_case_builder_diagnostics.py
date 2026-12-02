import json
from types import SimpleNamespace

from app.services.case_builder_diagnostics import summarize_demo


def test_verifier_failure_explained_without_raw_payload(tmp_path):
    audit = tmp_path / "audit" / "case_0001"
    audit.mkdir(parents=True)
    (audit / "partial_verification.json").write_text(
        json.dumps(
            {
                "attempts": [
                    {
                        "finish_reason": "length",
                        "error_code": "output_token_limit",
                        "error_type": "ValueError",
                        "raw_response": "SECRET",
                    }
                ]
            }
        )
    )
    result = summarize_demo(
        {
            "cases": [
                {
                    "status": "verification_blocked",
                    "flags": ["verifier_failed"],
                    "raw": "SECRET",
                }
            ]
        },
        tmp_path,
        [],
    )
    assert result[0]["flags"] == ["verifier_failed"]
    assert result[0]["attempts"] == [
        {
            "phase": "verification",
            "finish_reason": "length",
            "error_code": "output_token_limit",
            "error_type": "ValueError",
        }
    ]
    assert "SECRET" not in str(result)


def test_success_has_publication_blockers(tmp_path):
    draft = SimpleNamespace(
        audit={"quality_gate": {"blockers": ["clinical_approval_missing"]}}
    )
    result = summarize_demo(
        {"cases": [{"status": "blocked_for_publication"}]}, tmp_path, [draft]
    )
    assert result[0]["publication_blockers"] == ["clinical_approval_missing"]


def test_unknown_strings_not_exposed(tmp_path):
    result = summarize_demo(
        {
            "cases": [
                {
                    "status": "SECRET",
                    "reason": "SECRET",
                    "flags": ["SECRET"],
                    "error_type": "SECRET",
                }
            ]
        },
        tmp_path,
        [],
    )
    assert "SECRET" not in str(result)
    assert result[0]["status"] == "unknown"
