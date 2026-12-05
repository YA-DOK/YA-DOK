# AI Tutor, AI Evaluator & Pediatric RAG — Setup and Usage Guide

This document explains how the newly implemented **Pediatric RAG**, **AI Tutor**, and **AI Evaluator** work and how to run them in VS Code on the `develop` branch.

---

## 1. Architecture Overview

### 1.1 Pediatric RAG (`backend/app/ai/rag/`)
- **Primary Medical Sources Indexed (`data/knowledge/`):**
  1. **Pediatric Textbook:** *Clinical Cases in Paediatrics* (Nasser Gamal, New Edition, 1997) — `clinical-cases-paediatrics.chunks.jsonl` (142 page-indexed chunks, pp. 1–116).
  2. **Clinical Guideline:** *WHO IMCI Chart Booklet* (World Health Organization, March 2014) — `who-imci-chart-booklet.chunks.jsonl` (161 page-indexed chunks, pp. 1–79).
- **Why Page-Aware BM25 JSONL (and Swappable Protocol):**
  - Preserves **100% exact source title, source type (`textbook` vs `guideline`), chapter/section, page start/end (`p. X` / `pp. X–Y` or `"page unavailable"`), and verbatim passages**.
  - Resilient to OCR spelling variations (British/American folding: `paediatrics`/`pediatrics`, `diarrhoea`/`diarrhea`, `dyspnoea`/`dyspnea`).
  - Zero external vector DB latency or API keys required to run locally, while `KnowledgeRetriever` protocol allows swapping in `pgvector` later without changing Tutor or Evaluator code.
- **Adding More Books or Guidelines Later:**
  ```bash
  cd backend
  python -m app.ai.rag.build \
    --input /path/to/new_book_or_guideline.pdf \
    --source-id nelson-part-2 \
    --source-type textbook \
    --title "Nelson Textbook of Pediatrics - Part 2"
  ```

### 1.2 Real-Time AI Tutor (`backend/app/ai/tutor/`)
- **Runs ONLY during active training simulations** (automatically disabled in `test` assessment mode, paused sessions, or completed sessions).
- **Situation A (Action-Triggered):** Detects premature investigations ordered before history/examination, exam before history in stable patients, repeated orders, unindicated tests, or premature diagnosis submission.
- **Situation B (Configurable Inactivity):** Uses context-dependent inactivity thresholds (`TUTOR_INTRO_INACTIVITY_SECONDS`, `TUTOR_HISTORY_INACTIVITY_SECONDS`, `TUTOR_EXAM_INACTIVITY_SECONDS`, `TUTOR_DIAGNOSIS_INACTIVITY_SECONDS`) so learners are never interrupted simply for reading or thinking briefly.
- **Clinical Safety Rule:** Automatically detects IMCI general danger signs and critical vitals (lethargy, convulsions, cyanosis, severe respiratory distress, SpO₂ < 90%) and **never advises delaying stabilization/assessment to complete routine history**.
- **Output Guards:** Max 1–2 short sentences (English & Arabic), zero textbook/guideline citations or page numbers, zero diagnosis/answer-key leaks, and session-scoped deduplication.
- **UI (`frontend/components/simulation/AITutorBanner.tsx`):** Compact glass notification bar at the top of the simulation screen using existing `ydok-v2-glass` styling.

### 1.3 Post-Simulation AI Evaluator (`backend/app/ai/examiner/`)
- **Runs ONLY after simulation completion** (`GET /api/v1/simulation/sessions/{session_id}/evaluation`).
- **Body Interact-Style Action Audit:** Evaluates every recorded simulation event in chronological sequence:
  - Caregiver History Questions (`history_taking`)
  - Physical Examinations (`physical_examination`)
  - Laboratory Tests (`laboratory_tests`)
  - Diagnostic Imaging (`imaging`)
  - Initial Treatments & Management Plan (`treatments_and_management`)
  - Reassessments / Duplicate Orders (`reassessment`)
  - **Final Diagnosis (`final_diagnosis`)** — always recorded and graded as a `critical` priority action.
- **Case-Specific Priority & Status:**
  - Priorities: `critical`, `high`, `medium`, `low` (computed from case blueprint relevance, abnormality, vital status, and emergency context — not merely category).
  - Statuses: `approved`, `partially_approved` (including right test at wrong time), `not_approved`, `unnecessary`, `not_applicable`.
- **Verified Evidence Citations:** Every evaluated action and missed essential action attaches real passages from *Clinical Cases in Paediatrics* and/or *WHO IMCI Chart Booklet* with exact chapter/section and page number (never invented).
- **Supabase Persistence:** Stored in `simulation_evaluations` (`backend/app/models/simulation_evaluation.py` + Alembic migration `f07_0001_simulation_evaluations.py`).
- **UI (`frontend/components/simulation/AIEvaluatorReport.tsx`):** Rendered inside the completion modal / completed session view alongside `F05ClinicalReview`.

---

## 2. Running Locally in VS Code

### Step 1: Apply Database Migration (when using PostgreSQL / Supabase)
```bash
cd backend
alembic upgrade head
```

### Step 2: Start the Backend
```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### Step 3: Start the Frontend
```bash
cd frontend
npm install
npm run dev
```

### Step 4: Run Tests
```bash
cd backend
pytest tests/test_tutor_and_evaluator.py -v
```
