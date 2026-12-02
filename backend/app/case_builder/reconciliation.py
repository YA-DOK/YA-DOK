"""Reconcile explicitly linked normalized rows. Never infer case identity or clinical facts."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

GOOD = {"normalized", "recorded_text", "not_performed"}


def key(ref):
    return (ref["sha256"], ref["worksheet"], ref["excel_row"])


def index_rows(sources):
    index = {}
    for s in sources:
        for r in s["rows"]:
            ref = {k: s[k] for k in ("filename", "sha256", "worksheet")} | {
                "excel_row": r["excel_row"]
            }
            k = key(ref)
            if k in index:
                raise ValueError(
                    "Duplicate source row identity; remove duplicate file copies first."
                )
            index[k] = (ref, r)
    return index


def reconcile_field(q, members):
    observations = []
    primary_count = 0
    headers = set()
    for i, (ref, row) in enumerate(members):
        field = row["fields"][q]
        headers.add(field["header"])
        for obs in field["observations"]:
            observations.append(
                obs
                | {
                    "source_ref": ref,
                    "source_role": "primary" if i == 0 else "secondary",
                }
            )
        if i == 0:
            primary_count = len(observations)
    if len(headers) != 1:
        raise ValueError("Inconsistent field mapping across normalized sources.")
    valid = [o for o in observations if o["status"] in GOOD]
    primary = observations[:primary_count]
    groups = []
    for o in valid:
        matched = next(
            (
                g
                for g in groups
                if (g[0]["status"], g[0]["value"]) == (o["status"], o["value"])
            ),
            None,
        )
        if matched is None:
            groups.append([o])
        else:
            matched.append(o)
    unknown = any(o["status"] == "not_documented" for o in observations)
    review = any(o["status"] == "review" for o in observations)
    status, resolved = "missing", None
    if review or (unknown and valid):
        status = "needs_review"
    elif len(groups) > 1:
        status = (
            "multiple_text_fragments"
            if all(o["status"] == "recorded_text" for o in valid)
            else "conflict"
        )
    elif valid:
        status = (
            "recorded" if any(o["status"] in GOOD for o in primary) else "recovered"
        )
        resolved = {"status": valid[0]["status"], "value": valid[0]["value"]}
    elif unknown:
        status = "not_documented"
    return {
        "header": headers.pop(),
        "status": status,
        "resolved": resolved,
        "observations": observations,
        "distinct_evidence_groups": groups,
    }


def reconcile_case(case_id, members):
    field_keys = set(members[0][1]["fields"])
    if any(set(r["fields"]) != field_keys for _, r in members):
        raise ValueError("Inconsistent normalized question sets.")
    fields = {q: reconcile_field(q, members) for q in sorted(field_keys, key=int)}
    age = None
    if all(fields[q]["resolved"] is not None for q in ("1", "2")):
        pair = {
            "value": fields["2"]["resolved"]["value"],
            "unit": fields["1"]["resolved"]["value"],
        }
        # Require a complete age in at least one original row; never synthesize
        # an age from two independently incomplete rows.
        if any(r["age_pair"] == pair for _, r in members):
            age = pair
    flags = []
    if age is None:
        flags.append("age_unresolved")
    return {
        "case_id": case_id,
        "source_refs": [ref for ref, _ in members],
        "fields": fields,
        "age_pair": age,
        "flags": flags,
        "source_flags": [
            {"source_ref": ref, "flags": r["flags"]} for ref, r in members
        ],
        "unmapped_cells": [
            {"source_ref": ref, "cells": r["unmapped_cells"]} for ref, r in members
        ],
    }


def reconcile(sources, links):
    index = index_rows(sources)
    used, ids = set(), set()
    cases = []
    for link in links:
        cid = link["case_id"]
        if not isinstance(cid, str) or not cid.strip() or cid in ids:
            raise ValueError("Invalid or duplicate case ID.")
        keys = [key(link[role]) for role in ("primary", "secondary")]
        if len(set(keys)) != 2 or any(k in used or k not in index for k in keys):
            raise ValueError(
                "Link references missing, repeated, or already linked source row. Check source hashes and row numbers."
            )
        cases.append(reconcile_case(cid, [index[k] for k in keys]))
        ids.add(cid)
        used.update(keys)
    for k, member in index.items():
        if k not in used:
            cid = (
                "IMPORT-"
                + hashlib.sha256(json.dumps(k).encode("utf-8")).hexdigest()[:24]
            )
            if cid in ids:
                raise ValueError("Duplicate case ID.")
            ids.add(cid)
            cases.append(reconcile_case(cid, [member]))
    return cases


def audit(cases):
    return {
        "stage": "source_reconciliation",
        "case_count": len(cases),
        "cases": [
            {
                "case_id": c["case_id"],
                "source_count": len(c["source_refs"]),
                "source_refs": c["source_refs"],
                "age_resolved": c["age_pair"] is not None,
                "flags": c["flags"],
                "status_counts": dict(
                    Counter(f["status"] for f in c["fields"].values())
                ),
                "review_fields": [
                    {"question": q, "header": f["header"], "status": f["status"]}
                    for q, f in c["fields"].items()
                    if f["status"]
                    in {"needs_review", "conflict", "multiple_text_fragments"}
                ],
                "recovered_fields": [
                    f["header"]
                    for f in c["fields"].values()
                    if f["status"] == "recovered"
                ],
                "unmapped_nonempty_count": sum(
                    cell["value"] is not None and cell["value"] != ""
                    for group in c["unmapped_cells"]
                    for cell in group["cells"]
                ),
            }
            for c in cases
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--input", type=Path, default=Path("data/processed/normalized_sources.json")
    )
    p.add_argument(
        "--links",
        type=Path,
        help="Explicit reviewed link manifest; omit for independent cases.",
    )
    p.add_argument(
        "--confirm-links",
        action="store_true",
        help="Operator confirms each manifest pair represents the same case.",
    )
    p.add_argument(
        "--output", type=Path, default=Path("data/processed/reconciled_cases.json")
    )
    p.add_argument(
        "--report", type=Path, default=Path("reports/reconciliation_audit.json")
    )
    a = p.parse_args()
    if bool(a.links) != a.confirm_links:
        p.error("To apply links, provide both --links and --confirm-links.")
    if (
        a.output.resolve() == a.report.resolve()
        or a.output.exists()
        or a.report.exists()
    ):
        p.error("Output/report path already exists or overlaps; choose new paths.")
    data = json.loads(a.input.read_text(encoding="utf-8"))
    if data.get("stage") != "source_local_normalization":
        p.error("Expected normalized sources from Step 03.")
    manifest = (
        json.loads(a.links.read_text(encoding="utf-8"))
        if a.links
        else {"version": 1, "links": []}
    )
    if manifest.get("version") != 1:
        p.error("Unsupported manifest version.")
    cases = reconcile(data["sources"], manifest["links"])
    report = audit(cases)
    for path, payload in [
        (
            a.output,
            {
                "stage": "source_reconciliation",
                "contains_clinical_data": True,
                "cases": cases,
            },
        ),
        (a.report, report),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
    for c in report["cases"]:
        print(
            f"{c['case_id']}: sources={c['source_count']}, age_resolved={c['age_resolved']}, statuses={c['status_counts']}, unmapped_nonempty={c['unmapped_nonempty_count']}"
        )
    print(f"Cases: {report['case_count']}")
    print(f"Local clinical output: {a.output}")
    print(f"Audit (no clinical values): {a.report}")


if __name__ == "__main__":
    main()
