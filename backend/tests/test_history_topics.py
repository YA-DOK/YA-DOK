"""Bilingual history-topic glossary used by the evaluator until the Phase 3 judge."""
from __future__ import annotations

import pytest

from app.ai.examiner.history_topics import (
    item_topic,
    items_asked_by_question,
    topics_in_question,
)


@pytest.mark.parametrize("question,topics", [
    ("عندها fever من إمتى؟", {"fever"}),
    ("والحرارة وصلت كام؟", {"fever"}),
    ("هل في اي اعراض مصاحبه زي سخونية، ترجيع، إسهال، كحة، صعوبة في التنفس، طفح.؟",
     {"fever", "vomiting", "diarrhea", "cough", "breathing"}),
    ("الأكل والرضاعة، وعدد مرات البول (علامة جفاف).؟", {"feeding", "urine"}),
    ("أدوية، وحساسية، وأمراض في العيلة.؟", {"medications", "allergy", "family_history"}),
    ("Any allergies to medicines?", {"allergy", "medications"}),
    ("نفسها سريع؟", {"breathing"}),
    ("3ndha ka7a?", {"cough"}),
    # Not topics: timing words, the chief complaint, or "نفسها" meaning appetite.
    ("What brings you here today?", set()),
    ("بدأت إمتى وبتزيد ولا لأ؟", set()),
    ("نفسها مسدودة عن الأكل؟", {"feeding"}),
])
def test_topics_in_question(question, topics):
    assert topics_in_question(question) == topics


def test_item_topics_from_id_and_category():
    assert item_topic({"id": "breathing_difficulty", "category": "breathing"}) == "breathing"
    assert item_topic({"id": "allergies", "category": "allergy"}) == "allergy"
    assert item_topic({"id": "onset_duration", "category": "onset_duration"}) is None
    assert item_topic({"id": "chief_complaint", "category": "chief_complaint"}) is None


def test_items_asked_by_question():
    items = {"fever": {"id": "fever", "category": "fever"}, "cough": {"id": "cough", "category": "cough"},
             "onset_duration": {"id": "onset_duration", "category": "onset_duration"}}
    assert items_asked_by_question("عندها fever من إمتى؟", items) == ["fever"]
