"""Evaluator citations: blueprint-driven, case-topic scoped, no wrong fallback.

Regression for the first local run (2026-12-18): every action, Arabic or
English, cited the same p.14 chunk labelled "Bronchial Asthma".
"""
from __future__ import annotations

import asyncio

import pytest

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.references import ReferenceFinder, english_words, item_query
from app.ai.rag.retriever import get_retriever
from tests.test_examiner_phase1 import load_session

PNEUMONIA = "Community-acquired pneumonia pneumonia community-acquired pneumonia"


@pytest.fixture(scope="module")
def finder():
    return ReferenceFinder(get_retriever(), PNEUMONIA, age_months=18)


def test_topic_chapters_for_pneumonia(finder):
    assert finder.topic_chapters["clinical-cases-paediatrics"] == {"Pneumonia and Empyema"}
    imci = finder.topic_chapters["who-imci-chart-booklet"]
    assert any("Cough or Difficult Breathing" in t for t in imci)
    assert finder.diagnosis_words == "pneumonia"


def test_item_query_is_english_and_ignores_student_words():
    assert english_words("عندها fever من إمتى") == "fever"
    item = {"label": "Oxygen Saturation", "teaching_point": "Interpret in context."}
    assert item_query(item) == "Oxygen Saturation"
    assert "Interpret" in item_query(item, teaching=True)
    assert item_query(None, "fasting_glucose") == "fasting glucose"


def test_oxygen_saturation_cites_imci_pulse_oximetry(finder):
    hit = finder.find("Oxygen Saturation", "physical_examination")[0]
    assert hit.chunk.source_id == "who-imci-chart-booklet"
    assert "oxygen saturation" in hit.passage.lower()


def test_single_shared_word_is_not_a_reference(finder):
    # "fasting" stems to "fast" (as in "fast breathing"): not about glucose.
    assert finder.find("fasting glucose", "laboratory_tests") == []


def test_treatment_never_cites_a_history_page(finder):
    for hit in finder.find("treatment pneumonia", "treatments_and_management", limit=3):
        assert hit.chunk.source_type != "textbook" or hit.chunk.section == "Treatment and management"


def test_reused_passage_loses_rank():
    f = ReferenceFinder(get_retriever(), PNEUMONIA, age_months=18)
    hit = f.find("history fever cough breathing", "history_taking")[0]
    assert f.used[hit.chunk.chunk_id] == 1
    # The same query again never repeats the passage: another one, or none
    # (unreadable passages are not quoted, so there may be no second one).
    again = f.find("history fever cough breathing", "history_taking")
    assert not again or again[0].passage != hit.passage


def test_session_references_stay_in_case_chapters():
    session, bp = load_session()
    report = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))
    finder = ReferenceFinder(get_retriever(), PNEUMONIA, age_months=18)
    refs = [r for a in report.evaluated_actions for r in a.references]
    refs += [r for m in report.missed_critical_and_high_actions for r in m.references]
    refs += report.diagnosis_evaluation.references
    assert refs, "expected at least some citations"
    for ref in refs:
        assert ref.chapter in finder.topic_chapters[ref.source_id], (ref.chapter, ref.page_label)
        assert "Asthma" not in (ref.chapter or "")
    assert len({r.chunk_id for r in refs}) >= 5


def test_cbc_is_quoted_from_investigations_and_no_passage_repeats():
    session, bp = load_session()
    report = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))
    actions = report.evaluated_actions + report.missed_critical_and_high_actions
    cbc = next(a for a in report.evaluated_actions if "CBC" in a.action_name)
    textbook = [r for r in cbc.references if r.source_type == "textbook"]
    assert all(r.section == "Investigations" for r in textbook)
    passages = [r.supporting_passage.strip() for a in actions for r in a.references]
    assert len(passages) == len(set(passages))
    for a in actions:
        for r in a.references:
            if r.source_type == "guideline":
                assert len(r.supporting_passage) <= 400  # chart tables: best lines only
