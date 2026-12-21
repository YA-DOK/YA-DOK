# Case Blueprint v5

Status: **draft for clinician review**. Contract:
`backend/app/schemas/case_blueprint_v5.py`. Example (synthetic, engineering
only): `backend/tests/fixtures/blueprint_v5/synthetic_peds_opd_gastro_001.json`.
How to write one: `.claude/skills/new-case/SKILL.md`.

A blueprint holds **only case facts**. Chat behaviour, scoring weights and UI
text are global. Content is written in English; the patient agent speaks
Egyptian Arabic from those facts. Only `persona.opening_line` is in Arabic.

## Sections

| Section | Holds | Who sees it during a live session |
| --- | --- | --- |
| `meta` | Title, brief, setting, difficulty, duration, tags, standards (IMCI), sources, review workflow | Title, brief, setting, difficulty, duration |
| `patient` | Fictional name, age, sex, weight | Learner |
| `persona` | Who answers (mother, self...), language, emotion, health literacy, verbosity, opening line | Learner sees the opening line |
| `history[]` | One fact per item: category, text, present/absent/unknown, **disclosure** | Patient agent only |
| `examination[]` | Findings by system, vitals with units | Labels only (catalogue); finding after the learner examines |
| `investigations[]` | Labs, imaging, bedside tests, results, availability, turnaround | Labels only; results after ordering and turnaround |
| `management_actions[]` | Fluids, medication, procedures, advice, disposition | Labels only (catalogue) |
| `physiology` | Patient states and transitions triggered by time or actions | Through changed findings and the patient's words |
| `assessment` | Final diagnosis + leak terms, 3 to 6 differentials with why-not, red flags, expected management with time limits | Nobody until the session is complete |
| `education` | Learning objectives, debrief summary, hints, references | Hints in practice mode; the rest after completion |

## Fields every learnable item carries

| Field | Meaning |
| --- | --- |
| `id` | lowercase snake_case, unique across the whole case |
| `relevance` | `essential` (missing it is reported), `helpful`, `optional`, `not_indicated` (investigations only, counts against stewardship), or null until rated |
| `skills` | One or more of: history_taking, red_flag_recognition, physical_examination, investigation_stewardship, clinical_reasoning, diagnosis, management, communication, safety_netting |
| `teaching_point` | One line the debrief can use |
| `evidence` | At least one: `record` (+ source and page/column), `clinician_authored` (+ author), or `ai_proposed` (drafts only) |

## Disclosure policy (history)

| Value | The patient says it when... |
| --- | --- |
| `volunteered` | In the opening, unprompted |
| `on_open_question` | Asked "tell me more", "anything else?" |
| `on_direct_question` | Asked about the topic ("does he have fever?") |
| `on_specific_question` | Asked precisely ("how many wet diapers today?") |

This replaces the hard-coded question rules in the old patient agent.

## Physiology

States override exam findings (by exam id). Transitions fire on
`time_elapsed`, `action_taken` (a management action or investigation id), or
`action_missing_after` (action not done within N minutes). Example: some
dehydration worsens if ORS is not started within 20 minutes and improves once
it is.

## Approval rules (enforced by the validator)

A case can be `approved` only if: approver and date are set, it is anonymized,
there are no open review flags, every item has a relevance, no evidence is
`ai_proposed`, and no source is synthetic.

## Questions for the clinician review

1. Is the skill list right for pediatric undergraduate assessment? Anything to
   add (e.g. growth and development, nutrition counselling)?
2. Are four disclosure levels enough, or do we need "only if the learner shows
   empathy" for sensitive history?
3. For physiology, which pediatric presentations most need a deteriorating
   patient (dehydration, respiratory distress, sepsis, convulsions)?
4. Should expected management carry time limits for all emergency cases?
5. Which Egyptian curriculum or standards documents should `meta.standards`
   reference besides WHO IMCI?
