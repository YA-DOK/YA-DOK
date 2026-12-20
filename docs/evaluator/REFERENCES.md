# AI Evaluator: references

This is every source the AI Evaluator relies on. For each one it gives what the evaluator uses it for and where the rule lives in the code. When a rule or a source changes, update this file in the same pull request.

Status labels:
- **Source**: the rule is taken from a published source.
- **Design**: the rule is our own design choice. It still needs faculty confirmation.

## 1. Knowledge base (the books in Supabase)

These are stored in the `knowledge_sources`, `knowledge_chunks` and `knowledge_passages` tables. They are ingested with `python -m app.ai.rag.ingest --all`, and the chunk files are in `data/knowledge/`.

| Source id | Book | Used for | Link |
| --- | --- | --- | --- |
| `who-pocket-book-hospital-care-children` | WHO. *Pocket Book of Hospital Care for Children*, 2nd edition, 2013. ISBN 978-92-4-154837-3 | Reference quotes, and the first-line treatment the judge checks the plan against | [WHO publication page](https://www.who.int/publications/i/item/9789241548373) · [NCBI Bookshelf](https://www.ncbi.nlm.nih.gov/books/NBK154447/) |
| `who-imci-chart-booklet` | WHO. *Integrated Management of Childhood Illness (IMCI) Chart Booklet*, March 2014 | Reference quotes: assessment and classification charts | [WHO publication page](https://www.who.int/publications/m/item/integrated-management-of-childhood-illness---chart-booklet-(march-2014)) |
| `clinical-cases-paediatrics` | Nasser Gamal. *Clinical Cases in Paediatrics*, new edition, 1997 (OCR of the team's copy) | Reference quotes: history, examination and investigations | Print only (the team's copy) |

Students see only quotes that a reviewer has approved in the `reference_library` table. The code is in `backend/app/ai/examiner/reference_library.py`.

When an admin publishes a case, its items that have no approved quote are handled by themselves: the book search and the selector model propose quotes, and the AI reviewer approves the ones it is sure of (`REFERENCE_AUTO_PROPOSE_ON_PUBLISH`, `reference_automation.py`). Admins can approve, change, replace or reject any quote at any time on the review page (`/dashboard/admin/references`).

## 2. Fixed rules in the code

| Rule | Status | Source | Code |
| --- | --- | --- | --- |
| Communication: greet, introduce yourself, confirm the patient's identity (name and age), open with an open question, use plain language | Source | Kurtz SM, Silverman JD. The Calgary-Cambridge Referenced Observation Guides. *Med Educ* 1996;30(2):83-89. [doi:10.1111/j.1365-2923.1996.tb00724.x](https://doi.org/10.1111/j.1365-2923.1996.tb00724.x) | `matrix.py`, `judge.py` |
| Critical: respiratory rate not counted in a child with cough or difficult breathing | Source | WHO IMCI Chart Booklet 2014 (the "cough or difficult breathing" assessment classifies pneumonia by breathing rate); WHO Pocket Book 2013, ch. 4 | `matrix.py` |
| Critical: oxygen saturation never measured in a respiratory case | Source | WHO Pocket Book 2013, ch. 4 and ch. 10 (pulse oximetry, oxygen therapy) | `matrix.py` |
| Critical: a danger-sign examination missed when the child has the sign | Source | WHO IMCI Chart Booklet 2014 (general danger signs) | `matrix.py` |
| Critical: an item the case marks `critical_if_missed` | Case author | The case blueprint (reviewed by a clinician) | `matrix.py` |
| Critical: no diagnosis submitted | Design | — | `matrix.py` |
| Critical: codeine or tramadol under 12 years | Source | [FDA Drug Safety Communication, April 2017](https://www.fda.gov/Drugs/DrugSafety/ucm549679.htm); [EMA PRAC, 2013](https://www.ema.europa.eu/en/news/prac-recommends-restricting-use-codeine-when-used-pain-relief-children) | `drug_safety.py` |
| Critical: aspirin under 16 years (Reye's syndrome) | Source | MHRA / BNF for Children; [RCPCH Reye's syndrome](https://reyessyndrome.rcpch.ac.uk/about-reyes-syndrome/causes/) | `drug_safety.py` |
| Critical: promethazine under 2 years | Source | FDA boxed warning, 2004 ([PubMed 15972879](https://pubmed.ncbi.nlm.nih.gov/15972879/)) | `drug_safety.py` |
| Critical: over-the-counter cough and cold medicines under 2 years | Source | [FDA Public Health Advisory, January 2008](https://webarchive.library.unt.edu/eot2008/20080916165810/http:/www.fda.gov/cder/drug/advisory/cough_cold_2008.htm) | `drug_safety.py` |
| Critical: loperamide under 2 years | Source | FDA labeling ([drug monograph](https://www.drugs.com/monograph/loperamide.html)); WHO: no antidiarrhoeal drugs for children with acute diarrhoea (Pocket Book 2013, ch. 5) | `drug_safety.py` |
| Critical: a harmful thing written in the plan (contraindicated drug, dangerous dose, dangerous route) | Design (applied against the sources above) | The judge reports it with a quote, and the code verifies the quote | `judge.py` |
| Plan: first-line treatment and route for the child's severity (for example, oral amoxicillin for non-severe pneumonia) | Source | WHO Pocket Book 2013, section 4.2 (pneumonia) | `judge.py` (`plan_verdict_from_checks`) |
| Plan: treatment the child does not need (for example, admission or oxygen in non-severe pneumonia) gives "partly appropriate" | Source | WHO Pocket Book 2013, section 4.2 and ch. 10 (oxygen indications) | `judge.py` |

## 3. Scoring design

| Item | Status | Basis |
| --- | --- | --- |
| The 6 domains (communication, history, examination, investigations, diagnosis, management) | Design, based on a source | They follow the OSCE station structure. Harden RM et al. Assessment of clinical competence using objective structured examination. *BMJ* 1975;1(5955):447-451. [doi:10.1136/bmj.1.5955.447](https://doi.org/10.1136/bmj.1.5955.447) |
| Weights 15 / 25 / 15 / 15 / 20 / 10 | Design | Agreed in the team on 2026-12-11. They follow the usual OSCE practice of giving history-taking the largest share. They are not taken from a published rubric, and they are a setting, not fixed code. |
| Pass mark 60% with no critical error | Design (provisional) | To be set by a standard-setting method, such as modified Angoff or borderline regression. See Pell G, Fuller R, Homer M, Roberts T. How to measure the quality of the OSCE: AMEE Guide No. 49. *Med Teach* 2010;32(10):802-811. [doi:10.3109/0142159X.2010.507716](https://doi.org/10.3109/0142159X.2010.507716) |

## 4. AI models

| Job | Model | Setting |
| --- | --- | --- |
| Virtual patient | `LLM_MODEL` | `.env` |
| Evaluator judge and report translation | `openai/gpt-6-luna` (OpenRouter) | `EVALUATOR_JUDGE_MODEL` |
| Reference search by meaning | `baai/bge-m3` (OpenRouter). Chen J et al., BGE M3-Embedding, 2024, [arXiv:2402.03216](https://arxiv.org/abs/2402.03216) | knowledge settings |
| Reference line selection | judge model unless set | `REFERENCE_SELECTOR_MODEL` |
| Reference reviewer | `openai/gpt-6.3-astra` | `REFERENCE_REVIEWER_MODEL` |

## 5. Open items (need a clinician or the faculty)

- Confirm the weights and set the pass mark by modified Angoff (3-5 paediatricians).
- Confirm the critical-error list, and extend the age-limited drug list.
- Write a detailed expected management plan for each case.
