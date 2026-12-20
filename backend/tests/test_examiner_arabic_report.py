"""Report in the UI language (decision 2026-12-18): Arabic UI -> simple MSA.

Every sentence the evaluator writes from a template must come out in Arabic;
only item names and case-authored text (labels, teaching points) stay English.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner.i18n_ar import translate
from tests.test_examiner_judge import FIRST_RUN_VERDICT, FakeJudge
from tests.test_examiner_phase1 import load_session

ARABIC = re.compile(r"[\u0600-\u06FF]")


def report(lang, *, judge=None, plan=None, diagnosis=None):
    session, bp = load_session()
    if plan is not None:
        session.treatment_plan = plan
    if diagnosis is not None:
        session.diagnosis = diagnosis
    service = AIEvaluatorService(judge_llm=judge)
    return asyncio.run(service.evaluate_session(session, full_blueprint=bp, language=lang))


VARIANTS = {
    "first_run": {},
    "plan_and_judge": {"judge": FakeJudge({**FIRST_RUN_VERDICT, "diagnosis": {"verdict": "correct"}}),
                       "plan": "Admit, oxygen, IV ampicillin", "diagnosis": "التهاب رئوي"},
    "partial_plan": {"plan": "assess breathing effort and oxygenation, give paracetamol"},
}


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_every_template_sentence_is_arabic(variant):
    r = report("ar", **VARIANTS[variant])
    assert r.language == "ar"
    must_be_arabic = [
        r.clinical_competency_band, r.summary_feedback, *r.strengths, *r.areas_for_improvement,
        r.diagnosis_evaluation.explanation,
        *(b.label for b in r.category_breakdown),
        *(d.label for d in r.domain_scores),
        *(i.label for d in r.domain_scores if d.domain == "communication" for i in d.items),
        *(c.message for c in r.critical_errors), *(f.message for f in r.review_flags),
    ]
    for a in r.evaluated_actions:
        # Diagnosis and management "expected" fields hold the case's own text.
        if a.action_category not in ("final_diagnosis", "treatments_and_management"):
            must_be_arabic.append(a.expected_status)
        must_be_arabic += [a.clinical_context, a.clinical_importance, a.explanation]
        if a.timing_note:
            must_be_arabic.append(a.timing_note)
        if a.action_category in ("history_taking", "final_diagnosis", "treatments_and_management"):
            must_be_arabic.append(a.action_name)
    for m in r.missed_critical_and_high_actions:
        if m.action_category == "history_taking":
            must_be_arabic.append(m.action_name)
    untranslated = [t for t in must_be_arabic if t and not ARABIC.search(t)]
    assert untranslated == []
    # Explanations begin with the Arabic sentence (teaching points may follow in English).
    for a in r.evaluated_actions:
        assert ARABIC.match(a.explanation.strip()[0]) or a.explanation.startswith("'"), a.explanation


def test_english_report_is_unchanged_and_scores_match():
    en, ar = report("en"), report("ar")
    assert en.language == "en" and not ARABIC.search(en.summary_feedback)
    assert en.overall_score_percent == ar.overall_score_percent
    assert [d.score_percent for d in en.domain_scores] == [d.score_percent for d in ar.domain_scores]
    assert en.passed == ar.passed


def test_translate_keeps_case_text():
    text = "Relevant pediatric history question addressing fever. Ask about fever duration, severity and medications."
    out = translate(text)
    assert out.startswith("سؤال تاريخ مرضي مناسب عن: fever.")
    assert out.endswith("Ask about fever duration, severity and medications.")
    assert translate("Overall clinical score: 77.3% (Not Passed — Safety-Critical Error).") == (
        "الدرجة الإكلينيكية الكلية: 77.3% (غير ناجح بسبب خطأ حرج).")
    assert translate("Overall clinical score: 45.4% (Unsatisfactory — Critical Gaps Identified).") == (
        "الدرجة الإكلينيكية الكلية: 45.4% (أداء غير مُرضٍ، توجد ثغرات مهمة).")


def test_item_names_are_labels_not_ids_and_arabic_in_arabic():
    import asyncio

    from app.ai.examiner import AIEvaluatorService
    from tests.test_examiner_phase1 import load_session

    session, bp = load_session()
    en = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))
    ar = asyncio.run(AIEvaluatorService().evaluate_session(
        session, full_blueprint=bp, language="ar"))
    names = [i.label for d in en.domain_scores for i in d.items] + [m.action_name for m in en.missed_critical_and_high_actions]
    assert not [n for n in names if "_" in n], names
    assert "Respiratory rate" in names
    ar_names = [i.label for d in ar.domain_scores for i in d.items]
    assert "معدل التنفس" in ar_names and "الشكوى الرئيسية" in ar_names
    assert all("introduction" not in a.clinical_context for a in en.evaluated_actions)
