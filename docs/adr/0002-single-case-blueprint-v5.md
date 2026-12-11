# ADR 0002: One case contract, Blueprint v5

Date: 2026-12-11. Status: accepted (schema is a draft until clinician review).

## Context

Cases exist in v3.2 (JSON with relevance and disclosure ideas), v4 (strict
Pydantic with per-fact evidence) and a 981-line compatibility layer on an
unmerged branch. Every agent has to handle all of them.

## Decision

- `backend/app/schemas/case_blueprint_v5.py` is the only case contract.
- v5 keeps v4's evidence model, v3.2's disclosure and relevance, and adds:
  disclosure policy per history fact, global skill tags, management actions,
  a physiology model (states and triggers), red flags, hints and standards
  links (IMCI).
- The validator enforces approval rules: named approver, anonymized, every
  item rated, no `ai_proposed` evidence, not synthetic.
- `learner_safe_view()` is the only way case data reaches a learner during a
  live session.
- Existing v3.2 and v4 cases are migrated with the `new-case` skill, then v3.2,
  v4 and the compatibility layer are deleted.

## Consequences

- Agents and the frontend code against one shape.
- The clinician co-supervisor must review the v5 fields once (Phase 0 exit).
- Scoring weights stay global (per skill), not per case, as in v3.2.
