"""Arabic final diagnoses are matched like English ones (2026-12-18)."""
from __future__ import annotations

import pytest

from app.ai.examiner.diagnosis_terms import english_diagnosis_terms, matches_synonym
from app.ai.examiner.service import _match_diagnosis

EXPECTED = "Community-acquired pneumonia"
SYNONYMS = ["pneumonia", "community-acquired pneumonia", "التهاب رئوي", "التهاب الرئة"]
DIFFS = ["Bronchiolitis", "Croup", "Foreign Body Aspiration"]


@pytest.mark.parametrize("submitted", [
    "التهاب رئوي",
    "الالتهاب الرئوي",
    "التهاب رئوى مكتسب من المجتمع",
    "التهاب في الرئة",
    "Pneumonia",
    "community acquired pneumonia right lower lobe",
    "عندها pneumonia",
])
def test_correct_diagnosis_in_any_language_is_approved(submitted):
    status, _ = _match_diagnosis(submitted, EXPECTED, DIFFS, SYNONYMS)
    assert status == "approved"


def test_arabic_differential_is_partial():
    status, expl = _match_diagnosis("التهاب الشعيبات", EXPECTED, DIFFS, SYNONYMS)
    assert status == "partially_approved"
    assert "التهاب الشعيبات" in expl


def test_wrong_arabic_diagnosis_is_not_approved():
    status, _ = _match_diagnosis("التهاب سحائي", EXPECTED, DIFFS, SYNONYMS)
    assert status == "not_approved"


def test_arabic_without_blueprint_synonyms_scores_like_english():
    arabic, _ = _match_diagnosis("التهاب رئوي", EXPECTED, DIFFS, [])
    english, _ = _match_diagnosis("pneumonia", EXPECTED, DIFFS, [])
    assert arabic == english != "not_approved"


def test_glossary_terms():
    assert english_diagnosis_terms("التهاب سحائي") == ["meningitis"]
    assert english_diagnosis_terms("نزلة معوية مع جفاف") == ["gastroenteritis", "dehydration"]
    assert english_diagnosis_terms("fever") == []
    assert matches_synonym("التهاب الرئة", SYNONYMS) == "التهاب الرئة"
    assert matches_synonym("رئة", SYNONYMS) is None
