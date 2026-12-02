"""Execute or replay extraction into local candidates; never modify or approve a blueprint."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from .extraction import prepare, strict_json, validate, write_new
from .extraction_benchmark import BASELINE, payload, request_json
from .extraction_holdout import fixtures

BATCH_SIZE = 6
MAX_TEXT_CHARS = 6000


def verified_requests(draft_path, request_path):
    raw = draft_path.read_bytes()
    req = strict_json(request_path.read_bytes())
    draft = strict_json(raw)
    if (
        draft.get("stage") != "deterministic_mapping"
        or req.get("stage") != "extraction_preparation"
    ):
        raise ValueError("Wrong pipeline stage")
    if req.get("input_sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("Requests are stale relative to draft")
    expected = [prepare(c) for c in draft["cases"]]
    if expected != req["cases"] or len({c["case_id"] for c in expected}) != len(
        expected
    ):
        raise ValueError("Request content mismatch or duplicate case ID")
    return expected


def batches(case):
    group = []
    chars = 0
    for f in case["fragments"]:
        n = len(f["text"])
        if n > MAX_TEXT_CHARS:
            raise ValueError("Fragment exceeds local size limit")
        if group and (len(group) >= BATCH_SIZE or chars + n > MAX_TEXT_CHARS):
            yield {"case_id": case["case_id"], "fragments": group}
            group = []
            chars = 0
        group.append(f)
        chars += n
    if group:
        yield {"case_id": case["case_id"], "fragments": group}


def privacy_payload(case):
    p = payload(case, BASELINE)
    p["provider"].update(zdr=True, data_collection="deny")
    return p


def parse_response(case, returned_model, finish_reason, raw):
    if (
        returned_model != BASELINE
        or finish_reason != "stop"
        or not isinstance(raw, str)
    ):
        raise ValueError("Incomplete response or model mismatch")
    return validate(case, strict_json(raw))


def run_case(case, send, key):
    result = {
        "case_id": case["case_id"],
        "status": "candidate_only",
        "candidates": [],
        "attempts": [],
        "clinically_approved": False,
    }
    try:
        plan = list(batches(case))
    except ValueError:
        return result | {"status": "quarantined", "reason": "fragment_size_limit"}
    if not plan:
        return result | {"status": "no_extraction_required"}
    candidates = []
    for index, part in enumerate(plan, 1):
        attempt = {"batch": index, "fragment_count": len(part["fragments"])}
        result["attempts"].append(attempt)
        try:
            response = send("/chat/completions", privacy_payload(part), key)
            choice = response["choices"][0]
            attempt.update(
                returned_model=response.get("model"),
                provider=response.get("provider"),
                usage=response.get("usage"),
                generation_id=response.get("id"),
                finish_reason=choice.get("finish_reason"),
            )
            candidates.extend(
                parse_response(
                    part,
                    response.get("model"),
                    choice.get("finish_reason"),
                    choice["message"]["content"],
                )
            )
            attempt["status"] = "grounded"
        except Exception as e:  # noqa: BLE001 - Fail closed at model boundary
            attempt.update(status="error", error_type=type(e).__name__)
            if hasattr(e, "code"):
                attempt["http_status"] = e.code
            return result | {"status": "quarantined", "reason": "batch_failed"}
    result["candidates"] = candidates
    if any(c["status"] == "review" for c in candidates):
        result.update(status="quarantined", reason="unclassified_source_span")
    return result


def replay_holdout(folder):
    # Verify archived requests, not just case IDs; no network access in this path.
    frozen = fixtures()
    archived = strict_json((folder / "requests.json").read_bytes())
    expected = [
        {"case_id": c["case_id"], "payload": payload(c, BASELINE)} for c, _ in frozen
    ]
    if archived != expected:
        raise ValueError(
            "Archived holdout requests do not match current fixtures and prompt"
        )
    lines = (folder / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [strict_json(line) for line in lines if line.strip()]
    ids = [r["case_id"] for r in rows]
    if len(ids) != len(set(ids)) or set(ids) != {c["case_id"] for c, _ in frozen}:
        raise ValueError("Missing, unknown or duplicate holdout attempt")
    by_id = {r["case_id"]: r for r in rows}
    results = []
    for case, _ in frozen:
        row = by_id[case["case_id"]]
        if row.get("requested_model") != BASELINE:
            raise ValueError("Wrong archived requested model")
        result = {
            "case_id": case["case_id"],
            "status": "candidate_only",
            "candidates": [],
            "attempts": [],
            "clinically_approved": False,
        }
        try:
            if row.get("status") != "ok":
                raise ValueError("Archived response not accepted")
            result["candidates"] = parse_response(
                case,
                row.get("returned_model"),
                row.get("finish_reason"),
                row.get("raw_response"),
            )
            if any(c["status"] == "review" for c in result["candidates"]):
                result.update(status="quarantined", reason="unclassified_source_span")
        except (ValueError, TypeError, KeyError):
            result.update(status="quarantined", reason="archived_response_failed")
        results.append(result)
    return results


def audit(results, mode):
    return {
        "stage": "extraction_execution",
        "mode": mode,
        "clinical_approval": False,
        "case_count": len(results),
        "status_counts": dict(Counter(r["status"] for r in results)),
        "candidate_count": sum(len(r["candidates"]) for r in results),
        "cases": [
            {
                "case_id": r["case_id"],
                "status": r["status"],
                "reason": r.get("reason"),
                "candidate_count": len(r["candidates"]),
                "attempt_count": len(r["attempts"]),
            }
            for r in results
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--draft", type=Path, default=Path("data/processed/deterministic_drafts.json")
    )
    p.add_argument(
        "--requests", type=Path, default=Path("data/processed/extraction_requests.json")
    )
    p.add_argument("--replay-holdout", type=Path)
    p.add_argument("--live", action="store_true")
    p.add_argument(
        "--confirm-authorized-data",
        action="store_true",
        help="Only after de-identification and permission for external processing are verified.",
    )
    p.add_argument("--max-calls", type=int, default=10)
    a = p.parse_args()
    if a.live != a.confirm_authorized_data or (a.replay_holdout and a.live):
        p.error(
            "Live requires explicit authorized-data confirmation; replay is offline only."
        )
    if a.max_calls < 1:
        p.error("max-calls must be positive")
    if a.replay_holdout:
        results = replay_holdout(a.replay_holdout)
        mode = "synthetic_replay"
    else:
        cases = verified_requests(a.draft, a.requests)
        plans = []
        for c in cases:
            try:
                n = len(list(batches(c)))
            except ValueError:
                n = 0
            plans.append(n)
            print(f"{c['case_id']}: fragments={len(c['fragments'])}, planned_calls={n}")
        print("MODEL:", BASELINE, "TOTAL PLANNED CALLS:", sum(plans))
        if not a.live:
            print("DRY RUN ONLY — no network calls; no clinical facts approved.")
            return
        if sum(plans) > a.max_calls:
            p.error("Planned calls exceed configured limit")
        key = os.environ.get("OPENROUTER_API_KEY") or getpass(
            "OpenRouter API key (hidden): "
        )
        if not key.strip():
            p.error("Missing API key")
        results = []
        mode = "authorized_live"
        halted = False
        for c in cases:
            if halted:
                r = {
                    "case_id": c["case_id"],
                    "status": "quarantined",
                    "reason": "provider_auth_or_billing_stop",
                    "candidates": [],
                    "attempts": [],
                    "clinically_approved": False,
                }
            else:
                r = run_case(c, request_json, key)
                halted = any(
                    x.get("http_status") in (401, 402, 403) for x in r["attempts"]
                )
            results.append(r)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path("data/processed") / ("extraction_candidates_" + stamp + ".json")
    report = Path("reports") / ("extraction_execution_" + stamp + ".json")
    write_new(
        out,
        {
            "stage": "extraction_execution",
            "mode": mode,
            "contains_clinical_data": mode == "authorized_live",
            "clinical_approval": False,
            "model": BASELINE,
            "request_set_sha256": hashlib.sha256(
                json.dumps(
                    [c for c, _ in fixtures()] if mode == "synthetic_replay" else cases,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "cases": results,
        },
    )
    summary = audit(results, mode)
    write_new(report, summary)
    for r in summary["cases"]:
        print(f"{r['case_id']}: {r['status']}, candidates={r['candidate_count']}")
    print("Local candidate output:", out)
    print("Audit (no clinical values):", report)
    print("No blueprint modified; no clinical facts approved.")


if __name__ == "__main__":
    main()
