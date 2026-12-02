import json
from copy import deepcopy

import pytest

from app.case_builder.extraction import validate
from app.case_builder.extraction_benchmark import BASELINE
from app.case_builder.extraction_execution import replay_holdout
from app.case_builder.extraction_holdout import fixtures
from app.case_builder.semantic_verification import (
    VERIFIER_MODEL,
    challenge_cases,
    check_case,
    digest,
    load_candidates,
    parse_verdicts,
    reground,
    review_items,
    verifier_payload,
)

from .test_extraction_execution import archived


def staged(case, ref):
    return {
        "case_id": case["case_id"],
        "status": "candidate_only",
        "clinically_approved": False,
        "candidates": validate(case, ref),
    }


def reply(items, verdict="supported"):
    return {
        "model": VERIFIER_MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(
                        {
                            "verdicts": [
                                {"id": i["id"], "verdict": verdict} for i in items
                            ]
                        }
                    )
                },
            }
        ],
    }


def sender(verdict):
    def send(path, p, key):
        return reply(json.loads(p["messages"][1]["content"])["candidates"], verdict)

    return send


def test_holdout_offline(tmp_path):
    archived(tmp_path)
    rows = replay_holdout(tmp_path)
    pairs = list(zip([c for c, _ in fixtures()], rows))
    out = [check_case(c, r) for c, r in pairs]
    assert [x["status"] for x in out] == ["semantic_review_pending"] * 5 + [
        "quarantined"
    ]
    assert not any(x["clinically_approved"] for x in out)


def test_candidate_metadata_change():
    c, r = fixtures()[0]
    s = staged(c, r)
    s["candidates"][0]["start"] += 1
    assert check_case(c, s)["flags"] == ["reground_failed"]


def test_missing_candidate():
    c, r = fixtures()[0]
    s = staged(c, r)
    s["candidates"].pop()
    assert check_case(c, s)["flags"] == ["reground_failed"]


@pytest.mark.parametrize(
    "index,flag", [(1, "negation_status_conflict"), (2, "uncertainty_status_conflict")]
)
def test_wrong_status_grounded_but_quarantined(index, flag):
    c, r, _ = list(challenge_cases())[index]
    reground(c, r["candidates"])
    result = check_case(
        c, r, lambda *a: pytest.fail("No network needed for known conflict")
    )
    assert result["status"] == "quarantined" and flag in result["flags"]


def test_negative_exam_documented_is_valid():
    c, r, _ = list(challenge_cases())[3]
    assert check_case(c, r)["status"] == "semantic_review_pending"


def test_wrong_association_requires_semantic_verification():
    c, r, _ = list(challenge_cases())[4]
    reground(c, r["candidates"])
    assert check_case(c, r)["status"] == "semantic_review_pending"
    assert check_case(c, r, sender("contradicted"), "key")["status"] == "quarantined"


def test_supported_draft_is_not_approval():
    c, r, _ = next(iter(challenge_cases()))
    result = check_case(c, r, sender("supported"), "key")
    assert (
        result["status"] == "semantic_supported_draft"
        and result["clinically_approved"] is False
    )
    assert r["status"] == "candidate_only"


def test_uncertain_quarantined():
    c, r, _ = next(iter(challenge_cases()))
    assert check_case(c, r, sender("uncertain"), "key")["flags"] == [
        "semantic_disagreement"
    ]


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "unknown", "extra", "model", "length"]
)
def test_invalid_verdict_response(change):
    c, r, _ = next(iter(challenge_cases()))
    items = review_items(c, r["candidates"])
    res = reply(items)
    obj = json.loads(res["choices"][0]["message"]["content"])
    v = obj["verdicts"][0]
    if change == "missing":
        obj["verdicts"] = []
    if change == "duplicate":
        obj["verdicts"].append(deepcopy(v))
    if change == "unknown":
        v["id"] = "bad"
    if change == "extra":
        v["correction"] = "x"
    if change == "model":
        res["model"] = "wrong"
    if change == "length":
        res["choices"][0]["finish_reason"] = "length"
    res["choices"][0]["message"]["content"] = json.dumps(obj)
    with pytest.raises(ValueError):
        parse_verdicts(res, items, VERIFIER_MODEL)
    assert check_case(c, r, lambda *a: res, "key")["flags"] == ["verifier_failed"]


def test_payload_has_no_local_identifiers():
    c, r, _ = next(iter(challenge_cases()))
    items = review_items(c, r["candidates"])
    p = verifier_payload(items)
    assert p["provider"] == {
        "allow_fallbacks": False,
        "require_parameters": True,
        "zdr": True,
        "data_collection": "deny",
    }
    assert (
        "case_id" not in p["messages"][1]["content"]
        and "locators" not in p["messages"][1]["content"]
    )
    assert p["model"] != BASELINE


def test_load_candidate_source_binding(tmp_path):
    archived(tmp_path)
    cs = [c for c, _ in fixtures()]
    rs = replay_holdout(tmp_path)
    p = tmp_path / "candidates.json"
    doc = {
        "stage": "extraction_execution",
        "mode": "synthetic_replay",
        "clinical_approval": False,
        "contains_clinical_data": False,
        "model": BASELINE,
        "request_set_sha256": digest(cs),
        "cases": rs,
    }
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert len(load_candidates(p, None, None)[1]) == 6
    doc["request_set_sha256"] = "wrong"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError):
        load_candidates(p, None, None)


def test_verifier_error_not_supported():
    c, r, _ = next(iter(challenge_cases()))

    def fail(*a):
        raise RuntimeError("sensitive detail")

    result = check_case(c, r, fail, "key")
    assert result["status"] == "quarantined" and result["flags"] == ["verifier_failed"]
    assert "sensitive detail" not in json.dumps(result)
