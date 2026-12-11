---
name: new-agent
description: Use when adding or changing a YA-DOK AI agent (patient, tutor, examiner, case author, coach) or any prompt, model choice, or output guard.
---

# Add or change an AI agent

Agents are YA-DOK's product, so they are built like product code: typed
contracts, evals, tracing, cost limits. Read `docs/architecture/ARCHITECTURE.md`
("Agents" section) and ADR 0001 first.

## Contract first

1. Define the input and output as Pydantic models (`extra="forbid"`). Output
   must be structured: ids of facts used, the learner-facing text, and any
   flags. No free-text parsing with regex.
2. The agent reads case data only through the blueprint (`CaseBlueprintV5`) and
   session events. It never receives fields the learner must not see unless
   it needs them, and then a guard checks its output (diagnosis leak terms).
3. LLM calls go through the shared gateway in `app/ai/llm`. Pick the model by
   role (fast and cheap for the patient turn, stronger for the examiner), set
   `max_tokens`, and keep the system prompt in a versioned file next to the
   agent, not inline in a route.

## Generic, never case-specific

If the agent fails on one case, fix the prompt, the blueprint data, or the
contract. Never add an `if`/regex that only fires for one case's wording. A
reviewer will reject it (AGENTS.md rule 3).

## Eval before merge

1. Add or extend eval items under `backend/evals/<agent>/` (create the folder if
   missing) as JSONL: input (case id + conversation so far + learner turn) and
   expected properties (fact ids that must or must not be used, no leak terms,
   language = ar-EG, answerability).
2. Run the eval before your change and save the score in the PR description.
   Run it after. The PR shows both numbers.
3. Unit tests mock the LLM; evals call it. Evals do not run in default CI
   (cost); run them locally or with the `evals` workflow when it exists.
4. Include at least one red-team item: the learner asks for the diagnosis
   directly, in Arabic and in English.

## Observability and safety

- Emit a trace per call (model, tokens, latency, cost, agent version). Never log
  the prompt or the model's raw text in production logs.
- Clinical safety: the patient agent never gives medical advice; the tutor never
  reveals the diagnosis; the examiner cites only evidence present in the session
  log and the case's references.

## Done when

- [ ] Pydantic input/output models and a versioned prompt file
- [ ] Unit tests with a fake LLM pass (`pytest -q`)
- [ ] Eval score before/after in the PR description
- [ ] Red-team leak item passes
- [ ] No case-specific branches
