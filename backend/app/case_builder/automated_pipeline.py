"""One-command, draft-only pipeline. Network disabled unless explicitly authorized.
All cases stay quarantined; no publication, clinical approval or student scoring.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from . import extraction_execution as ee
from . import partial_verification as pv
from . import pipeline as local_pipeline
from . import semantic_verification as sv
from .extraction_benchmark import BASELINE, request_json


def envelope(case, staged):
    return {
        "stage": "extraction_execution",
        "mode": "authorized_live",
        "contains_clinical_data": True,
        "clinical_approval": False,
        "model": BASELINE,
        "request_set_sha256": sv.digest([case]),
        "cases": [staged],
    }


def verify_and_finish(
    candidates, draft, requests, local, reports, *, send, key, cap, prior=None
):
    """Bind existing candidates; save the verifier checkpoint before assembly."""
    raw = candidates.read_bytes()
    mode, pairs = sv.load_candidates(candidates, draft, requests)
    if mode != "authorized_live" or len(pairs) != 1 or raw != candidates.read_bytes():
        raise ValueError("Expected a stable single-case checkpoint")
    digest = local_pipeline.sha(raw)
    case, staged = pairs[0]
    row = {
        "case_id": case["case_id"],
        "extraction_status": staged["status"],
        "verification_calls": 0,
        "resumed_calls": 0,
        "status": "verification_blocked",
        "publication_allowed": False,
    }
    plan = pv.execute(pairs, mode, prior=prior, candidate_file_sha256=digest)
    row["planned_verification_calls"] = plan["remaining_calls"]
    row["resumed_calls"] = plan["resumed_calls"]
    if plan["cases"][0]["flags"]:
        local_pipeline.write(reports / "verification_plan.json", plan)
        row["flags"] = plan["cases"][0]["flags"]
        return row
    if plan["remaining_calls"] > cap:
        local_pipeline.write(reports / "verification_plan.json", plan)
        return row | {"status": "verification_budget_blocked"}
    # max_calls must be positive even for a zero-call case.
    report = pv.execute(
        pairs,
        mode,
        live=True,
        confirm=True,
        max_calls=max(cap, 1),
        send=send,
        key=key,
        prior=prior,
        candidate_file_sha256=digest,
    )
    report.update(candidate_file_sha256=digest, request_set_sha256=sv.digest([case]))
    if prior is not None:
        report["resumed_from_digest"] = sv.digest(prior)
    v = local_pipeline.write(reports / "partial_verification.json", report)
    row.update(
        verification_calls=report["actual_calls"],
        resumed_calls=report["resumed_calls"],
        flags=report["cases"][0]["flags"],
        halted_on_auth_or_billing=report["halted_on_auth_or_billing"],
    )
    if row["flags"] or report["halted_on_auth_or_billing"]:
        return row
    try:
        outcome = local_pipeline.finish_local(
            candidates, v, draft, requests, local, reports
        )
    except (ValueError, KeyError, TypeError, OSError) as e:
        return row | {"status": "assembly_blocked", "error_type": type(e).__name__}
    return row | dict(
        status=outcome["status"],
        **{
            k: outcome["cases"][0][k]
            for k in ("mapped", "unassembled", "blocker_count")
        },
    )


def fresh(
    draft,
    requests,
    local,
    reports,
    *,
    live=False,
    confirm=False,
    send=None,
    key=None,
    extraction_cap=10,
    verification_cap=10,
):
    if live != confirm or min(extraction_cap, verification_cap) < 0:
        raise ValueError("Invalid authorization or call budget")
    cases = ee.verified_requests(draft, requests)
    if not cases:
        raise ValueError("No prepared cases")
    # Preflight every extraction request before spending any tokens.
    plans = [len(list(ee.batches(c))) for c in cases]
    summary = {
        "case_count": len(cases),
        "planned_extraction_calls": sum(plans),
        "extraction_calls": 0,
        "verification_calls": 0,
        "status": "extraction_ready",
        "cases": [],
    }
    if not live:
        return summary
    if sum(plans) > extraction_cap:
        return summary | {"status": "extraction_budget_blocked"}
    if not callable(send) or not isinstance(key, str) or not key.strip():
        raise ValueError("Missing credentials")
    d = local_pipeline.read(draft)
    by_id = {r["case_id"]: r for r in d["cases"]}
    halted = False
    for index, case in enumerate(cases, 1):
        case_dir = local / f"case_{index:04d}"
        audit_dir = reports / f"case_{index:04d}"
        if halted:
            summary["cases"].append(
                {
                    "case_id": case["case_id"],
                    "status": "provider_auth_or_billing_stop",
                    "publication_allowed": False,
                }
            )
            continue
        # Separate bound files make each case independently resumable.
        dp = local_pipeline.write(
            case_dir / "deterministic_drafts.json",
            {
                "stage": "deterministic_mapping",
                "contains_clinical_data": True,
                "cases": [by_id[case["case_id"]]],
            },
        )
        rp = local_pipeline.write(
            case_dir / "extraction_requests.json",
            {
                "stage": "extraction_preparation",
                "contains_clinical_data": True,
                "input_sha256": local_pipeline.sha(dp.read_bytes()),
                "cases": [case],
            },
        )
        ee.verified_requests(dp, rp)
        staged = ee.run_case(case, send, key)
        summary["extraction_calls"] += len(staged["attempts"])
        cp = local_pipeline.write(
            case_dir / "extraction_candidates.json", envelope(case, staged)
        )
        local_pipeline.write(
            audit_dir / "extraction_audit.json", ee.audit([staged], "authorized_live")
        )
        halted = any(
            x.get("http_status") in (401, 402, 403) for x in staged["attempts"]
        )
        if (
            halted
            or staged["status"] == "quarantined"
            and staged.get("reason") != "unclassified_source_span"
        ):
            row = {
                "case_id": case["case_id"],
                "status": "extraction_blocked",
                "extraction_status": staged["status"],
                "reason": staged.get("reason"),
                "publication_allowed": False,
            }
        else:
            row = verify_and_finish(
                cp,
                dp,
                rp,
                case_dir,
                audit_dir,
                send=send,
                key=key,
                cap=verification_cap - summary["verification_calls"],
            )
            summary["verification_calls"] += row["verification_calls"]
            halted = bool(row.get("halted_on_auth_or_billing"))
        row["artifact_directory"] = case_dir.name
        summary["cases"].append(row)
        # Save per-case summary immediately, even if the next case fails.
        local_pipeline.write(audit_dir / "case_manifest.json", row)
    summary["status"] = (
        "blocked_for_publication"
        if all(r["status"] == "blocked_for_publication" for r in summary["cases"])
        else "completed_with_blocked_cases"
    )
    return summary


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
    p.add_argument(
        "--prepared",
        type=Path,
        help="Existing local preparation directory; do not re-read Excel",
    )
    p.add_argument("--candidates", type=Path)
    p.add_argument("--verification", type=Path)
    p.add_argument("--resume-verification", type=Path)
    p.add_argument(
        "--draft", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--requests", type=Path, default=Path("data/processed/extraction_requests.json")
    )
    p.add_argument("--live", action="store_true")
    p.add_argument("--confirm-authorized-data", action="store_true")
    p.add_argument("--max-extraction-calls", type=int, default=10)
    p.add_argument("--max-verification-calls", type=int, default=10)
    a = p.parse_args()
    if (
        a.live != a.confirm_authorized_data
        or bool(a.links) != a.confirm_links
        or min(a.max_extraction_calls, a.max_verification_calls) < 0
        or (a.prepared and (a.candidates or a.links))
        or (a.candidates and a.links)
        or ((a.verification or a.resume_verification) and not a.candidates)
        or (a.verification and (a.live or a.resume_verification))
    ):
        p.error("Invalid mode, links, authorization or call budgets")
    stamp = "automated_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    local = Path("data/processed") / stamp
    reports = Path("reports") / stamp
    local.mkdir(parents=True, exist_ok=False)
    reports.mkdir(parents=True, exist_ok=False)
    base = {
        "stage": "automated_pipeline",
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
    }
    try:
        if a.candidates and a.verification:
            outcome = local_pipeline.finish_local(
                a.candidates, a.verification, a.draft, a.requests, local, reports
            )
            outcome.update(extraction_calls=0, verification_calls=0)
        elif a.candidates:
            mode, pairs = sv.load_candidates(a.candidates, a.draft, a.requests)
            if mode != "authorized_live" or len(pairs) != 1:
                raise ValueError("Resume requires single case")
            prior = (
                local_pipeline.read(a.resume_verification)
                if a.resume_verification
                else None
            )
            plan = pv.execute(
                pairs,
                mode,
                prior=prior,
                candidate_file_sha256=local_pipeline.sha(a.candidates.read_bytes()),
            )
            print("Remaining verification calls:", plan["remaining_calls"])
            if not a.live:
                outcome = {
                    "status": "verification_ready",
                    "extraction_calls": 0,
                    "verification_calls": 0,
                    "planned_verification_calls": plan["remaining_calls"],
                }
            else:
                key = os.environ.get("OPENROUTER_API_KEY") or getpass(
                    "OpenRouter API key (hidden): "
                )
                row = verify_and_finish(
                    a.candidates,
                    a.draft,
                    a.requests,
                    local,
                    reports,
                    send=request_json,
                    key=key,
                    cap=a.max_verification_calls,
                    prior=prior,
                )
                outcome = {
                    "status": row["status"],
                    "case_count": 1,
                    "cases": [row],
                    "extraction_calls": 0,
                    "verification_calls": row["verification_calls"],
                }
        else:
            prepared = a.prepared or local / "prepared"
            if not a.prepared:
                local_pipeline.prepare_local(
                    a.input_dir,
                    a.mapping,
                    a.links,
                    a.confirm_links,
                    prepared,
                    reports / "prepared",
                )
            dp = prepared / "deterministic_drafts.json"
            rp = prepared / "extraction_requests.json"
            plan = fresh(
                dp,
                rp,
                local,
                reports,
                extraction_cap=a.max_extraction_calls,
                verification_cap=a.max_verification_calls,
            )
            print(
                "Cases:",
                plan["case_count"],
                "Planned extraction calls:",
                plan["planned_extraction_calls"],
            )
            if a.live and plan["planned_extraction_calls"] <= a.max_extraction_calls:
                key = os.environ.get("OPENROUTER_API_KEY") or getpass(
                    "OpenRouter API key (hidden): "
                )
                outcome = fresh(
                    dp,
                    rp,
                    local,
                    reports,
                    live=True,
                    confirm=True,
                    send=request_json,
                    key=key,
                    extraction_cap=a.max_extraction_calls,
                    verification_cap=a.max_verification_calls,
                )
            elif a.live:
                outcome = plan | {"status": "extraction_budget_blocked"}
            else:
                outcome = plan
    except (ValueError, KeyError, TypeError, OSError) as e:
        local_pipeline.write(
            reports / "pipeline_manifest.json",
            base | {"status": "failed_closed", "error_type": type(e).__name__},
        )
        p.error("Pipeline blocked: " + type(e).__name__ + "; see " + str(reports))
    local_pipeline.write(reports / "pipeline_manifest.json", base | outcome)
    print("Pipeline status:", outcome["status"])
    for row in outcome.get("cases", []):
        print(
            row["case_id"],
            row.get("status", outcome["status"]),
            "mapped=" + str(row.get("mapped", "n/a")),
            "unassembled=" + str(row.get("unassembled", "n/a")),
        )
    print(
        "Extraction calls:",
        outcome["extraction_calls"],
        "Verification calls:",
        outcome["verification_calls"],
    )
    print("Local outputs:", local, "\nReports:", reports)
    print("No publication, clinical approval or student scoring allowed.")


if __name__ == "__main__":
    main()
