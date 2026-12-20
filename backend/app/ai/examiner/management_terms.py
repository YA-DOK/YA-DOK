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


# Expected steps that are assessments ("Promptly assess breathing effort and
# oxygenation") are done when the student examined those things before the plan.
_ASSESS_STEP = re.compile(r"^\s*(?:promptly |rapidly |urgently |immediately )?(?:re-?)?"
                          r"(?:assess|evaluate|check|measure|examine)\b", re.IGNORECASE)
# concept -> (words in the step, words in a done examination / asked history topic)
_ASSESS_CONCEPTS: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "breathing": (re.compile(r"breathing effort|work of breathing|respiratory (?:effort|distress|rate)", re.IGNORECASE),
                  re.compile(r"work of breathing|respiratory rate|retraction|recession|breathing", re.IGNORECASE)),
    "oxygenation": (re.compile(r"oxygenation|oxygen saturation|spo2|saturation|hypox", re.IGNORECASE),
                    re.compile(r"spo2|oxygen saturation|pulse ox", re.IGNORECASE)),
    "stability": (re.compile(r"clinical stability|overall (?:clinical )?(?:stability|condition)|vital signs"
                             r"|ha?emodynamic", re.IGNORECASE),
                  re.compile(r"heart rate|pulse rate|blood pressure|capillary refill|temperature", re.IGNORECASE)),
    "hydration": (re.compile(r"hydration|dehydration|oral fluids|fluid intake|tolerate (?:oral|fluids|feeds)", re.IGNORECASE),
                  re.compile(r"hydration|capillary refill|mucous|skin turgor|fontanel", re.IGNORECASE)),
}


def _concept_done(concept: str, done: list[str]) -> bool:
    if any(_ASSESS_CONCEPTS[concept][1].search(d) for d in done):
        return True
    # Hydration from the history alone needs both intake and urine output.
    return concept == "hydration" and all(
        any(re.search(w, d, re.IGNORECASE) for d in done) for w in (r"feeding|intake", r"urine"))


def is_assessment_step(step: str) -> bool:
    """"Assess / evaluate / check ..." steps: done at the bedside, never by writing a plan."""
    return bool(_ASSESS_STEP.search(step or ""))


def assessment_steps_done(steps: list[str], done: list[str]) -> list[str]:
    """Expected assessment steps whose every named concept appears among ``done``
    (examination names and asked history topics, before the plan)."""
    out: list[str] = []
    for step in steps:
        if not _ASSESS_STEP.search(step):
            continue
        concepts = [c for c, (in_step, _) in _ASSESS_CONCEPTS.items() if in_step.search(step)]
        if concepts and all(_concept_done(c, done) for c in concepts):
            out.append(step)
    return out
