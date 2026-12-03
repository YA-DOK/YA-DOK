"""Fictional fixture regression; no network or database writes."""
import hashlib
import json

import pytest

from app.case_builder.extraction_benchmark import BASELINE
from app.case_builder.semantic_verification import VERIFIER_MODEL
from app.services import case_builder_demo as service
from app.services.case_builder_preflight import prepare_workbook


def reference():
    return json.loads(
        service.COMPLETE_DEMO.with_name("synthetic_complete_reference.json").read_text(
            encoding="utf-8"
        )
    )


def test_complete_preflight():
    raw = service.COMPLETE_DEMO.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == reference()["fixture_sha256"]
    assert service.demo_budget(raw) == (2, 4)
    assert service.demo_budget(service.DEMO.read_bytes()) == (1, 1)
    assert prepare_workbook(raw) == {
        "status": "extraction_ready",
        "case_count": 1,
        "fragment_count": 12,
        "planned_extraction_calls": 2,
        "model_calls": 0,
        "stored": False,
        "publication_allowed": False,
        "clinical_approval": False,
        "student_scoring_allowed": False,
    }


def test_complete_rejects_changed_bytes(monkeypatch, tmp_path):
    raw = service.COMPLETE_DEMO.read_bytes() + b"changed"
    path = tmp_path / "replacement.xlsx"
    path.write_bytes(raw)
    monkeypatch.setattr(service, "COMPLETE_DEMO", path)
    with pytest.raises(ValueError):
        service.validate_demo(raw)


def test_complete_pipeline_reference(tmp_path):
    expected = reference()
    calls = []

    def fake(path, payload, key):
        assert path == "/chat/completions" and key == "fake"
        assert payload["provider"]["zdr"] is True
        assert payload["provider"]["data_collection"] == "deny"
        assert payload["provider"]["allow_fallbacks"] is False
        calls.append(payload["model"])
        data = json.loads(payload["messages"][1]["content"])
        if payload["model"] == BASELINE:
            fragments = []
            for f in data["fragments"]:
                segment = expected["expected_segments"][str(f["question"])]
                assert f["text"] == segment["quote"]
                fragments.append({"fragment_id": f["fragment_id"], "segments": [segment]})
            reply = {"fragments": fragments}
        else:
            assert payload["model"] == VERIFIER_MODEL
            reply = {
                "verdicts": [
                    {"id": c["id"], "verdict": "supported"}
                    for c in data["candidates"]
                ]
            }
        return {
            "model": payload["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}],
        }

    outcome, drafts = service.build_demo(
        service.COMPLETE_DEMO.read_bytes(), tmp_path, "fake", fake
    )
    assert outcome["status"] == "blocked_for_publication", outcome
    assert calls.count(BASELINE) == calls.count(VERIFIER_MODEL) == 2
    assert len(drafts) == 1
    bp = drafts[0].blueprint.model_dump(mode="json")
    for path, value in expected["expected_deterministic"].items():
        item = bp
        for part in path.split("."):
            item = item[part]
        assert item == value, path
    assert bp["meta"]["review_status"] == "draft"
    assert bp["meta"]["reviewed_by"] is None
    assert bp["meta"]["source_refs"][0]["kind"] == "synthetic_fixture"
    assert bp["patient"]["display_name"] is None
    assert bp["ground_truth"]["severity"] is None
    assert not bp["educational_content"]["learning_objectives"]
    gate = drafts[0].audit["quality_gate"]
    assert gate["mapped_candidates"] == 12
    assert gate["unassembled_candidates"] == 0
    assert "clinical_approval_missing" in gate["blockers"]
    assert not gate["publication_allowed"]
    assert not gate["student_scoring_allowed"]
    assert any(x["text"] == "No vomiting." and x["status"] == "absent" for x in bp["clinical_history"])
    result = bp["investigations"]["laboratory"]["items"][0]["results"][0]
    assert (result["label"], result["value"], result["unit"]) == ("CRP", "4", "mg/L")
    diagnostic = service.summarize_demo(outcome, tmp_path, drafts)[0]
    assert len(diagnostic["attempts"]) == 4
