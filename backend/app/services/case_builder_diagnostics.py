"""Bounded, source-free diagnostics for the local fictional demo."""

import json
from pathlib import Path

STATUS = {
    "blocked_for_publication",
    "extraction_blocked",
    "verification_blocked",
    "verification_budget_blocked",
    "assembly_blocked",
    "provider_auth_or_billing_stop",
}
CODES = {
    "ineligible_upstream_state",
    "upstream_integrity_failed",
    "verifier_failed",
    "provider_auth_or_billing_stop",
    "fragment_size_limit",
    "batch_failed",
    "unclassified_source_span",
    "output_token_limit",
    "invalid_or_failed_verifier_response",
    "upstream_case_quarantine",
    "clinical_approval_missing",
    "educational_content_deferred",
    "privacy_attestation_missing",
    "unassembled_candidates",
    "unresolved_fields",
    "unmapped_source_cells",
    "source_reconciliation_flags",
    "pending_extraction",
    "missing_fields",
    "respondent_role_unresolved",
    "schema_publication_preflight_issues",
}
FINISH = {"stop", "length", "content_filter", "tool_calls", "error", "unknown"}
ERROR_TYPES = {
    "ValueError",
    "KeyError",
    "TypeError",
    "OSError",
    "RuntimeError",
    "TimeoutError",
    "HTTPError",
    "URLError",
    "JSONDecodeError",
    "ProviderError",
}


def _known(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"


def _read(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _attempts(doc, phase):
    result = []
    for row in doc.get("attempts", [])[:4]:
        if not isinstance(row, dict):
            continue
        item = {"phase": phase}
        for key, allowed in (
            ("finish_reason", FINISH),
            ("error_code", CODES),
            ("error_type", ERROR_TYPES),
        ):
            if key in row:
                item[key] = _known(row[key], allowed)
        code = row.get("http_status")
        if type(code) is int and 100 <= code <= 599:
            item["http_status"] = code
        result.append(item)
    return result


def summarize_demo(outcome: dict, root: Path, drafts: list) -> list[dict]:
    """Never return model text, provider payloads, source values or raw exception messages."""
    result = []
    for index, row in enumerate(outcome.get("cases", [])[:1], 1):
        entry = {"case_index": index, "status": _known(row.get("status"), STATUS)}
        if row.get("reason") is not None:
            entry["reason"] = _known(row["reason"], CODES)
        if row.get("error_type") is not None:
            entry["error_type"] = _known(row["error_type"], ERROR_TYPES)
        entry["flags"] = [_known(v, CODES) for v in row.get("flags", [])[:20]]
        name = f"case_{index:04d}"
        extraction = _read(root / "result" / name / "extraction_candidates.json")
        staged = extraction.get("cases", [])
        verifier = _read(root / "audit" / name / "partial_verification.json")
        entry["attempts"] = _attempts(staged[0], "extraction") if staged else []
        entry["attempts"].extend(_attempts(verifier, "verification"))
        if index <= len(drafts):
            gate = drafts[index - 1].audit["quality_gate"]
            entry["publication_blockers"] = [
                _known(v, CODES) for v in gate["blockers"][:20]
            ]
        else:
            entry["publication_blockers"] = []
        result.append(entry)
    return result
