"""Student-facing names of case items, in English and Arabic.

Blueprint history items carry an id and a category but no label, and the
simulation records exams/orders by id ("respiratory_rate"); the report must
never show those raw keys.  Arabic names keep the usual English abbreviation
in brackets where students know it that way (CBC, CRP, SpO2).
"""
from __future__ import annotations

import re
from typing import Any

# id or category -> (English, Arabic)
ITEM_LABELS: dict[str, tuple[str, str]] = {
    # history
    "chief_complaint": ("Chief complaint", "الشكوى الرئيسية"),
    "onset_duration": ("Onset and duration", "بداية الأعراض ومدتها"),
    "onset": ("Onset and duration", "بداية الأعراض ومدتها"),
    "fever": ("Fever", "الحرارة"),
    "cough": ("Cough", "الكحة"),
    "breathing_difficulty": ("Difficulty breathing", "صعوبة التنفس"),
    "breathing": ("Difficulty breathing", "صعوبة التنفس"),
    "feeding": ("Feeding and intake", "الأكل والرضاعة"),
    "urine_output": ("Urine output", "كمية البول"),
    "hydration": ("Hydration", "حالة السوائل"),
    "immunization": ("Immunization", "التطعيمات"),
    "vaccination": ("Immunization", "التطعيمات"),
    "birth_history": ("Birth history", "تاريخ الولادة"),
    "development": ("Growth and development", "النمو والتطور"),
    "allergies": ("Allergies", "الحساسية"),
    "allergy": ("Allergies", "الحساسية"),
    "medications": ("Medications", "الأدوية"),
    "family_history": ("Family history", "التاريخ العائلي"),
    "past_history": ("Past medical history", "التاريخ المرضي السابق"),
    "contacts": ("Sick contacts", "مخالطة مرضى"),
    "vomiting": ("Vomiting", "القيء"),
    "diarrhea": ("Diarrhoea", "الإسهال"),
    "convulsions": ("Convulsions", "التشنجات"),
    "danger_signs": ("General danger signs", "علامات الخطر العامة"),
    # examination
    "temperature": ("Body temperature", "درجة الحرارة"),
    "respiratory_rate": ("Respiratory rate", "معدل التنفس"),
    "heart_rate": ("Heart rate", "معدل ضربات القلب"),
    "blood_pressure": ("Blood pressure", "ضغط الدم"),
    "oxygen_saturation": ("Oxygen saturation (SpO2)", "نسبة الأكسجين (SpO2)"),
    "chest_auscultation": ("Chest auscultation", "سماع الصدر"),
    "work_of_breathing": ("Work of breathing", "مجهود التنفس"),
    "general_appearance": ("General appearance", "المظهر العام"),
    "capillary_refill": ("Capillary refill", "زمن امتلاء الشعيرات"),
    "weight": ("Weight", "الوزن"),
    # investigations
    "cbc": ("Complete blood count (CBC)", "صورة دم كاملة (CBC)"),
    "crp": ("C-reactive protein (CRP)", "بروتين سي التفاعلي (CRP)"),
    "chest_xray": ("Chest X-ray", "أشعة على الصدر"),
    "blood_culture": ("Blood culture", "مزرعة دم"),
    "fasting_glucose": ("Fasting glucose", "سكر صائم"),
    "electrolytes": ("Electrolytes", "الأملاح"),
    "urinalysis": ("Urine analysis", "تحليل بول"),
}

_BY_ENGLISH = {en.lower(): ar for en, ar in ITEM_LABELS.values()}


def _humanize(raw: str) -> str:
    text = re.sub(r"[_\s]+", " ", raw).strip()
    return text[:1].upper() + text[1:] if text else raw


def item_label(item_id: str, item: dict[str, Any] | None = None) -> str:
    """English display name of a case item: our table, then the blueprint label."""
    for key in (item_id, str((item or {}).get("category") or "")):
        if key in ITEM_LABELS:
            return ITEM_LABELS[key][0]
    label = str((item or {}).get("label") or "").strip()
    return label or _humanize(item_id)


def display_name(item: dict[str, Any] | None, recorded_name: str) -> str:
    """Name of an exam or order as the student should read it."""
    if item and item.get("id"):
        return item_label(str(item["id"]), item)
    return item_label(recorded_name)


def arabic_label(english: str) -> str | None:
    """Arabic name for an English label produced by ``item_label``; None if unknown."""
    return _BY_ENGLISH.get(english.strip().lower())
