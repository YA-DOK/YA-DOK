"""Offline assembly of quarantined, semantically supported v4 drafts. No publication."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from .deterministic_mapping import CaseBlueprintV40, publication_preflight, source_key
from .extraction import strict_json, write_new
from .partial_verification import prepare
from .semantic_verification import VERIFIER_MODEL, digest, load_candidates

HISTORY = {
    6: "chief_complaint",
    7: "negative_symptom",
    8: "hpi",
    9: "past_medical",
    10: "medication",
    12: "allergy",
    13: "nutrition",
    14: "birth_neonatal",
    16: "family",
}
EXAM = {
    26: "respiratory",
    27: "cardiovascular",
    28: "abdominal",
    29: "neurological",
    30: "ent",
    31: "skin",
    32: "general",
    33: "musculoskeletal",
    34: "other",
}
GROUP = {36: "laboratory", 37: "imaging", 38: "other"}
RECORD = {
    35: "recorded_differentials",
    40: "actual_management",
    41: "recommended_management_in_record",
}


def bound_decisions(pairs, report, file_hash):
    expected = {
        "stage": "partial_verification",
        "mode": "authorized_live",
        "live": True,
        "clinical_approval": False,
        "case_quarantine_released": False,
        "verifier_model": VERIFIER_MODEL,
        "halted_on_auth_or_billing": False,
        "candidate_file_sha256": file_hash,
        "request_set_sha256": digest([c for c, _ in pairs]),
    }
    if any(report.get(k) != v for k, v in expected.items()):
        raise ValueError("Unbound or incomplete verification report")
    plans = [prepare(c, s) for c, s in pairs]
    total = sum(len(p) for _, p in plans)
    attempts = report["attempts"]
    resumed = report["resumed_calls"]
    actual = report["actual_calls"]
    if (
        type(resumed) is not int
        or type(actual) is not int
        or resumed < 0
        or actual < 0
        or (actual == 0 and total != 0)
        or resumed + actual != total
        or report["planned_calls"] != total
        or report["remaining_calls"] != actual
        or len(attempts) != total
    ):
        raise ValueError("Incomplete attempts")
    for i, a in enumerate(attempts, 1):
        if (
            a.get("call") != i
            or a.get("model") != VERIFIER_MODEL
            or "error_type" in a
            or "http_status" in a
            or a.get("finish_reason", "stop") != "stop"
        ):
            raise ValueError("Failed attempt")
    rows = report["cases"]
    if len(rows) != len(pairs):
        raise ValueError("Case count mismatch")
    for (case, staged), (plan, parts), row in zip(pairs, plans, rows):
        if plan["flags"]:
            raise ValueError("Invalid upstream plan")
        ids = {i["id"] for p in parts for i in p}
        v = row["verdicts"]
        if (
            type(v) is not dict
            or set(v) != ids
            or any(
                x not in ("supported", "contradicted", "uncertain") for x in v.values()
            )
        ):
            raise ValueError("Incomplete verdicts")
        ex = deepcopy(plan["excluded_fragments"])
        cs = staged["candidates"]
        for i, c in enumerate(cs, 1):
            verdict = v.get(f"c{i:03d}")
            if verdict is not None and verdict != "supported":
                ex.setdefault(c["fragment_id"], []).append("semantic_" + verdict)
        ex = {k: sorted(set(x)) for k, x in ex.items()}
        supported = [
            f"c{i:03d}"
            for i, c in enumerate(cs, 1)
            if v.get(f"c{i:03d}") == "supported" and c["fragment_id"] not in ex
        ]
        checks = {
            **plan,
            "planned_calls": len(parts),
            "verdicts": v,
            "excluded_fragments": ex,
            "supported_ids": supported,
            "excluded_count": len(cs) - len(supported),
            "status": "partial_supported_draft" if supported else "quarantined",
        }
        if row != checks:
            raise ValueError("Verification case mismatch")
    return rows


def assemble(draft, staged, decision):
    b = deepcopy(draft["blueprint"])
    CaseBlueprintV40.model_validate(b)
    if (
        b["case_id"] != staged["case_id"]
        or draft["case_id"] != staged["case_id"]
        or b["meta"]["review_status"] != "draft"
        or b["meta"]["reviewed_by"] is not None
    ):
        raise ValueError("Not an unapproved matching draft")
    refs = {
        source_key(r): f"source_{i}"
        for i, r in enumerate(draft["source_locator_manifest"], 1)
    }
    source_by_id = {r["id"]: r for r in b["meta"]["source_refs"]}
    for key, sid in refs.items():
        sr = source_by_id[sid]
        if (sr["import_id"], sr["row"]) != (key[0], key[2]):
            raise ValueError("Source mismatch")

    def evidence(c):
        ev = []
        for loc in c["locators"]:
            e = {
                "origin": "record",
                "source_ref_id": refs[source_key(loc["source_ref"])],
                "column": loc["column"],
                "excerpt": c["quote"].strip(),
            }
            if e not in ev:
                ev.append(e)
        if not ev:
            raise ValueError("Missing source evidence")
        return ev

    supported = set(decision["supported_ids"])
    cs = staged["candidates"]
    side = []
    mapped = []
    disposition = {}
    # Do not merge duplicate or conflicting investigation labels across fragments.
    labels = Counter(
        (c["question"], c["label"].strip().casefold())
        for i, c in enumerate(cs, 1)
        if f"c{i:03d}" in supported
        and c["route"] == "investigation"
        and c["status"] == "available"
        and c["label"]
        and c["value"]
    )
    for i, c in enumerate(cs, 1):
        cid = f"c{i:03d}"
        ident = "extracted_" + cid
        q = c["question"]
        status = c["status"]
        reason = None
        if cid not in supported:
            reason = "excluded_by_verification"
        else:
            ev = evidence(c)
            text = c["quote"].strip()
            if q in HISTORY:
                b["clinical_history"].append(
                    {
                        "id": ident,
                        "category": HISTORY[q],
                        "text": None if status == "not_documented" else text,
                        "status": status,
                        "evidence": ev,
                    }
                )
            elif q in EXAM:
                b["physical_examination"].append(
                    {
                        "id": ident,
                        "system": EXAM[q],
                        "label": EXAM[q] + " examination",
                        "type": "finding",
                        "status": status,
                        "finding": None if status == "not_documented" else text,
                        "abnormal": None,
                        "evidence": ev,
                    }
                )
            elif q in RECORD and status == "recorded":
                b["ground_truth"][RECORD[q]].append(
                    {"id": ident, "text": text, "evidence": ev}
                )
            elif q in GROUP and status == "available" and c["label"] and c["value"]:
                group = b["investigations"][GROUP[q]]
                if labels[(q, c["label"].strip().casefold())] > 1:
                    reason = "duplicate_or_conflicting_test_label"
                elif group["status"] not in ("not_documented", "performed"):
                    reason = "investigation_group_conflict"
                else:
                    group["status"] = "performed"
                    group["evidence"].extend(
                        e for e in ev if e not in group["evidence"]
                    )
                    group["items"].append(
                        {
                            "id": ident,
                            "label": c["label"],
                            "status": "performed",
                            "result_status": "available",
                            "evidence": ev,
                            "results": [
                                {
                                    "id": ident + "_result",
                                    "label": c["label"],
                                    "status": "available",
                                    "value": c["value"],
                                    "unit": c["unit"],
                                    "evidence": ev,
                                }
                            ],
                        }
                    )
            else:
                reason = "supported_but_not_safely_representable"
        if reason:
            side.append(
                {"candidate_id": cid, "reason": reason, "candidate": deepcopy(c)}
            )
            disposition[cid] = "sidecar"
        else:
            mapped.append({"candidate_id": cid, "fact_id": ident, "question": q})
            disposition[cid] = "mapped"
    model = CaseBlueprintV40.model_validate(b)
    ledger = deepcopy(draft["field_ledger"])
    by_q = {}
    for i, c in enumerate(cs, 1):
        by_q.setdefault(c["question"], []).append(disposition[f"c{i:03d}"])
    for r in ledger:
        if r["question"] in by_q:
            if r["status"] != "pending_extraction":
                raise ValueError("Unexpected assembly field")
            vals = by_q[r["question"]]
            n = vals.count("mapped")
            r.update(
                status="assembled"
                if n == len(vals)
                else "partially_assembled"
                if n
                else "review",
                reason="assembly_candidate_disposition",
                mapped_candidates=n,
                total_candidates=len(vals),
            )
    return {
        "case_id": draft["case_id"],
        "status": "quarantined_partial_blueprint",
        "clinical_approval": False,
        "publication_allowed": False,
        "blueprint": model.model_dump(mode="json"),
        "publication_preflight": publication_preflight(model),
        "field_ledger": ledger,
        "mapped_candidates": mapped,
        "unassembled_candidates": side,
        "review_fields": deepcopy(draft["review_fields"]),
        "unmapped_cells": deepcopy(draft["unmapped_cells"]),
        "source_locator_manifest": deepcopy(draft["source_locator_manifest"]),
        "reconciliation_flags": deepcopy(draft["reconciliation_flags"]),
        "verification_excluded_fragments": deepcopy(decision["excluded_fragments"]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--verification", type=Path, required=True)
    p.add_argument(
        "--draft", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--requests", type=Path, default=Path("data/processed/extraction_requests.json")
    )
    a = p.parse_args()
    try:
        before = hashlib.sha256(a.input.read_bytes()).hexdigest()
        draft_raw = a.draft.read_bytes()
        report_raw = a.verification.read_bytes()
        mode, pairs = load_candidates(a.input, a.draft, a.requests)
        if (
            mode != "authorized_live"
            or before != hashlib.sha256(a.input.read_bytes()).hexdigest()
            or draft_raw != a.draft.read_bytes()
        ):
            raise ValueError("Unstable input or mode")
        decisions = bound_decisions(pairs, strict_json(report_raw), before)
        drafts = {d["case_id"]: d for d in strict_json(draft_raw)["cases"]}
        rows = [
            assemble(drafts[c["case_id"]], s, r) for (c, s), r in zip(pairs, decisions)
        ]
    except (ValueError, KeyError, TypeError, OSError) as e:
        p.error("Assembly blocked: " + type(e).__name__)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path("data/processed") / f"clinical_blueprints_{stamp}.json"
    audit = Path("reports") / f"clinical_assembly_{stamp}.json"
    binding = {
        "candidate_file_sha256": before,
        "verification_file_sha256": hashlib.sha256(report_raw).hexdigest(),
        "draft_file_sha256": hashlib.sha256(draft_raw).hexdigest(),
    }
    write_new(
        out,
        dict(
            stage="clinical_assembly",
            contains_clinical_data=True,
            clinical_approval=False,
            publication_allowed=False,
            **binding,
            cases=rows,
        ),
    )
    safe = []
    for r, d in zip(rows, decisions):
        x = {
            "case_id": r["case_id"],
            "status": r["status"],
            "schema": "PASS",
            "supported": len(d["supported_ids"]),
            "mapped": len(r["mapped_candidates"]),
            "sidecar": len(r["unassembled_candidates"]),
            "field_statuses": dict(Counter(f["status"] for f in r["field_ledger"])),
        }
        safe.append(x)
        print(
            f"{x['case_id']}: schema=PASS, supported={x['supported']}, mapped={x['mapped']}, sidecar={x['sidecar']}, status={x['status']}"
        )
    write_new(
        audit,
        dict(
            stage="clinical_assembly",
            clinical_approval=False,
            publication_allowed=False,
            **binding,
            cases=safe,
        ),
    )
    print("Local clinical output:", out)
    print("Audit:", audit)
    print("No API calls; quarantine retained; no clinical facts approved.")


if __name__ == "__main__":
    main()
