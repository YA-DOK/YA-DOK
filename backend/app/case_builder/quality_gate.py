"""Offline readiness report for partial v4 drafts. Never authorizes publication."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from .deterministic_mapping import CaseBlueprintV40, publication_preflight
from .extraction import strict_json, write_new
from .sandbox_enrichment import build as regenerate


def assess(assembly, proposals, assembly_sha256):
    # Validate binding and regenerate the complete deterministic proposal to detect drift.
    if regenerate(assembly, assembly_sha256) != proposals:
        raise ValueError("Proposal or assembly binding mismatch")
    rows = []
    for row, proposal in zip(assembly["cases"], proposals["cases"]):
        b = CaseBlueprintV40.model_validate(row["blueprint"])
        preflight = publication_preflight(b)
        if row["publication_preflight"] != preflight:
            raise ValueError("Stale publication preflight")
        ledger = row["field_ledger"]
        if (
            len(ledger) != 45
            or any(type(f["question"]) is not int for f in ledger)
            or {f["question"] for f in ledger} != set(range(1, 46))
        ):
            raise ValueError("Incomplete field ledger")
        allowed = {
            "mapped",
            "assembled",
            "partially_assembled",
            "missing",
            "review",
            "pending_extraction",
        }
        if any(f["status"] not in allowed for f in ledger):
            raise ValueError("Unknown ledger status")
        mapped = row["mapped_candidates"]
        side = row["unassembled_candidates"]
        # Every staged candidate has exactly one disposition; IDs are assigned sequentially upstream.
        ids = [x["candidate_id"] for x in mapped + side]
        if len(ids) != len(set(ids)) or set(ids) != {
            f"c{i:03d}" for i in range(1, len(ids) + 1)
        }:
            raise ValueError("Incomplete candidate disposition")
        facts = {h.id for h in b.clinical_history} | {
            e.id for e in b.physical_examination
        }
        facts |= {
            i.id
            for g in (
                b.investigations.laboratory,
                b.investigations.imaging,
                b.investigations.other,
            )
            for i in g.items
        }
        for name in (
            "recorded_differentials",
            "actual_management",
            "recommended_management_in_record",
        ):
            facts |= {x.id for x in getattr(b.ground_truth, name)}
        if any(
            x["fact_id"] != "extracted_" + x["candidate_id"]
            or x["fact_id"] not in facts
            for x in mapped
        ):
            raise ValueError("Invalid mapped fact reference")
        if any("extracted_" + x["candidate_id"] in facts for x in side):
            raise ValueError("Excluded candidate leaked into mapped facts")
        statuses = dict(Counter(f["status"] for f in ledger))
        blockers = [
            "upstream_case_quarantine",
            "clinical_approval_missing",
            "educational_content_deferred",
        ]
        if not b.meta.anonymized:
            blockers.append("privacy_attestation_missing")
        if side:
            blockers.append("unassembled_candidates")
        if (
            row["review_fields"]
            or statuses.get("review")
            or statuses.get("partially_assembled")
        ):
            blockers.append("unresolved_fields")
        if row["unmapped_cells"]:
            blockers.append("unmapped_source_cells")
        if row["reconciliation_flags"]:
            blockers.append("source_reconciliation_flags")
        if statuses.get("pending_extraction"):
            blockers.append("pending_extraction")
        if statuses.get("missing"):
            blockers.append("missing_fields")
        if not proposal["persona_proposal"]["respondent_role"]:
            blockers.append("respondent_role_unresolved")
        if preflight:
            blockers.append("schema_publication_preflight_issues")
        # Do not copy source values, excerpts, persona text, or raw preflight messages.
        rows.append(
            {
                "case_id": b.case_id,
                "status": "blocked_for_publication",
                "schema": "PASS",
                "field_statuses": statuses,
                "mapped_candidates": len(mapped),
                "unassembled_candidates": len(side),
                "preflight_issue_count": len(preflight),
                "blockers": blockers,
                "clinical_approval": False,
                "sandbox_proposals_only": True,
                "publication_allowed": False,
                "student_scoring_allowed": False,
            }
        )
    return {
        "stage": "quality_gate",
        "policy": "quarantined_drafts_v1",
        "assembly_sha256": assembly_sha256,
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
        "cases": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--enrichment", type=Path, required=True)
    a = p.parse_args()
    try:
        raw = a.input.read_bytes()
        proposal_raw = a.enrichment.read_bytes()
        result = assess(
            strict_json(raw), strict_json(proposal_raw), hashlib.sha256(raw).hexdigest()
        )
        result["enrichment_sha256"] = hashlib.sha256(proposal_raw).hexdigest()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        p.error("Quality gate blocked: " + type(e).__name__)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = Path("reports") / f"quality_gate_{stamp}.json"
    write_new(path, result)
    for row in result["cases"]:
        print(
            f"{row['case_id']}: {row['status']}, schema={row['schema']}, mapped={row['mapped_candidates']}, unassembled={row['unassembled_candidates']}"
        )
        for code in row["blockers"]:
            print("  " + code)
    print("Audit:", path)
    print(
        "No API calls; no blueprint modified; no publication or student scoring allowed."
    )


if __name__ == "__main__":
    main()
