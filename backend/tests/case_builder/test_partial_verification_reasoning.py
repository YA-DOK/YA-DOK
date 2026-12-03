import json
from copy import deepcopy

import pytest

from app.case_builder.partial_verification import execute
from app.case_builder.semantic_verification import digest

from .test_partial_verification_resume import ok, stopped


def test_low_reasoning_preserves_privacy_and_budget_and_legacy_checkpoint():
    ps, prior = stopped()
    # Simulate previous released version's audit without newly logged fields.
    for a in prior["attempts"]:
        for k in ("reasoning_effort", "max_tokens", "finish_reason", "error_code"):
            a.pop(k, None)
    original = deepcopy(prior)
    sent = []

    def send(path, p, key):
        assert p["reasoning"] == {"effort": "low"} and p["max_tokens"] == 2000
        assert p["provider"] == {
            "allow_fallbacks": False,
            "require_parameters": True,
            "zdr": True,
            "data_collection": "deny",
        }
        sent.append(p)
        return ok(path, p, key)

    r = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=prior,
        candidate_file_sha256="testhash",
        max_calls=2,
        send=send,
        key="mock",
    )
    assert len(sent) == 2 and prior == original
    assert (
        r["attempts"][-1]["reasoning_effort"] == "low"
        and r["attempts"][-1]["finish_reason"] == "stop"
    )
    assert (
        len(r["cases"][0]["supported_ids"]) == 10
        and not r["clinical_approval"]
        and not r["case_quarantine_released"]
    )


def test_truncated_reply_is_not_accepted_and_logs_safe_reason():
    ps, prior = stopped()

    def truncated(path, p, key):
        r = ok(path, p, key)
        r["choices"][0]["finish_reason"] = "length"
        r["choices"][0]["message"]["content"] = "private sentinel"
        return r

    r = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=prior,
        candidate_file_sha256="testhash",
        max_calls=2,
        send=truncated,
        key="mock",
    )
    assert r["actual_calls"] == 1 and not r["cases"][0]["supported_ids"]
    assert (
        r["attempts"][-1]["error_code"] == "output_token_limit"
        and r["attempts"][-1]["finish_reason"] == "length"
    )
    assert "private sentinel" not in json.dumps(r)
    assert (
        r["cases"][0]["status"] == "quarantined" and not r["halted_on_auth_or_billing"]
    )


def test_resume_after_new_truncation_preserves_completed_prefix():
    ps, prior = stopped()
    sent = []

    def send(path, p, key):
        sent.append(1)
        r = ok(path, p, key)
        if len(sent) == 2:
            r["choices"][0]["finish_reason"] = "length"
        return r

    r = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=prior,
        candidate_file_sha256="testhash",
        max_calls=2,
        send=send,
        key="mock",
    )
    r.update(candidate_file_sha256="testhash", request_set_sha256=digest([ps[0][0]]))
    plan = execute(ps, "authorized_live", prior=r, candidate_file_sha256="testhash")
    assert plan["resumed_calls"] == 2 and plan["remaining_calls"] == 1
    out = execute(
        ps,
        "authorized_live",
        live=True,
        confirm=True,
        prior=r,
        candidate_file_sha256="testhash",
        max_calls=1,
        send=ok,
        key="mock",
    )
    assert out["actual_calls"] == 1 and len(out["cases"][0]["supported_ids"]) == 10
    assert not out["clinical_approval"] and not out["case_quarantine_released"]
    r["attempts"][-1]["finish_reason"] = "stop"
    with pytest.raises(ValueError):
        execute(ps, "authorized_live", prior=r, candidate_file_sha256="testhash")
