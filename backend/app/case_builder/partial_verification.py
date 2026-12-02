"""Step 07A: verify intact fragments from an unresolved real-case draft.
Never change upstream candidates, clear case quarantine or approve clinical data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from copy import deepcopy
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from .extraction import write_new
from .extraction_benchmark import BASELINE, request_json
from .extraction_execution import batches
from .semantic_verification import (
    VERIFIER_MODEL,
    digest,
    load_candidates,
    local_flags,
    parse_verdicts,
    reground,
    review_items,
    strict_json,
    verifier_payload,
)

STANDARD_BATCH_LIMIT = 6
LARGE_FRAGMENT_LIMIT = 12
MAX_INPUT_CHARS = 24000
REASONING_EFFORT = "low"
VERIFIER_MAX_TOKENS = 2000

CONTEXT_PROMPT = (
    " Use the question header as context for terse entries. In Important Negative Symptoms, "
    "a bare symptom name describes a negative symptom, not a positive finding; "
    "if the text contradicts that context or is ambiguous, return uncertain. "
    "Never expand ambiguous abbreviations or infer missing clinical details."
)


def prepare(case, staged):
    cs = staged["candidates"]
    result = {
        "case_id": case["case_id"],
        "status": "quarantined",
        "clinically_approved": False,
        "candidate_count": len(cs),
        "request_sha256": digest(case),
        "candidates_sha256": digest(cs),
        "excluded_fragments": {},
        "supported_ids": [],
        "verdicts": {},
        "flags": [],
    }
    if (
        staged.get("case_id") != case["case_id"]
        or staged.get("clinically_approved") is not False
        or not (
            (
                staged.get("status") == "quarantined"
                and staged.get("reason") == "unclassified_source_span"
            )
            or (
                staged.get("status") in ("candidate_only", "no_extraction_required")
                and staged.get("reason") is None
            )
        )
    ):
        result["flags"] = ["ineligible_upstream_state"]
        return result, []
    if staged["status"] == "no_extraction_required":
        if case["fragments"] or cs or staged.get("attempts") != []:
            result["flags"] = ["upstream_integrity_failed"]
            return result, []
        result.update(eligible_count=0, excluded_count=0)
        return result, []
    try:
        expected = list(batches(case))
        attempts = staged["attempts"]
        if not expected or len(attempts) != len(expected):
            raise ValueError("Incomplete batches")
        for i, (a, part) in enumerate(zip(attempts, expected), 1):
            if (
                a.get("batch") != i
                or a.get("fragment_count") != len(part["fragments"])
                or a.get("status") != "grounded"
                or a.get("returned_model") != BASELINE
                or a.get("finish_reason") != "stop"
            ):
                raise ValueError("Invalid extraction attempt")
        reground(case, cs)
        if any(c["status"] == "review" for c in cs) != (
            staged["status"] == "quarantined"
        ):
            raise ValueError("Inconsistent review evidence")
    except (ValueError, TypeError, KeyError):
        result["flags"] = ["upstream_integrity_failed"]
        return result, []
    grouped = {}
    headers = {f["fragment_id"]: f["header"] for f in case["fragments"]}
    for c, item in zip(cs, review_items(case, cs)):
        fid = c["fragment_id"]
        flags = local_flags(c)
        if c["question"] == 7 and c["status"] == "present":
            flags.append("negative_question_present_conflict")
        if flags:
            result["excluded_fragments"].setdefault(fid, []).extend(flags)
        grouped.setdefault(fid, []).append(dict(item, header=headers[fid]))
    # Keep whole fragments together. Exclude rather than truncate large inputs.
    parts = []
    current = []
    for fid, group in grouped.items():
        if fid in result["excluded_fragments"]:
            continue
        if (
            len(group) > LARGE_FRAGMENT_LIMIT
            or len(json.dumps(group, ensure_ascii=False)) > MAX_INPUT_CHARS
        ):
            result["excluded_fragments"][fid] = ["fragment_verification_size_limit"]
            continue
        # A moderately large fragment gets a dedicated request. Keep all siblings
        # and the complete source together; no truncation or relaxed verdict rules.
        if len(group) > STANDARD_BATCH_LIMIT:
            if current:
                parts.append(current)
                current = []
            parts.append(group)
            continue
        if current and (
            len(current) + len(group) > STANDARD_BATCH_LIMIT
            or len(json.dumps(current + group, ensure_ascii=False)) > MAX_INPUT_CHARS
        ):
            parts.append(current)
            current = []
        current.extend(group)
    if current:
        parts.append(current)
    result["excluded_fragments"] = {
        k: sorted(set(v)) for k, v in result["excluded_fragments"].items()
    }
    result["eligible_count"] = sum(map(len, parts))
    result["excluded_count"] = len(cs) - result["eligible_count"]
    result["status"] = "partial_verification_pending" if parts else "quarantined"
    return result, parts


def resume_checkpoint(pairs, plans, prior, candidate_file_sha256):
    """Reuse only complete prefix batches from a trusted local interruption audit.

    Legacy audits do not retain raw provider replies or signatures. This checks
    consistency and binding to the input, not authenticity of the audit itself.
    One case only: legacy attempts have no case identifiers.
    """
    if len(pairs) != 1 or type(prior) is not dict or not candidate_file_sha256:
        raise ValueError("Resume requires one case and a local bound audit")
    case, _staged = pairs[0]
    plan, parts = plans[0]
    expected = {
        "stage": "partial_verification",
        "mode": "authorized_live",
        "live": True,
        "clinical_approval": False,
        "case_quarantine_released": False,
        "verifier_model": VERIFIER_MODEL,
        "candidate_file_sha256": candidate_file_sha256,
        "request_set_sha256": digest([case]),
        "planned_calls": len(parts),
    }
    for k, v in expected.items():
        if prior.get(k) != v:
            raise ValueError("Checkpoint binding mismatch: " + k)
    if not parts or len(prior.get("cases", [])) != 1:
        raise ValueError("Invalid checkpoint case count")
    row = prior["cases"][0]
    for k, v in {
        "case_id": case["case_id"],
        "request_sha256": plan["request_sha256"],
        "candidates_sha256": plan["candidates_sha256"],
        "candidate_count": plan["candidate_count"],
        "clinically_approved": False,
        "status": "quarantined",
        "supported_ids": [],
        "flags": ["verifier_failed"],
        "excluded_count": plan["candidate_count"],
        "excluded_fragments": plan["excluded_fragments"],
        "eligible_count": plan["eligible_count"],
        "planned_calls": len(parts),
    }.items():
        if row.get(k) != v:
            raise ValueError("Checkpoint case mismatch: " + k)
    attempts = prior["attempts"]
    completed = len(attempts) - 1
    if not 0 <= completed < len(parts) or prior["actual_calls"] + prior.get(
        "resumed_calls", 0
    ) != len(attempts):
        raise ValueError("Invalid checkpoint call counts")
    if [a.get("call") for a in attempts] != list(range(1, len(attempts) + 1)):
        raise ValueError("Invalid checkpoint sequence")
    last = attempts[-1]
    billing = prior.get("halted_on_auth_or_billing") is True and last.get(
        "http_status"
    ) in (401, 402, 403)
    truncated = (
        prior.get("halted_on_auth_or_billing") is False
        and last.get("model") == VERIFIER_MODEL
        and last.get("finish_reason") == "length"
        and last.get("error_code") == "output_token_limit"
        and last.get("http_status") is None
    )
    if not last.get("error_type") or not (billing or truncated):
        raise ValueError("Checkpoint is not a supported interruption")
    for a in attempts[:-1]:
        if a.get("model") != VERIFIER_MODEL or "error_type" in a or "http_status" in a:
            raise ValueError("Invalid completed attempt")
    ids = {item["id"] for part in parts[:completed] for item in part}
    verdicts = row["verdicts"]
    if (
        type(verdicts) is not dict
        or set(verdicts) != ids
        or any(
            v not in ("supported", "contradicted", "uncertain")
            for v in verdicts.values()
        )
    ):
        raise ValueError("Checkpoint does not contain exactly the completed prefix")
    return completed, deepcopy(attempts[:-1]), deepcopy(verdicts)


def execute(
    pairs,
    mode,
    *,
    live=False,
    confirm=False,
    max_calls=10,
    send=None,
    key=None,
    prior=None,
    candidate_file_sha256=None,
):
    if mode != "authorized_live" or live != confirm:
        raise ValueError(
            "Only authorized real-case recovery; live requires explicit confirmation"
        )
    if type(max_calls) is not int or max_calls < 1:
        raise ValueError("Invalid call budget")
    plans = [prepare(c, s) for c, s in pairs]
    planned = sum(len(p) for _, p in plans)
    resumed, attempts, prior_verdicts = (
        resume_checkpoint(pairs, plans, prior, candidate_file_sha256)
        if prior is not None
        else (0, [], {})
    )
    remaining = planned - resumed
    if live and (
        remaining > max_calls
        or send is None
        or not isinstance(key, str)
        or not key.strip()
    ):
        raise ValueError("Call budget or credentials invalid")
    calls = 0
    halted = False
    rows = []
    for (case, staged), (r, parts) in zip(pairs, plans):
        rows.append(r)
        r["planned_calls"] = len(parts)
        if resumed:
            r["verdicts"].update(prior_verdicts)
            parts = parts[resumed:]
        if not live or not parts:
            continue
        if halted:
            r.update(
                status="quarantined",
                flags=["provider_auth_or_billing_stop"],
                excluded_count=r["candidate_count"],
            )
            continue
        try:
            for part in parts:
                p = verifier_payload(part)
                p["messages"][0]["content"] += CONTEXT_PROMPT
                p["reasoning"] = {"effort": REASONING_EFFORT}
                p["max_tokens"] = VERIFIER_MAX_TOKENS
                calls += 1
                attempt = {
                    "call": len(attempts) + 1,
                    "reasoning_effort": REASONING_EFFORT,
                    "max_tokens": VERIFIER_MAX_TOKENS,
                }
                attempts.append(attempt)
                response = send("/chat/completions", p, key)
                attempt.update(
                    model=response.get("model"),
                    provider=response.get("provider"),
                    usage=response.get("usage"),
                    generation_id=response.get("id"),
                )
                choices = response.get("choices")
                if (
                    isinstance(choices, list)
                    and choices
                    and isinstance(choices[0], dict)
                ):
                    reason = choices[0].get("finish_reason")
                    attempt["finish_reason"] = (
                        reason
                        if reason
                        in ("stop", "length", "content_filter", "tool_calls", "error")
                        else "unknown"
                    )
                r["verdicts"].update(parse_verdicts(response, part, VERIFIER_MODEL))
        except Exception as e:  # noqa: BLE001 - Fail closed at model boundary
            r.update(
                status="quarantined",
                flags=["verifier_failed"],
                excluded_count=r["candidate_count"],
            )
            attempt["error_type"] = type(e).__name__
            if hasattr(e, "code"):
                attempt["http_status"] = e.code
                halted = e.code in (401, 402, 403)
            elif attempt.get("finish_reason") == "length":
                attempt["error_code"] = "output_token_limit"
            else:
                attempt["error_code"] = "invalid_or_failed_verifier_response"
            continue
        # A non-supported verdict excludes all siblings within the same source fragment.
        for i, c in enumerate(staged["candidates"], 1):
            cid = f"c{i:03d}"
            v = r["verdicts"].get(cid)
            if v is not None and v != "supported":
                r["excluded_fragments"].setdefault(c["fragment_id"], []).append(
                    "semantic_" + v
                )
        r["excluded_fragments"] = {
            k: sorted(set(v)) for k, v in r["excluded_fragments"].items()
        }
        r["supported_ids"] = [
            f"c{i:03d}"
            for i, c in enumerate(staged["candidates"], 1)
            if r["verdicts"].get(f"c{i:03d}") == "supported"
            and c["fragment_id"] not in r["excluded_fragments"]
        ]
        r["status"] = "partial_supported_draft" if r["supported_ids"] else "quarantined"
        r["excluded_count"] = len(staged["candidates"]) - len(r["supported_ids"])
    return {
        "stage": "partial_verification",
        "mode": mode,
        "live": live,
        "clinical_approval": False,
        "case_quarantine_released": False,
        "verifier_model": VERIFIER_MODEL if live else None,
        "planned_calls": planned,
        "remaining_calls": remaining,
        "resumed_calls": resumed,
        "actual_calls": calls,
        "halted_on_auth_or_billing": halted,
        "cases": rows,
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
    p.add_argument(
        "--resume",
        type=Path,
        help="Trusted local audit from interrupted verification; single case only",
    )
    p.add_argument("--live", action="store_true")
    p.add_argument("--confirm-authorized-data", action="store_true")
    p.add_argument("--max-calls", type=int, default=10)
    a = p.parse_args()
    try:
        before = hashlib.sha256(a.input.read_bytes()).hexdigest()
        mode, pairs = load_candidates(a.input, a.draft, a.requests)
        if before != hashlib.sha256(a.input.read_bytes()).hexdigest():
            raise ValueError("Input changed")
        if a.live != a.confirm_authorized_data:
            raise ValueError("Authorization mismatch")
        prior_bytes = a.resume.read_bytes() if a.resume else None
        prior = strict_json(prior_bytes) if a.resume else None
        if a.resume and type(prior) is not dict:
            raise ValueError("Invalid checkpoint envelope")
        plan = execute(
            pairs,
            mode,
            max_calls=a.max_calls,
            prior=prior,
            candidate_file_sha256=before,
        )
        if a.live and plan["remaining_calls"] > a.max_calls:
            raise ValueError("Call limit exceeded")
    except (ValueError, TypeError, KeyError, OSError) as e:
        p.error("Input or authorization failed: " + type(e).__name__)
    for r in plan["cases"]:
        print(
            f"{r['case_id']}: {r['status']}, total={r['candidate_count']}, eligible={r.get('eligible_count', 0)}, excluded={r.get('excluded_count', r['candidate_count'])}, planned_calls={r['planned_calls']}"
        )
        for fid, flags in r["excluded_fragments"].items():
            print(f"  {fid}: {','.join(flags)}")
    print("TOTAL PLANNED CALLS:", plan["planned_calls"])
    if a.resume:
        print("REUSED COMPLETED BATCHES:", plan["resumed_calls"])
        print("REMAINING API CALLS:", plan["remaining_calls"])
        last = prior["attempts"][-1]
        if "http_status" in last:
            print("PREVIOUS HTTP STATUS:", last["http_status"])
        else:
            print("PREVIOUS ERROR:", last.get("error_code", "unknown"))
    print(
        "VERIFIER SETTINGS: reasoning_effort="
        + REASONING_EFFORT
        + ", max_tokens="
        + str(VERIFIER_MAX_TOKENS)
    )
    if not a.live or not plan["planned_calls"]:
        print("No network calls; case quarantine retained.")
        return
    key = os.environ.get("OPENROUTER_API_KEY") or getpass(
        "OpenRouter API key (hidden): "
    )
    report = execute(
        pairs,
        mode,
        live=True,
        confirm=True,
        max_calls=a.max_calls,
        send=request_json,
        key=key,
        prior=prior,
        candidate_file_sha256=before,
    )
    if a.resume:
        report["resume_from_sha256"] = hashlib.sha256(prior_bytes).hexdigest()
    report["candidate_file_sha256"] = before
    report["request_set_sha256"] = digest([c for c, _ in pairs])
    out = Path("reports") / (
        "partial_verification_"
        + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        + ".json"
    )
    write_new(out, report)
    for r in report["cases"]:
        print(
            f"{r['case_id']}: {r['status']}, supported={len(r['supported_ids'])}, excluded={r.get('excluded_count', r['candidate_count'])}, flags={','.join(r['flags']) or 'none'}"
        )
    print("Actual calls:", report["actual_calls"])
    print("Audit:", out)
    print(
        "No blueprint modified; case quarantine retained; no clinical facts approved."
    )
    if report["halted_on_auth_or_billing"]:
        raise SystemExit("Provider auth/billing stop; audit saved.")


if __name__ == "__main__":
    main()
