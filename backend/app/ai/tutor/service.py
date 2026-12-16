"""Real-time AI Tutor service for pediatric clinical simulations.

Responsibilities:
- Monitors the learner's recorded simulation events and current patient state.
- Situation A (action-triggered): detects premature, unindicated, or workflow-violating
  orders while strictly respecting emergency / IMCI danger-sign clinical priorities
  (never advising a learner to delay stabilization for routine history).
- Situation B (inactivity-triggered): detects completed stages where the learner
  has paused past configurable context-dependent thresholds without taking the
  expected next clinical step.
- Retrieves supporting pediatric textbook & WHO IMCI guideline passages via RAG
  to ground optional LLM refinement.
- Enforces hard output guards: 1-2 short sentences, zero diagnosis/answer-key leaks,
  zero citations/chapters/page numbers/quotes in Tutor notifications, and session-scoped
  deduplication so learners never receive repeated or nagging hints.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from app.ai.rag.retriever import KnowledgeRetriever, get_retriever
from app.simulation.engine import SimulationSession

from .contracts import HintType, PriorityLevel, TutorConfig, TutorHintDecision

_EMERGENCY_KEYWORDS = (
    "lethargic",
    "unconscious",
    "convuls",
    "cyanosis",
    "central cyanosis",
    "stridor",
    "severe respiratory distress",
    "grunting",
    "apnea",
    "apnoea",
    "shock",
    "unable to drink",
    "not able to drink",
    "severe dehydration",
    "severe palmar pallor",
    "critical",
    "emergency",
    "resuscitat",
    "hypoxia",
    "status epilepticus",
    "status asthmaticus",
)

_CITATION_NOISE_RE = re.compile(
    r"(\bchapter\s*\d+|\bchap\.?\s*\d+|\bpage\s*\d+|\bpp?\.?\s*\d+"
    r"|\baccording to\b|\bnelson\b|\bimci\b|\bwho guideline\b|\btextbook\b"
    r"|[\"“”«»])",
    re.IGNORECASE,
)


def _norm(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().replace("_", " ").split())


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def detect_emergency_context(case_data: dict[str, Any], ground_truth: dict[str, Any] | None = None) -> tuple[bool, list[str]]:
    """Identify time-critical / IMCI general danger signs in case presentation or vitals."""
    signals: list[str] = []
    meta = case_data.get("meta") if isinstance(case_data.get("meta"), dict) else {}
    patient = case_data.get("patient") if isinstance(case_data.get("patient"), dict) else {}
    brief_blob = " ".join(
        str(x or "")
        for x in (
            meta.get("short_brief"),
            meta.get("setting"),
            (ground_truth or {}).get("severity"),
        )
    ).lower()
    for kw in _EMERGENCY_KEYWORDS:
        if kw in brief_blob:
            signals.append(kw)

    age_months = patient.get("age_months")
    for item in case_data.get("exam_items") or []:
        if not isinstance(item, dict):
            continue
        label = _norm(f"{item.get('id', '')} {item.get('label', '')}")
        finding = str(item.get("finding") or "").lower()
        for kw in _EMERGENCY_KEYWORDS:
            if kw in finding and kw not in signals:
                signals.append(kw)
        val = item.get("value")
        num: float | None = None
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            num = float(val)
        elif isinstance(val, str):
            try:
                num = float(val.strip())
            except ValueError:
                num = None
        if num is not None:
            if ("spo2" in label or "oxygen" in label) and num < 90:
                signals.append(f"hypoxemia (SpO2 {num:g}%)")
            # RR >= 65 exceeds every IMCI fast-breathing cut-off (60/50/40), so it is
            # flagged as severe tachypnea at any age.
            if (
                ("respiratory rate" in label or label == "rr")
                and isinstance(age_months, (int, float))
                and num >= 65
            ):
                signals.append(f"severe tachypnea (RR {num:g}/min)")

    for h in case_data.get("history_items") or []:
        if not isinstance(h, dict) or not h.get("volunteer_on_open_question"):
            continue
        blob = " ".join(str(f) for f in (h.get("facts") or [])).lower()
        for kw in ("convuls", "lethargic", "unconscious", "unable to drink", "cyanosis"):
            if kw in blob and kw not in signals:
                signals.append(kw)

    return (len(signals) > 0), signals[:4]


def _leak_terms(case_data: dict[str, Any], ground_truth: dict[str, Any] | None) -> list[str]:
    terms: list[str] = []
    gt = ground_truth or case_data.get("ground_truth") or {}
    if isinstance(gt, dict):
        fd = gt.get("final_diagnosis")
        if isinstance(fd, dict):
            if fd.get("label"):
                terms.append(str(fd["label"]))
            for t in fd.get("leak_terms") or []:
                if t:
                    terms.append(str(t))
        elif isinstance(fd, str):
            terms.append(fd)
    edu = case_data.get("educational_content")
    if isinstance(edu, dict):
        for t in edu.get("diagnosis_leak_terms") or []:
            if t:
                terms.append(str(t))
    return [t.strip() for t in terms if isinstance(t, str) and len(t.strip()) >= 3]


def sanitize_hint_text(text: str, leak_terms: list[str]) -> str | None:
    """Enforce <=2 short sentences, no citations/quotes/page numbers, no diagnosis leaks."""
    cleaned = " ".join((text or "").replace("\n", " ").split()).strip()
    cleaned = cleaned.strip("\"'“”«»")
    if not cleaned:
        return None
    if _CITATION_NOISE_RE.search(cleaned):
        return None
    lower = cleaned.casefold()
    for term in leak_terms:
        if term.casefold() in lower:
            return None
    sentences = [s.strip() for s in re.split(r"(?<=[.!?؟])\s+", cleaned) if s.strip()]
    if len(sentences) > 2:
        cleaned = " ".join(sentences[:2])
    if len(cleaned) > 220:
        return None
    return cleaned


def _authored_lookup(case_data: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {"examination": {}, "investigation": {}}
    for item in case_data.get("exam_items") or []:
        if isinstance(item, dict):
            for k in (item.get("id"), item.get("label")):
                if k:
                    out["examination"][_norm(k)] = item
    for key in ("case_investigation_items", "investigations"):
        raw = case_data.get(key)
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    for k in (item.get("id"), item.get("label")):
                        if k:
                            out["investigation"][_norm(k)] = item
    for item in case_data.get("imaging") or []:
        if isinstance(item, dict):
            for k in (item.get("id"), item.get("label")):
                if k:
                    out["investigation"][_norm(k)] = item
    return out


def summarize_session_progress(session: SimulationSession) -> dict[str, Any]:
    history_turns = 0
    exams: list[str] = []
    investigations: list[str] = []
    last_action_event = None
    for ev in session.events:
        if ev.event_type == "patient_question":
            history_turns += 1
            last_action_event = ev
        elif ev.event_type == "examination_requested":
            if not (ev.details or {}).get("repeated"):
                exams.append(str((ev.details or {}).get("name") or ""))
            last_action_event = ev
        elif ev.event_type == "investigation_requested":
            if not (ev.details or {}).get("repeated"):
                investigations.append(str((ev.details or {}).get("name") or ""))
            last_action_event = ev
        elif ev.event_type == "diagnosis_submitted":
            last_action_event = ev

    if session.diagnosis:
        stage = "ready_to_complete"
    elif investigations:
        stage = "diagnosis_and_management"
    elif exams:
        stage = "investigations"
    elif history_turns > 0:
        stage = "examination"
    else:
        stage = "history_taking"

    return {
        "history_turns": history_turns,
        "examinations": exams,
        "investigations": investigations,
        "has_diagnosis": bool(session.diagnosis),
        "last_action_event": last_action_event,
        "inferred_stage": stage,
    }


def _make_hint_id(session_id: str, rule_key: str) -> str:
    digest = hashlib.sha1(f"{session_id}:{rule_key}".encode()).hexdigest()[:12]
    return f"hint-{digest}"


class AITutorService:
    """Clinical instructor providing compact, non-intrusive guidance during simulation."""

    def __init__(
        self,
        retriever: KnowledgeRetriever | None = None,
        llm: Any | None = None,
        config: TutorConfig | None = None,
    ) -> None:
        self.retriever = retriever
        self.llm = llm
        self.config = config or TutorConfig()

    def _rag(self) -> KnowledgeRetriever:
        return self.retriever if self.retriever is not None else get_retriever()

    async def evaluate(
        self,
        session: SimulationSession,
        *,
        ground_truth: dict[str, Any] | None = None,
        dismissed_hint_ids: set[str] | None = None,
        shown_hint_ids: set[str] | None = None,
        idle_seconds: float | None = None,
        now: datetime | None = None,
    ) -> TutorHintDecision:
        if session.is_completed or session.is_paused:
            return TutorHintDecision(should_notify=False)
        if getattr(session, "mode", "training") == "test":
            # Never coach during graded TEST mode assessments.
            return TutorHintDecision(should_notify=False)

        dismissed = dismissed_hint_ids or set()
        shown = shown_hint_ids or set()
        current_time = _utc(now or datetime.now(UTC))
        # Tutor-only port: no blueprint_compat layer, so the session snapshot is used
        # as-is (v3.2 shape) and ground truth comes from the caller or the raw blueprint.
        raw_case = session.case_data or {}
        case_data = raw_case
        if ground_truth is None and isinstance(raw_case.get("ground_truth"), dict):
            ground_truth = raw_case["ground_truth"]
        emergency, danger_signals = detect_emergency_context(case_data, ground_truth)
        leaks = _leak_terms(raw_case, ground_truth)
        progress = summarize_session_progress(session)
        catalogue = _authored_lookup(case_data)

        last_ev = progress["last_action_event"]
        computed_idle = idle_seconds
        if computed_idle is None:
            anchor = last_ev.timestamp if last_ev is not None else (
                session.events[0].timestamp if session.events else current_time
            )
            computed_idle = max(0.0, (current_time - _utc(anchor)).total_seconds())

        candidate = self._detect_candidate(
            session=session,
            case_data=case_data,
            progress=progress,
            catalogue=catalogue,
            emergency=emergency,
            danger_signals=danger_signals,
            idle_seconds=computed_idle,
            seen_ids=dismissed | shown,
        )
        if candidate is None:
            return TutorHintDecision(
                should_notify=False,
                workflow_stage=progress["inferred_stage"],
                emergency_detected=emergency,
            )

        rule_key, hint_type, priority, related_action, reason, default_en, default_ar, rag_query = candidate
        hint_id = _make_hint_id(session.session_id, rule_key)

        evidence = self._rag().retrieve(rag_query, limit=2, min_coverage=0.35, min_score=3.0)
        en_msg = default_en
        ar_msg = default_ar

        if self.llm is not None and evidence:
            refined = await self._refine_with_llm(
                session=session,
                progress=progress,
                hint_type=hint_type,
                priority=priority,
                related_action=related_action,
                reason=reason,
                emergency=emergency,
                evidence_passages=[e.passage for e in evidence],
                leaks=leaks,
            )
            if refined:
                en_msg, ar_msg = refined

        safe_en = sanitize_hint_text(en_msg, leaks) or sanitize_hint_text(default_en, leaks)
        safe_ar = sanitize_hint_text(ar_msg, leaks) or default_ar
        if not safe_en:
            return TutorHintDecision(should_notify=False, emergency_detected=emergency)

        return TutorHintDecision(
            should_notify=True,
            hint_id=hint_id,
            hint_type=hint_type,
            hint_message=safe_en,
            hint_message_ar=safe_ar,
            related_action=related_action,
            priority=priority,
            reason=reason,
            workflow_stage=progress["inferred_stage"],
            emergency_detected=emergency,
        )

    def _detect_candidate(
        self,
        *,
        session: SimulationSession,
        case_data: dict[str, Any],
        progress: dict[str, Any],
        catalogue: dict[str, dict[str, dict[str, Any]]],
        emergency: bool,
        danger_signals: list[str],
        idle_seconds: float,
        seen_ids: set[str],
    ) -> tuple[str, HintType, PriorityLevel, str | None, str, str, str, str] | None:
        cfg = self.config
        history_turns: int = progress["history_turns"]
        exams: list[str] = progress["examinations"]
        investigations: list[str] = progress["investigations"]
        last_ev = progress["last_action_event"]
        brief = str((case_data.get("meta") or {}).get("short_brief") or "pediatric assessment")

        def unseen(rule_key: str) -> bool:
            return _make_hint_id(session.session_id, rule_key) not in seen_ids

        # Clinical Safety Rule: in emergency / danger-sign presentations, prioritize
        # immediate airway/breathing/circulation & vital assessment before lengthy history.
        if emergency and not exams and history_turns >= 2 and unseen("emergency_assess_first"):
            return (
                "emergency_assess_first",
                "clinical_priority",
                "critical",
                "Focused vital signs and airway/breathing/circulation exam",
                "Patient shows acute danger signs; rapid clinical assessment and stabilization take priority over extended history.",
                "This child has acute clinical warning signs. Prioritize vital signs and focused airway, breathing, and circulation assessment without delay.",
                "تظهر على الطفل علامات خطورة حادة؛ ابدأ فورًا بتقييم العلامات الحيوية ومجرى الهواء والتنفس والدورة الدموية قبل إطالة التاريخ المرضي.",
                f"general danger signs urgent assessment {brief}",
            )

        # Situation A: Inspect the most recent learner action if performed recently (<= 25s ago)
        if last_ev is not None and idle_seconds <= 25.0:
            details = last_ev.details or {}
            if last_ev.event_type == "investigation_requested":
                inv_name = str(details.get("name") or "investigation")
                inv_key = _norm(inv_name)
                authored = catalogue["investigation"].get(inv_key)

                # A1: Premature investigation before history & physical exam (non-emergency only!)
                if not emergency and (history_turns == 0 or len(exams) == 0):
                    rule = f"premature_inv:{inv_key}"
                    if unseen(rule):
                        missing_part = (
                            "history and physical examination"
                            if history_turns == 0 and len(exams) == 0
                            else ("patient's history" if history_turns == 0 else "physical examination")
                        )
                        missing_ar = (
                            "التاريخ المرضي والفحص الإكلينيكي"
                            if history_turns == 0 and len(exams) == 0
                            else ("التاريخ المرضي" if history_turns == 0 else "الفحص الإكلينيكي")
                        )
                        return (
                            rule,
                            "incorrect_action",
                            "high",
                            inv_name,
                            f"Ordered '{inv_name}' before completing {missing_part}.",
                            f"Before ordering investigations, make sure you complete the {missing_part} to guide test selection.",
                            f"قبل طلب الفحوصات، احرص على استكمال {missing_ar} لتوجيه اختيار التحاليل والأشعة.",
                            f"pediatric history taking physical examination before investigations {inv_name} {brief}",
                        )

                # A2: Repeated order
                if details.get("repeated") is True:
                    rule = f"repeat_inv:{inv_key}"
                    if unseen(rule):
                        return (
                            rule,
                            "incorrect_action",
                            "low",
                            inv_name,
                            f"Repeated an already-ordered investigation ('{inv_name}').",
                            f"You have already ordered {inv_name}. Review its saved result in the clinical workspace instead of repeating it.",
                            f"لقد طلبت «{inv_name}» بالفعل؛ راجع النتيجة المحفوظة بدلًا من تكرار الطلب.",
                            f"clinical assessment review results {brief}",
                        )

                # A3: Explicitly not-indicated or unavailable test for this presentation
                if (authored and authored.get("relevance") == "not_indicated") or details.get("status") == "unavailable":
                    rule = f"unindicated_inv:{inv_key}"
                    if unseen(rule):
                        return (
                            rule,
                            "incorrect_action",
                            "medium",
                            inv_name,
                            f"Ordered '{inv_name}', which is not indicated for the current clinical findings.",
                            f"{inv_name} is not a priority for the current presentation. Focus on targeted tests supported by your clinical findings.",
                            f"فحص «{inv_name}» غير ذي أولوية للصورة الإكلينيكية الحالية؛ ركّز على الفحوصات الموجّهة بمعطيات الفحص.",
                            f"targeted investigations {brief}",
                        )

            elif last_ev.event_type == "examination_requested":
                ex_name = str(details.get("name") or "examination")
                ex_key = _norm(ex_name)
                authored = catalogue["examination"].get(ex_key)

                # Premature exam before any history in a stable, non-emergency patient
                if not emergency and history_turns == 0 and unseen("exam_before_history"):
                    return (
                        "exam_before_history",
                        "incorrect_action",
                        "medium",
                        ex_name,
                        "Started physical examination before taking an initial history in a stable patient.",
                        "Take a brief focused history from the caregiver first so your physical examination targets the main complaint.",
                        "ابدأ بأخذ تاريخ مرضي موجز من المرافق لتوجيه الفحص الإكلينيكي نحو الشكوى الأساسية.",
                        f"history taking complaints present history {brief}",
                    )

                if authored and authored.get("relevance") == "not_indicated":
                    rule = f"unindicated_exam:{ex_key}"
                    if unseen(rule):
                        return (
                            rule,
                            "incorrect_action",
                            "low",
                            ex_name,
                            f"Performed '{ex_name}', which is low-yield for this presentation.",
                            "Focus your examination on the organ systems directly related to the child's presenting symptoms.",
                            "ركّز الفحص الإكلينيكي على الأجهزة المرتبطة مباشرةً بأعراض الطفل الحالية.",
                            f"focused physical examination {brief}",
                        )

            elif last_ev.event_type == "diagnosis_submitted":
                # Submitted final diagnosis without doing essential history/exam
                essential_exams = [
                    it for it in (case_data.get("exam_items") or [])
                    if isinstance(it, dict) and it.get("relevance") == "essential"
                ]
                done_exam_norms = {_norm(x) for x in exams}
                missed_essential_exam = any(
                    _norm(it.get("id")) not in done_exam_norms and _norm(it.get("label")) not in done_exam_norms
                    for it in essential_exams
                )
                if (history_turns == 0 or missed_essential_exam) and unseen("premature_diagnosis"):
                    return (
                        "premature_diagnosis",
                        "incorrect_action",
                        "high",
                        "Final diagnosis",
                        "Submitted a diagnosis before completing essential clinical assessment.",
                        "You entered a diagnosis before completing key clinical assessments. Consider verifying essential examination findings before finishing.",
                        "أدخلت التشخيص قبل استكمال التقييم الإكلينيكي الأساسي؛ يُفضّل مراجعة علامات الفحص الضرورية قبل إنهاء الجلسة.",
                        f"clinical assessment diagnosis {brief}",
                    )

        # Situation B: Configurable, context-dependent inactivity / missing expected step
        # B0: Opened session and idle without starting history/assessment
        if history_turns == 0 and not exams and not investigations and idle_seconds >= cfg.intro_inactivity_seconds:
            if emergency and unseen("idle_emergency_start"):
                return (
                    "idle_emergency_start",
                    "clinical_priority",
                    "critical",
                    "Check general danger signs and vitals",
                    "Session inactive while emergency presentation awaits initial triage.",
                    "Begin immediately by checking vital signs and general danger signs, then ask the caregiver about the acute problem.",
                    "ابدأ فورًا بفحص العلامات الحيوية وعلامات الخطورة العامة ثم اسأل المرافق عن المشكلة الحادة.",
                    f"check general danger signs {brief}",
                )
            if unseen("idle_start_history"):
                return (
                    "idle_start_history",
                    "next_step",
                    "medium",
                    "History taking",
                    "Learner has not initiated history taking after opening the case.",
                    "Start by greeting the caregiver and asking about the child's chief complaint, onset, and associated symptoms.",
                    "ابدأ بتحية المرافق والسؤال عن الشكوى الرئيسية وبداية الأعراض والأعراض المصاحبة.",
                    f"history taking complaints onset {brief}",
                )

        # B1: Completed sufficient history taking, inactive without proceeding to physical examination
        if (
            history_turns >= cfg.min_history_turns_for_completion
            and len(exams) == 0
            and idle_seconds >= cfg.history_to_exam_inactivity_seconds
            and unseen("idle_proceed_to_exam")
        ):
            return (
                "idle_proceed_to_exam",
                "next_step",
                "medium",
                "Physical examination",
                "Completed initial history taking and remained inactive without starting physical examination.",
                "You have gathered key history details. Consider proceeding to a focused physical examination.",
                "لقد جمعت معطيات مهمة من التاريخ المرضي؛ انتقل الآن إلى الفحص الإكلينيكي المركّز.",
                f"physical examination {brief}",
            )

        # B2: Did some exam, missed essential exams, or needs investigations
        if len(exams) >= 1 and len(investigations) == 0 and not session.diagnosis and idle_seconds >= cfg.exam_to_investigations_inactivity_seconds:
            essential_exams = [
                it for it in (case_data.get("exam_items") or [])
                if isinstance(it, dict) and it.get("relevance") == "essential"
            ]
            done_exam_norms = {_norm(x) for x in exams}
            missing_exams = [
                it for it in essential_exams
                if _norm(it.get("id")) not in done_exam_norms and _norm(it.get("label")) not in done_exam_norms
            ]
            if missing_exams and unseen("idle_missing_essential_exam"):
                sys_name = str(missing_exams[0].get("system") or "key system").replace("_", " ")
                return (
                    "idle_missing_essential_exam",
                    "missing_action",
                    "high",
                    "Focused system examination",
                    f"Missing essential examination in '{sys_name}'.",
                    f"Before moving on, complete the relevant {sys_name} examination to avoid missing important clinical signs.",
                    "قبل الانتقال للخطوة التالية، استكمل الفحص الإكلينيكي للأجهزة المرتبطة بالشكوى حتى لا تفوتك علامات مهمة.",
                    f"examination signs {sys_name} {brief}",
                )

            essential_invs = [
                it for it in (
                    *(case_data.get("case_investigation_items") or []),
                    *(case_data.get("imaging") or []),
                )
                if isinstance(it, dict) and it.get("relevance") in ("essential", "helpful")
            ]
            if essential_invs and len(exams) >= cfg.min_exams_for_completion and unseen("idle_proceed_to_investigations"):
                return (
                    "idle_proceed_to_investigations",
                    "next_step",
                    "medium",
                    "Targeted investigations",
                    "Completed examination and remained inactive without ordering indicated investigations.",
                    "You have completed the clinical examination. Consider ordering targeted investigations if needed to confirm your assessment.",
                    "استكملت الفحص الإكلينيكي؛ فكّر في طلب الفحوصات المناسبة لتأكيد تقييمك الإكلينيكي.",
                    f"investigations diagnosis {brief}",
                )

        # B3: Has sufficient clinical information (history + exam +/- investigations) but hasn't submitted diagnosis & plan
        if (
            history_turns >= 2
            and len(exams) >= 1
            and not session.diagnosis
            and idle_seconds >= cfg.diagnosis_inactivity_seconds
            and unseen("idle_formulate_diagnosis")
        ):
            return (
                "idle_formulate_diagnosis",
                "next_step",
                "medium",
                "Differential diagnosis and management plan",
                "Sufficient clinical data gathered; learner has not recorded diagnosis and management plan.",
                "Review the history, examination, and available results, then formulate your diagnosis and initial management plan.",
                "راجع معطيات التاريخ المرضي والفحص والنتائج المتاحة، ثم صُغ التشخيص وخطة العلاج المبدئية.",
                f"differential diagnosis treatment management {brief}",
            )

        # B4: Diagnosis submitted without a management plan
        if (
            session.diagnosis
            and not (session.treatment_plan or "").strip()
            and idle_seconds >= cfg.history_to_exam_inactivity_seconds
            and unseen("idle_missing_management_plan")
        ):
            return (
                "idle_missing_management_plan",
                "missing_action",
                "medium",
                "Management plan",
                "Recorded a diagnosis without outlining an initial treatment/management plan.",
                "Before ending the encounter, make sure you include an appropriate initial management plan alongside your diagnosis.",
                "قبل إنهاء الجلسة، احرص على كتابة خطة علاجية مبدئية مناسبة بجانب التشخيص.",
                f"treatment management {brief}",
            )

        return None

    async def _refine_with_llm(
        self,
        *,
        session: SimulationSession,
        progress: dict[str, Any],
        hint_type: HintType,
        priority: PriorityLevel,
        related_action: str | None,
        reason: str,
        emergency: bool,
        evidence_passages: list[str],
        leaks: list[str],
    ) -> tuple[str, str] | None:
        meta = session.case_data.get("meta") or {}
        patient = session.case_data.get("patient") or {}
        prompt_ctx = {
            "case_brief": meta.get("short_brief"),
            "patient_age_months": patient.get("age_months"),
            "workflow_stage": progress["inferred_stage"],
            "history_questions_asked": progress["history_turns"],
            "examinations_done": progress["examinations"][-6:],
            "investigations_done": progress["investigations"][-6:],
            "emergency_priority": emergency,
            "hint_type": hint_type,
            "priority": priority,
            "related_action": related_action,
            "clinical_issue": reason,
            "reference_context_do_not_cite": evidence_passages[:2],
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a pediatric clinical instructor coaching a medical student live. "
                    "Return strict JSON: {\"en\": \"...\", \"ar\": \"...\"}. "
                    "Rules: max 2 short sentences (under 180 chars); NEVER reveal the final diagnosis; "
                    "NEVER include book titles, chapter numbers, page numbers, WHO/IMCI names, or quotes; "
                    "never advise delaying emergency stabilization."
                ),
            },
            {"role": "user", "content": json.dumps(prompt_ctx, ensure_ascii=False)},
        ]
        try:
            raw = await self.llm.generate(messages, temperature=0.1, max_tokens=180)
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                return None
            parsed = json.loads(match.group(0))
            en = sanitize_hint_text(str(parsed.get("en") or ""), leaks)
            ar = sanitize_hint_text(str(parsed.get("ar") or ""), leaks)
            if en and ar:
                return en, ar
        except Exception:  # noqa: BLE001 - any LLM/provider failure falls back to the rule-based hint
            return None
        return None
