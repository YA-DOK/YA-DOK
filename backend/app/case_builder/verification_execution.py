"""Step 06G: execute semantic verification on staged candidates, never publish."""

from __future__ import annotations

import argparse
import hashlib
import os
from collections import Counter
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from .extraction import write_new
from .extraction_benchmark import BASELINE, request_json
from .semantic_verification import VERIFIER_MODEL, check_case, digest, load_candidates


def plan(pairs):
    rows = []
    for case, staged in pairs:
        check = check_case(case, staged)
        n = (
            (check["candidate_count"] + 5) // 6
            if check["status"] == "semantic_review_pending"
            else 0
        )
        rows.append(
            {"case_id": case["case_id"], "status": check["status"], "planned_calls": n}
        )
    return rows


def authorize(mode, live, confirm):
    if mode not in ("synthetic_replay", "authorized_live"):
        raise ValueError("Unknown candidate source mode")
    if confirm != (live and mode == "authorized_live"):
        raise ValueError(
            "Clinical live verification requires explicit authorized-data confirmation; synthetic replay does not use it."
        )


def execute(
    pairs, mode, *, live=False, confirm=False, max_calls=20, send=None, key=None
):
    authorize(mode, live, confirm)
    if type(max_calls) is not int or max_calls < 1:
        raise ValueError("max_calls must be positive")
    planned = sum(r["planned_calls"] for r in plan(pairs))
    if live and planned > max_calls:
        raise ValueError("Planned calls exceed configured limit")
    if live and (send is None or not isinstance(key, str) or not key.strip()):
        raise ValueError("Missing live transport or key")
    calls = 0
    halted = False
    attempts = []

    def bounded_send(path, payload, secret):
        nonlocal calls, halted
        if halted or calls >= max_calls:
            raise RuntimeError("Network calls blocked")
        calls += 1
        row = {"call": calls}
        attempts.append(row)
        try:
            response = send(path, payload, secret)
            row.update(
                model=response.get("model"),
                provider=response.get("provider"),
                usage=response.get("usage"),
                generation_id=response.get("id"),
            )
            return response
        except Exception as e:
            row["error_type"] = type(e).__name__
            if hasattr(e, "code"):
                row["http_status"] = e.code
                halted = e.code in (401, 402, 403)
            raise

    results = []
    for case, staged in pairs:
        local = check_case(case, staged)
        if live and local["status"] == "semantic_review_pending":
            if halted:
                local.update(
                    status="quarantined", flags=["provider_auth_or_billing_stop"]
                )
            else:
                local = check_case(case, staged, bounded_send, key)
        # Bind each decision to exact request and candidate data, not merely a case ID.
        local.update(
            request_sha256=digest(case), candidates_sha256=digest(staged["candidates"])
        )
        results.append(local)
    return {
        "stage": "verification_execution",
        "mode": mode,
        "live": live,
        "clinical_approval": False,
        "extractor_model": BASELINE,
        "verifier_model": VERIFIER_MODEL if live else None,
        "planned_calls": planned,
        "actual_calls": calls,
        "halted_on_auth_or_billing": halted,
        "status_counts": dict(Counter(r["status"] for r in results)),
        "cases": results,
        "attempts": attempts,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument(
        "--draft", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--requests", type=Path, default=Path("data/processed/extraction_requests.json")
    )
    p.add_argument("--live", action="store_true")
    p.add_argument("--confirm-authorized-data", action="store_true")
    p.add_argument("--max-calls", type=int, default=20)
    a = p.parse_args()
    try:
        before = hashlib.sha256(a.input.read_bytes()).hexdigest()
        mode, pairs = load_candidates(a.input, a.draft, a.requests)
        if before != hashlib.sha256(a.input.read_bytes()).hexdigest():
            raise ValueError("Candidate file changed while loading")
        authorize(mode, a.live, a.confirm_authorized_data)
        rows = plan(pairs)
        total = sum(r["planned_calls"] for r in rows)
        if a.max_calls < 1 or (a.live and total > a.max_calls):
            raise ValueError("Invalid call limit or planned calls exceed limit")
    except (ValueError, KeyError, TypeError, OSError) as e:
        p.error("Input or authorization failed: " + type(e).__name__)
    for r in rows:
        print(f"{r['case_id']}: {r['status']}, planned_calls={r['planned_calls']}")
    print("MODE:", mode, "VERIFIER:", VERIFIER_MODEL, "TOTAL PLANNED CALLS:", total)
    if not a.live:
        print("DRY RUN ONLY — no network calls; no clinical facts approved.")
        return
    key = os.environ.get("OPENROUTER_API_KEY") or getpass(
        "OpenRouter API key (hidden): "
    )
    if not key.strip():
        p.error("Missing API key")
    report = execute(
        pairs,
        mode,
        live=True,
        confirm=a.confirm_authorized_data,
        max_calls=a.max_calls,
        send=request_json,
        key=key,
    )
    report["candidate_file_sha256"] = before
    report["request_set_sha256"] = digest([c for c, _ in pairs])
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path("reports") / ("verification_execution_" + stamp + ".json")
    write_new(out, report)
    for r in report["cases"]:
        print(
            f"{r['case_id']}: {r['status']}, candidates={r['candidate_count']}, flags={','.join(r['flags']) or 'none'}"
        )
    print("Actual calls:", report["actual_calls"])
    print("Audit:", out)
    print("No blueprint modified; no clinical facts approved.")
    if report["halted_on_auth_or_billing"]:
        raise SystemExit("Stopped on provider auth/billing error; audit saved.")


if __name__ == "__main__":
    main()
