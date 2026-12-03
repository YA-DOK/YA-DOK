import json
from copy import deepcopy
from urllib.error import HTTPError

import pytest

from app.case_builder.extraction import validate
from app.case_builder.extraction_holdout import fixtures
from app.case_builder.semantic_verification import VERIFIER_MODEL, digest
from app.case_builder.verification_execution import authorize, execute, plan


def pairs():
    out = []
    for c, r in fixtures():
        cs = validate(c, r)
        out.append(
            (
                c,
                {
                    "case_id": c["case_id"],
                    "status": "quarantined"
                    if any(s["status"] == "review" for s in cs)
                    else "candidate_only",
                    "clinically_approved": False,
                    "candidates": cs,
                },
            )
        )
    return out


def send(path, p, key):
    items = json.loads(p["messages"][1]["content"])["candidates"]
    assert p["provider"]["zdr"] is True and p["provider"]["data_collection"] == "deny"
    return {
        "model": VERIFIER_MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(
                        {
                            "verdicts": [
                                {"id": i["id"], "verdict": "supported"} for i in items
                            ]
                        }
                    )
                },
            }
        ],
    }


def test_plan():
    assert [x["planned_calls"] for x in plan(pairs())] == [1, 1, 1, 1, 1, 0]


def test_offline_never_calls():
    r = execute(
        pairs(), "synthetic_replay", send=lambda *a: pytest.fail("network called")
    )
    assert r["actual_calls"] == 0 and r["status_counts"] == {
        "semantic_review_pending": 5,
        "quarantined": 1,
    }


def test_live_replay():
    ps = pairs()
    before = deepcopy(ps)
    r = execute(ps, "synthetic_replay", live=True, send=send, key="key")
    assert r["actual_calls"] == 5 and r["status_counts"] == {
        "semantic_supported_draft": 5,
        "quarantined": 1,
    }
    assert (
        ps == before
        and not r["clinical_approval"]
        and all(not c["clinically_approved"] for c in r["cases"])
    )
    assert r["cases"][0]["request_sha256"] == digest(ps[0][0])
    assert r["cases"][0]["candidates_sha256"] == digest(ps[0][1]["candidates"])
    assert "Fever yesterday" not in json.dumps(r)


def test_real_requires_confirmation():
    with pytest.raises(ValueError):
        execute(
            pairs(),
            "authorized_live",
            live=True,
            send=lambda *a: pytest.fail("network called"),
            key="key",
        )


def test_real_authorized_mock():
    r = execute(
        pairs(), "authorized_live", live=True, confirm=True, send=send, key="key"
    )
    assert (
        r["actual_calls"] == 5
        and r["mode"] == "authorized_live"
        and not r["clinical_approval"]
    )


def test_synthetic_confirmation_rejected():
    with pytest.raises(ValueError):
        authorize("synthetic_replay", True, True)


def test_budget():
    with pytest.raises(ValueError):
        execute(
            pairs(),
            "synthetic_replay",
            live=True,
            max_calls=4,
            send=lambda *a: pytest.fail("network called"),
            key="key",
        )


def test_billing_stop():
    def fail(*a):
        raise HTTPError("https://example.invalid", 402, "private", None, None)

    r = execute(pairs(), "synthetic_replay", live=True, send=fail, key="key")
    assert (
        r["actual_calls"] == 1
        and r["halted_on_auth_or_billing"]
        and r["status_counts"] == {"quarantined": 6}
    )
    assert r["cases"][1]["flags"] == [
        "provider_auth_or_billing_stop"
    ] and "private" not in json.dumps(r)


def test_other_failure_does_not_stop_cases():
    calls = []

    def flaky(*a):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("private")
        return send(*a)

    r = execute(pairs(), "synthetic_replay", live=True, send=flaky, key="key")
    assert r["actual_calls"] == 5 and r["status_counts"] == {
        "quarantined": 2,
        "semantic_supported_draft": 4,
    }
