# AGENTS.md: rules for every coding agent and every human on YA-DOK

Claude Code, Codex and teammates all follow this file. `CLAUDE.md` points here.
If this file and your habits disagree, this file wins. Change it with a PR.

## What YA-DOK is

An AI clinical-learning environment for Egyptian medical students, starting with
**pediatrics**. A student picks a case, interviews the patient or caregiver in
Egyptian Arabic or English (text or voice), examines, orders tests, diagnoses,
manages, and gets an evidence-linked debrief. The loop is
**Learn → Practice → Assess → Improve**. OSCE-style Exam mode is one mode, not
the whole product.

Educational use only. YA-DOK never diagnoses or advises real patients.

## Repository map

| Path | What | Stack |
| --- | --- | --- |
| `backend/` | API, simulation engine, AI agents | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic 2 |
| `frontend/` | Web app | Next.js 16, React 19, Tailwind 4, TypeScript |
| `docs/architecture/` | Target architecture | Markdown |
| `docs/adr/` | Architecture decisions (one file per decision) | Markdown |
| `docs/blueprint/` | Case Blueprint spec (v5 is the single target) | Markdown |
| `.claude/skills/` | Repeatable procedures for agents | SKILL.md files |
| `avatar-unity/` | Deferred. Do not invest time here before Phase 4 | Unity |

Read `docs/architecture/ARCHITECTURE.md` before any change that crosses modules.

## Commands

```bash
# backend (from backend/)
pip install -r requirements-test.txt
ruff check .
pytest -q                       # whole suite runs in seconds; keep it that way
pytest -q tests/test_case_blueprint_v5.py   # one file

# frontend (from frontend/)
npm ci
npm run lint
npx tsc --noEmit
npm run build
```

A change is not done until `ruff check .` and `pytest -q` pass for backend
changes, and lint + type check pass for frontend changes.

## Non-negotiable rules

1. **One of each.** One patient agent, one blueprint version (v5), one session
   path (Postgres). Do not add a second implementation next to an old one;
   replace it, or open an ADR first.
2. **Domain names, not people or feature numbers.** New code goes in modules
   named after the domain (`cases`, `sessions`, `agents/patient`,
   `agents/examiner`, `learning`, `evals`). Never create `f08/`, `feature09/`
   or `<name>-backend/`.
3. **No case-specific logic in code.** No regex or `if` written for one case
   ("how old is your daughter", "wet diapers"). If the agent needs it, the
   blueprint or the prompt must carry it, so it works on case 30 too.
4. **The answer key never reaches the browser.** Diagnosis, differentials,
   rubric, red flags and debrief stay server-side until the session is
   complete. Use `CaseBlueprintV5.learner_safe_view()` for anything a learner
   can see during a session.
5. **Every agent change ships with an eval.** A prompt or agent change needs a
   case in `backend/evals/` (or a test) that fails before and passes after.
   See `.claude/skills/new-agent`.
6. **Every medical fact has evidence.** Each blueprint fact carries `origin`
   (`record`, `clinician_authored`, `ai_proposed`). An approved case contains
   no `ai_proposed` evidence. Agents never invent clinical facts.
7. **No identifying patient data.** No names, national IDs, file numbers,
   hospital names or exact dates in cases, fixtures, logs, prompts or images.
8. **No secrets in git.** Keys live in `.env` (ignored). Never log prompts,
   model output or medical content in production logs; log reason codes.

## Git and PRs

- `main` is protected. Branch from it: `feat/<area>-<short>`, `fix/<area>-<short>`.
  Until the Phase 0 merge of `develop` into `main` lands, branch from and
  target `develop`.
- A branch lives at most one week. Small PRs: aim under 400 changed lines.
- Conventional commits: `feat(agents): ...`, `fix(sessions): ...`, `docs(adr): ...`.
- Every PR: CI green, one approving review, description says what changed,
  why, and how it was tested. Link the issue.
- Do not merge your own PR. Do not force-push shared branches.

## Python style

- Type hints everywhere. Pydantic models with `extra="forbid"` for contracts.
- Async for I/O (LLM, DB, HTTP). No blocking calls in request handlers.
- LLM calls go through the single LLM gateway (`app/ai/llm`), never raw `httpx`
  from a feature.
- Structured output (Pydantic) from every agent. Never parse free text with regex.

## Frontend style

- Use the shared design system components; no new one-off colors or spacing.
- One component per file, under 300 lines. Pages compose components.
- Server data through typed API clients in `frontend/lib/`, never ad-hoc `fetch`.
- Read `frontend/AGENTS.md` for Next.js version notes before writing Next code.

## Skills

Use the skill when the task matches:

| Task | Skill |
| --- | --- |
| Add or migrate a case blueprint | `.claude/skills/new-case` |
| Add or change an AI agent or prompt | `.claude/skills/new-agent` |
| Review a PR before approval | `.claude/skills/pr-review` |
