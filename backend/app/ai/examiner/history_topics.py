"""Bilingual history-topic matching for the evaluator (interim, deterministic).

A history item counts as *asked* when the student's own question names its topic,
in English, Arabic or Arabizi ("عندها fever من إمتى؟", "في حساسية؟"). This adds
credit only; it never removes coverage that the patient's cited facts give.

This is a small, case-agnostic glossary of common pediatric history topics, not a
per-case rule. Timing words ("when", "امتى") are deliberately absent because they
attach to every symptom. A semantic coverage judge (Phase 3) will replace this.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

# topic -> (words naming the blueprint item, words naming the topic in a question)
_TOPICS: dict[str, tuple[frozenset[str], tuple[str, ...]]] = {
    "fever": (
        frozenset({"fever", "temperature", "pyrexia"}),
        ("fever", "fevers", "febrile", "temperature", "temp",
         "سخونيه", "سخونه", "سخونيات", "حراره", "حمي",
         "so5ona", "sokhoneya", "sokhnia", "s5ona", "7arara"),
    ),
    "cough": (
        frozenset({"cough"}),
        ("cough", "coughs", "coughing", "كحه", "كح", "بتكح", "بيكح", "سعال", "ka7a", "ke7a", "kohha"),
    ),
    "breathing": (
        frozenset({"breathing", "dyspnea", "dyspnoea", "respiratory", "wheeze", "wheezing"}),
        ("breathing", "breathe", "breath", "dyspnea", "dyspnoea", "shortness of breath", "wheeze",
         "wheezing", "تنفس", "التنفس", "تنفسها", "تنفسه", "نهجان", "بتنهج",
         "بينهج", "ضيق نفس", "صفير", "تزييق", "كرشه"),
    ),
    "allergy": (
        frozenset({"allergy", "allergies", "allergic"}),
        ("allergy", "allergies", "allergic", "حساسيه", "7asaseya", "hasaseya"),
    ),
    "vomiting": (
        frozenset({"vomiting", "vomit", "emesis"}),
        ("vomit", "vomits", "vomiting", "throwing up", "ترجيع", "بترجع", "بيرجع", "قيء", "قئ",
         "استفراغ", "targe3"),
    ),
    "diarrhea": (
        frozenset({"diarrhea", "diarrhoea", "stool", "stools"}),
        ("diarrhea", "diarrhoea", "loose stool", "loose stools", "اسهال", "es-hal", "eshal"),
    ),
    "feeding": (
        frozenset({"feeding", "intake", "appetite", "nutrition", "diet"}),
        ("feeding", "feed", "feeds", "eating", "appetite", "breastfeeding", "drinking", "fluids",
         "اكل", "الاكل", "بتاكل", "بياكل", "رضاعه", "الرضاعه", "بترضع", "بيرضع", "شرب", "بتشرب",
         "بيشرب", "سوايل"),
    ),
    "urine": (
        frozenset({"urine", "urinary", "diaper", "diapers", "micturition"}),
        ("urine", "urination", "urinating", "pee", "diaper", "diapers", "nappies",
         "بول", "البول", "بيبي", "تبول", "حفاضه", "حفاضات", "حفاض", "بامبرز"),
    ),
    "immunization": (
        frozenset({"immunization", "immunisation", "vaccination", "vaccinations", "vaccine", "vaccines"}),
        ("vaccine", "vaccines", "vaccinated", "vaccination", "vaccinations", "immunization",
         "immunisation", "immunizations", "shots", "تطعيم", "تطعيمات", "لقاح", "لقاحات", "ta3timat"),
    ),
    "medications": (
        frozenset({"medication", "medications", "drug", "drugs"}),
        ("medication", "medications", "medicine", "medicines", "drugs", "ادويه", "دوا", "دواء"),
    ),
    "family_history": (
        frozenset({"family"}),
        ("family history", "family", "العيله", "العائله", "عيلتكم", "حد في العيله"),
    ),
    "past_history": (
        frozenset({"past", "chronic", "previous"}),
        ("past medical", "medical history", "chronic", "previous illness", "admitted", "admission",
         "hospitalized", "hospitalised", "امراض مزمنه", "مرض مزمن", "اتحجزت", "اتحجز",
         "دخلت المستشفي", "دخل المستشفي"),
    ),
}

# Arabic clitics that may be attached to a topic word: و ف ب ك ل + optional ال, and
# possessive or plural endings.
_AR_PREFIX = r"(?:[وفبكل]?(?:ال)?|لل)"
_AR_SUFFIX = r"(?:ها|ه|هم|ات|اتها|ك)?"


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    for src, dst in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه"), ("ـ", "")):
        text = text.replace(src, dst)
    return " ".join(text.split())


def _pattern(term: str) -> str:
    norm = _normalize(term)
    if re.search(r"[\u0600-\u06FF]", norm):
        return rf"(?<![\w]){_AR_PREFIX}{re.escape(norm)}{_AR_SUFFIX}(?![\w])"
    return rf"(?<![\w]){re.escape(norm)}(?![\w])"


# "نفسها" means "her breath" but also "her appetite / she wants" ("نفسها مسدودة",
# "نفسها تاكل"), so it names breathing only when not followed by those words.
_EXTRA: dict[str, tuple[str, ...]] = {
    "breathing": (r"(?<![\w])و?نفس(?:ها|ه)(?!\s+(?:مسدود|مفتوح|في|تاكل|ياكل|تشرب|يشرب))(?![\w])",),
}

_QUESTION_PATTERNS: dict[str, re.Pattern[str]] = {
    topic: re.compile("|".join([_pattern(t) for t in terms] + list(_EXTRA.get(topic, ()))))
    for topic, (_, terms) in _TOPICS.items()
}


def topics_in_question(question: str) -> set[str]:
    """History topics the student's question names explicitly."""
    text = _normalize(question)
    return {topic for topic, pattern in _QUESTION_PATTERNS.items() if pattern.search(text)}


def item_topic(item: dict[str, Any]) -> str | None:
    """The glossary topic of a blueprint history item, from its id and category words."""
    words = set(re.split(r"[\W_]+", f"{item.get('id', '')} {item.get('category', '')}".lower())) - {""}
    for topic, (item_words, _) in _TOPICS.items():
        if words & item_words:
            return topic
    return None


def items_asked_by_question(question: str, history_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """Blueprint history item ids whose topic the question names."""
    asked = topics_in_question(question)
    if not asked:
        return []
    return [hid for hid, item in history_by_id.items() if item_topic(item) in asked]
