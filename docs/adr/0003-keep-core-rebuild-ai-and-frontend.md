# ADR 0003: Keep the domain core, rebuild the AI layer and the frontend

Date: 2026-12-11. Status: accepted.

## Context

A full rewrite was on the table. The simulation core (event-sourced sessions,
frozen case snapshots, idempotency, Postgres persistence, 815 passing tests),
auth, Alembic migrations, voice and the case-builder pipeline are solid. The
weak parts are the AI layer (case-specific rules, three patient agents, empty
tutor and examiner on `develop`) and the frontend (1000-line pages, no design
system).

## Decision

- Keep and consolidate: sessions, auth, migrations, voice, case-builder pipeline.
- Rebuild: all agents (patient, tutor, examiner, author, coach) on Blueprint v5
  and the shared orchestrator; the frontend on a design system (Tailwind +
  shadcn/ui, tokens from Figma).
- Defer: Unity avatar, hardware torso, 3D landing page.

## Consequences

- Phase 1 starts from a working, tested base instead of an empty repo.
- Code that encodes one case's wording is deleted, not refactored.
- The landing page becomes a simple marketing page; effort goes to the learning
  loop.
