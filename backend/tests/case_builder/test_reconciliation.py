import json
from copy import deepcopy

import pytest

from app.case_builder.reconciliation import audit, reconcile


def obs(status, value):
    return {
        "status": status,
        "value": value,
        "rule": "fixture",
        "source": {
            "header": "fixture",
            "coordinate": "A3",
            "value": value,
            "number_format": "General",
            "data_type": "s",
        },
    }


def src(h, age=(0.3, None), history="record A", imaging=None):
    vals = {
        "1": ("normalized" if age[1] is not None else "missing", age[1]),
        "2": ("normalized" if age[0] is not None else "missing", age[0]),
        "8": ("recorded_text", history),
        "37": (
            "not_performed"
            if imaging == "none"
            else "recorded_text"
            if imaging
            else "missing",
            None if imaging == "none" else imaging,
        ),
    }
    row = {
        "excel_row": 3,
        "fields": {
            q: {"header": q, "observations": [obs(*v)]} for q, v in vals.items()
        },
        "age_pair": dict(zip(("value", "unit"), age)),
        "flags": [],
        "unmapped_cells": [],
    }
    return {
        "filename": h + ".xlsx",
        "sha256": h * 64,
        "worksheet": "Form",
        "rows": [row],
    }


def link(a, b):
    def ref(s):
        return {"sha256": s["sha256"], "worksheet": s["worksheet"], "excel_row": 3}

    return {"case_id": "PILOT-001", "primary": ref(a), "secondary": ref(b)}


def pair():
    a, b = src("a"), src("b", (0.3, "months"), "record B", "none")
    return a, b, link(a, b)


def test_no_auto_merge():
    a, b, _ = pair()
    cases = reconcile([a, b], [])
    assert len(cases) == 2 and cases[0]["age_pair"] is None
    assert cases == reconcile([a, b], [])


def test_recover_age_and_imaging():
    a, b, l = pair()
    c = reconcile([a, b], [l])[0]
    assert c["age_pair"] == {"value": 0.3, "unit": "months"}
    assert c["fields"]["1"]["status"] == "recovered"
    assert c["fields"]["37"]["resolved"] == {"status": "not_performed", "value": None}
    assert c["fields"]["37"]["observations"][1]["source_ref"]["sha256"] == b["sha256"]


def test_text_not_silently_joined():
    a, b, l = pair()
    f = reconcile([a, b], [l])[0]["fields"]["8"]
    assert f["status"] == "multiple_text_fragments" and f["resolved"] is None
    assert len(f["distinct_evidence_groups"]) == 2


def test_identical_observations_grouped_but_preserved():
    a, b, l = pair()
    b["rows"][0]["fields"]["8"]["observations"] = [obs("recorded_text", "record A")]
    f = reconcile([a, b], [l])[0]["fields"]["8"]
    assert (
        f["status"] == "recorded"
        and len(f["observations"]) == 2
        and len(f["distinct_evidence_groups"]) == 1
    )


def test_age_conflict_blocks_pair():
    a, b, l = pair()
    b["rows"][0]["fields"]["2"]["observations"] = [obs("normalized", 1)]
    b["rows"][0]["age_pair"]["value"] = 1
    c = reconcile([a, b], [l])[0]
    assert c["age_pair"] is None and c["fields"]["2"]["status"] == "conflict"


def test_no_age_stitching_from_two_incomplete_rows():
    a, b = src("a"), src("b", (None, "months"))
    assert reconcile([a, b], [link(a, b)])[0]["age_pair"] is None


def test_unknown_does_not_silently_become_documented():
    a, b, l = pair()
    a["rows"][0]["fields"]["1"]["observations"] = [obs("not_documented", None)]
    c = reconcile([a, b], [l])[0]
    assert c["fields"]["1"]["status"] == "needs_review" and c["age_pair"] is None


def test_review_blocks_resolution():
    a, b, l = pair()
    a["rows"][0]["fields"]["37"]["observations"] = [obs("review", None)]
    assert reconcile([a, b], [l])[0]["fields"]["37"]["status"] == "needs_review"


def test_performed_text_conflicts_with_none():
    a, b, l = pair()
    a["rows"][0]["fields"]["37"]["observations"] = [obs("recorded_text", "scan")]
    assert reconcile([a, b], [l])[0]["fields"]["37"]["status"] == "conflict"


def test_stale_hash_rejected():
    a, b, l = pair()
    l["secondary"]["sha256"] = "different"
    with pytest.raises(ValueError):
        reconcile([a, b], [l])


def test_source_cannot_be_linked_twice():
    a, b, l = pair()
    c = src("c")
    l2 = link(a, c)
    l2["case_id"] = "PILOT-002"
    with pytest.raises(ValueError):
        reconcile([a, b, c], [l, l2])


def test_duplicate_source_copy_rejected():
    a, b, l = pair()
    duplicate = deepcopy(a)
    duplicate["filename"] = "copy.xlsx"
    with pytest.raises(ValueError):
        reconcile([a, b, duplicate], [l])


def test_unmapped_preserved_and_audit_no_values():
    a, b, l = pair()
    b["rows"][0]["unmapped_cells"] = [
        {"header": "old", "value": "private-fixture-text"}
    ]
    cases = reconcile([a, b], [l])
    r = audit(cases)
    assert cases[0]["unmapped_cells"][1]["cells"][0]["value"] == "private-fixture-text"
    assert r["cases"][0]["unmapped_nonempty_count"] == 1
    assert "private-fixture-text" not in json.dumps(r) and "record A" not in json.dumps(
        r
    )


def test_numeric_equivalence():
    a, b, l = pair()
    a["rows"][0]["fields"]["2"]["observations"] = [obs("normalized", 1)]
    b["rows"][0]["fields"]["2"]["observations"] = [obs("normalized", 1.0)]
    assert reconcile([a, b], [l])[0]["fields"]["2"]["status"] == "recorded"
