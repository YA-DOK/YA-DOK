import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.case_builder.deterministic_mapping import TEMPLATE, audit, build
from app.case_builder.ingestion import SourceCell, SourceRow
from app.case_builder.preprocessing import normalize_row
from app.case_builder.reconciliation import reconcile

ROOT = Path(__file__).resolve().parents[2] / "app/case_builder/assets"
FIELDS = json.loads((ROOT / "form_mapping_v4_draft.json").read_text(encoding="utf-8"))[
    "fields"
]
T = json.loads(TEMPLATE.read_text(encoding="utf-8"))


def fixture(overrides=None):
    values = {
        1: "Days",
        2: 9,
        3: "Female",
        4: "Outpatient",
        5: "Neonatology",
        6: "fictional complaint",
        7: "fictional negative",
        11: "No known allergies",
        15: "Up to date",
        17: "Well-appearing",
        18: 37,
        19: 120,
        20: 30,
        21: "90/60",
        22: "98%",
        23: 3,
        24: 48,
        25: "Skin",
        36: "fictional lab text",
        37: "None",
        39: "fictional diagnosis",
        42: "No",
        43: "Stable",
        44: "Easy",
        45: "fictional private note",
    }
    values.update(overrides or {})
    cells = tuple(
        SourceCell(f["header"], f"A{i + 2}", values.get(f["question"]), "General", "s")
        for i, f in enumerate(FIELDS)
    )
    row = normalize_row(SourceRow(3, cells), FIELDS)
    return reconcile(
        [
            {
                "filename": "fictional.xlsx",
                "sha256": "a" * 64,
                "worksheet": "Form",
                "rows": [row],
            }
        ],
        [],
    )[0]


def mapped(overrides=None):
    return build(fixture(overrides), T, source_kind="synthetic_fixture")


def ledger(b):
    return {f["question"]: f["status"] for f in b["field_ledger"]}


def test_full_ledger():
    b = mapped()
    assert set(ledger(b)) == set(range(1, 46))
    assert len(b["field_ledger"]) == 45


def test_age_original_and_evidence():
    a = mapped()["blueprint"]["patient"]["age"]
    assert a["value"] == 9 and a["unit"] == "days"
    assert len(a["evidence"]) == 2


def test_incomplete_age_not_invented():
    b = mapped({1: None})
    assert b["blueprint"]["patient"]["age"] is None
    assert ledger(b)[2] == "review"


def test_no_clinical_approval_or_certainty():
    b = mapped()
    d = b["blueprint"]
    assert d["meta"]["review_status"] == "draft" and not d["meta"]["anonymized"]
    assert d["ground_truth"]["final_diagnosis"]["certainty"] == "not_documented"
    assert b["publication_preflight"]


def test_vitals_canonical_links():
    d = mapped()["blueprint"]
    e = {i["id"]: i for i in d["physical_examination"]}
    assert e["spo2"]["value"] == 98 and e["blood_pressure"]["value"] == "90/60"
    assert d["patient"]["weight_kg"] == e[d["patient"]["weight_fact_id"]]["value"]
    assert all(x["abnormal"] is None for x in e.values())


def test_invalid_weight_goes_to_review():
    b = mapped({23: 0})
    assert ledger(b)[23] == "review" and b["blueprint"]["patient"]["weight_kg"] is None


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "not_documented"),
        ("Not documented", "not_documented"),
        ("None", "not_performed"),
        ("fictional scan", "not_documented"),
    ],
)
def test_imaging_status(value, expected):
    b = mapped({37: value})
    g = b["blueprint"]["investigations"]["imaging"]
    assert g["status"] == expected
    assert not g["items"]
    assert ledger(b)[37] == (
        "pending_extraction"
        if value == "fictional scan"
        else "missing"
        if value is None
        else "mapped"
    )


def test_allergy_distinction():
    a = mapped()["blueprint"]["clinical_history"][0]
    assert a["status"] == "absent" and a["text"] == "No known drug allergies"
    assert (
        mapped({11: "Not documented"})["blueprint"]["clinical_history"][0]["status"]
        == "not_documented"
    )


def test_allergy_conflict_both_deferred():
    b = mapped({12: "fictional reaction"})
    assert ledger(b)[11] == ledger(b)[12] == "review"
    assert not any(
        f["category"] == "allergy" for f in b["blueprint"]["clinical_history"]
    )


def test_pending_text_and_sidecar_preserved():
    b = mapped()
    assert ledger(b)[6] == ledger(b)[36] == "pending_extraction"
    assert ledger(b)[25] == ledger(b)[42] == ledger(b)[45] == "review"
    assert "fictional private note" in json.dumps(b["review_fields"])
    assert "fictional complaint" in json.dumps(b["extraction_queue"])
    assert not b["blueprint"]["educational_content"]["learning_objectives"]


def test_conflict_not_mapped():
    c = fixture()
    c["fields"]["3"]["status"] = "conflict"
    c["fields"]["3"]["resolved"] = None
    b = build(c, T)
    assert ledger(b)[3] == "review" and b["blueprint"]["patient"]["sex"] is None


def test_audit_no_clinical_values():
    report = json.dumps(audit([mapped()]))
    assert (
        "fictional private note" not in report and "fictional diagnosis" not in report
    )


def test_deterministic_and_no_mutation():
    c = fixture()
    before = deepcopy(c)
    template = deepcopy(T)
    assert build(c, T) == build(c, T)
    assert c == before and T == template


def test_missing_evidence_fails_closed():
    c = fixture()
    c["fields"]["3"]["observations"] = []
    with pytest.raises(ValueError, match="supporting source evidence"):
        build(c, T)
