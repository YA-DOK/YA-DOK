import json
from copy import deepcopy

import pytest

from app.case_builder.quality_gate import assess
from app.case_builder.sandbox_enrichment import build

from .test_sandbox_enrichment import assembled


def inputs():
    a = {
        "stage": "clinical_assembly",
        "clinical_approval": False,
        "publication_allowed": False,
        "cases": [assembled()],
    }
    return a, build(a, "fixturehash")


def test_gate_blocks_and_preserves():
    a, p = inputs()
    before = deepcopy((a, p))
    r = assess(a, p, "fixturehash")
    assert (a, p) == before
    row = r["cases"][0]
    assert row["schema"] == "PASS" and row["status"] == "blocked_for_publication"
    assert (
        not row["publication_allowed"]
        and not row["student_scoring_allowed"]
        and not row["clinical_approval"]
    )
    assert row["mapped_candidates"] == 2 and row["unassembled_candidates"] == 2
    assert (
        "unassembled_candidates" in row["blockers"]
        and "clinical_approval_missing" in row["blockers"]
    )
    assert "fictional diagnosis" not in json.dumps(r) and "Cough." not in json.dumps(r)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(assembly_sha256="bad"),
        lambda p: p["cases"][0].update(publication_allowed=True),
        lambda p: p["cases"][0]["persona_proposal"].update(
            opening_lines={"en": "invented"}
        ),
        lambda p: p["cases"].clear(),
    ],
)
def test_proposal_mismatch(change):
    a, p = inputs()
    change(p)
    with pytest.raises(ValueError):
        assess(a, p, "fixturehash")


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["field_ledger"].pop(),
        lambda r: r["mapped_candidates"][0].update(fact_id="wrong"),
        lambda r: r["unassembled_candidates"].pop(0),
        lambda r: r.update(publication_preflight=[]),
    ],
)
def test_assembly_integrity(change):
    a, p = inputs()
    change(a["cases"][0])
    p = build(a, "fixturehash")
    with pytest.raises(ValueError):
        assess(a, p, "fixturehash")
