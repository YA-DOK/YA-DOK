import json
from copy import deepcopy

import pytest

from app.case_builder.clinical_assembly import assemble, bound_decisions
from app.case_builder.sandbox_enrichment import build, propose

from .test_clinical_assembly import fixture


def assembled():
    d, c, s, r = fixture()
    return assemble(d, s, bound_decisions([(c, s)], r, "fixturehash")[0])


def test_proposals_only():
    row = assembled()
    original = deepcopy(row)
    out = propose(row)
    assert row == original and out == propose(row)
    assert (
        out["persona_proposal"]["respondent_role"] == "caregiver"
        and out["persona_proposal"]["fictional"]
    )
    assert out["persona_proposal"]["emotional_state"] is None
    assert len(out["learning_objective_proposals"]) == 3
    assert (
        not out["clinical_approval"]
        and not out["publication_allowed"]
        and not out["student_scoring_allowed"]
    )
    assert "expected_management" in out["clinical_content_deferred"]
    text = json.dumps(out)
    assert (
        "fictional diagnosis" not in text
        and "Cough." not in text
        and "Unclear." not in text
    )


@pytest.mark.parametrize(
    "age", [None, {"value": 12.0, "unit": "months"}, {"value": 1.0, "unit": "years"}]
)
def test_unresolved_role(age):
    row = assembled()
    old = row["blueprint"]["patient"]["age"]
    row["blueprint"]["patient"]["age"] = None if age is None else {**old, **age}
    assert propose(row)["persona_proposal"]["respondent_role"] is None
    assert propose(row)["persona_proposal"]["opening_lines"] == {}


@pytest.mark.parametrize("flag", ["clinical_approval", "publication_allowed"])
def test_approval_rejected(flag):
    row = assembled()
    row[flag] = True
    with pytest.raises(ValueError):
        propose(row)


def test_ids_not_from_sidecar():
    row = assembled()
    out = propose(row)
    ids = set(out["persona_proposal"]["allowed_history_fact_ids"])
    assert "extracted_c002" not in ids and "extracted_c003" not in ids
    assert ids <= {x["id"] for x in row["blueprint"]["clinical_history"]}


def test_duplicate_disposition_blocked():
    row = assembled()
    row["unassembled_candidates"][0]["candidate_id"] = row["mapped_candidates"][0][
        "candidate_id"
    ]
    with pytest.raises(ValueError):
        propose(row)


def test_document_binding():
    row = assembled()
    doc = {
        "stage": "clinical_assembly",
        "clinical_approval": False,
        "publication_allowed": False,
        "cases": [row],
    }
    out = build(doc, "test_hash")
    assert out["assembly_sha256"] == "test_hash"
    doc["cases"].append(deepcopy(row))
    with pytest.raises(ValueError):
        build(doc, "test_hash")
