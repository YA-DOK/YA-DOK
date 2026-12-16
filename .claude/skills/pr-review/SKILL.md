---
name: pr-review
description: Use when reviewing a YA-DOK pull request before approving or merging it, whether a teammate's PR or your own before asking for review.
---

# Review a YA-DOK PR

Goal: protect the product's coherence. Most damage in this repo came from
parallel copies of the same thing, case-specific hacks, and big-bang branches.

## 1. Size and scope

- Over ~400 changed lines (excluding fixtures and lockfiles)? Ask to split.
- Does the PR do one thing that matches its title and linked issue?

## 2. Architecture checks (block on any)

- [ ] Adds a second implementation of something that exists (another patient
      agent, blueprint version, session store, API client)?
- [ ] New folder named after a person or a feature number (`f08`, `feature09`)?
- [ ] Regex or `if` that targets one case's wording or one patient's age/sex?
- [ ] Answer-key data (diagnosis, differentials, rubric, red flags, debrief)
      returned by an endpoint a learner can call during a live session?
- [ ] LLM called outside `app/ai/llm`, or free-text output parsed with regex?
- [ ] Agent or prompt change without an eval before/after score?
- [ ] Identifying patient data, secrets, or raw prompts/model text in logs?

## 3. Correctness

- Run it: from `backend/`, `ruff check .` and `pytest -q`; from `frontend/`,
  `npm run lint` and `npx tsc --noEmit`. CI green is required, not optional.
- Read the tests: do they fail if the feature breaks? Tests that only assert a
  mock was called do not count.
- Error paths: what does the learner see if the LLM times out?

## 4. Product checks

- Arabic text renders right-to-left and reads naturally.
- New UI uses design-system components and tokens; works on a phone width.
- Copy is clear to a medical student, not to the developer.

## 5. Write the review

- Start with the verdict: approve, approve with nits, or request changes.
- Each blocking comment says what to change and why, with file:line.
- Separate blocking from non-blocking (`nit:`).
- If you used an AI tool, end the comment with a note saying so.
