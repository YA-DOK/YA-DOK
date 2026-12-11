"""Universal Blueprint Compatibility & Normalization Layer.

Allows the simulation engine (F03), AI Patient Chat & Voice (F04 / Point 06),
Clinical Tools & Vitals (F05), Real-Time AI Tutor (F06), and Post-Simulation
AI Evaluator (F07) to run seamlessly on:
- Legacy Case Blueprint v3.2
- New Case Blueprint v4.0 (`case_blueprint_v4.0_template.json`)
- Future or customized blueprint templates (`v4.x`, `v5.x`, extra fields,
  null optional fields, renamed aliases, or human-entered Supabase JSONB).

Security invariant:
- Student-facing session snapshots (`adapt_for_session_snapshot`) ALWAYS use an
  explicit allowlist and strip `ground_truth`, `diagnosis_leak_terms`,
  `expected_management`, and `differential_candidates`.
"""
from __future__ import annotations

import math
import re
from copy import deepcopy
from typing import Any

_MAX_F04_FACT_CHARS = 330
_MAX_F04_FACTS = 115
_MAX_F04_TOTAL_CHARS = 15000
_RESERVED_FACT_IDS = {"demographic_age", "demographic_sex", "demographic_age__0", "demographic_sex__0"}

_NEGATION_PREFIX_RE = re.compile(
    r"^\s*(?:no\b|not\b|none\b|denies\b|negative\b|free\b|without\b|absent\b|لا\s|مفيش|مافيش|بدون|عدم\s)",
    re.IGNORECASE,
)

_VITAL_SPEC: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("temperature", "Temperature", "°C", ("temperature", "temp", "body_temperature", "fever_temp")),
    ("heart_rate", "Heart Rate", "bpm", ("heart_rate", "hr", "pulse", "pulse_rate")),
    ("respiratory_rate", "Respiratory Rate", "breaths/min", ("respiratory_rate", "rr", "respiration_rate")),
    ("blood_pressure", "Blood Pressure", "mmHg", ("blood_pressure", "bp")),
    ("spo2", "SpO₂", "%", ("spo2", "sp_o2", "oxygen_saturation", "o2_saturation", "sat")),
    ("weight", "Weight", "kg", ("weight", "weight_kg", "body_weight")),
    ("height", "Height", "cm", ("height", "height_cm", "length", "length_cm")),
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _clean_str(value: Any, max_len: int = 2000) -> str | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    text = str(value).strip()
    return text[:max_len] if text else None


