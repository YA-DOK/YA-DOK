"""One-command local preparation or checkpoint-to-quality-gate orchestration.

No network, no model calls, no approval. The existing live extraction and
partial verification CLIs remain explicit external-processing boundaries.
"""

from __future__ import annotations

import argparse
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from . import (
    clinical_assembly,
    extraction,
    extraction_execution,
    ingestion,
    preprocessing,
    quality_gate,
    reconciliation,
    sandbox_enrichment,
    semantic_verification,
)
from . import deterministic_mapping as dm


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return extraction.strict_json(path.read_bytes())


def write(path, payload):
    extraction.write_new(path, payload)
    return path


def prepare_local(input_dir, mapping, links, confirm_links, local, reports):
    if bool(links) != confirm_links:
        raise ValueError("Explicit link confirmation required")
    config = read(mapping)
    fields = config["fields"]
    if len(fields) != 45 or {f["question"] for f in fields} != set(range(1, 46)):
        raise ValueError("Invalid mapping")
    paths = sorted(p for p in input_dir.glob("*.xlsx") if not p.name.startswith("~$"))
    if not paths:
        raise ValueError("No Excel inputs")
    sheets = [ingestion.read_source(p) for p in paths]
    write(
        reports / "ingestion_audit.json",
        {
            "stage": "ingestion_only",
            "mapping_version": config["version"],
            "sources": [ingestion.audit(s, fields) for s in sheets],
        },
    )
    normalized = [preprocessing.normalize_sheet(s, fields) for s in sheets]
    write(
        local / "normalized_sources.json",
        {
            "stage": "source_local_normalization",
            "contains_clinical_data": True,
            "sources": normalized,
        },
    )
    write(
        reports / "preprocessing_audit.json",
        {
            "stage": "source_local_normalization",
            "sources": [preprocessing.summarize(s) for s in normalized],
        },
    )
    manifest = read(links) if links else {"version": 1, "links": []}
    if manifest.get("version") != 1:
        raise ValueError("Invalid link manifest")
    cases = reconciliation.reconcile(normalized, manifest["links"])
    if not cases:
        raise ValueError("No cases")
    reconciled = write(
        local / "reconciled_cases.json",
        {
            "stage": "source_reconciliation",
            "contains_clinical_data": True,
            "cases": cases,
        },
    )
    write(reports / "reconciliation_audit.json", reconciliation.audit(cases))
    template = read(dm.TEMPLATE)
    drafts = [dm.build(c, template) for c in cases]
    draft_path = write(
        local / "deterministic_drafts.json",
        {
            "stage": "deterministic_mapping",
            "contains_clinical_data": True,
            "input_sha256": sha(reconciled.read_bytes()),
            "cases": drafts,
        },
    )
    write(reports / "deterministic_mapping_audit.json", dm.audit(drafts))
    requests = [extraction.prepare(c) for c in drafts]
    req_path = write(
        local / "extraction_requests.json",
        {
            "stage": "extraction_preparation",
            "contains_clinical_data": True,
            "input_sha256": sha(draft_path.read_bytes()),
            "cases": requests,
        },
    )
    write(reports / "extraction_preparation_audit.json", extraction.audit(requests))
    # Verify regenerated requests through the existing extractor boundary.
    extraction_execution.verified_requests(draft_path, req_path)
    return {
        "status": "extraction_ready",
        "case_count": len(cases),
        "fragment_count": sum(len(c["fragments"]) for c in requests),
        "planned_extraction_calls": sum(
            len(list(extraction_execution.batches(c))) for c in requests
        ),
    }


