"""Arabic names of common paediatric diagnoses, for matching a submitted diagnosis.

Students write the final diagnosis in Arabic, English or both.  The evaluator's
matcher compares English words, so Arabic names found here are translated to
their English term before matching.  A case can add its own synonyms in the
blueprint (``ground_truth.final_diagnosis.leak_terms``); those are checked first.
"""
from __future__ import annotations

import re

from .history_topics import _normalize

# Arabic (any common spelling) -> English diagnosis words.
_ARABIC_DIAGNOSES: dict[str, tuple[str, ...]] = {
    "pneumonia": ("التهاب رئوي", "التهاب الرئه", "التهاب بالرئه", "التهاب في الرئه", "نزله شعبيه حاده",
                  "التهاب رئوي مكتسب من المجتمع", "الالتهاب الرئوي", "نيمونيا"),
    "bronchopneumonia": ("التهاب شعبي رئوي", "التهاب رئوي شعبي"),
    "bronchiolitis": ("التهاب الشعيبات", "التهاب القصيبات", "التهاب الشعب الدقيقه"),
    "asthma": ("ربو", "الربو", "ازمه ربو", "حساسيه صدر", "ازمه صدريه"),
    "croup": ("خانوق", "الخانوق", "التهاب الحنجره"),
    "gastroenteritis": ("نزله معويه", "التهاب معدي معوي", "التهاب المعده والامعاء"),
    "diarrhea": ("اسهال", "الاسهال"),
    "dehydration": ("جفاف", "الجفاف"),
    "meningitis": ("التهاب سحائي", "الالتهاب السحائي", "التهاب السحايا", "حمي شوكيه"),
    "sepsis": ("تسمم دم", "تسمم الدم", "انتان دم", "انتان الدم", "انتان"),
    "urinary tract infection": ("التهاب مسالك بوليه", "التهاب المسالك البوليه", "عدوي بوليه"),
    "otitis media": ("التهاب الاذن الوسطي", "التهاب الودن الوسطي", "التهاب ودن"),
    "tonsillitis": ("التهاب اللوز", "التهاب اللوزتين"),
    "febrile seizure": ("تشنج حراري", "تشنجات حراريه", "تشنج حمي"),
    "malnutrition": ("سوء تغذيه", "سوء التغذيه"),
    "anemia": ("انيميا", "فقر دم", "فقر الدم"),
    "thalassemia": ("ثلاسيميا", "انيميا البحر المتوسط"),
    "nephrotic syndrome": ("متلازمه نفروزيه", "المتلازمه الكلويه", "نيفروتيك"),
    "glomerulonephritis": ("التهاب كبيبات الكلي", "التهاب الكلي الحاد"),
    "rheumatic fever": ("حمي روماتيزميه", "الحمي الروماتيزميه"),
    "diabetic ketoacidosis": ("حماض كيتوني سكري", "غيبوبه سكر", "حماض كيتوني"),
    "measles": ("حصبه", "الحصبه"),
    "malaria": ("ملاريا", "الملاريا"),
}


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w)(?:ال|وال|و|ب|بال)?{re.escape(phrase)}(?!\w)", text) is not None


def _one_edit_apart(a: str, b: str) -> bool:
    """True when a and b differ by at most one inserted, deleted or changed letter."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
        j += 1
    return edits + (len(b) - j) <= 1


def _contains_typo(text: str, phrase: str) -> bool:
    """``phrase`` (8+ letters) in ``text`` with one typing slip ("لتهاب رئوي")."""
    if len(phrase) < 8:
        return False
    words = text.split()
    n = len(phrase.split())
    for k in range(len(words) - n + 1):
        window = " ".join(words[k:k + n])
        for prefix in ("", "ال"):
            if window.startswith(prefix) and _one_edit_apart(window[len(prefix):], phrase):
                return True
    return False


def english_diagnosis_terms(submitted: str) -> list[str]:
    """English diagnosis words for Arabic names found in ``submitted`` (one typo tolerated)."""
    text = _normalize(submitted or "")
    found: list[str] = []
    # Longest phrases first so "التهاب رئوي شعبي" wins over "التهاب رئوي".
    pairs = sorted(
        ((_normalize(ar), en) for en, names in _ARABIC_DIAGNOSES.items() for ar in names),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    for phrase, english in pairs:
        if english not in found and (_contains(text, phrase) or _contains_typo(text, phrase)):
            found.append(english)
            text = text.replace(phrase, " ")
    return found


def matches_synonym(submitted: str, synonyms: list[str]) -> str | None:
    """The blueprint synonym that ``submitted`` contains, if any (any script)."""
    text = _normalize(submitted or "")
    for synonym in sorted(synonyms, key=len, reverse=True):
        norm = _normalize(synonym)
        if len(norm) >= 4 and (_contains(text, norm) or _contains_typo(text, norm)):
            return synonym
    return None
