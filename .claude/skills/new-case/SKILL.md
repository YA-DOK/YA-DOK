---
name: new-case
description: Use when adding a new clinical case to YA-DOK or migrating a v3.2/v4 case to Blueprint v5, from a hospital record, a clinician's notes, or a synthetic fixture.
---

# Add or migrate a case (Blueprint v5)

The contract is `backend/app/schemas/case_blueprint_v5.py`; the human spec is
`docs/blueprint/BLUEPRINT_V5.md`. Read both before starting.

## Inputs you need

- The source: a de-identified hospital record, a clinician's notes, or an
  existing v3.2 / v4 JSON file.
- Who the reviewing clinician is (their name goes in `authored_by` /
  `review.reviewed_by`, never invented).

If the source still contains a name, national ID, file number, hospital name or
exact date, **stop** and ask for a de-identified copy. Do not de-identify by
guessing.

## Steps

1. **Pick the id.** `case_id` = `PEDS_<SETTING>_<TOPIC>_<NNN>`, e.g.
   `PEDS_OPD_GASTRO_002`. File goes in `data/cases/v5/<case_id>.json`.
   Synthetic test-only cases go in `backend/tests/fixtures/blueprint_v5/`.
2. **Copy facts, do not write dialogue.** History facts are short neutral
   English statements a caregiver could know ("Stools are watery, about six a
   day"). The patient agent turns them into Egyptian Arabic. Only
   `persona.opening_line` is written in Arabic.
3. **Evidence on every fact.**
   - From the record: `origin: "record"` + `source_ref_id` + `page` or `column`.
   - From the clinician: `origin: "clinician_authored"` + `authored_by`.
   - Filled in by an AI to complete the case: `origin: "ai_proposed"`. Allowed
     in drafts only. The validator blocks `approved` while any remain.
4. **Disclosure.** For each history fact set `disclosure`:
   `volunteered` (said in the opening), `on_open_question`,
   `on_direct_question`, or `on_specific_question` (only if asked precisely).
5. **Relevance and skills.** Set `relevance` (`essential`, `helpful`,
   `optional`; `not_indicated` for investigations only) and one or more
   `skills` from the global taxonomy. Leave `relevance: null` if the clinician
   has not rated it; the validator blocks approval until it is set.
6. **Physiology (optional but valuable).** If the patient should change over
   time or with treatment, add `physiology.states` and `transitions`
   (e.g. worsens after 20 minutes without ORS; improves after
   `mgmt_ors_plan_b`). State overrides may only target exam finding ids.
7. **Assessment.** `final_diagnosis` with `leak_terms` (words the patient must
   never say), 3 to 6 `differentials`, each with `why_not` and `fact_ids` from
   this case, `red_flags`, and `expected_management` that references
   `management_actions`.
8. **Standards.** Link the IMCI classification or other framework in
   `meta.standards` and reference it from learning objectives.
9. **Validate.**

   ```bash
   cd backend
   python -c "import json,sys; from app.schemas.case_blueprint_v5 import CaseBlueprintV5; CaseBlueprintV5.model_validate(json.load(open(sys.argv[1]))); print('ok')" ../data/cases/v5/<case_id>.json
   pytest -q tests/test_case_blueprint_v5.py
   ```

10. **Review.** Open a PR with `review.status: "in_review"`. The clinician
    approves in review; only then set `approved`, `approved_by`, `approved_at`.

## Migrating from v3.2 / v4

| v3.2 / v4 | v5 |
| --- | --- |
| `history_items[].facts` / `clinical_history[]` | `history[]`, one fact per item |
| `volunteer_on_open_question: true` | `disclosure: "on_open_question"` |
| `known: false` | `status: "unknown_to_respondent"` |
| `exam_items[]` / `physical_examination[]` | `examination[]` |
| `investigations[]` + `imaging[]` / `investigations.{laboratory,imaging,other}` | `investigations[]` with `category` |
| `ground_truth.final_diagnosis` | `assessment.final_diagnosis` |
| `ground_truth.distractors[]` / `educational_content.differential_candidates[]` | `assessment.differentials[]` |
| `origin: "authored"` | `origin: "clinician_authored"` |
| `educational_content.hint_content[]` | `education.hints[]` |

Anything you cannot map: keep it out and add a line to `meta.review.flags`.
