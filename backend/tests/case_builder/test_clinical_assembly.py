import json
from copy import deepcopy

import pytest

from app.case_builder.clinical_assembly import assemble, bound_decisions
from app.case_builder.extraction import prepare, validate
from app.case_builder.extraction_benchmark import BASELINE, segment
from app.case_builder.extraction_execution import batches
from app.case_builder.partial_verification import execute
from app.case_builder.semantic_verification import VERIFIER_MODEL, digest

from .test_deterministic_mapping import mapped


def fixture():
    d = mapped({6: "Cough.", 7: "Fever", 9: "Unclear.", 36: "Hb 11."})
    c = prepare(d)
    ss = {
        6: segment("Cough.", "present"),
        7: segment("Fever", "present"),
        9: segment("Unclear.", "review"),
        36: segment("Hb 11.", "available", "Hb", "11"),
    }
    cs = validate(
        c,
        {
            "fragments": [
                {"fragment_id": f["fragment_id"], "segments": [ss[f["question"]]]}
                for f in c["fragments"]
            ]
        },
    )
    s = {
        "case_id": c["case_id"],
        "status": "quarantined",
        "reason": "unclassified_source_span",
        "clinically_approved": False,
        "candidates": cs,
        "attempts": [
            {
                "batch": i,
                "fragment_count": len(p["fragments"]),
                "status": "grounded",
                "returned_model": BASELINE,
                "finish_reason": "stop",
            }
            for i, p in enumerate(batches(c), 1)
        ],
    }

    def mock(path, p, key):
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
                                    {"id": i["id"], "verdict": "supported"}
                                    for i in items
                                ]
                            }
                        )
                    },
                }
            ],
        }

    report = execute(
        [(c, s)], "authorized_live", live=True, confirm=True, send=mock, key="mock"
    )
    report.update(candidate_file_sha256="fixturehash", request_set_sha256=digest([c]))
    return d, c, s, report


def test_assembly():
    d, c, s, r = fixture()
    before = deepcopy((d, c, s, r))
    dec = bound_decisions([(c, s)], r, "fixturehash")[0]
    out = assemble(d, s, dec)
    assert (d, c, s, r) == before
    assert (
        out["status"] == "quarantined_partial_blueprint"
        and not out["publication_allowed"]
        and not out["clinical_approval"]
    )
    assert (
        len(out["mapped_candidates"]) == 2 and len(out["unassembled_candidates"]) == 2
    )
    b = out["blueprint"]
    assert b["meta"]["review_status"] == "draft"
    assert b["patient"] == d["blueprint"]["patient"]
    assert b["ground_truth"] == d["blueprint"]["ground_truth"]
    result = b["investigations"]["laboratory"]["items"][0]["results"][0]
    assert result["value"] == "11" and result["unit"] is None and result["flag"] is None
    assert result["evidence"][0]["excerpt"] == "Hb 11."
    assert b["investigations"]["imaging"]["status"] == "not_performed"
    assert "Fever" not in json.dumps(b) and "Unclear." not in json.dumps(b)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(candidate_file_sha256="bad"),
        lambda r: r.update(clinical_approval=True),
        lambda r: r["cases"][0]["supported_ids"].append("c002"),
        lambda r: r["attempts"][0].update(error_type="ValueError"),
        lambda r: r["cases"][0]["verdicts"].clear(),
    ],
)
def test_invalid_audit(mutate):
    _d, c, s, r = fixture()
    mutate(r)
    with pytest.raises(ValueError):
        bound_decisions([(c, s)], r, "fixturehash")


def test_missing_locator_fails():
    d, c, s, r = fixture()
    dec = bound_decisions([(c, s)], r, "fixturehash")[0]
    s["candidates"][0]["locators"] = []
    with pytest.raises(ValueError):
        assemble(d, s, dec)


def test_not_documented_lab_stays_sidecar():
    d, _c, s, r = fixture()
    i = next(i for i, x in enumerate(s["candidates"]) if x["question"] == 36)
    s["candidates"][i].update(status="not_documented", value=None, unit=None)
    # Exercise the mapper only; full CLI separately enforces source/decision binding.
    out = assemble(d, s, r["cases"][0])
    assert out["blueprint"]["investigations"]["laboratory"]["items"] == []
    assert any(
        x["candidate"]["question"] == 36
        and x["reason"] == "supported_but_not_safely_representable"
        for x in out["unassembled_candidates"]
    )


def test_legacy_reused_attempt_metadata():
    _d, c, s, r = fixture()
    r["attempts"][0].pop("finish_reason", None)
    assert bound_decisions([(c, s)], r, "fixturehash") == r["cases"]
