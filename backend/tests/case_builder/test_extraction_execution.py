import hashlib
import json
from copy import deepcopy

import pytest

from app.case_builder.extraction import prepare
from app.case_builder.extraction_benchmark import BASELINE, payload
from app.case_builder.extraction_execution import (
    audit,
    batches,
    parse_response,
    privacy_payload,
    replay_holdout,
    run_case,
    verified_requests,
)
from app.case_builder.extraction_holdout import fixtures

from .test_deterministic_mapping import mapped


def archived(tmp):
    f = fixtures()
    (tmp / "requests.json").write_text(
        json.dumps(
            [{"case_id": c["case_id"], "payload": payload(c, BASELINE)} for c, _ in f]
        ),
        encoding="utf-8",
    )
    rows = [
        {
            "case_id": c["case_id"],
            "requested_model": BASELINE,
            "returned_model": BASELINE,
            "finish_reason": "stop",
            "status": "ok",
            "raw_response": json.dumps(r),
        }
        for c, r in f
    ]
    (tmp / "attempts.jsonl").write_text(
        "\n".join(map(json.dumps, rows)), encoding="utf-8"
    )
    return rows


def test_verified_requests(tmp_path):
    b = mapped()
    d = tmp_path / "draft.json"
    q = tmp_path / "request.json"
    d.write_text(
        json.dumps({"stage": "deterministic_mapping", "cases": [b]}), encoding="utf-8"
    )
    r = {
        "stage": "extraction_preparation",
        "input_sha256": hashlib.sha256(d.read_bytes()).hexdigest(),
        "cases": [prepare(b)],
    }
    q.write_text(json.dumps(r), encoding="utf-8")
    assert verified_requests(d, q) == [prepare(b)]
    r["cases"][0]["fragments"][0]["text"] = "changed"
    q.write_text(json.dumps(r), encoding="utf-8")
    with pytest.raises(ValueError):
        verified_requests(d, q)


def test_stale_request(tmp_path):
    d = tmp_path / "d"
    q = tmp_path / "q"
    d.write_text(json.dumps({"stage": "deterministic_mapping", "cases": []}))
    q.write_text(
        json.dumps(
            {"stage": "extraction_preparation", "input_sha256": "bad", "cases": []}
        )
    )
    with pytest.raises(ValueError):
        verified_requests(d, q)


def test_batches_preserve_order():
    c, _ = fixtures()[0]
    c = deepcopy(c)
    c["fragments"] *= 4
    assert [f for p in batches(c) for f in p["fragments"]] == c["fragments"]
    assert all(len(p["fragments"]) <= 6 for p in batches(c))


def test_long_fragment_fails_closed():
    c, _ = fixtures()[0]
    c["fragments"][0]["text"] = "x" * 6001
    assert (
        run_case(c, lambda *a: pytest.fail("network called"), "key")["status"]
        == "quarantined"
    )


def test_privacy_payload():
    c = prepare(mapped())
    p = privacy_payload(c)
    assert p["provider"] == {
        "zdr": True,
        "data_collection": "deny",
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    assert "fictional.xlsx" not in json.dumps(p) and "locators" not in json.dumps(p)


def test_complete_response_staged():
    c, r = fixtures()[0]
    result = run_case(
        c,
        lambda *a: {
            "model": BASELINE,
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(r)}}
            ],
        },
        "key",
    )
    assert (
        result["status"] == "candidate_only"
        and len(result["candidates"]) == 3
        and not result["clinically_approved"]
    )


def test_review_quarantine():
    c, r = fixtures()[-1]
    result = run_case(
        c,
        lambda *a: {
            "model": BASELINE,
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(r)}}
            ],
        },
        "key",
    )
    assert (
        result["status"] == "quarantined"
        and result["reason"] == "unclassified_source_span"
    )


@pytest.mark.parametrize("model,reason", [(BASELINE, "length"), ("other", "stop")])
def test_reject_incomplete(model, reason):
    c, r = fixtures()[0]
    with pytest.raises(ValueError):
        parse_response(c, model, reason, json.dumps(r))


def test_failure_never_stages_partial():
    c, _ = fixtures()[0]
    c["fragments"] *= 4
    called = []

    def fail(*args):
        called.append(1)
        raise RuntimeError("private")

    result = run_case(c, fail, "key")
    assert (
        result["status"] == "quarantined"
        and result["candidates"] == []
        and len(called) == 1
        and "private" not in json.dumps(result)
    )


def test_replay(tmp_path):
    archived(tmp_path)
    r = replay_holdout(tmp_path)
    a = audit(r, "synthetic_replay")
    assert (
        a["candidate_count"] == 19
        and a["status_counts"] == {"candidate_only": 5, "quarantined": 1}
        and not a["clinical_approval"]
    )
    assert "Fever yesterday" not in json.dumps(a)


def test_replay_mismatch(tmp_path):
    archived(tmp_path)
    (tmp_path / "requests.json").write_text("[]")
    with pytest.raises(ValueError):
        replay_holdout(tmp_path)


def test_later_batch_failure_discards_first_batch():
    c, r = fixtures()[0]
    _other, _other_ref = fixtures()[1]
    c = deepcopy(c)
    for i in range(6):
        f = deepcopy(c["fragments"][0])
        f["fragment_id"] = f"f{i + 4:03d}"
        c["fragments"].append(f)
    calls = []

    def send(path, p, key):
        calls.append(p)
        if len(calls) > 1:
            raise RuntimeError("failure")
        inp = json.loads(p["messages"][1]["content"])["fragments"]
        by_text = {
            f["text"]: rr["segments"]
            for f, rr in zip(fixtures()[0][0]["fragments"], r["fragments"])
        }
        reply = {
            "fragments": [
                {"fragment_id": f["fragment_id"], "segments": by_text[f["text"]]}
                for f in inp
            ]
        }
        return {
            "model": BASELINE,
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(reply)}}
            ],
        }

    result = run_case(c, send, "key")
    assert (
        len(calls) == 2
        and result["attempts"][0]["status"] == "grounded"
        and result["candidates"] == []
        and result["status"] == "quarantined"
    )
