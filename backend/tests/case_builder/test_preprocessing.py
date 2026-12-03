import pytest

from app.case_builder.ingestion import SourceCell, SourceRow
from app.case_builder.preprocessing import normalize_cell, normalize_row


def cell(value, header="SpO₂ (%)", fmt="General", dtype="n"):
    return SourceCell(header, "A3", value, fmt, dtype)


@pytest.mark.parametrize(
    "value,fmt,expected",
    [
        (0.98, "0%", 98),
        (98, "General", 98),
        ("98%", "General", 98),
        (1, "0%", 100),
        (0, "0%", 0),
    ],
)
def test_spo2(value, fmt, expected):
    assert normalize_cell(cell(value, fmt=fmt), 22)[:2] == ("normalized", expected)


@pytest.mark.parametrize(
    "value,fmt",
    [
        (0.98, "General"),
        (1, "General"),
        (101, "General"),
        (1.1, "0%"),
        (0.98, '0"%"'),
        (True, "General"),
    ],
)
def test_ambiguous_or_invalid_spo2(value, fmt):
    assert normalize_cell(cell(value, fmt=fmt), 22)[0] == "review"


def test_missing_negative_distinct():
    assert normalize_cell(cell(None), 37)[0] == "missing"
    assert normalize_cell(cell("Not documented"), 37)[0] == "not_documented"
    assert normalize_cell(cell("None"), 37)[0] == "not_performed"
    assert normalize_cell(cell("No known allergies"), 11)[:2] == (
        "normalized",
        "no_known_allergies",
    )


def test_formula_and_error_never_interpreted():
    for dtype in ("f", "e"):
        assert normalize_cell(cell(98, dtype=dtype), 22)[0] == "review"


def test_bp_pair():
    assert normalize_cell(cell("90/60"), 21)[1] == {
        "systolic": 90,
        "diastolic": 60,
        "unit": "mmHg",
    }
    assert normalize_cell(cell("unknown pair"), 21)[0] == "review"


def fields():
    return [
        {"question": 1, "header": "Age Unit"},
        {
            "question": 2,
            "header": "Age Value",
            "legacy_headers": ["Patient Age (month)"],
        },
        {
            "question": 8,
            "header": "HPI merged",
            "legacy_headers": ["History", "Associated"],
        },
        {
            "question": 37,
            "header": "Radiology",
            "legacy_headers": ["Radiology Findings"],
        },
    ]


def test_legacy_age_and_original_text():
    r = normalize_row(
        SourceRow(
            3,
            (
                cell(0.3, "Patient Age (month)"),
                cell("  Original typo  ", "History"),
                cell("Sleepy", "Associated"),
                cell("None", "Radiology Findings"),
            ),
        ),
        fields(),
    )
    assert r["age_pair"] == {"value": 0.3, "unit": "months"}
    assert (
        r["fields"]["1"]["observations"][0]["source"]["header"] == "Patient Age (month)"
    )
    obs = r["fields"]["8"]["observations"]
    assert [o["value"] for o in obs] == ["Original typo", "Sleepy"]
    assert obs[0]["source"]["value"] == "  Original typo  "
    assert r["fields"]["37"]["observations"][0]["status"] == "review"


def test_new_age_incomplete():
    r = normalize_row(
        SourceRow(
            3, (cell(0.3, "Age Value"), cell(None, "Age Unit"), cell("Note", "Extra"))
        ),
        fields(),
    )
    assert r["age_pair"] == {"value": 0.3, "unit": None}
    assert r["flags"] == ["incomplete_age_pair"]
    assert r["unmapped_cells"][0]["value"] == "Note"


def test_none_in_legacy_lab_result_is_not_proof_test_unperformed():
    mapping = fields() + [
        {"question": 36, "header": "Labs", "legacy_headers": ["Laboratory Results"]}
    ]
    r = normalize_row(SourceRow(3, (cell("None", "Laboratory Results"),)), mapping)
    assert r["fields"]["36"]["observations"][0]["status"] == "review"
