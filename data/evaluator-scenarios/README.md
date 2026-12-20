# Evaluator scenario bank

42 scripted student sessions of case SYN-PED-RESP-001 (`backend/app/ai/examiner/scenarios.py`),
each with the outcome a clinician expects: Egyptian Arabic, MSA, English and Franco-Arabic,
different openings, information the caregiver volunteers, bundled questions, skipped vital
signs, unindicated tests, right / wrong / unsafe / missing plans and diagnoses.

From `backend/`:

| Command | What it checks |
|---|---|
| `python -m app.ai.examiner.scenario_bank` | the live AI judge (`EVALUATOR_JUDGE_MODEL`) |
| `... --record ../data/evaluator-scenarios/recordings/<model>.json` | live, and keeps the raw replies |
| `... --replay <file>` | recorded replies, offline |
| `... --rules` | the provisional rules-only report |
| `... --oracle` | a scripted perfect judge: our code around the model |

Done bar (READY line): history / communication / examination items >= 95%, critical errors,
diagnosis and plan 100%.

`recordings/*.json` are replayed by `tests/test_evaluator_scenario_bank.py`, so a code change
that breaks how real model replies are read fails CI without any network call.

`SYN-PED-RESP-001.blueprint.json` is a snapshot of the case, so the bank does not depend on the
database.
