"""Read de-identified Excel exports without changing or interpreting clinical facts."""

from __future__ import annotations

import argparse
import hashlib
import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


def normalize_header(text: str) -> str:
    # Normalize only for matching. Keep the original header on every cell.
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


@dataclass(frozen=True)
class SourceCell:
    header: str
    coordinate: str
    value: Any
    number_format: str
    data_type: str


@dataclass(frozen=True)
class SourceRow:
    excel_row: int
    cells: tuple[SourceCell, ...]


@dataclass(frozen=True)
class SourceSheet:
    filename: str
    sha256: str
    sheet: str
    headers: tuple[str, ...]
    rows: tuple[SourceRow, ...]
    blank_rows: tuple[int, ...]


def read_source(path: Path, sheet: str | None = None) -> SourceSheet:
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError("Only .xlsx input is supported.")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    # Formula strings are retained, never evaluated or treated as clinical values.
    workbook = load_workbook(path, data_only=False, read_only=False, keep_links=False)
    try:
        if sheet is None:
            if len(workbook.sheetnames) != 1:
                raise ValueError("Multiple worksheets: select one with --sheet.")
            sheet = workbook.sheetnames[0]
        ws = workbook[sheet]
        columns: dict[int, str] = {}
        seen: set[str] = set()
        for cell in ws[1]:
            if is_blank(cell.value):
                continue
            if not isinstance(cell.value, str) or cell.data_type in {"f", "e"}:
                raise ValueError(f"Invalid header at {cell.coordinate}.")
            normalized = normalize_header(cell.value)
            if normalized in seen:
                raise ValueError(f"Duplicate normalized header at {cell.coordinate}.")
            seen.add(normalized)
            columns[cell.column] = cell.value
        if not columns:
            raise ValueError("No headers found in row 1.")
        rows: list[SourceRow] = []
        blanks: list[int] = []
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.column not in columns and not is_blank(cell.value):
                    raise ValueError(
                        f"Value under a missing header at {cell.coordinate}."
                    )
            if all(is_blank(cell.value) for cell in row):
                blanks.append(row[0].row)
                continue
            cells = tuple(
                SourceCell(
                    header,
                    row[col - 1].coordinate,
                    row[col - 1].value,
                    row[col - 1].number_format,
                    row[col - 1].data_type,
                )
                for col, header in columns.items()
            )
            rows.append(SourceRow(row[0].row, cells))
        return SourceSheet(
            path.name,
            digest,
            sheet,
            tuple(columns.values()),
            tuple(rows),
            tuple(blanks),
        )
    finally:
        workbook.close()


def inspect_headers(source: SourceSheet, fields: list[dict]) -> dict:
    lookup = {normalize_header(header): header for header in source.headers}
    matched, legacy, missing = [], [], []
    used: set[str] = set()
    for field in fields:
        target = field["header"]
        key = normalize_header(target)
        aliases = [normalize_header(a) for a in field.get("legacy_headers", [])]
        found_aliases = [lookup[a] for a in aliases if a in lookup and a != key]
        used.update(a for a in aliases if a in lookup)
        if key in lookup:
            used.add(key)
            matched.append(
                {
                    "question": field["question"],
                    "header": target,
                    "source_header": lookup[key],
                    "also_present_legacy": found_aliases,
                }
            )
        elif found_aliases:
            legacy.append(
                {
                    "question": field["question"],
                    "header": target,
                    "source_headers": found_aliases,
                }
            )
        else:
            missing.append({"question": field["question"], "header": target})
    # Timestamp is administrative metadata, not clinical content.
    extra = [h for k, h in lookup.items() if k not in used and k != "timestamp"]
    return {
        "direct_matches": matched,
        "legacy_matches": legacy,
        "missing_headers": missing,
        "extra_headers": extra,
    }


def audit(source: SourceSheet, fields: list[dict]) -> dict:
    headers = inspect_headers(source, fields)
    row_summaries = []
    for row in source.rows:
        clinical = [c for c in row.cells if normalize_header(c.header) != "timestamp"]
        flagged = [
            {"cell": c.coordinate, "header": c.header, "type": c.data_type}
            for c in clinical
            if c.data_type in {"f", "e"}
        ]
        row_summaries.append(
            {
                "excel_row": row.excel_row,
                "filled_non_timestamp_cells": sum(
                    not is_blank(c.value) for c in clinical
                ),
                "blank_non_timestamp_cells": sum(is_blank(c.value) for c in clinical),
                "formula_or_error_cells": flagged,
            }
        )
    return {
        "filename": source.filename,
        "source_sha256": source.sha256,
        "worksheet": source.sheet,
        "column_count": len(source.headers),
        "nonempty_rows": len(source.rows),
        "blank_excel_rows": list(source.blank_rows),
        "mapping_counts": {k: len(v) for k, v in headers.items()},
        "headers": headers,
        "rows": row_summaries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit Excel structure without exporting clinical values."
    )
    parser.add_argument("--input-dir", type=Path, default=Path("data/raw"))
    parser.add_argument(
        "--mapping",
        type=Path,
        default=Path(__file__).resolve().parent / "assets/form_mapping_v4_draft.json",
    )
    parser.add_argument(
        "--report", type=Path, default=Path("reports/ingestion_audit.json")
    )
    parser.add_argument("--sheet", default=None)
    args = parser.parse_args()
    mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
    paths = sorted(
        p for p in args.input_dir.glob("*.xlsx") if not p.name.startswith("~$")
    )
    if not paths:
        parser.error("No .xlsx files found in input directory.")
    reports = [
        audit(read_source(path, args.sheet), mapping["fields"]) for path in paths
    ]
    report = {
        "stage": "ingestion_only",
        "mapping_version": mapping["version"],
        "note": "Rows are not unique cases. No case merging, clinical interpretation or publication.",
        "sources": reports,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    # Prevent accidental report overwrite. Original Excel files are never written.
    with args.report.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    for r in reports:
        counts = r["mapping_counts"]
        print(
            f"{r['filename']}: columns={r['column_count']}, rows={r['nonempty_rows']}, "
            f"blank_rows={len(r['blank_excel_rows'])}, direct={counts['direct_matches']}, "
            f"legacy={counts['legacy_matches']}, missing={counts['missing_headers']}, "
            f"extra={counts['extra_headers']}"
        )
    print(f"Report saved: {args.report}")


if __name__ == "__main__":
    main()
