import json
from copy import deepcopy
from urllib.error import HTTPError

import pytest

from app.case_builder.extraction import STATUS, route, validate
from app.case_builder.extraction_benchmark import BASELINE, segment
from app.case_builder.extraction_execution import batches
from app.case_builder.partial_verification import execute, prepare
from app.case_builder.semantic_verification import VERIFIER_MODEL, digest


def pair():
    specs = [
        (9, "Unclear history.", [segment("Unclear history.", "review")]),
        (7, "Fever", [segment("Fever", "present")]),
        (
            26,
            "Normal entry. Unclear sound.",
            [
                segment("Normal entry.", "documented"),
                segment("Unclear sound.", "review"),
            ],
        ),
        (
            8,
            "Cough. No vomiting.",
            [segment("Cough.", "present"), segment("No vomiting.", "absent")],
        ),
        (36, "Hb 11.", [segment("Hb 11.", "available", "Hb", "11")]),
    ]
    fs = []
    blocks = []
    for i, (q, text, ss) in enumerate(specs, 1):
        fid = f"f{i:03d}"
        r = route(q)
        fs.append(
            {
                "fragment_id": fid,
                "question": q,
                "route": r,
                "header": "Important Negative Symptoms" if q == 7 else "Synthetic",
                "text": text,
                "allowed_statuses": sorted(STATUS[r]),
                "locators": [],
            }
        )
        blocks.append({"fragment_id": fid, "segments": ss})
    c = {"case_id": "fictional", "fragments": fs}
    cs = validate(c, {"fragments": blocks})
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
    return c, s


def reply(path, p, key, uncertain=None):
    assert p["provider"]["zdr"] and p["provider"]["data_collection"] == "deny"
    items = json.loads(p["messages"][1]["content"])["candidates"]
    assert all("header" in i for i in items)
    assert {i["id"] for i in items} == {"c005", "c006", "c007"}
    return {
        "model": VERIFIER_MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(
                        {
                            "verdicts": [
                                {
                                    "id": i["id"],
                                    "verdict": "uncertain"
                                    if i["id"] == uncertain
                                    else "supported",
                                }
                                for i in items
                            ]
                        }
                    )
                },
            }
        ],
    }


def test_fragment_and_negative_context():
    c, s = pair()
    r, parts = prepare(c, s)
    assert r["eligible_count"] == 3 and r["excluded_count"] == 4 and len(parts) == 1
    assert r["excluded_fragments"] == {
        "f001": ["source_requires_review"],
        "f002": ["negative_question_present_conflict"],
        "f003": ["source_requires_review"],
    }
    assert r["candidates_sha256"] == digest(s["candidates"])


def test_no_network_offline():
    r = execute([pair()], "authorized_live", send=lambda *a: pytest.fail("network"))
    assert (
        r["actual_calls"] == 0
        and r["cases"][0]["status"] == "partial_verification_pending"
    )


def test_live_preserves_quarantine_and_original():
    ps = [pair()]
    before = deepcopy(ps)
    r = execute(ps, "authorized_live", live=True, confirm=True, send=reply, key="key")
    assert (
        r["cases"][0]["supported_ids"] == ["c005", "c006", "c007"]
        and r["cases"][0]["status"] == "partial_supported_draft"
    )
    assert (
        not r["case_quarantine_released"]
        and not r["clinical_approval"]
        and before == ps
    )
    assert "No vomiting" not in json.dumps(r)


def test_uncertainty_excludes_sibling():
    r = execute(
        [pair()],
        "authorized_live",
        live=True,
        confirm=True,
        send=lambda *a: reply(*a, uncertain="c005"),
        key="key",
    )["cases"][0]
    assert r["supported_ids"] == ["c007"] and r["excluded_fragments"]["f004"] == [
        "semantic_uncertain"
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.update(reason="batch_failed"),
        lambda s: s["attempts"].clear(),
        lambda s: s["candidates"].pop(),
        lambda s: s["candidates"][0].update(start=1),
        lambda s: s.update(clinically_approved=True),
    ],
)
def test_invalid_upstream_never_recovered(mutate):
    c, s = pair()
    mutate(s)
    r, parts = prepare(c, s)
    assert not parts and r["status"] == "quarantined"


def test_unauthorized_and_synthetic_blocked():
    with pytest.raises(ValueError):
        execute([pair()], "authorized_live", live=True, send=reply, key="key")
    with pytest.raises(ValueError):
        execute([pair()], "synthetic_replay")


def test_billing_failure_no_promoted_ids():
    def fail(*a):
        raise HTTPError("https://example.invalid", 402, "private", None, None)

    r = execute(
        [pair()], "authorized_live", live=True, confirm=True, send=fail, key="key"
    )
    assert (
        r["halted_on_auth_or_billing"]
        and r["cases"][0]["supported_ids"] == []
        and r["cases"][0]["status"] == "quarantined"
    )


def test_bad_verdict_blocks_all():
    r = execute(
        [pair()],
        "authorized_live",
        live=True,
        confirm=True,
        send=lambda *a: {},
        key="key",
    )["cases"][0]
    assert r["supported_ids"] == [] and r["status"] == "quarantined"
