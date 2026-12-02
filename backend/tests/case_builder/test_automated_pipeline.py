import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from app.case_builder import automated_pipeline as ap
from app.case_builder import extraction, pipeline
from app.case_builder.extraction_benchmark import BASELINE, segment
from app.case_builder.semantic_verification import VERIFIER_MODEL

from .test_deterministic_mapping import mapped
from .test_pipeline import checkpoint


def prepared(tmp, drafts):
    d = pipeline.write(
        tmp / "draft.json", {"stage": "deterministic_mapping", "cases": drafts}
    )
    r = pipeline.write(
        tmp / "requests.json",
        {
            "stage": "extraction_preparation",
            "input_sha256": pipeline.sha(d.read_bytes()),
            "cases": [extraction.prepare(x) for x in drafts],
        },
    )
    return d, r


def draft(text="Cough.", case_id="SYN-001"):
    d = mapped({6: text, 7: None, 36: None})
    d["case_id"] = d["blueprint"]["case_id"] = case_id
    return d


def mock(path, p, key):
    assert p["provider"]["zdr"] and p["provider"]["data_collection"] == "deny"
    data = json.loads(p["messages"][1]["content"])
    if p["model"] == BASELINE:
        reply = {
            "fragments": [
                {
                    "fragment_id": f["fragment_id"],
                    "segments": [
                        segment(
                            f["text"],
                            "review" if f["text"] == "Unclear." else "present",
                        )
                    ],
                }
                for f in data["fragments"]
            ]
        }
    else:
        assert p["model"] == VERIFIER_MODEL and p["reasoning"] == {"effort": "low"}
        reply = {
            "verdicts": [
                {"id": i["id"], "verdict": "supported"} for i in data["candidates"]
            ]
        }
    return {
        "model": p["model"],
        "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(reply)}}
        ],
    }


def run(tmp, drafts, **kwargs):
    d, r = prepared(tmp, drafts)
    return ap.fresh(d, r, tmp / "local", tmp / "reports", **kwargs)


def live(**kwargs):
    return dict(live=True, confirm=True, send=mock, key="mock", **kwargs)


def test_offline_no_network(tmp_path):
    out = run(tmp_path, [draft()], send=lambda *a: pytest.fail("network"))
    assert (
        out["planned_extraction_calls"] == 1
        and out["extraction_calls"] == 0
        and out["verification_calls"] == 0
    )


def test_clean_case_end_to_end(tmp_path):
    out = run(tmp_path, [draft()], **live())
    assert (
        out["status"] == "blocked_for_publication"
        and out["extraction_calls"] == out["verification_calls"] == 1
    )
    assert out["cases"][0]["mapped"] == 1
    gate = pipeline.read(tmp_path / "reports/case_0001/quality_gate.json")
    assert not gate["publication_allowed"] and not gate["student_scoring_allowed"]


def test_all_excluded_no_verifier_call(tmp_path):
    out = run(tmp_path, [draft("Unclear.")], **live())
    assert out["status"] == "blocked_for_publication" and out["verification_calls"] == 0
    assert out["cases"][0]["unassembled"] == 1 and out["cases"][0]["mapped"] == 0
    b = pipeline.read(tmp_path / "local/case_0001/clinical_blueprints.json")
    assert "Unclear." not in json.dumps(b["cases"][0]["blueprint"])


def test_no_extraction_no_calls(tmp_path):
    out = run(tmp_path, [draft(None)], **live(extraction_cap=0, verification_cap=0))
    assert (
        out["status"] == "blocked_for_publication"
        and out["extraction_calls"] == out["verification_calls"] == 0
    )
    assert out["cases"][0]["mapped"] == out["cases"][0]["unassembled"] == 0


def test_extraction_budget_no_calls(tmp_path):
    out = run(tmp_path, [draft()], **live(extraction_cap=0))
    assert out["status"] == "extraction_budget_blocked" and out["extraction_calls"] == 0


def test_verification_budget_preserves_checkpoint(tmp_path):
    out = run(tmp_path, [draft()], **live(verification_cap=0))
    assert (
        out["cases"][0]["status"] == "verification_budget_blocked"
        and out["verification_calls"] == 0
    )
    assert (tmp_path / "local/case_0001/extraction_candidates.json").exists()
    assert not (tmp_path / "local/case_0001/clinical_blueprints.json").exists()


def test_failed_case_does_not_stop_next_case(tmp_path):
    seen = []

    def send(*a):
        seen.append(a[1]["model"])
        if len(seen) == 1:
            raise RuntimeError("private")
        return mock(*a)

    out = run(
        tmp_path,
        [draft(case_id="SYN-001"), draft(case_id="SYN-002")],
        live=True,
        confirm=True,
        send=send,
        key="mock",
    )
    assert [r["status"] for r in out["cases"]] == [
        "extraction_blocked",
        "blocked_for_publication",
    ]
    assert out["extraction_calls"] == 2 and out["verification_calls"] == 1


def test_billing_stop_and_checkpoint(tmp_path):
    def send(*a):
        if a[1]["model"] == VERIFIER_MODEL:
            raise HTTPError("https://example.invalid", 402, "private", None, None)
        return mock(*a)

    out = run(
        tmp_path,
        [draft(case_id="SYN-001"), draft(case_id="SYN-002")],
        live=True,
        confirm=True,
        send=send,
        key="mock",
    )
    assert out["extraction_calls"] == out["verification_calls"] == 1
    assert out["cases"][1]["status"] == "provider_auth_or_billing_stop"
    assert (tmp_path / "reports/case_0001/partial_verification.json").exists()
    assert not (tmp_path / "local/case_0001/clinical_blueprints.json").exists()
    c = tmp_path / "local/case_0001"
    prior = pipeline.read(tmp_path / "reports/case_0001/partial_verification.json")
    row = ap.verify_and_finish(
        c / "extraction_candidates.json",
        c / "deterministic_drafts.json",
        c / "extraction_requests.json",
        tmp_path / "resumed",
        tmp_path / "resume_reports",
        send=mock,
        key="mock",
        cap=1,
        prior=prior,
    )
    assert row["status"] == "blocked_for_publication" and row["verification_calls"] == 1


def test_complete_checkpoint_offline_cli(tmp_path, monkeypatch):
    c, v, d, r = checkpoint(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [
            "automated_pipeline",
            "--candidates",
            str(c),
            "--verification",
            str(v),
            "--draft",
            str(d),
            "--requests",
            str(r),
        ],
    )
    monkeypatch.setattr(ap, "request_json", lambda *a: pytest.fail("network"))
    ap.main()
    report = pipeline.read(
        next(Path("reports").glob("automated_*/pipeline_manifest.json"))
    )
    assert (
        report["status"] == "blocked_for_publication"
        and report["extraction_calls"] == report["verification_calls"] == 0
    )


def test_unauthorized(tmp_path):
    with pytest.raises(ValueError):
        run(
            tmp_path,
            [draft()],
            live=True,
            confirm=False,
            send=lambda *a: pytest.fail("network"),
        )