def _safe_id(raw_id: Any, prefix: str, index: int, used: set[str]) -> str:
    candidate = ""
    if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool):
        candidate = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw_id).strip()).strip("_").lower()
    if not candidate or len(candidate) < 2 or candidate in _RESERVED_FACT_IDS:
        candidate = f"{prefix}_{index:03d}"
    if not candidate[0].isalpha():
        candidate = f"{prefix}_{candidate}"
    candidate = candidate[:72]
    base = candidate
    suffix = 2
    while candidate in used or candidate in _RESERVED_FACT_IDS:
        candidate = f"{base[:66]}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def parse_flexible_number(value: Any, *, kind: str = "generic") -> float | None:
    """Parse clean numbers as well as human-entered clinical strings (e.g. '2 k 250 g', '31. 5')."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    txt = value.strip()
    if not txt:
        return None

    # Handle composite kg + gram strings such as "2 kllio 250 g" or "3 k 300 g"
    if kind == "weight":
        kg_g = re.search(
            r"([0-9]+(?:\.[0-9]+)?)\s*(?:kg|kilo|kllio|k)\b[^0-9]*([0-9]{2,4})\s*(?:g|gm|gram|grams)?\b",
            txt,
            re.IGNORECASE,
        )
        if kg_g:
            return round(float(kg_g.group(1)) + float(kg_g.group(2)) / 1000.0, 3)

    # Collapse spaces around decimal point: "31. 5" -> "31.5"
    compact = re.sub(r"(\d)\s*\.\s*(\d)", r"\1.\2", txt)
    if compact.endswith("%"):
        compact = compact[:-1].strip()
    m = re.search(r"[-+]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", compact)
    if not m:
        return None
    try:
        num = float(m.group(0))
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def parse_flexible_int(value: Any) -> int | None:
    num = parse_flexible_number(value)
    if num is None:
        return None
    return int(round(num))


def _normalize_sex(raw: Any) -> str | None:
    txt = (_clean_str(raw, 40) or "").casefold()
    if txt in ("male", "m", "boy", "ذكر", "ولد"):
        return "male"
    if txt in ("female", "f", "girl", "أنثى", "انثى", "بنت"):
        return "female"
    if txt in ("other",):
        return "other"
    return txt[:16] if txt and txt not in ("unknown", "not documented", "null", "none") else None


def _normalize_age(patient: dict[str, Any], raw_root: dict[str, Any]) -> tuple[int | None, str | None, dict[str, Any] | None]:
    """Return `(age_months_int, human_age_display, structured_age_dict)` across v3.2, v4.0, and custom shapes."""
    # 1) Structured object: {"value": 10, "unit": "days"}
    age_obj = patient.get("age")
    if isinstance(age_obj, dict):
        val = parse_flexible_number(age_obj.get("value"))
        unit = (_clean_str(age_obj.get("unit"), 24) or "months").casefold().rstrip("s")
        if val is not None and val >= 0:
            unit_plural = {
                "hour": ("hours", val / (24.0 * 30.4375)),
                "hr": ("hours", val / (24.0 * 30.4375)),
                "day": ("days", val / 30.4375),
                "d": ("days", val / 30.4375),
                "week": ("weeks", val / 4.345),
                "wk": ("weeks", val / 4.345),
                "month": ("months", val),
                "mo": ("months", val),
                "year": ("years", val * 12.0),
                "yr": ("years", val * 12.0),
            }.get(unit, ("months", val))
            u_name, months_float = unit_plural
            months_int = max(0, min(1440, int(round(months_float))))
            val_fmt = f"{int(val)}" if float(val).is_integer() else f"{val:g}"
            display = f"{val_fmt} {u_name[:-1] if val == 1 else u_name}"
            return months_int, display, {"value": val, "unit": u_name}

    # 2) Legacy or flat numeric fields: age_months / age_years / age_days
    if patient.get("age_months") is not None:
        m_val = parse_flexible_number(patient.get("age_months"))
        if m_val is not None and m_val >= 0:
            m_int = max(0, min(1440, int(round(m_val))))
            return m_int, f"{m_int} months", {"value": m_val, "unit": "months"}

    if patient.get("age_years") is not None:
        y_val = parse_flexible_number(patient.get("age_years"))
        if y_val is not None and y_val >= 0:
            m_int = max(0, min(1440, int(round(y_val * 12.0))))
            val_fmt = f"{int(y_val)}" if float(y_val).is_integer() else f"{y_val:g}"
            return m_int, f"{val_fmt} years", {"value": y_val, "unit": "years"}

    if patient.get("age_days") is not None:
        d_val = parse_flexible_number(patient.get("age_days"))
        if d_val is not None and d_val >= 0:
            m_int = max(0, min(1440, int(round(d_val / 30.4375))))
            val_fmt = f"{int(d_val)}" if float(d_val).is_integer() else f"{d_val:g}"
            return m_int, f"{val_fmt} days", {"value": d_val, "unit": "days"}

    # 3) String or scalar in `patient.age` or `raw_root.age` (e.g. "10 days", "3 years", 24)
    raw_age = age_obj if not isinstance(age_obj, dict) else None
    if raw_age is None:
        raw_age = raw_root.get("age") or raw_root.get("patient_age")
    if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool) and raw_age >= 0:
        unit_hint = (_clean_str(patient.get("age_unit") or raw_root.get("age_unit"), 24) or "months")
        return _normalize_age({"age": {"value": raw_age, "unit": unit_hint}}, {})
    if isinstance(raw_age, str) and raw_age.strip():
        m = re.search(
            r"([0-9]+(?:\.[0-9]+)?)\s*(hours?|hrs?|days?|d|weeks?|wks?|months?|mos?|years?|yrs?)?",
            raw_age.strip(),
            re.IGNORECASE,
        )
        if m:
            unit_tok = m.group(2) or (_clean_str(patient.get("age_unit"), 24) or "months")
            return _normalize_age({"age": {"value": float(m.group(1)), "unit": unit_tok}}, {})

    return None, None, None


def _collect_relevance_map(raw: dict[str, Any]) -> dict[str, str]:
    rel_map: dict[str, str] = {}
    edu = _as_dict(raw.get("educational_content"))
    for entry in _as_list(edu.get("relevance_by_item_id")):
        if isinstance(entry, dict) and entry.get("item_id") and entry.get("relevance"):
            rel_map[str(entry["item_id"]).strip().casefold()] = str(entry["relevance"]).strip().lower()
    extra_map = raw.get("relevance_by_item_id") or edu.get("relevance_map") or raw.get("relevance_map")
    if isinstance(extra_map, dict):
        for k, v in extra_map.items():
            if k and isinstance(v, str):
                rel_map[str(k).strip().casefold()] = v.strip().lower()
    return rel_map


def _split_long_fact(text: str, max_chars: int = _MAX_F04_FACT_CHARS) -> list[str]:
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    parts: list[str] = []
    sentences = re.split(r"(?<=[.!?؟؛;\n])\s+", cleaned)
    buf = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(sent) > max_chars:
            if buf:
                parts.append(buf)
                buf = ""
            for i in range(0, len(sent), max_chars):
                chunk = sent[i : i + max_chars].strip()
                if chunk:
                    parts.append(chunk)
        elif not buf:
            buf = sent
        elif len(buf) + 1 + len(sent) <= max_chars:
            buf = f"{buf} {sent}"
        else:
            parts.append(buf)
            buf = sent
    if buf:
        parts.append(buf)
    return parts


def _normalize_history(
    raw: dict[str, Any],
    rel_map: dict[str, str],
    *,
    opening_line: str | None,
    short_brief: str | None,
    allow_minimal_fallback: bool,
) -> list[dict[str, Any]]:
    source_list: list[Any] = []
    if isinstance(raw.get("history_items"), list):
        source_list = raw["history_items"]
    elif isinstance(raw.get("clinical_history"), list):
        source_list = raw["clinical_history"]
    elif isinstance(raw.get("history"), list):
        source_list = raw["history"]
    elif isinstance(raw.get("history"), dict):
        h_dict = raw["history"]
        if isinstance(h_dict.get("facts"), list):
            source_list = h_dict["facts"]
        elif isinstance(h_dict.get("items"), list):
            source_list = h_dict["items"]
        else:
            source_list = [
                {"id": f"hist_{k}", "category": str(k), "text": v, "status": "present"}
                for k, v in h_dict.items()
                if isinstance(v, str) and v.strip()
            ]
    elif isinstance(raw.get("symptoms"), list):
        source_list = raw["symptoms"]

    used_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    total_facts = 0
    total_chars = 0

    for idx, entry in enumerate(source_list, start=1):
        if isinstance(entry, str) and entry.strip():
            entry = {"text": entry.strip(), "category": "clinical_history", "status": "present"}
        if not isinstance(entry, dict):
            continue

        raw_id = entry.get("id")
        item_id = _safe_id(raw_id, "hist", idx, used_ids)
        category = _clean_str(entry.get("category") or entry.get("domain") or entry.get("section"), 60) or "clinical_history"

        # Determine `known` across v3.2 (`known: bool`) and v4.0 (`status: present|absent|not_documented|uncertain`)
        status = (_clean_str(entry.get("status"), 30) or "").casefold()
        if isinstance(entry.get("known"), bool):
            known = entry["known"]
        elif status in ("present", "absent", "documented", "positive", "negative", "known"):
            known = True
        elif status in ("not_documented", "uncertain", "unknown", "missing"):
            known = False
        else:
            known = bool(entry.get("facts") or entry.get("text") or entry.get("fact") or entry.get("statement") or entry.get("value"))

        raw_facts: list[str] = []
        if isinstance(entry.get("facts"), list):
            for f in entry["facts"]:
                s = _clean_str(f, 2000)
                if s:
                    raw_facts.append(s)
        else:
            single = _clean_str(
                entry.get("text")
                or entry.get("fact")
                or entry.get("statement")
                or entry.get("description")
                or entry.get("value"),
                2000,
            )
            if single:
                timing = _clean_str(entry.get("timing") or entry.get("duration"), 120)
                if timing and timing.casefold() not in single.casefold():
                    single = f"{single} (Timing: {timing})"
                if status in ("absent", "negative") and not _NEGATION_PREFIX_RE.match(single):
                    single = f"Negative / absent: {single}"
                raw_facts.append(single)

        bounded_facts: list[str] = []
        for rf in raw_facts:
            for piece in _split_long_fact(rf):
                if total_facts >= _MAX_F04_FACTS or total_chars + len(piece) > _MAX_F04_TOTAL_CHARS:
                    break
                bounded_facts.append(piece)
                total_facts += 1
                total_chars += len(piece)

        if known and not bounded_facts:
            known = False

        lookup_key = str(raw_id or item_id).strip().casefold()
        relevance = _clean_str(entry.get("relevance"), 30) or rel_map.get(lookup_key) or rel_map.get(item_id.casefold())
        normalized.append({
            "id": item_id,
            "category": category,
            "known": known,
            "facts": bounded_facts,
            "volunteer_on_open_question": bool(
                entry.get("volunteer_on_open_question")
                or category.casefold() in ("chief_complaint", "complaint", "presenting_complaint")
            ),
            "relevance": relevance,
            "teaching_point": _clean_str(entry.get("teaching_point") or entry.get("rationale"), 500),
        })

    has_known = any(item["known"] and item["facts"] for item in normalized)
    if not has_known and allow_minimal_fallback:
        seed = opening_line or short_brief
        if seed:
            fallback_facts = _split_long_fact(seed)
            if fallback_facts:
                fid = _safe_id("chief_complaint_fallback", "hist", len(normalized) + 1, used_ids)
                normalized.append({
                    "id": fid,
                    "category": "chief_complaint",
                    "known": True,
                    "facts": fallback_facts[:2],
                    "volunteer_on_open_question": True,
                    "relevance": "essential",
                    "teaching_point": None,
                })
    return normalized


def _format_exam_value(value: Any, unit: str | None, label: str) -> tuple[Any, str | None]:
    if isinstance(value, dict):
        if "systolic" in value and "diastolic" in value:
            sys_v = parse_flexible_int(value.get("systolic"))
            dia_v = parse_flexible_int(value.get("diastolic"))
            if sys_v is not None and dia_v is not None:
                return f"{sys_v}/{dia_v}", _clean_str(value.get("unit"), 20) or unit or "mmHg"
        return _clean_str(value.get("text") or value.get("value"), 300), unit
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if ("spo2" in label.casefold() or "oxygen" in label.casefold() or unit == "%") and 0 < float(value) <= 1.0:
            return round(float(value) * 100.0, 1), unit or "%"
        return value, unit
    if isinstance(value, str):
        stripped = value.strip()
        bp_m = re.fullmatch(r"([0-9]{2,3})\s*/\s*([0-9]{2,3})", stripped)
        if bp_m:
            return f"{bp_m.group(1)}/{bp_m.group(2)}", unit or "mmHg"
        num = parse_flexible_number(stripped)
        if num is not None and re.fullmatch(r"[-+]?[0-9.\s%]+", stripped):
            if ("spo2" in label.casefold() or "oxygen" in label.casefold() or unit == "%") and 0 < num <= 1.0 and "%" not in stripped:
                num = round(num * 100.0, 1)
            return (int(num) if float(num).is_integer() else num), unit
    return value, unit


def _normalize_exams(
    raw: dict[str, Any],
    patient: dict[str, Any],
    rel_map: dict[str, str],
) -> list[dict[str, Any]]:
    source_list: list[Any] = []
    if isinstance(raw.get("exam_items"), list):
        source_list = list(raw["exam_items"])
    elif isinstance(raw.get("physical_examination"), list):
        source_list = list(raw["physical_examination"])
    elif isinstance(raw.get("examination"), list):
        source_list = list(raw["examination"])
    elif isinstance(raw.get("examination"), dict):
        ex_d = raw["examination"]
        if isinstance(ex_d.get("facts"), list) or isinstance(ex_d.get("items"), list):
            source_list = list(ex_d.get("facts") or ex_d.get("items") or [])
        else:
            source_list = [
                {"id": k, "system": k, "label": str(k).replace("_", " ").title(), "type": "exam", "finding": v}
                for k, v in ex_d.items()
                if v is not None
            ]
    elif isinstance(raw.get("physical_examination"), dict):
        source_list = [
            {"id": k, "system": k, "label": str(k).replace("_", " ").title(), "type": "exam", "finding": v}
            for k, v in raw["physical_examination"].items()
            if v is not None
        ]

    # Merge top-level `vitals` / `vital_signs` if supplied separately
    vitals_raw = raw.get("vitals") or raw.get("vital_signs")
    if isinstance(vitals_raw, dict):
        for canonical_id, default_label, default_unit, aliases in _VITAL_SPEC:
            for alias in aliases:
                if alias in vitals_raw and vitals_raw[alias] is not None:
                    source_list.append({
                        "id": canonical_id,
                        "system": "vitals",
                        "label": default_label,
                        "type": "vital",
                        "value": vitals_raw[alias],
                        "unit": default_unit,
                    })
                    break
    elif isinstance(vitals_raw, list):
        source_list.extend(vitals_raw)

    used_ids: set[str] = set()
    exams: list[dict[str, Any]] = []
    seen_vital_kinds: set[str] = set()

    for idx, entry in enumerate(source_list, start=1):
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        label = _clean_str(entry.get("label") or entry.get("name") or raw_id, 160) or f"Examination {idx}"
        item_id = _safe_id(raw_id or label, "exam", idx, used_ids)
        system = _clean_str(entry.get("system") or entry.get("category"), 60) or "general"
        ex_type = _clean_str(entry.get("type"), 40) or ("vital" if system.casefold() in ("vitals", "vital_signs") else "exam")

        status = (_clean_str(entry.get("status"), 30) or "documented").casefold()
        documented = status not in ("not_documented", "not_assessed", "unavailable", "unknown", "missing")

        unit = _clean_str(entry.get("unit"), 30)
        val, unit = _format_exam_value(entry.get("value") if documented else None, unit, f"{item_id} {label}")
        finding = _clean_str(entry.get("finding") or entry.get("text") or entry.get("result"), 1000) if documented else None
        if isinstance(val, str) and not finding and not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?(?:/[0-9]{1,3})?", val.strip()):
            finding = val
            val = None

        for canonical_id, _, _, aliases in _VITAL_SPEC:
            if item_id.casefold() in aliases or label.casefold().replace(" ", "_") in aliases:
                seen_vital_kinds.add(canonical_id)

        lookup_key = str(raw_id or item_id).strip().casefold()
        relevance = _clean_str(entry.get("relevance"), 30) or rel_map.get(lookup_key) or rel_map.get(item_id.casefold())
        exams.append({
            "id": item_id,
            "system": system,
            "label": label,
            "type": ex_type,
            "value": val,
            "unit": unit,
            "finding": finding,
            "abnormal": bool(entry.get("abnormal")) if entry.get("abnormal") is not None else False,
            "relevance": relevance,
            "teaching_point": _clean_str(entry.get("teaching_point"), 500),
        })

    # Ensure recorded patient weight/height are also accessible if not already in exam_items
    if patient.get("weight_kg") is not None and "weight" not in seen_vital_kinds:
        wid = _safe_id("weight", "exam", len(exams) + 1, used_ids)
        exams.append({
            "id": wid, "system": "vitals", "label": "Weight", "type": "vital",
            "value": patient["weight_kg"], "unit": "kg", "finding": None,
            "abnormal": False, "relevance": rel_map.get("weight"), "teaching_point": None,
        })
    if patient.get("height_cm") is not None and "height" not in seen_vital_kinds:
        hid = _safe_id("height", "exam", len(exams) + 1, used_ids)
        exams.append({
            "id": hid, "system": "vitals", "label": "Height", "type": "vital",
            "value": patient["height_cm"], "unit": "cm", "finding": None,
            "abnormal": False, "relevance": rel_map.get("height"), "teaching_point": None,
        })
    return exams


def _normalize_investigations_and_imaging(
    raw: dict[str, Any],
    rel_map: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_lab_items: list[Any] = []
    raw_img_items: list[Any] = []

    inv_root = raw.get("investigations")
    if isinstance(raw.get("case_investigation_items"), list):
        raw_lab_items.extend(raw["case_investigation_items"])
    elif isinstance(inv_root, list):
        raw_lab_items.extend(inv_root)
    elif isinstance(inv_root, dict):
        # v4.0 grouped investigations (`laboratory`, `imaging`, `other`, or any future sub-group!)
        has_v4_groups = any(
            isinstance(v, dict) and ("items" in v or "status" in v)
            for v in inv_root.values()
        )
        if has_v4_groups:
            for grp_name, grp_val in inv_root.items():
                items = grp_val.get("items") if isinstance(grp_val, dict) else grp_val
                if not isinstance(items, list):
                    continue
                if grp_name.casefold() in ("imaging", "radiology", "xray", "ultrasound"):
                    raw_img_items.extend(items)
                else:
                    raw_lab_items.extend(items)
        else:
            # Legacy flat dict `{"cbc": {"WBC": {"value": 15000}}}`
            for k, v in inv_root.items():
                if isinstance(v, dict):
                    rows = [
                        {"id": f"{k}_{rk}", "label": str(rk), **(rv if isinstance(rv, dict) else {"value": rv})}
                        for rk, rv in v.items()
                    ]
                    raw_lab_items.append({"id": k, "label": str(k), "results": rows})
                elif v is not None:
                    raw_lab_items.append({"id": k, "label": str(k), "report_text": str(v)})

    for extra_lab_key in ("laboratory", "labs", "other_investigations", "procedures"):
        val = raw.get(extra_lab_key)
        if isinstance(val, list):
            raw_lab_items.extend(val)
        elif isinstance(val, dict) and isinstance(val.get("items"), list):
            raw_lab_items.extend(val["items"])

    for extra_img_key in ("imaging", "radiology"):
        val = raw.get(extra_img_key)
        if isinstance(val, list):
            raw_img_items.extend(val)
        elif isinstance(val, dict) and isinstance(val.get("items"), list):
            raw_img_items.extend(val["items"])

    used_ids: set[str] = set()
    labs: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_lab_items, start=1):
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        label = _clean_str(entry.get("label") or entry.get("name") or raw_id, 160) or f"Investigation {idx}"
        item_id = _safe_id(raw_id or label, "inv", idx, used_ids)

        status = (_clean_str(entry.get("status"), 30) or "performed").casefold()
        res_status = (_clean_str(entry.get("result_status"), 30) or "available").casefold()
        available = status not in ("not_performed", "not_documented", "cancelled") and res_status not in (
            "not_available",
            "not_documented",
        )

        rows: list[dict[str, Any]] = []
        if available:
            for r_idx, r in enumerate(_as_list(entry.get("results")), start=1):
                if not isinstance(r, dict):
                    continue
                r_status = (_clean_str(r.get("status"), 30) or "available").casefold()
                if r_status in ("not_available", "not_documented") or r.get("value") is None:
                    continue
                rows.append({
                    "id": _clean_str(r.get("id"), 80) or f"{item_id}_r{r_idx}",
                    "label": _clean_str(r.get("label") or r.get("name"), 120) or label,
                    "value": r.get("value"),
                    "unit": _clean_str(r.get("unit"), 40),
                    "ref_range": _clean_str(r.get("ref_range") or r.get("reference_range"), 80),
                    "flag": _clean_str(r.get("flag"), 30),
                })
            # Support free-text lab/procedure summaries in v4.0 (`report_text` or scalar `value`/`finding`)
            if not rows:
                summary_val = _clean_str(
                    entry.get("report_text") or entry.get("finding") or entry.get("value") or entry.get("result"),
                    1000,
                )
                if summary_val is not None:
                    rows.append({
                        "id": f"{item_id}_summary",
                        "label": label,
                        "value": summary_val,
                        "unit": _clean_str(entry.get("unit"), 40),
                        "ref_range": _clean_str(entry.get("ref_range"), 80),
                        "flag": _clean_str(entry.get("flag"), 30),
                    })

        lookup_key = str(raw_id or item_id).strip().casefold()
        relevance = _clean_str(entry.get("relevance"), 30) or rel_map.get(lookup_key) or rel_map.get(item_id.casefold())
        labs.append({
            "id": item_id,
            "label": label,
            "relevance": relevance,
            "teaching_point": _clean_str(entry.get("teaching_point"), 500),
            "results": rows,
        })

    images: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_img_items, start=1):
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        label = _clean_str(entry.get("label") or entry.get("name") or raw_id, 160) or f"Imaging {idx}"
        item_id = _safe_id(raw_id or label, "img", idx, used_ids)

        status = (_clean_str(entry.get("status"), 30) or "performed").casefold()
        res_status = (_clean_str(entry.get("result_status") or entry.get("report_status"), 30) or "available").casefold()
        available = status not in ("not_performed", "not_documented") and res_status not in (
            "not_available",
            "not_documented",
        )

        report_text = _clean_str(entry.get("report_text") or entry.get("finding") or entry.get("result"), 2000) if available else None
        asset = _clean_str(entry.get("image_asset") or entry.get("asset_ref"), 1024) if available else None
        lookup_key = str(raw_id or item_id).strip().casefold()
        relevance = _clean_str(entry.get("relevance"), 30) or rel_map.get(lookup_key) or rel_map.get(item_id.casefold())

        images.append({
            "id": item_id,
            "label": label,
            "modality": _clean_str(entry.get("modality"), 60) or "imaging",
            "body_part": _clean_str(entry.get("body_part"), 80),
            "image_asset": asset,
            "report_status": "available" if (report_text or asset) else "not_available",
            "report_text": report_text,
            "relevance": relevance,
            "teaching_point": _clean_str(entry.get("teaching_point"), 500),
        })

    return labs, images


def extract_secret_ground_truth(raw: dict[str, Any]) -> dict[str, Any]:
    """Server-only extraction of diagnosis, leak terms, differentials, and expected management."""
    gt = _as_dict(raw.get("ground_truth"))
    edu = _as_dict(raw.get("educational_content"))

    # Final diagnosis label + certainty
    diag_raw = gt.get("final_diagnosis")
    if diag_raw is None:
        diag_raw = raw.get("final_diagnosis") or raw.get("diagnosis") or gt.get("diagnosis")
    diag_id = "final_dx"
    diag_label: str | None = None
    leak_terms: list[str] = []

    if isinstance(diag_raw, dict):
        diag_id = _clean_str(diag_raw.get("id"), 80) or diag_id
        diag_label = _clean_str(diag_raw.get("label") or diag_raw.get("text") or diag_raw.get("name"), 300)
        for t in _as_list(diag_raw.get("leak_terms")):
            s = _clean_str(t, 200)
            if s:
                leak_terms.append(s)
    elif isinstance(diag_raw, str):
        diag_label = _clean_str(diag_raw, 300)

    for source_terms in (
        edu.get("diagnosis_leak_terms"),
        gt.get("leak_terms"),
        raw.get("diagnosis_leak_terms"),
        raw.get("leak_terms"),
    ):
        for t in _as_list(source_terms):
            s = _clean_str(t, 200)
            if s:
                leak_terms.append(s)
    if diag_label and diag_label not in leak_terms:
        leak_terms.insert(0, diag_label)
    dedup_leaks = list(dict.fromkeys(leak_terms))

    # Differentials / distractors
    distractors: list[dict[str, str | None]] = []
    seen_diff: set[str] = set()
    for bucket in (
        gt.get("distractors"),
        gt.get("recorded_differentials"),
        edu.get("differential_candidates"),
        raw.get("differential_diagnoses"),
        raw.get("differentials"),
    ):
        for idx, d in enumerate(_as_list(bucket), start=1):
            lbl = _clean_str(d.get("label") or d.get("text") or d.get("name"), 240) if isinstance(d, dict) else _clean_str(d, 240)
            if not lbl or lbl.casefold() in seen_diff:
                continue
            seen_diff.add(lbl.casefold())
            why = _clean_str(d.get("why_not") or d.get("rationale"), 400) if isinstance(d, dict) else None
            distractors.append({"id": f"diff_{idx}", "label": lbl, "why_not": why})

    # Expected management
    mgmt: list[str] = []
    seen_mgmt: set[str] = set()
    for bucket in (
        edu.get("expected_management"),
        gt.get("expected_management"),
        gt.get("recommended_management_in_record"),
        gt.get("actual_management"),
        gt.get("management_in_record"),
        raw.get("expected_management"),
        raw.get("treatment_plan"),
    ):
        items = [bucket] if isinstance(bucket, str) else _as_list(bucket)
        for m in items:
            txt = _clean_str(m.get("text") or m.get("label"), 400) if isinstance(m, dict) else _clean_str(m, 400)
            if txt and txt.casefold() not in seen_mgmt:
                seen_mgmt.add(txt.casefold())
                mgmt.append(txt)

    sev_raw = gt.get("severity")
    severity = _clean_str(sev_raw.get("text") if isinstance(sev_raw, dict) else sev_raw, 160)

    deb_raw = gt.get("debrief") or edu.get("debrief")
    debrief_summary: str | None = None
    learning_points: list[str] = []
    if isinstance(deb_raw, dict):
        debrief_summary = _clean_str(deb_raw.get("summary") or deb_raw.get("text"), 1200)
        for lp in _as_list(deb_raw.get("learning_points")):
            s = _clean_str(lp.get("text") if isinstance(lp, dict) else lp, 300)
            if s:
                learning_points.append(s)
    elif isinstance(deb_raw, str):
        debrief_summary = _clean_str(deb_raw, 1200)
    for lo in _as_list(edu.get("learning_objectives")):
        s = _clean_str(lo.get("text") if isinstance(lo, dict) else lo, 300)
        if s and s not in learning_points:
            learning_points.append(s)

    return {
        "final_diagnosis": {
            "id": diag_id,
            "label": diag_label,
            "leak_terms": dedup_leaks,
        },
        "distractors": distractors,
        "expected_management": mgmt,
        "severity": severity,
        "debrief": {
            "summary": debrief_summary,
            "learning_points": learning_points,
        },
    }


def adapt_blueprint(
    raw: dict[str, Any],
    *,
    fallback_case_id: str | None = None,
    allow_minimal_fallback: bool = False,
) -> dict[str, Any]:
    """Normalize ANY blueprint JSON (`3.2`, `4.0`, `4.x`, `5.x`, custom) into a unified canonical structure."""
    if not isinstance(raw, dict):
        raise TypeError("Blueprint must be a JSON object.")

    orig_version = _clean_str(raw.get("schema_version"), 24) or "auto"
    case_id = (
        _clean_str(raw.get("case_id") or raw.get("id") or raw.get("case_code"), 120)
        or _clean_str(fallback_case_id, 120)
        or "CASE-UNSPECIFIED"
    )

    meta_in = _as_dict(raw.get("meta"))
    duration = parse_flexible_int(
        meta_in.get("estimated_duration_minutes")
        if meta_in.get("estimated_duration_minutes") is not None
        else (meta_in.get("duration_minutes") or raw.get("estimated_duration_minutes") or raw.get("duration_minutes"))
    )
    if duration is not None and duration <= 0:
        duration = None

    meta = {
        "title": _clean_str(meta_in.get("title") or raw.get("title") or raw.get("case_title"), 200) or case_id,
        "subtitle": _clean_str(meta_in.get("subtitle") or raw.get("subtitle"), 240),
        "short_brief": _clean_str(
            meta_in.get("short_brief") or meta_in.get("summary") or raw.get("short_brief") or raw.get("summary"),
            500,
        ),
        "specialty": _clean_str(meta_in.get("specialty") or raw.get("specialty") or raw.get("department"), 100) or "Pediatrics",
        "setting": _clean_str(meta_in.get("setting") or raw.get("setting") or raw.get("case_type"), 100),
        "content_language": _clean_str(meta_in.get("content_language") or raw.get("content_language"), 16) or "en",
        "difficulty": _clean_str(meta_in.get("difficulty") or raw.get("difficulty") or raw.get("complexity"), 40),
        "estimated_duration_minutes": duration,
        "thumbnail": _clean_str(meta_in.get("thumbnail") or raw.get("thumbnail"), 500),
        "anonymized": bool(meta_in.get("anonymized", raw.get("anonymized", False))),
        "review_status": _clean_str(meta_in.get("review_status") or raw.get("review_status"), 30) or "draft",
        "reviewed_by": _clean_str(meta_in.get("reviewed_by") or raw.get("reviewed_by"), 160),
    }

    patient_in = _as_dict(raw.get("patient") or raw.get("demographics"))
    age_months, age_display, age_struct = _normalize_age(patient_in, raw)
    weight_kg = parse_flexible_number(
        patient_in.get("weight_kg") if patient_in.get("weight_kg") is not None else patient_in.get("weight"),
        kind="weight",
    )
    if weight_kg is not None and not (0 < weight_kg < 400):
        weight_kg = None
    height_cm = parse_flexible_number(
        patient_in.get("height_cm") if patient_in.get("height_cm") is not None else patient_in.get("height")
    )
    if height_cm is not None and not (0 < height_cm < 260):
        height_cm = None

    patient = {
        "display_name": _clean_str(patient_in.get("display_name") or patient_in.get("name"), 80),
        "age_months": age_months,
        "age_display": age_display,
        "age": age_struct,
        "sex": _normalize_sex(patient_in.get("sex") or patient_in.get("gender")),
        "weight_kg": weight_kg,
        "height_cm": height_cm,
    }

    persona_in = _as_dict(raw.get("persona") or raw.get("caregiver"))
    default_role = "patient" if (age_months is not None and age_months >= 216) else "mother"
    verbosity = (_clean_str(persona_in.get("verbosity"), 24) or "short").lower()
    if verbosity not in ("short", "medium", "long"):
        verbosity = "short"
    persona = {
        "respondent_role": _clean_str(persona_in.get("respondent_role") or persona_in.get("role"), 40) or default_role,
        "speech_language": _clean_str(persona_in.get("speech_language") or persona_in.get("language"), 16) or "ar-EG",
        "emotional_state": _clean_str(persona_in.get("emotional_state"), 100),
        "speech_style": _clean_str(persona_in.get("speech_style"), 140),
        "verbosity": verbosity,
        "opening_line": _clean_str(persona_in.get("opening_line"), 400),
    }

    rel_map = _collect_relevance_map(raw)
    history_items = _normalize_history(
        raw,
        rel_map,
        opening_line=persona["opening_line"],
        short_brief=meta["short_brief"],
        allow_minimal_fallback=allow_minimal_fallback,
    )
    exam_items = _normalize_exams(raw, patient, rel_map)
    labs, imaging = _normalize_investigations_and_imaging(raw, rel_map)
    ground_truth = extract_secret_ground_truth(raw)

    return {
        "schema_version": "3.2",
        "original_schema_version": orig_version,
        "case_id": case_id,
        "meta": meta,
        "patient": patient,
        "persona": persona,
        "history_items": history_items,
        "exam_items": exam_items,
        "case_investigation_items": labs,
        "imaging": imaging,
        "ground_truth": ground_truth,
    }


def public_metadata_leak_issues(raw_or_adapted: dict[str, Any]) -> list[str]:
    """Ensure student-visible title/subtitle/brief never reveal the secret diagnosis or leak terms."""
    meta = _as_dict(raw_or_adapted.get("meta"))
    public_text = " ".join(
        str(s or "")
        for s in (
            meta.get("title") or raw_or_adapted.get("title"),
            meta.get("subtitle") or raw_or_adapted.get("subtitle"),
            meta.get("short_brief") or raw_or_adapted.get("short_brief"),
        )
    ).casefold()
    gt = extract_secret_ground_truth(raw_or_adapted)
    terms = gt["final_diagnosis"].get("leak_terms") or []
    for term in terms:
        if isinstance(term, str) and len(term.strip()) >= 3 and term.strip().casefold() in public_text:
            return ["public metadata reveals a diagnosis/leak term"]
    return []


def adapt_for_session_snapshot(
    raw_or_model: Any,
    *,
    expected_case_id: str | None = None,
) -> dict[str, Any]:
    """Convert ANY blueprint version/model/dict into a student-safe F03/F04/F05/F06 engine snapshot.

    Never includes `ground_truth`, `educational_content`, `leak_terms`, or `expected_management`.
    """
    if hasattr(raw_or_model, "model_dump"):
        raw = raw_or_model.model_dump(mode="json")
    elif isinstance(raw_or_model, dict):
        raw = deepcopy(raw_or_model)
    else:
        raise TypeError("Unsupported blueprint object.")

    canonical = adapt_blueprint(
        raw,
        fallback_case_id=expected_case_id,
        allow_minimal_fallback=True,
    )

    examinations_lookup: dict[str, Any] = {}
    for item in canonical["exam_items"]:
        if item.get("value") is None and not item.get("finding"):
            continue
        res = {
            "value": item.get("value"),
            "unit": item.get("unit"),
            "finding": item.get("finding"),
        }
        examinations_lookup[item["id"]] = res
        examinations_lookup.setdefault(item["label"], res)

    investigations_lookup: dict[str, Any] = {}
    for item in canonical["case_investigation_items"]:
        results_dict = {}
        for r in item.get("results") or []:
            if r.get("value") is None:
                continue
            results_dict[r["label"]] = {
                "value": r.get("value"),
                "unit": r.get("unit"),
                "ref_range": r.get("ref_range"),
                "flag": r.get("flag"),
            }
        if results_dict:
            investigations_lookup[item["id"]] = results_dict
            investigations_lookup.setdefault(item["label"], results_dict)

    return {
        "schema_version": "3.2",
        "original_schema_version": canonical["original_schema_version"],
        "case_id": canonical["case_id"],
        "meta": canonical["meta"],
        "patient": canonical["patient"],
        "persona": canonical["persona"],
        "history_items": canonical["history_items"],
        "exam_items": canonical["exam_items"],
        "case_investigation_items": canonical["case_investigation_items"],
        "imaging": canonical["imaging"],
        "physical_examination": examinations_lookup,
        "investigations": investigations_lookup,
    }


def needs_runtime_adaptation(case_data: dict[str, Any]) -> bool:
    """Detect raw v4.0 or future/custom blueprint dicts that have not yet been projected."""
    if not isinstance(case_data, dict):
        return False
    if case_data.get("schema_version") not in (None, "3.2"):
        return True
    patient = case_data.get("patient")
    if isinstance(patient, dict) and "age_months" not in patient and ("age" in patient or "age_years" in patient or "age_days" in patient):
        return True
    if "exam_items" not in case_data and (
        isinstance(case_data.get("physical_examination"), list)
        or isinstance(case_data.get("vitals"), (dict, list))
        or isinstance(case_data.get("vital_signs"), (dict, list))
    ):
        return True
    inv = case_data.get("investigations")
    if "case_investigation_items" not in case_data and (
        isinstance(inv, list)
        or (isinstance(inv, dict) and any(isinstance(v, dict) and "items" in v for v in inv.values()))
    ):
        return True
    return False


def ensure_adapted_case_data(case_data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(case_data, dict):
        return {}
    if needs_runtime_adaptation(case_data):
        return adapt_for_session_snapshot(case_data)
    return case_data

