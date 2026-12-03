import json

from app.case_builder.extraction_benchmark import (
    execute,
    fixtures,
    payload,
    score,
    summarize,
)


def test_reference_all_grounded():
    for c, r in fixtures():
        assert score(c, r, json.dumps(r))["exact_case"]


def test_wrong_negation_not_exact():
    c, r = fixtures()[0]
    raw = json.loads(json.dumps(r))
    raw["fragments"][0]["segments"][1]["status"] = "present"
    s = score(c, r, json.dumps(raw))
    assert s["grounded"] and not s["exact_case"] and s["fp"] == s["fn"] == 1


def test_missing_fragment_counts_as_failure():
    c, r = fixtures()[0]
    s = score(c, r, '{"fragments":[]}')
    assert not s["grounded"] and s["fn"] == 4


def test_payload_does_not_include_reference_or_locators():
    c, _r = fixtures()[0]
    p = payload(c, "test/model")
    assert (
        "locators" not in p["messages"][1]["content"]
        and "B01_negation" not in p["messages"][1]["content"]
    )
    assert p["max_tokens"] == 2500


def test_mocked_live_and_summary():
    c, r = fixtures()[0]

    def fake(path, p, key):
        return {
            "model": "test/model",
            "provider": "mock",
            "usage": {"cost": 0.01, "prompt_tokens": 100, "completion_tokens": 50},
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(r)}}
            ],
        }

    row = execute(c, r, "test/model", "fake", fake)
    assert row["exact_case"]
    assert summarize([row])["test/model"]["strict_span_f1"] == 1


def test_mismatch_fails_and_missing_cost_not_zero():
    c, r = fixtures()[0]
    row = execute(c, r, "test/model", "fake", lambda *a: {"model": "other/model"})
    assert row["status"] == "error"
    assert summarize([row])["test/model"]["reported_cost_total"] is None


def test_truncation_fails():
    c, r = fixtures()[0]
    row = execute(
        c,
        r,
        "test/model",
        "fake",
        lambda *a: {
            "model": "test/model",
            "choices": [
                {"finish_reason": "length", "message": {"content": json.dumps(r)}}
            ],
        },
    )
    assert row["status"] == "error" and not row["exact_case"]
