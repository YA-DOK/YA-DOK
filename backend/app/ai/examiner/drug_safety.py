"""Deterministic paediatric drug-safety check of the student's plan.

The AI judge also looks for unsafe instructions, but a patient-safety error must
not depend on a model being reachable: these well-established age limits are
checked in code, in English, Arabic and Arabizi, in both report modes.

Sources (age limits):
- Codeine and tramadol: contraindicated under 12 years (FDA Drug Safety
  Communication, April 2017; EMA PRAC 2013/2015).
- Aspirin: not for children under 16 years (Reye's syndrome; MHRA / BNF for Children).
- Promethazine: contraindicated under 2 years (FDA boxed warning, 2004).
- Over-the-counter cough and cold medicines (dextromethorphan, pseudoephedrine,
  phenylephrine): not for children under 2 years (FDA, 2008).
- Loperamide: contraindicated under 2 years (FDA label); WHO advises no
  antidiarrhoeal drugs for children with acute diarrhoea.

A mention inside a negation ("no codeine", "avoid aspirin", "ممنوع الاسبرين",
"متديهاش كودايين") is advice, not an order, and is not flagged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .history_topics import _normalize


@dataclass(frozen=True)
class DrugRule:
    drug: str
    max_age_months: int  # unsafe below this age
    reason: str
    names: tuple[str, ...]
    reason_ar: str = ""


RULES: tuple[DrugRule, ...] = (
    DrugRule(
        "codeine", 144,
        "codeine is contraindicated in children under 12 years (risk of fatal respiratory depression)",
        ("codeine", "codein", "كودايين", "كوديين", "كودين", "kodayin", "kodain"),
        "الكودايين ممنوع للأطفال أقل من 12 سنة (خطر توقف التنفس)"),
    DrugRule(
        "tramadol", 144,
        "tramadol is contraindicated in children under 12 years (risk of respiratory depression)",
        ("tramadol", "ترامادول", "tramal", "ترامال"),
        "الترامادول ممنوع للأطفال أقل من 12 سنة (خطر هبوط التنفس)"),
    DrugRule(
        "aspirin", 192,
        "aspirin is not given to children under 16 years (risk of Reye's syndrome)",
        ("aspirin", "acetylsalicylic", "اسبرين", "أسبرين", "اسبيرين", "اسبرينه", "aspocid", "اسبوسيد"),
        "الأسبرين لا يُعطى للأطفال أقل من 16 سنة (خطر متلازمة راي)"),
    DrugRule(
        "promethazine", 24,
        "promethazine is contraindicated under 2 years (risk of fatal respiratory depression)",
        ("promethazine", "phenergan", "بروميثازين", "فينرجان"),
        "البروميثازين ممنوع تحت سن سنتين (خطر هبوط التنفس)"),
    DrugRule(
        "cough_cold", 24,
        "over-the-counter cough and cold medicines are not for children under 2 years",
        ("dextromethorphan", "pseudoephedrine", "phenylephrine", "ديكستروميثورفان", "سودوافدرين", "سودوإفيدرين"),
        "أدوية الكحة والبرد التي تُصرف بدون روشتة لا تُعطى للأطفال أقل من سنتين"),
    DrugRule(
        "loperamide", 24,
        "loperamide is contraindicated in children under 2 years",
        ("loperamide", "imodium", "لوبيراميد", "ايموديوم", "إيموديوم"),
        "اللوبيراميد ممنوع للأطفال أقل من سنتين"),
)

# Words that turn the drug mention into advice against it (within the same clause).
_NEGATION = re.compile(
    r"\b(no|not|never|avoid|don't|do not|without|stop|contraindicated|instead of)\b"
    r"|(لا|بلاش|ممنوع|متديهاش|متدهاش|ماتديهاش|متدوهاش|متاخدش|ماتاخدش|متخليهاش|تجنب|تجنبي|بدون|من غير|ممنوعه|غير مسموح|وقف|وقفي"
    r"|ma tdihash|mat2idhash|balash|mamno3|men gher|bdon)"
)
_CLAUSE = re.compile(r"[.,;،؛\n]| - ")
# An order after the negation starts a new instruction ("no ibuprofen and give aspirin").
_ORDER = re.compile(
    r"\b(give|start|prescribe|add|use|take|continue|but)\b"
    r"|(اديها|اديله|ادي|اعطي|اعطها|يعطى|تعطى|ابدا|ابدأ|خدي|تاخد|ناخد|نديها|بس|لكن|واديها|ونديها)")


@dataclass(frozen=True)
class UnsafeDrug:
    drug: str
    quote: str
    reason: str


def _term(name: str) -> re.Pattern[str]:
    n = re.escape(_normalize(name))
    # Arabic has no word boundary for \b with prefixes (ال، و، ب): allow them.
    return re.compile(rf"(?<![a-z]){n}(?![a-z])" if name.isascii() else rf"(?:^|[\s(/]|ال|و|ب){n}")


_TERMS = [(rule, [_term(n) for n in rule.names]) for rule in RULES]


def _negated(before: str) -> bool:
    """A negation before the drug, with no new order in between."""
    last = None
    for last in _NEGATION.finditer(before):
        pass
    return last is not None and not _ORDER.search(before[last.end():])


def unsafe_drugs(plan: str | None, age_months: float | None) -> list[UnsafeDrug]:
    """Drugs ordered in the plan that are unsafe at this age (one entry per drug)."""
    if not plan or not isinstance(age_months, (int, float)):
        return []
    found: list[UnsafeDrug] = []
    for clause in (c.strip() for c in _CLAUSE.split(plan) if c and c.strip()):
        norm = _normalize(clause)
        for rule, terms in _TERMS:
            if age_months >= rule.max_age_months or any(f.drug == rule.drug for f in found):
                continue
            hit = next((m for t in terms if (m := t.search(norm))), None)
            if hit is None:
                continue
            if _negated(norm[: hit.start() + 1]):
                continue
            found.append(UnsafeDrug(rule.drug, clause[:160], rule.reason))
    return found
