import json
from copy import deepcopy
from urllib.error import HTTPError

import pytest

from app.case_builder.partial_verification import execute
from app.case_builder.semantic_verification import VERIFIER_MODEL, digest

from .test_partial_verification_large_fragment import make_pair


def ok(path, p, key):
    assert p["provider"]["zdr"] and p["provider"]["data_collection"] == "deny"
    items = json.loads(p["messages"][1]["content"])["candidates"]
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


def stopped():
    ps = [make_pair()]
    seen = []

    def send(*args):
        seen.append(1)
        if len(seen) == 2:
            raise HTTPError("https://example.invalid", 402, "billing", None, None)
        return ok(*args)

    r = execute(ps, "authorized_live", live=True, confirm=True, send=send, key="mock")
    r.update(candidate_file_sha256="testhash", request_set_sha256=digest([ps[0][0]]))
    # Legacy audit has neither of the new counters.
    r.pop("resumed_calls")
    r.pop("remaining_calls")
    assert r["actual_calls"] == 2 and r["cases"][0]["supported_ids"] == []
    return ps, r


def test_resume_dry_run_no_network():
    ps, r = stopped()
    original = deepcopy(r)
    out = execute(
        ps,
        "authorized_live",
        prior=r,
        candidate_file_sha256="testhash",
        send=lambda *a: pytest.fail("network"),
    )
    assert (
        out["remaining_calls"] == 2
        and out["resumed_calls"] == 1
        and out["actual_calls"] == 0
    )
    assert not out["cases"][0]["supported_ids"] and r == original


def test_resume_only_remaining_and_keep_quarantine():
    ps, r = stopped()
    seen = []

    def send(path, p, key):
        seen.append(len(json.loads(p["messages"][1]["content"])["candidates"]))
        return ok(path, p, key)

    out = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=r,
        candidate_file_sha256="testhash",
        max_calls=2,
        send=send,
        key="mock",
    )
    assert seen == [8, 1] and out["actual_calls"] == 2 and out["resumed_calls"] == 1
    assert (
        len(out["cases"][0]["supported_ids"]) == 10
        and not out["case_quarantine_released"]
        and not out["clinical_approval"]
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(candidate_file_sha256="wrong"),
        lambda r: r.update(request_set_sha256="wrong"),
        lambda r: r["cases"][0]["verdicts"].update(c999="supported"),
        lambda r: r["cases"][0]["verdicts"].clear(),
        lambda r: r["attempts"][0].update(model="wrong"),
        lambda r: r["attempts"][-1].update(http_status=429),
        lambda r: r["cases"][0].update(supported_ids=["c002"]),
    ],
)
def test_invalid_checkpoint_rejected(mutate):
    ps, r = stopped()
    mutate(r)
    with pytest.raises(ValueError):
        execute(ps, "authorized_live", prior=r, candidate_file_sha256="testhash")


def test_budget_counts_remaining_only():
    ps, r = stopped()
    with pytest.raises(ValueError):
        execute(
            ps,
            "authorized_live",
            live=True,
            confirm=True,
            prior=r,
            candidate_file_sha256="testhash",
            max_calls=1,
            send=lambda *a: pytest.fail("network"),
            key="mock",
        )


def test_second_billing_stop_can_resume_again():
    ps, r = stopped()
    n = []

    def send(*args):
        n.append(1)
        if len(n) == 2:
            raise HTTPError("https://example.invalid", 402, "billing", None, None)
        return ok(*args)

    out = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=r,
        candidate_file_sha256="testhash",
        max_calls=2,
        send=send,
        key="mock",
    )
    out.update(candidate_file_sha256="testhash", request_set_sha256=digest([ps[0][0]]))
    assert not out["cases"][0]["supported_ids"] and out["halted_on_auth_or_billing"]
    plan = execute(ps, "authorized_live", prior=out, candidate_file_sha256="testhash")
    assert plan["remaining_calls"] == 1 and plan["resumed_calls"] == 2
