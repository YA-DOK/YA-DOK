"""Conservative, source-local normalization. No case merging or clinical inference."""

from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .ingestion import SourceCell, SourceSheet, is_blank, normalize_header, read_source

NUMERIC = {2, 18, 19, 20, 22, 23, 24}
ENUMS = {
    1: {"days": "days", "months": "months", "years": "years"},
    3: {"male": "male", "female": "female"},
    4: {x.casefold(): x for x in ("Emergency Department", "Outpatient", "Inpatient")},
    11: {"yes": "yes", "no": "no", "no known allergies": "no_known_allergies"},
    15: {"up to date": "up_to_date", "incomplete": "incomplete"},
    17: {
        "well-appearing": "well-appearing",
        "ill-appearing": "ill-appearing",
        "toxic-appearing": "toxic-appearing",
    },
    42: {"yes": "yes", "no": "no", "already admitted": "already_admitted"},
    43: {
        x.casefold(): x
        for x in ("Improved", "Recovered", "Stable", "Deteriorated", "Referred")
    },
    44: {"easy": "easy", "moderate": "moderate", "difficult": "difficult"},
}
UNKNOWN = {"not documented", "unknown", "not assessed"}


def safe_value(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def evidence(cell: SourceCell) -> dict:
    out = asdict(cell)
    out["value"] = safe_value(cell.value)
    return out


def number(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str) and re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value.strip()
    ):
        n = float(value)
        return n if math.isfinite(n) else None
    return None


def percent_format(fmt: str) -> bool:
    # Ignore quoted/escaped literal percent signs. Conditional/multi-section
    # formats are intentionally not interpreted automatically.
    if ";" in fmt or "[" in fmt:
        return False
    return "%" in re.sub(r'"[^"]*"|\\.|_.|\*.', "", fmt)


def normalize_cell(cell: SourceCell, q: int) -> tuple[str, Any, str]:
    v = cell.value
    if cell.data_type in {"f", "e"}:
        return "review", None, "formula_or_error"
    if is_blank(v):
        return "missing", None, "blank_cell"
    if isinstance(v, str) and v.strip().casefold() in UNKNOWN:
        return "not_documented", None, "explicit_unknown"
    if q in NUMERIC:
        explicit_percent = q == 22 and isinstance(v, str) and v.strip().endswith("%")
        n = number(v.strip()[:-1] if explicit_percent else v)
        if n is None:
            return "review", None, "invalid_numeric"
        if q == 22:
            if (
                not explicit_percent
                and isinstance(v, (int, float))
                and percent_format(cell.number_format)
            ):
                n = round(n * 100, 12)
                rule = "excel_percentage_to_percent_points"
            elif explicit_percent:
                rule = "explicit_percent_text"
            elif 0 <= n <= 1:
                return "review", None, "ambiguous_spo2_scale"
            else:
                rule = "percent_points_as_recorded"
            if not 0 <= n <= 100:
                return "review", None, "spo2_outside_percentage_bounds"
            return "normalized", n, rule
        if q != 18 and n < 0:
            return "review", None, "negative_measurement"
        return "normalized", n, "numeric_as_recorded"
    if q == 21:
        m = re.fullmatch(
            r"\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*([0-9]+(?:\.[0-9]+)?)\s*", str(v)
        )
        if not m:
            return "review", None, "unparsed_blood_pressure"
        return (
            "normalized",
            {"systolic": float(m[1]), "diastolic": float(m[2]), "unit": "mmHg"},
            "explicit_bp_pair",
        )
    if q in (36, 37, 38) and isinstance(v, str) and v.strip().casefold() == "none":
        return "not_performed", None, "explicit_none_in_investigation_field"
    if q in ENUMS:
        mapped = ENUMS[q].get(str(v).strip().casefold())
        if mapped is None:
            return "review", None, "unmapped_category"
        return "normalized", mapped, "explicit_category"
    if not isinstance(v, str):
        return "review", None, "expected_text"
    return "recorded_text", v.strip(), "trim_outer_whitespace_only"


