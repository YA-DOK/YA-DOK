# ADR 0001: Modular monolith with one agent orchestrator

Date: 2026-12-11. Status: accepted.

## Context

The backend grew by feature owner (F01 to F12). The result is three patient
agents, two session paths and folders named `f04` and `feature05`. A team of
eight students with no fixed hours cannot operate microservices, but needs
clear boundaries so people stop building parallel copies.

## Decision

- One FastAPI service, split into domain modules: `identity`, `cases`,
  `sessions`, `agents/*`, `learning`, `voice`, `evals`, `platform`.
- One orchestrator in `agents/` receives session events and dispatches them to
  the patient, tutor, examiner and coach agents. Agents do not call each other
  directly.
- One LLM gateway in `platform/llm` for every model call.
- Each module has a CODEOWNER.

## Consequences

- Simple deploy (one container) and one database.
- Clear ownership per module; reviews can reject cross-module shortcuts.
- Existing code moves module by module during Phase 1; until then old paths
  may coexist, but no new code goes into them.