def finish_local(candidates, verification, draft, requests, local, reports):
    raw = candidates.read_bytes()
    draft_raw = draft.read_bytes()
    req_raw = requests.read_bytes()
    report_raw = verification.read_bytes()
    mode, pairs = semantic_verification.load_candidates(candidates, draft, requests)
    if mode != "authorized_live" or any(
        p.read_bytes() != b
        for p, b in [(candidates, raw), (draft, draft_raw), (requests, req_raw)]
    ):
        raise ValueError("Unstable input or unsupported mode")
    decisions = clinical_assembly.bound_decisions(
        pairs, extraction.strict_json(report_raw), sha(raw)
    )
    drafts = {d["case_id"]: d for d in extraction.strict_json(draft_raw)["cases"]}
    rows = [
        clinical_assembly.assemble(drafts[c["case_id"]], s, r)
        for (c, s), r in zip(pairs, decisions)
    ]
    assembly = {
        "stage": "clinical_assembly",
        "contains_clinical_data": True,
        "clinical_approval": False,
        "publication_allowed": False,
        "candidate_file_sha256": sha(raw),
        "verification_file_sha256": sha(report_raw),
        "draft_file_sha256": sha(draft_raw),
        "cases": rows,
    }
    a = write(local / "clinical_blueprints.json", assembly)
    a_hash = sha(a.read_bytes())
    proposals = sandbox_enrichment.build(assembly, a_hash)
    write(local / "sandbox_enrichment.json", proposals)
    gate = quality_gate.assess(assembly, proposals, a_hash)
    write(reports / "quality_gate.json", gate)
    return {
        "status": "blocked_for_publication",
        "case_count": len(rows),
        "cases": [
            {
                "case_id": r["case_id"],
                "mapped": r["mapped_candidates"],
                "unassembled": r["unassembled_candidates"],
                "blocker_count": len(r["blockers"]),
            }
            for r in gate["cases"]
        ],
        "input_sha256": {
            "candidates": sha(raw),
            "verification": sha(report_raw),
            "draft": sha(draft_raw),
            "requests": sha(req_raw),
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-dir", type=Path, default=Path("data/raw"))
    p.add_argument(
        "--mapping",
        type=Path,
        default=Path(__file__).resolve().parent / "assets/form_mapping_v4_draft.json",
    )
    p.add_argument("--links", type=Path)
    p.add_argument("--confirm-links", action="store_true")
    p.add_argument("--candidates", type=Path)
    p.add_argument("--verification", type=Path)
    p.add_argument(
        "--draft", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--requests", type=Path, default=Path("data/processed/extraction_requests.json")
    )
    a = p.parse_args()
    if (
        bool(a.candidates) != bool(a.verification)
        or (a.candidates and (a.links or a.confirm_links))
        or bool(a.links) != a.confirm_links
    ):
        p.error(
            "Use both checkpoint files, or prepare raw sources with explicitly confirmed links."
        )
    run = "pipeline_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    local = Path("data/processed") / run
    reports = Path("reports") / run
    local.mkdir(parents=True, exist_ok=False)
    reports.mkdir(parents=True, exist_ok=False)
    base = {
        "stage": "pipeline",
        "mode": "checkpoint" if a.candidates else "prepare",
        "api_calls": 0,
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
    }
    try:
        result = (
            finish_local(
                a.candidates, a.verification, a.draft, a.requests, local, reports
            )
            if a.candidates
            else prepare_local(
                a.input_dir, a.mapping, a.links, a.confirm_links, local, reports
            )
        )
    except (ValueError, KeyError, TypeError, OSError) as e:
        write(
            reports / "pipeline_manifest.json",
            dict(base, status="failed_closed", error_type=type(e).__name__),
        )
        p.error("Pipeline blocked: " + type(e).__name__ + "; see " + str(reports))
    write(reports / "pipeline_manifest.json", dict(base, **result))
    print("Pipeline status:", result["status"])
    print("Cases:", result["case_count"])
    if a.candidates:
        for r in result["cases"]:
            print(
                f"{r['case_id']}: mapped={r['mapped']}, unassembled={r['unassembled']}, blockers={r['blocker_count']}"
            )
    else:
        print(
            "Fragments:",
            result["fragment_count"],
            "Planned extraction calls:",
            result["planned_extraction_calls"],
        )
    print("Local outputs:", local)
    print("Reports:", reports)
    print("No API calls; no publication or student scoring allowed.")


if __name__ == "__main__":
    main()
