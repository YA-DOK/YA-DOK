import json
from copy import deepcopy

from app.case_builder.extraction import STATUS, validate
from app.case_builder.extraction_benchmark import BASELINE, segment
from app.case_builder.extraction_execution import batches
from app.case_builder.partial_verification import LARGE_FRAGMENT_LIMIT, execute, prepare
from app.case_builder.semantic_verification import VERIFIER_MODEL


def make_pair(n=8, long_text=False):
    specs = [
        (9, "history", "Unclear history.", [segment("Unclear history.", "review")]),
        (8, "history", "Cough.", [segment("Cough.", "present")]),
    ]
    ss = [
        segment(f"Test{i} {i}.", "available", f"Test{i}", str(i))
        for i in range(1, n + 1)
    ]
    if long_text:
        ss[0]["quote"] += " " + "x" * 2300
    specs.append((36, "investigation", " ".join(s["quote"] for s in ss), ss))
    specs.append((8, "history", "No fever.", [segment("No fever.", "absent")]))
    fs = []
    blocks = []
    for i, (q, r, text, segs) in enumerate(specs, 1):
        fid = f"f{i:03d}"
        fs.append(
            {
                "fragment_id": fid,
                "question": q,
                "route": r,
                "header": "Synthetic",
                "text": text,
                "allowed_statuses": sorted(STATUS[r]),
                "locators": [],
            }
        )
        blocks.append({"fragment_id": fid, "segments": segs})
    c = {"case_id": "fictional", "fragments": fs}
    cs = validate(c, {"fragments": blocks})
    s = {
        "case_id": "fictional",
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


def test_large_fragment_dedicated_intact_request():
    c, s = make_pair()
    r, parts = prepare(c, s)
    assert [len(p) for p in parts] == [1, 8, 1]
    assert r["eligible_count"] == 10 and r["excluded_count"] == 1
    assert set(r["excluded_fragments"]) == {"f001"}
    assert all(i["source"] == c["fragments"][2]["text"] for i in parts[1])


def test_upper_bound_kept():
    c, s = make_pair(LARGE_FRAGMENT_LIMIT + 1)
    r, parts = prepare(c, s)
    assert r["excluded_fragments"]["f003"] == ["fragment_verification_size_limit"]
    assert sum(map(len, parts)) == 2


def test_char_bound_kept():
    c, s = make_pair(12, long_text=True)
    r, parts = prepare(c, s)
    assert r["excluded_fragments"]["f003"] == ["fragment_verification_size_limit"]
    assert sum(map(len, parts)) == 2


def test_large_fragment_disagreement_excludes_siblings():
    c, s = make_pair()
    original = deepcopy(s)
    sent = []

    def send(path, p, key):
        assert p["provider"]["zdr"] and p["provider"]["data_collection"] == "deny"
        items = json.loads(p["messages"][1]["content"])["candidates"]
        sent.append(items)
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
                                        "verdict": "contradicted"
                                        if i["id"] == "c003"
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

    report = execute(
        [(c, s)],
        "authorized_live",
        live=True,
        confirm=True,
        max_calls=3,
        send=send,
        key="mock",
    )
    r = report["cases"][0]
    assert [len(i) for i in sent] == [1, 8, 1]
    assert r["supported_ids"] == ["c002", "c011"] and r["excluded_fragments"][
        "f003"
    ] == ["semantic_contradicted"]
    assert not report["case_quarantine_released"] and s == original
