# CLAUDE.md

@AGENTS.md

## Notes for Claude Code

- `AGENTS.md` above is the source of truth for rules, commands and structure.
- Skills live in `.claude/skills/`. Load the matching skill before starting a
  case, agent, or review task.
- Before editing across modules, read `docs/architecture/ARCHITECTURE.md` and
  the ADRs in `docs/adr/`.
- Plan first for anything over ~100 lines: write the plan in the PR
  description, then implement in small commits.
- After backend edits run `ruff check .` and the relevant `pytest` files from
  `backend/`. Run the whole suite before opening a PR.