def normalize_row(row, fields: list[dict]) -> dict:
    lookup = {normalize_header(c.header): c for c in row.cells}
    used = {"timestamp"}
    results = {}
    for f in fields:
        q = f["question"]
        key = normalize_header(f["header"])
        aliases = [normalize_header(a) for a in f.get("legacy_headers", [])]
        candidates = [lookup[k] for k in dict.fromkeys([key, *aliases]) if k in lookup]
        used.update(k for k in [key, *aliases] if k in lookup)
        observations = []
        for c in candidates:
            # Legacy test names/results and HPI/associated symptoms are distinct
            # fragments; do not join or treat one as a substitute for the other.
            if normalize_header(c.header) != key and q in (8, 36, 37):
                status, val, rule = normalize_cell(c, q)
                if status == "not_performed" and normalize_header(c.header) in {
                    normalize_header("Radiology Findings"),
                    normalize_header("Laboratory Results"),
                }:
                    status, val, rule = (
                        "review",
                        None,
                        "none_in_result_not_performance_evidence",
                    )
            else:
                status, val, rule = normalize_cell(c, q)
            observations.append(
                {"status": status, "value": val, "rule": rule, "source": evidence(c)}
            )
        if q == 1 and key not in lookup:
            old = lookup.get(normalize_header("Patient Age (month)"))
            if old is not None and normalize_cell(old, 2)[0] == "normalized":
                observations.append(
                    {
                        "status": "normalized",
                        "value": "months",
                        "rule": "explicit_legacy_age_header",
                        "source": evidence(old),
                    }
                )
        results[str(q)] = {
            "header": f["header"],
            "observations": observations,
            "status": "observations_available" if observations else "missing_header",
        }

    # Do not construct a complete age if either value or unit is missing/ambiguous.
    def one(q):
        obs = results[str(q)]["observations"]
        good = [o["value"] for o in obs if o["status"] == "normalized"]
        if (
            any(o["status"] == "review" for o in obs)
            or not good
            or any(v != good[0] for v in good)
        ):
            return None
        return good[0]

    age_value, age_unit = one(2), one(1)
    flags = []
    if (age_value is None) != (age_unit is None):
        flags.append("incomplete_age_pair")
    extras = [evidence(c) for c in row.cells if normalize_header(c.header) not in used]
    return {
        "excel_row": row.excel_row,
        "fields": results,
        "age_pair": {"value": age_value, "unit": age_unit},
        "flags": flags,
        "unmapped_cells": extras,
    }


def normalize_sheet(source: SourceSheet, fields: list[dict]) -> dict:
    return {
        "filename": source.filename,
        "sha256": source.sha256,
        "worksheet": source.sheet,
        "rows": [normalize_row(row, fields) for row in source.rows],
    }


def summarize(source: dict) -> dict:
    rows = []
    for row in source["rows"]:
        reviews, normalized, missing = [], [], []
        for f in row["fields"].values():
            if not f["observations"] or all(
                o["status"] in ("missing", "not_documented") for o in f["observations"]
            ):
                missing.append(f["header"])
            for o in f["observations"]:
                entry = {
                    "header": f["header"],
                    "cell": o["source"]["coordinate"],
                    "rule": o["rule"],
                }
                if o["status"] == "review":
                    reviews.append(entry)
                elif o["status"] == "normalized":
                    normalized.append(entry)
        rows.append(
            {
                "excel_row": row["excel_row"],
                "review": reviews,
                "normalized": normalized,
                "missing_fields": missing,
                "flags": row["flags"],
                "unmapped_columns": [c["header"] for c in row["unmapped_cells"]],
            }
        )
    return {k: source[k] for k in ("filename", "sha256", "worksheet")} | {"rows": rows}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-dir", type=Path, default=Path("data/raw"))
    p.add_argument(
        "--mapping",
        type=Path,
        default=Path(__file__).resolve().parent / "assets/form_mapping_v4_draft.json",
    )
    p.add_argument(
        "--output", type=Path, default=Path("data/processed/normalized_sources.json")
    )
    p.add_argument(
        "--report", type=Path, default=Path("reports/preprocessing_audit.json")
    )
    p.add_argument("--sheet", default=None)
    args = p.parse_args()
    paths = sorted(
        x for x in args.input_dir.glob("*.xlsx") if not x.name.startswith("~$")
    )
    if not paths:
        p.error("No .xlsx input found.")
    if (
        args.output.resolve() == args.report.resolve()
        or args.output.exists()
        or args.report.exists()
    ):
        p.error("Output/report path already exists or overlaps; choose new paths.")
    fields = json.loads(args.mapping.read_text(encoding="utf-8"))["fields"]
    sources = [normalize_sheet(read_source(x, args.sheet), fields) for x in paths]
    for path, payload in [
        (
            args.output,
            {
                "stage": "source_local_normalization",
                "contains_clinical_data": True,
                "sources": sources,
            },
        ),
        (
            args.report,
            {
                "stage": "source_local_normalization",
                "sources": [summarize(s) for s in sources],
            },
        ),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
    for s in sources:
        for r in summarize(s)["rows"]:
            print(
                f"{s['filename']} row={r['excel_row']}: normalized={len(r['normalized'])}, review={len(r['review'])}, missing={len(r['missing_fields'])}, flags={','.join(r['flags']) or 'none'}"
            )
    print(f"Local clinical output: {args.output}")
    print(f"Audit (no clinical values): {args.report}")


if __name__ == "__main__":
    main()
