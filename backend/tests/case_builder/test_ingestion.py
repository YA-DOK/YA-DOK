import hashlib
import json

import pytest
from openpyxl import Workbook

from app.case_builder.ingestion import audit, read_source


def make_file(tmp_path, headers, rows):
    p = tmp_path / "source.xlsx"
    w = Workbook()
    s = w.active
    s.append(headers)
    for row in rows:
        s.append(row)
    w.save(p)
    return p


def test_original_value_format_location_and_unchanged_file(tmp_path):
    p = make_file(
        tmp_path, [" SpO₂ (%)\n", "History"], [[None, None], [0.98, "  No fever  "]]
    )
    from openpyxl import load_workbook

    w = load_workbook(p)
    w.active["A3"].number_format = "0%"
    w.save(p)
    w.close()
    before = hashlib.sha256(p.read_bytes()).hexdigest()
    s = read_source(p)
    assert s.sha256 == before == hashlib.sha256(p.read_bytes()).hexdigest()
    assert s.blank_rows == (2,)
    assert s.rows[0].excel_row == 3
    c = s.rows[0].cells[0]
    assert (c.header, c.coordinate, c.value, c.number_format) == (
        " SpO₂ (%)\n",
        "A3",
        0.98,
        "0%",
    )
    assert s.rows[0].cells[1].value == "  No fever  "


def test_missing_zero_and_explicit_none_are_distinct(tmp_path):
    p = make_file(tmp_path, ["A", "B", "C"], [[0, None, "None"]])
    s = read_source(p)
    assert [c.value for c in s.rows[0].cells] == [0, None, "None"]
    assert audit(s, [])["rows"][0]["filled_non_timestamp_cells"] == 2


def test_header_matching_and_legacy_aliases(tmp_path):
    p = make_file(
        tmp_path,
        ["Was  the patient admitted?", "Old HPI", "Old symptoms", "Timestamp", "Extra"],
        [[1, 2, 3, 4, 5]],
    )
    fields = [
        {"question": 1, "header": "Was the patient admitted?"},
        {"question": 2, "header": "HPI", "legacy_headers": ["Old HPI", "Old symptoms"]},
        {"question": 3, "header": "Missing"},
    ]
    r = audit(read_source(p), fields)
    assert r["mapping_counts"] == {
        "direct_matches": 1,
        "legacy_matches": 1,
        "missing_headers": 1,
        "extra_headers": 1,
    }
    assert r["headers"]["legacy_matches"][0]["source_headers"] == [
        "Old HPI",
        "Old symptoms",
    ]
    assert r["headers"]["extra_headers"] == ["Extra"]


def test_duplicate_header_blocked(tmp_path):
    p = make_file(tmp_path, ["Age Value", " age   value "], [[1, 2]])
    with pytest.raises(ValueError, match="Duplicate normalized header"):
        read_source(p)


def test_unheaded_value_blocked(tmp_path):
    p = make_file(tmp_path, ["Age", None], [[1, "unexpected"]])
    with pytest.raises(ValueError, match="missing header"):
        read_source(p)


def test_formula_and_error_flagged_not_evaluated(tmp_path):
    p = make_file(tmp_path, ["Age", "Lab"], [["=1+2", "#DIV/0!"]])
    s = read_source(p)
    assert s.rows[0].cells[0].value == "=1+2"
    assert len(audit(s, [])["rows"][0]["formula_or_error_cells"]) == 2


def test_report_does_not_export_clinical_values(tmp_path):
    p = make_file(tmp_path, ["Timestamp", "History"], [["exact date", "PRIVATE_VALUE"]])
    r = json.dumps(audit(read_source(p), []))
    assert "PRIVATE_VALUE" not in r and "exact date" not in r


def test_multiple_sheets_require_selection(tmp_path):
    p = make_file(tmp_path, ["Age"], [[1]])
    from openpyxl import load_workbook

    w = load_workbook(p)
    w.create_sheet("Other")
    w.save(p)
    w.close()
    with pytest.raises(ValueError, match="Multiple worksheets"):
        read_source(p)
    assert read_source(p, "Sheet").rows[0].excel_row == 2
