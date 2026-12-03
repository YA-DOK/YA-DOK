"""Build partial v4 drafts, retain pending extraction and review inputs locally."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from app.schemas.case_blueprint_v4 import CaseBlueprintV40, publication_preflight

TEMPLATE = Path(__file__).resolve().parent / "assets/case_blueprint_v4.0_template.json"
EXAMS = {
    "17": ("general_condition", "general", "General condition", None),
    "18": ("temperature", "vitals", "Temperature", "°C"),
    "19": ("heart_rate", "vitals", "Heart rate", "bpm"),
    "20": ("respiratory_rate", "vitals", "Respiratory rate", "breaths/min"),
    "21": ("blood_pressure", "vitals", "Blood pressure", "mmHg"),
    "22": ("spo2", "vitals", "SpO₂", "%"),
    "23": ("weight", "vitals", "Weight", "kg"),
    "24": ("height", "vitals", "Height", "cm"),
}
GROUPS = {"36": "laboratory", "37": "imaging", "38": "other"}
REVIEW = {"25", "42", "45"}
DETERMINISTIC = {
    "1",
    "2",
    "3",
    "4",
    "5",
    "11",
    "15",
    "17",
    "18",
    "19",
    "20",
    "21",
    "22",
    "23",
    "24",
    "39",
    "43",
    "44",
}
BLOCKED = {"conflict", "needs_review"}


def source_key(ref):
    return (ref["sha256"], ref["worksheet"], ref["excel_row"])


def build(case, template, *, source_kind="excel"):
    if source_kind not in ("excel", "synthetic_fixture"):
        raise ValueError("Unsupported source kind")
    fields = case["fields"]
    if set(fields) != {str(i) for i in range(1, 46)}:
        raise ValueError("Expected all 45 reconciled form fields")
    draft = deepcopy(template)
    draft["case_id"] = case["case_id"]
    refs = {}
    for i, ref in enumerate(case["source_refs"], 1):
        sid = f"source_{i}"
        if source_key(ref) in refs:
            raise ValueError("Duplicate source reference")
        refs[source_key(ref)] = sid
        draft["meta"]["source_refs"].append(
            {
                "id": sid,
                "kind": source_kind,
                "import_id": ref["sha256"],
                "name": ref["filename"],
                "row": ref["excel_row"],
            }
        )
    if not refs:
        raise ValueError("Missing sources")
    ledger = {}
    queue = []
    review = []

    def mark(q, status, reason):
        ledger[q] = {
            "question": int(q),
            "header": fields[q]["header"],
            "status": status,
            "reason": reason,
        }

    def defer(q, reason):
        mark(q, "review", reason)
        review.append({"question": int(q), "reason": reason, "field": fields[q]})

    def pending(q):
        mark(
            q,
            "pending_extraction",
            "multiple_fragments_require_grounding"
            if fields[q]["status"] == "multiple_text_fragments"
            else "text_requires_extraction",
        )
        queue.append({"question": int(q), "field": fields[q]})

    def ev(q, *, unknown=False):
        f = fields[q]
        r = f["resolved"]
        result = []
        for o in f["observations"]:
            if not (
                o["status"] == "not_documented"
                if unknown
                else r is not None
                and (o["status"], o["value"]) == (r["status"], r["value"])
            ):
                continue
            v = o["source"]["value"]
            excerpt = str(v).strip() if v is not None else None
            e = {
                "origin": "record",
                "source_ref_id": refs[source_key(o["source_ref"])],
                "column": o["source"]["header"],
                "excerpt": excerpt or None,
            }
            if e not in result:
                result.append(e)
        if not result:
            raise ValueError(f"Field {q} lacks supporting source evidence")
        return result

    def value(q):
        return fields[q]["resolved"]["value"]

    def record(q, key, text):
        return {"id": key, "text": text, "evidence": ev(q)}

    # Age must be resolved as a complete original pair by reconciliation.
    for q in ("1", "2"):
        if case["age_pair"] is not None:
            mark(q, "mapped", "complete_original_age_pair")
        elif fields[q]["status"] == "missing":
            mark(q, "missing", "no_recorded_value")
        else:
            defer(q, "age_pair_unresolved")
    if case["age_pair"] is not None:
        a = case["age_pair"]
        if (
            fields["1"]["resolved"] is None
            or fields["2"]["resolved"] is None
            or a != {"value": value("2"), "unit": value("1")}
        ):
            raise ValueError("Age pair inconsistent with reconciled fields")
        evidence = ev("1") + ev("2")
        draft["patient"]["age"] = {
            "value": a["value"],
            "unit": a["unit"],
            "precision": "as_recorded",
            "evidence": list(
                {json.dumps(e, sort_keys=True): e for e in evidence}.values()
            ),
        }
    for q in map(str, range(3, 46)):
        f = fields[q]
        status = f["status"]
        r = f["resolved"]
        if status in BLOCKED:
            defer(q, "unresolved_source_conflict")
            continue
        if status == "missing":
            mark(q, "missing", "no_recorded_value")
            continue
        if (
            q == "12"
            and fields["11"]["resolved"] is not None
            and fields["11"]["resolved"]["value"] in ("no", "no_known_allergies")
            and status != "not_documented"
        ):
            defer(q, "negative_allergy_status_with_details")
            continue
        if q in REVIEW:
            defer(q, "review_sidecar_no_direct_schema_field")
            continue
        if status == "not_documented":
            if q in ("11", "15"):
                draft["clinical_history"].append(
                    {
                        "id": "allergy_status" if q == "11" else "vaccination_status",
                        "category": "allergy" if q == "11" else "vaccination",
                        "status": "not_documented",
                        "evidence": ev(q, unknown=True),
                    }
                )
            elif q in EXAMS:
                ident, system, label, unit = EXAMS[q]
                draft["physical_examination"].append(
                    {
                        "id": ident,
                        "system": system,
                        "label": label,
                        "type": "measurement" if unit else "finding",
                        "status": "not_documented",
                        "evidence": ev(q, unknown=True),
                    }
                )
            elif q in GROUPS:
                draft["investigations"][GROUPS[q]] = {
                    "status": "not_documented",
                    "items": [],
                    "evidence": ev(q, unknown=True),
                }
            # Keep explicit unknowns for nullable scalar and text fields in the local review file.
            else:
                defer(q, "explicit_unknown_preserved")
                continue
            mark(q, "mapped", "explicit_unknown_not_negative")
            continue
        if q in GROUPS and r is not None and r["status"] == "not_performed":
            draft["investigations"][GROUPS[q]] = {
                "status": "not_performed",
                "items": [],
                "evidence": ev(q),
            }
            mark(q, "mapped", "explicit_not_performed")
            continue
        if q not in DETERMINISTIC:
            if status == "multiple_text_fragments" or (
                r is not None and r["status"] == "recorded_text"
            ):
                pending(q)
            else:
                defer(q, "unexpected_extraction_input")
            continue
        if r is None:
            defer(q, "unresolved_deterministic_value")
            continue
        v = value(q)
        if q in ("3", "4", "5", "44"):
            target, key = {
                "3": ("patient", "sex"),
                "4": ("meta", "setting"),
                "5": ("meta", "specialty"),
                "44": ("meta", "difficulty"),
            }[q]
            draft[target][key] = v
            draft[target]["field_evidence"][key] = ev(q)
        elif q in ("11", "15"):
            if (
                q == "11"
                and v in ("no", "no_known_allergies")
                and fields["12"]["status"] not in ("missing", "not_documented")
            ):
                defer(q, "negative_allergy_status_with_details")
                continue
            label = {
                "yes": "Allergy reported; details not inferred",
                "no": "No drug allergies reported",
                "no_known_allergies": "No known drug allergies",
                "up_to_date": "Vaccination up to date",
                "incomplete": "Vaccination incomplete",
            }[v]
            draft["clinical_history"].append(
                {
                    "id": "allergy_status" if q == "11" else "vaccination_status",
                    "category": "allergy" if q == "11" else "vaccination",
                    "text": label,
                    "status": "absent" if q == "11" and v != "yes" else "present",
                    "evidence": ev(q),
                }
            )
        elif q in EXAMS:
            ident, system, label, unit = EXAMS[q]
            if q in ("23", "24") and v <= 0:
                defer(q, "nonpositive_display_measurement")
                continue
            item = {
                "id": ident,
                "system": system,
                "label": label,
                "type": "measurement" if unit else "finding",
                "status": "documented",
                "abnormal": None,
                "evidence": ev(q),
            }
            if unit:
                if q == "21":
                    v = f"{v['systolic']:g}/{v['diastolic']:g}"
                item.update(value=v, unit=unit)
            else:
                item["finding"] = v
            draft["physical_examination"].append(item)
            if q in ("23", "24"):
                key = "weight" if q == "23" else "height"
                draft["patient"][key + ("_kg" if q == "23" else "_cm")] = v
                draft["patient"][key + "_fact_id"] = ident
        elif q == "39":
            draft["ground_truth"]["final_diagnosis"] = {
                "id": "recorded_final_diagnosis",
                "label": v,
                "certainty": "not_documented",
                "evidence": ev(q),
            }
        elif q == "43":
            draft["ground_truth"]["outcome_in_record"] = record(
                q, "recorded_outcome", v
            )
        mark(q, "mapped", "deterministic_from_record")
    model = CaseBlueprintV40.model_validate(draft)
    return {
        "case_id": case["case_id"],
        "blueprint": model.model_dump(mode="json"),
        "publication_preflight": publication_preflight(model),
        "field_ledger": list(ledger.values()),
        "extraction_queue": queue,
        "review_fields": review,
        "source_locator_manifest": case["source_refs"],
        "unmapped_cells": case["unmapped_cells"],
        "reconciliation_flags": case["flags"],
    }


def audit(bundle):
    return {
        "stage": "deterministic_mapping",
        "case_count": len(bundle),
        "cases": [
            {
                "case_id": d["case_id"],
                "structural_validation": "pass",
                "status_counts": dict(Counter(f["status"] for f in d["field_ledger"])),
                "exam_count": len(d["blueprint"]["physical_examination"]),
                "history_count": len(d["blueprint"]["clinical_history"]),
                "field_ledger": d["field_ledger"],
                "publication_preflight": d["publication_preflight"],
            }
            for d in bundle
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--input", type=Path, default=Path("data/processed/reconciled_cases.json")
    )
    p.add_argument(
        "--output", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--report", type=Path, default=Path("reports/deterministic_mapping_audit.json")
    )
    p.add_argument(
        "--synthetic",
        action="store_true",
        help="Mark all input sources as synthetic fixtures.",
    )
    a = p.parse_args()
    if (
        a.output.resolve() == a.report.resolve()
        or a.output.exists()
        or a.report.exists()
    ):
        p.error("Output/report already exists or overlaps; choose new paths.")
    raw = a.input.read_bytes()
    data = json.loads(raw)
    if data.get("stage") != "source_reconciliation":
        p.error("Expected Step 04 reconciliation output.")
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    bundle = [
        build(c, template, source_kind="synthetic_fixture" if a.synthetic else "excel")
        for c in data["cases"]
    ]
    report = audit(bundle)
    for path, payload in [
        (
            a.output,
            {
                "stage": "deterministic_mapping",
                "contains_clinical_data": True,
                "input_sha256": hashlib.sha256(raw).hexdigest(),
                "cases": bundle,
            },
        ),
        (a.report, report),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, allow_nan=False)
            fh.write("\n")
    for c in report["cases"]:
        print(
            f"{c['case_id']}: schema=PASS, statuses={c['status_counts']}, exam={c['exam_count']}, history={c['history_count']}"
        )
    print(f"Cases: {len(bundle)} (draft only)")
    print(f"Local clinical output: {a.output}")
    print(f"Audit (no clinical values): {a.report}")


if __name__ == "__main__":
    main()
