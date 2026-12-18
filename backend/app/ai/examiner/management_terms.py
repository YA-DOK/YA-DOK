"""Management concepts named in a plan, in English, Arabic or Egyptian Arabic.

The rules-only check compares the student's plan with the case's expected
management steps word by word, which never matches an Arabic plan ("حجز،
أوكسجين، أموكسيسيلين") nor a concrete plan against generic steps ("escalate
care", "assess oxygenation").  Both sides are reduced to the same concepts.
"""
from __future__ import annotations

import re

from .history_topics import _normalize

# concept -> words that name it (English stems, Arabic after _normalize)
_CONCEPTS: dict[str, tuple[str, ...]] = {
    "admission": ("admit", "admission", "hospitali", "ward", "icu", "picu", "escalat", "refer",
                  "حجز", "احجز", "دخول", "تنويم", "مستشفي", "رعايه", "تحويل"),
    "oxygen": ("oxygen", "o2", "spo2", "oxygenation", "nasal cannula", "اكسجين", "اوكسجين"),
    "antibiotic": ("antibiotic", "amoxicillin", "ampicillin", "ceftriaxone", "cefotaxime", "gentamicin",
                   "co-amoxiclav", "augmentin", "مضاد حيوي", "مضادات حيويه", "اموكسيسيلين",
                   "اموكسيسلين", "سيفترياكسون", "امبيسيلين"),
    "fluids": ("fluid", "hydration", "ors", "iv fluid", "dehydrat", "محاليل", "سوائل", "جفاف"),
    "antipyretic": ("paracetamol", "acetaminophen", "ibuprofen", "antipyretic", "fever control",
                    "باراسيتامول", "خافض", "بروفين"),
    "monitoring": ("monitor", "reassess", "observe", "observation", "vital signs", "متابعه", "ملاحظه",
                   "مراقبه"),
}
_ARABIC = re.compile(r"[\u0600-\u06FF]")


def management_concepts(text: str) -> set[str]:
    lowered = (text or "").lower()
    arabic = _normalize(text or "") if _ARABIC.search(text or "") else ""
    found: set[str] = set()
    for concept, words in _CONCEPTS.items():
        for w in words:
            hit = (w in arabic) if _ARABIC.search(w) else re.search(rf"\b{re.escape(w)}", lowered)
            if hit:
                found.add(concept)
                break
    return found
