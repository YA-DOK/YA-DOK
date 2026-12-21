# YA-DOK target architecture

Status: accepted for Phase 0 (December 2026). Decisions behind it: `docs/adr/`.

YA-DOK is a **modular monolith**: one FastAPI backend, one Next.js frontend,
one Postgres (Supabase). Modules are split by domain. AI agents are first-class
modules that share one orchestrator, one LLM gateway and one eval harness.

## Big picture

```
 Browser (Next.js)
   │  REST + SSE (patient replies stream)          Supabase Auth (JWT)
   ▼                                                      │
 FastAPI ──────────────────────────────────────────────────┘
   ├── identity     users, roles (student / reviewer / admin), auth checks
   ├── cases        Blueprint v5, case library, versions, review workflow
   ├── sessions     event store per attempt, modes (practice / exam), timers
   ├── agents
   │    ├── orchestrator   routes each session event to the right agents
   │    ├── patient        grounded patient / caregiver dialogue + physiology
   │    ├── tutor          practice-mode Socratic prompts, never the answer
   │    ├── examiner       post-session, evidence-linked assessment
   │    ├── author         hospital record → Blueprint v5 draft (clinician reviews)
   │    └── coach          learner model, next-case recommendation
   ├── learning     skills profile, progress, Learn-layer lessons (RAG)
   ├── voice        STT / TTS adapters
   ├── evals        golden sets, red-team sets, clinician agreement reports
   └── platform     LLM gateway, tracing, cost limits, config
   │
   ▼
 Postgres (Supabase): cases, case_versions, sessions, session_events,
 assessments, skill_scores, knowledge_chunks (pgvector)   + Storage (images)
```

## Core flows

**Practice session.** Learner starts a case → `sessions` freezes the approved
case version and appends `session_created` → every learner action (question,
exam, order, management, diagnosis) is an event → the orchestrator sends
questions to `patient`, time and action events to `physiology` (inside
`patient`) and, in practice mode, to `tutor` → replies stream back over SSE and
are stored as events.

**Debrief.** Session completes → `examiner` reads the full event log and the
case's answer key → produces a structured assessment: per-skill scores, items
obtained and missed, red flags, test stewardship, management, each with the
event ids and references that justify it → `coach` updates the skills profile
and suggests the next case.

**Case authoring.** Reviewer uploads a de-identified record → `author`
extracts facts with evidence, marks gaps as `ai_proposed`, checks consistency →
reviewer edits and approves in Case Studio → `cases` publishes a new version.
The existing `case_builder` pipeline is the starting point for this.

## Agents: shared rules

- Input and output are Pydantic models. Output always lists the fact ids it
  used, so every reply is traceable to the blueprint.
- The answer key is passed only to agents that need it (`examiner`, and
  `tutor` with a leak guard). The `patient` agent gets the facts and persona,
  plus `leak_terms` for its output guard.
- All model calls go through `platform/llm`: model routing per agent role,
  timeouts, retries, per-session token budget, and a trace (model, tokens,
  latency, cost, agent and prompt version).
- Prompts are versioned files next to their agent.
- Each agent has an eval set in `evals/`. A change ships with a before/after
  score.

## Current code → target module

| Today | Target | Action |
| --- | --- | --- |
| `app/simulation/` + `services/simulation_pg_service.py` | `sessions` | Keep the Postgres path and event model; remove the in-memory path |
| `app/ai/f04/`, `app/simulation/patient_agent.py`, `services/v4_sandbox_patient.py` | `agents/patient` | Rebuild once, generic, reusing f04's fact-id and leak-screen ideas; delete the other two |
| `app/feature05/` | `sessions` (orders) + `agents/examiner` | Fold order handling into sessions; the review becomes part of the examiner |
| `app/case_builder/` | `agents/author` + `cases` | Keep pipeline, retarget output to Blueprint v5 |
| `schemas/case_blueprint_v4.py`, `services/blueprint_compat.py` (branch) | `cases` (Blueprint v5) | Migrate existing cases, then delete |
| `feature/ai-tutor-and-evaluator` branch | `agents/tutor`, `agents/examiner`, `learning` (RAG) | Port in small PRs, not one merge |
| `services/voice_*.py` | `voice` | Keep |
| `frontend/app/simulation/page.tsx` (1000+ lines) | design-system components | Rebuild |
| `avatar-unity/` | deferred | No work before Phase 4 |

Moves happen module by module during Phase 1. Each move is its own PR with the
old path deleted in the same PR.
