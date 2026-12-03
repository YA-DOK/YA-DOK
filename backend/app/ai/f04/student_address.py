"""Conservative local address hints, not verified gender identity.

Only a small explicit list of first-name spellings is used. Unknown or shared
names get neutral phrasing. Never send a profile name to the model.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

AddressStyle = Literal["masculine", "feminine", "neutral"]


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = "".join(c for c in value if not unicodedata.combining(c))
    return value.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ـ": ""}))


_MALE = frozenset(_normalize(x) for x in (
    "أحمد", "محمد", "محمود", "أشرف", "عمر", "علي", "يوسف", "كريم", "مصطفى",
    "خالد", "حسام", "مجدي", "مروان", "عمرو", "حسن", "حسين", "طارق", "ياسين", "إبراهيم",
    "عبدالله", "عبدالرحمن", "عبدالعزيز", "خالد", "زياد", "سيف", "أدهم", "مالك",
    "ahmed", "ahmad", "mohamed", "mohammed", "muhammad", "mahmoud", "ashraf", "omar", "amr",
    "ali", "youssef", "yousef", "yusuf", "karim", "kareem", "mostafa", "mustafa", "khaled",
    "hossam", "hussam", "magdy", "magdi", "marwan", "hassan", "hussein", "tarek", "tariq",
    "yassin", "yaseen", "ibrahim", "abdullah", "abdelrahman", "abdulrahman", "ziad", "zeyad", "seif", "adham", "malek",
))
_FEMALE = frozenset(_normalize(x) for x in (
    "مريم", "سارة", "ساره", "بسملة", "بسمله", "فاطمة", "فاطمه", "آية", "ايه", "آلاء",
    "منة", "منه", "هاجر", "ياسمين", "شهد", "جنى", "رحمة", "رحمه", "دينا", "دعاء",
    "أسماء", "اسماء", "هدى", "سلمى", "ندى", "ملك", "ريم", "روان", "إسراء", "زينب",
    "sara", "sarah", "mariam", "maryam", "basmala", "basmalah", "fatma", "fatima", "aya", "ayah", "alaa",
    "menna", "mena", "hager", "hajar", "yasmine", "yasmin", "shahd", "jana", "rahma", "dina", "doaa",
    "asmaa", "asma", "hoda", "salma", "nada", "malak", "reem", "rawan", "esraa", "zainab", "zeinab",
))
# Commonly shared/ambiguous spellings, including transliterations.
_AMBIGUOUS = frozenset(_normalize(x) for x in (
    "نور", "إسلام", "رضا", "أمل", "صفاء", "إحسان", "جهاد", "إيمان", "علاء", "آلاء",
    "nour", "noor", "nur", "islam", "eslam", "reda", "rida", "amal", "safaa", "ihsan", "ehsan", "jihad", "gehad", "eman", "iman", "alaa", "mena", "malak",
))


def address_from_name(full_name: str | None) -> AddressStyle:
    if not isinstance(full_name, str) or not full_name.strip():
        return "neutral"
    # Do not interpret arbitrary text, titles, or email addresses as a name.
    tokens = full_name.strip().split()
    if not 1 <= len(tokens) <= 12 or len(full_name) > 255:
        return "neutral"
    if any(not all(c.isalpha() or unicodedata.combining(c) or c == "ـ" for c in t) for t in tokens):
        return "neutral"
    first = _normalize(tokens[0])
    if first in _AMBIGUOUS or (first in _MALE and first in _FEMALE):
        return "neutral"
    if first in _MALE:
        return "masculine"
    if first in _FEMALE:
        return "feminine"
    return "neutral"


def address_policy(style: AddressStyle | None) -> str:
    common = ("\nSTUDENT ADDRESS: This is a grammatical address hint only, not a patient fact. "
              "Do not infer gender from the patient or question. Do not use ambiguous direct pronouns "
              "such as hadretak/hadretik. Keep the clinical facts and question coverage unchanged. ")
    if style == "masculine":
        return common + "If a title is natural, use Egyptian Arabic يا دكتور. Use it sparingly, not in every response."
    if style == "feminine":
        return common + "If a title is natural, use Egyptian Arabic يا دكتورة. Use it sparingly, not in every response."
    return common + "Use neutral sentences without gendered titles or direct gendered address."


def fixed_courtesy_address(reply: str, style: AddressStyle | None) -> str:
    # Only called on server-authored courtesy/identity templates, not arbitrary LLM text.
    if style is None or style == "masculine":
        return reply
    if style == "feminine":
        return re.sub(r"(?<!\w)يا دكتور(?!\w)", "يا دكتورة", reply).replace("، اتفضل.", "، اتفضلي.")
    return re.sub(r"\s+يا دكتور(?!\w)", "", reply).replace("، اتفضل.", ".")


def fixed_guard_address(reply: str, intent: str, style: AddressStyle | None) -> str:
    # Clinical guard intent and validation have already been decided. Only the
    # server-authored redirection is rendered differently, never history facts.
    if style is None:
        return reply
    if intent not in {"diagnosis_attempt", "management_attempt", "examination_request", "investigation_request"}:
        return reply
    title = {"masculine": " يا دكتور", "feminine": " يا دكتورة", "neutral": ""}[style]
    if intent == "diagnosis_attempt":
        return "التشخيص ده بيتحدد بعد الكشف" + title + "."
    if intent == "management_attempt":
        return "مش هقدر أحدد علاج أو جرعة، القرار الطبي بيتحدد بعد التقييم" + title + "."
    return fixed_courtesy_address(reply, style)
