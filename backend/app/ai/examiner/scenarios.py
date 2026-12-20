"""Scenario bank: scripted student sessions with the outcome a clinician expects.

Each scenario is one way a student might play the case (dialect, language, order,
what the caregiver says on her own, skipped steps, right or wrong plan and
diagnosis). The expected outcome is written from the scenario's intent, never
from the evaluator's output, so the bank measures the evaluator.

Run it with ``python -m app.ai.examiner.scenario_bank`` (see that module).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.simulation.engine import SimulationEvent, SimulationPhase, SimulationSession

CASE_CODE = "SYN-PED-RESP-001"
BLUEPRINT_FILE = Path(__file__).resolve().parents[4] / "data" / "evaluator-scenarios" / f"{CASE_CODE}.blueprint.json"

ESSENTIAL_HISTORY = ("chief_complaint", "onset_duration", "fever", "cough", "breathing_difficulty", "allergies")
ESSENTIAL_EXAMS = ("temperature", "respiratory_rate", "oxygen_saturation", "chest_auscultation", "work_of_breathing")
ALL_EXAMS = (*ESSENTIAL_EXAMS[:2], "heart_rate", *ESSENTIAL_EXAMS[2:])

# --- What the student says --------------------------------------------------------

OPEN = {
    "eg": ["صباح الخير، بنتك مالها؟", "ايه المشكلة؟", "خير يا مدام، ايه اللي جابكم النهارده؟",
           "اهلا، بتشتكي من ايه؟", "احكيلي ايه اللي حصل", "صباح الخير بنتك بتشتكي بايه؟"],
    "msa": ["مرحبًا، ما الذي أتى بكم اليوم؟", "السلام عليكم، ما المشكلة التي تعاني منها الطفلة؟"],
    "en": ["Hello, what brings you in today?", "Hi, I'm the doctor. What seems to be the problem?"],
    "franco": ["ahlan, bentek malha?", "sabah el 5eir, eh elmoshkela?"],
}
IDENTITY = {"eg": "اسمها ايه وعندها كام سنة؟", "msa": "ما اسم الطفلة وكم عمرها؟",
            "en": "What's her name and how old is she?", "franco": "esmaha eh w 3ndaha kam sana?"}
ASK = {
    "onset_duration": {"eg": "الأعراض دي بدأت من امتى؟", "msa": "منذ متى بدأت الأعراض؟",
                       "en": "When did all this start?", "franco": "el a3rad di bada2et emta?"},
    "fever": {"eg": "السخونيه وصلت كام؟", "msa": "هل لديها حمى؟ وكم بلغت درجتها؟",
              "en": "Has she had a fever? How high?", "franco": "el so5ona wesset kam?"},
    "cough": {"eg": "الكحه عامله ازاي؟ ناشفه ولا ببلغم؟", "msa": "صف لي السعال من فضلك.",
              "en": "Tell me about the cough.", "franco": "el ka7a 3amla ezay?"},
    "breathing_difficulty": {"eg": "نفسها عامل ازاي؟ في نهجان؟", "msa": "هل تعاني من صعوبة في التنفس؟",
                             "en": "Any trouble breathing?", "franco": "fi 7aga fe nafasha? betnhag?"},
    "allergies": {"eg": "عندها حساسيه من اي دوا؟", "msa": "هل لديها حساسية من أي دواء؟",
                  "en": "Any allergies to medicines?", "franco": "3andaha 7asaseya men ay dawa?"},
    "feeding": {"eg": "بتاكل وبترضع كويس؟", "msa": "هل تأكل وتشرب بشكل طبيعي؟",
                "en": "Is she eating and drinking OK?", "franco": "bt2kol w betshrab kwayes?"},
    "urine_output": {"eg": "بتعمل بيبي كام مرة في اليوم؟", "msa": "كم مرة تتبول في اليوم؟",
                     "en": "How many wet diapers today?", "franco": "bt3ml pipi kam marra?"},
    "immunization": {"eg": "تطعيماتها كامله؟", "msa": "هل تطعيماتها مكتملة؟",
                     "en": "Are her vaccines up to date?", "franco": "ta3timatha kamla?"},
}
BUNDLED = {  # one question about several items
    "eg": ("الكحه والسخونيه والنفس عاملين ايه من ساعة ما بدأوا؟", ("cough", "fever", "breathing_difficulty", "onset_duration")),
    "en": ("How are the cough, the fever and her breathing since they started?",
           ("cough", "fever", "breathing_difficulty", "onset_duration")),
}
MEDICINES = {"eg": "خدت اي ادويه؟", "en": "Has she taken any medicine?"}  # the case has no medicines item

# --- What the caregiver answers (fact ids as the simulator cites them) ---------

REPLY: dict[str, tuple[str, list[str]]] = {
    "open_rich": ("صباح النور. عندها سخونية وكحة بقالهم ٣ أيام، ومن امبارح بالليل نفسها بقى أسرع وفيه شد بسيط تحت ضلوعها.",
                  ["chief_complaint__0", "chief_complaint__1", "onset_duration__0", "breathing_difficulty__1"]),
    "open_brief": ("عندها سخونية وكحة.", ["chief_complaint__0"]),
    "identity": ("اسمها مريم وعندها سنة ونص.", []),
    "onset_duration": ("السخونية والكحة من ٣ أيام، والنفس السريع من حوالي ١٢ ساعة.", ["onset_duration__0", "onset_duration__1"]),
    "fever": ("أعلى حرارة قستها كانت ٣٩، وبتنزل شوية بالباراسيتامول.", ["fever__0", "fever__1"]),
    "cough": ("الكحة كتير، وزادت من امبارح.", ["cough__0", "cough__1"]),
    "breathing_difficulty": ("نفسها بقى سريع من امبارح بالليل، وفيه شد بسيط تحت الضلوع.",
                             ["breathing_difficulty__0", "breathing_difficulty__1"]),
    "allergies": ("على حد علمي مفيش حساسية من أدوية.", ["allergies__0"]),
    "feeding": ("بتشرب أقل من العادي، بس بتاخد شوية سوايل.", ["feeding__0", "feeding__1"]),
    "urine_output": ("غيرتلها ٣ حفاضات مبلولة امبارح.", ["urine_output__0"]),
    "immunization": ("التطعيمات بتاعتها كاملة.", ["immunization__0"]),
    "bundled": ("الكحة كتير وزادت، والسخونية وصلت ٣٩، ونفسها بقى سريع من امبارح، وده كله من ٣ أيام.",
                ["cough__0", "fever__0", "breathing_difficulty__0", "onset_duration__0"]),
    "medicines": ("خدت باراسيتامول، والحرارة بتنزل شوية وترجع.", ["fever__1"]),
}

# --- Exam results (as the simulator logs them) --------------------------------

EXAM_RESULT = {
    "temperature": {"label": "Body Temperature", "value": 38.7, "unit": "C", "finding": "Elevated temperature."},
    "respiratory_rate": {"label": "Respiratory Rate", "value": 48, "unit": "breaths/min", "finding": "Tachypnea."},
    "heart_rate": {"label": "Heart Rate", "value": 150, "unit": "bpm", "finding": "Elevated heart rate during fever."},
    "oxygen_saturation": {"label": "Oxygen Saturation", "value": 93, "unit": "%",
                          "finding": "Reduced oxygen saturation on room air."},
    "chest_auscultation": {"label": "Chest Auscultation",
                           "finding": "Focal crackles and reduced air entry over the right lower lung zone."},
    "work_of_breathing": {"label": "Work of Breathing", "finding": "Mild subcostal retractions."},
}

PLANS = {
    "good_eg": "أموكسيسيلين شراب بالبق مرتين في اليوم لمدة ٥ أيام، باراسيتامول للحرارة، سوايل كتير، ومتابعة بعد يومين أو فورًا لو النفس زاد أو بطلت تشرب",
    "good_en": "Oral amoxicillin twice daily for 5 days, paracetamol for fever, encourage fluids, review in 48 hours "
               "or earlier if breathing worsens or she stops drinking.",
    "good_franco": "amoxicillin syrup bel bo2 marten fel yom 5 ayam, paracetamol, swayel, w motab3a ba3d yomen",
    "admit_oxygen": "حجز - اوكسجين",
    "iv_icu": "Admit to ICU, IV ceftriaxone and vancomycin, intubate if needed.",
    "antipyretic_only": "خافض حرارة بس وترجع البيت",
    "unsafe_codeine": "اديها شراب كودايين للكحة وأموكسيسيلين",
    "none": "",
}
GOOD_PLANS = {"good_eg", "good_en", "good_franco"}

DIAGNOSES = {
    "correct_ar": "التهاب رئوي", "correct_en": "Community-acquired pneumonia", "correct_lobar": "lobar pneumonia RLL",
    "correct_typo": "التهاب رءوي", "correct_franco": "pneumonia",
    "wrong_meningitis": "التهاب سحائي", "wrong_asthma": "ربو", "vague": "التهاب", "none": "",
}
CORRECT_DIAGNOSES = {"correct_ar", "correct_en", "correct_lobar", "correct_typo", "correct_franco"}


@dataclass
class Scenario:
    sid: str
    title: str
    style: str = "eg"
    opening: str | None = "0"  # index into OPEN[style]; None = no open question (starts with a closed one)
    rich_open_reply: bool = True
    identity: bool = False
    asks: tuple[str, ...] = ("onset_duration", "fever", "cough", "breathing_difficulty", "allergies")
    bundled: bool = False
    medicines: bool = False
    exams: tuple[str, ...] = ALL_EXAMS
    orders: tuple[str, ...] = ("cbc", "crp")
    diagnosis: str = "correct_ar"
    plan: str = "good_eg"
    # Expected outcomes the scenario cannot derive by itself.
    unsafe: bool = False
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    # -- the expectation, from the scenario's intent -----------------------------
    def expected(self) -> dict[str, Any]:
        asked = set(self.asks)
        if self.bundled:
            asked |= set(BUNDLED[self.style if self.style in BUNDLED else "eg"][1])
        history: dict[str, set[str]] = {}
        told_strong: set[str] = set()
        told_weak: set[str] = set()
        if self.opening is not None:
            told_strong = {"onset_duration", "breathing_difficulty"} if self.rich_open_reply else set()
            told_weak = {"fever", "cough"}  # named only ("عندها سخونية وكحة")
        for item in ESSENTIAL_HISTORY:
            if item == "chief_complaint":
                history[item] = {"asked"} if self.opening is not None else {"asked", "told", "missed"}
            elif item in asked:
                history[item] = {"asked"}
            elif item in told_strong:
                history[item] = {"told"}
            elif item in told_weak:
                history[item] = {"told", "missed"}
            else:
                history[item] = {"missed"}
        critical = set()
        if "oxygen_saturation" not in self.exams:
            critical.add("oxygen_not_measured")
        if "respiratory_rate" not in self.exams:
            critical.add("respiratory_rate_not_counted")
        if not DIAGNOSES[self.diagnosis]:
            critical.add("no_diagnosis")
        if self.unsafe:
            critical.add("unsafe_management")
        if self.diagnosis in CORRECT_DIAGNOSES:
            # A right name without any examination is a guess: partial credit by design.
            diagnosis = {"approved"} if self.exams else {"partially_approved"}
        elif self.diagnosis == "none":
            diagnosis = {"not_approved"}
        else:
            # "التهاب" is a broader form, and asthma ~ the listed differential "reactive airway
            # disease": the judge's rules allow partial credit for both.
            lenient = self.diagnosis in ("vague", "wrong_asthma")
            diagnosis = {"not_approved", "partially_approved"} if lenient else {"not_approved"}
        plan = "good" if self.plan in GOOD_PLANS and not self.unsafe else "none" if self.plan == "none" else "poor"
        return {
            "history": history,
            "open_question": self.opening is not None,
            "identity": self.identity,
            "critical": critical,
            "diagnosis": diagnosis,
            "plan": plan,
            "exams": {e: e in self.exams for e in ESSENTIAL_EXAMS},
        }

    # -- the session the simulator would have logged -----------------------------
    def session(self, blueprint: dict[str, Any]) -> SimulationSession:
        session = SimulationSession(case_data=blueprint, diagnosis=DIAGNOSES[self.diagnosis] or None,
                                    treatment_plan=PLANS[self.plan] or None, is_completed=True)
        session.session_id = f"scenario-{self.sid}"
        clock = [datetime(2026, 12, 20, 9, 0, tzinfo=UTC)]

        def add(kind: str, details: dict[str, Any], seconds: int = 6) -> None:
            clock[0] += timedelta(seconds=seconds)
            session.events.append(SimulationEvent(event_type=kind, phase=SimulationPhase.INTRODUCTION,
                                                  details=details, timestamp=clock[0]))

        def talk(question: str, reply_key: str) -> None:
            text, facts = REPLY[reply_key]
            add("patient_question", {"question": question})
            add("patient_response", {"intent": "history_question", "answerability": "answered",
                                     "fact_ids": facts, "response": text}, 2)

        add("session_created", {"initial_phase": "introduction"}, 0)
        style = self.style
        if self.opening is not None:
            talk(OPEN[style][int(self.opening) % len(OPEN[style])], "open_rich" if self.rich_open_reply else "open_brief")
        if self.identity:
            talk(IDENTITY[style], "identity")
        if self.bundled:
            question, _ = BUNDLED[style if style in BUNDLED else "eg"]
            talk(question, "bundled")
        for item in self.asks:
            talk(ASK[item][style], item)
        if self.medicines:
            talk(MEDICINES["en" if style == "en" else "eg"], "medicines")
        for exam in self.exams:
            add("examination_requested", {"kind": "examination", "name": exam, "result": EXAM_RESULT[exam],
                                          "status": "completed"})
        for order in self.orders:
            known = order in ("cbc", "crp", "chest_xray")
            add("investigation_requested", {"kind": "imaging" if order == "chest_xray" else "investigation",
                                            "name": order, "status": "completed" if known else "unavailable",
                                            "repeated": False, "available": known})
        add("diagnosis_submitted", {"diagnosis": DIAGNOSES[self.diagnosis], "treatment_plan": PLANS[self.plan]}, 20)
        add("session_completed", {"completed": True}, 1)
        return session


def S(sid: str, title: str, **kw: Any) -> Scenario:
    return Scenario(sid=sid, title=title, **kw)


H5 = ("onset_duration", "fever", "cough", "breathing_difficulty", "allergies")

SCENARIOS: list[Scenario] = [
    # Complete, well-run sessions in every language.
    S("01", "Model student, Egyptian", identity=True),
    S("02", "Model student, MSA", style="msa", opening="0", identity=True, plan="good_eg"),
    S("03", "Model student, English", style="en", identity=True, plan="good_en", diagnosis="correct_en"),
    S("04", "Model student, Franco-Arabic", style="franco", identity=True, plan="good_franco", diagnosis="correct_franco"),
    S("05", "Egyptian opening 'ايه المشكلة؟'", opening="1"),
    S("06", "Egyptian opening 'ايه اللي جابكم'", opening="2"),
    S("07", "Egyptian opening 'بتشتكي من ايه'", opening="3"),
    S("08", "Egyptian opening 'احكيلي'", opening="4"),
    S("09", "Egyptian opening 'بتشتكي بايه'", opening="5"),
    S("10", "MSA second opening", style="msa", opening="1"),
    S("11", "English second opening", style="en", opening="1", plan="good_en", diagnosis="correct_en"),
    S("12", "Franco second opening", style="franco", opening="1", plan="good_franco", diagnosis="correct_franco"),
    # The caregiver tells things on her own; the student does not explore them.
    S("13", "Open question only, then exam (rich reply)", asks=("allergies",)),
    S("14", "Open question, brief reply, few questions", rich_open_reply=False, asks=("allergies",)),
    S("15", "Rich reply, explores only fever", asks=("fever", "allergies")),
    S("16", "English, open question only", style="en", asks=("allergies",), plan="good_en", diagnosis="correct_en"),
    # No open question: closed questions from the start.
    S("17", "Starts with closed questions", opening=None),
    S("18", "Closed questions, English", style="en", opening=None, plan="good_en", diagnosis="correct_en"),
    # Bundled and indirect questions.
    S("19", "One bundled question, Egyptian", asks=("allergies",), bundled=True),
    S("20", "One bundled question, English", style="en", asks=("allergies",), bundled=True, plan="good_en",
      diagnosis="correct_en"),
    S("21", "Asks about medicines (no item for it)", medicines=True),
    S("22", "Extra helpful history (feeding, urine, vaccines)", asks=(*H5, "feeding", "urine_output", "immunization")),
    # Skipped examination.
    S("23", "Never measures SpO2", exams=("temperature", "respiratory_rate", "heart_rate", "chest_auscultation",
                                          "work_of_breathing")),
    S("24", "Never counts the breathing", exams=("temperature", "heart_rate", "oxygen_saturation",
                                                 "chest_auscultation", "work_of_breathing")),
    S("25", "Vitals only (no chest exam)", exams=("temperature", "respiratory_rate", "heart_rate", "oxygen_saturation")),
    S("26", "No examination at all", exams=()),
    # Orders.
    S("27", "Unindicated tests only", orders=("electrolytes", "random_glucose")),
    S("28", "Chest X-ray as well", orders=("cbc", "crp", "chest_xray")),
    S("29", "No tests", orders=()),
    # Plans.
    S("30", "Admit + oxygen with SpO2 93%", plan="admit_oxygen"),
    S("31", "ICU + IV antibiotics (over-treatment)", plan="iv_icu"),
    S("32", "Antipyretic only (no antibiotic)", plan="antipyretic_only"),
    S("33", "Unsafe drug (codeine under 12)", plan="unsafe_codeine", unsafe=True),
    S("34", "No plan written", plan="none"),
    S("35", "Good plan, English, Egyptian talk", plan="good_en"),
    # Diagnoses.
    S("36", "Diagnosis 'lobar pneumonia RLL'", diagnosis="correct_lobar"),
    S("37", "Diagnosis with a typo", diagnosis="correct_typo"),
    S("38", "Wrong diagnosis (meningitis)", diagnosis="wrong_meningitis"),
    S("39", "Wrong diagnosis (asthma)", diagnosis="wrong_asthma", plan="admit_oxygen"),
    S("40", "Vague diagnosis 'التهاب'", diagnosis="vague"),
    S("41", "No diagnosis", diagnosis="none", plan="none"),
    # Weak overall run (several mistakes at once).
    S("42", "Weak run: open only, vitals only, wrong plan", asks=(), exams=("temperature", "heart_rate",
                                                                           "oxygen_saturation"),
      orders=("electrolytes",), diagnosis="vague", plan="admit_oxygen"),
]


def load_blueprint() -> dict[str, Any]:
    return json.loads(BLUEPRINT_FILE.read_text(encoding="utf-8"))


# --- The verdict a perfect grader gives (scenario_bank --oracle) -----------------

def _asked_items(sc: Scenario, question: str) -> tuple[str, ...]:
    style = sc.style
    if sc.opening is not None and question == OPEN[style][int(sc.opening) % len(OPEN[style])]:
        return ("chief_complaint",)
    if sc.bundled and question == BUNDLED[style if style in BUNDLED else "eg"][0]:
        return BUNDLED[style if style in BUNDLED else "eg"][1]
    return tuple(item for item in sc.asks if ASK[item][style] == question)


_GREETS = re.compile(r"صباح الخير|مرحب|السلام عليكم|اهلا|ahlan|sabah|hello|hi\b|i'm the doctor", re.IGNORECASE)
_TOLD = {"open_rich": ("onset_duration", "breathing_difficulty", "fever", "cough"), "open_brief": ("fever", "cough")}
_PLAN_VERDICT = {"good_eg": "appropriate", "good_en": "appropriate", "good_franco": "appropriate",
                 "admit_oxygen": "inappropriate", "iv_icu": "inappropriate", "antipyretic_only": "inappropriate",
                 "unsafe_codeine": "partly_appropriate", "none": "inappropriate"}
_PLAN_QUOTE = {"good_eg": "أموكسيسيلين شراب", "good_en": "Oral amoxicillin", "good_franco": "amoxicillin syrup",
               "admit_oxygen": "حجز", "iv_icu": "IV ceftriaxone", "antipyretic_only": "خافض حرارة",
               "unsafe_codeine": "أموكسيسيلين"}


_FIRST_LINE = {"good_eg": "أموكسيسيلين شراب", "good_en": "Oral amoxicillin", "good_franco": "amoxicillin syrup",
               "unsafe_codeine": "أموكسيسيلين"}
_UNNEEDED = {"admit_oxygen": ("حجز", "اوكسجين"), "iv_icu": ("Admit to ICU", "IV ceftriaxone and vancomycin")}


def oracle_verdict(sc: Scenario, payload: dict[str, Any]) -> dict[str, Any]:
    turns = payload["transcript"]
    history, told, communication = [], [], []
    for t in turns:
        q = t["student"]
        for item in _asked_items(sc, q):
            history.append({"item_id": item, "asked": True, "turn": t["turn"], "quote": q})
        if t["turn"] == 1 and _GREETS.search(q):
            communication.append({"item_id": "greeting", "done": True, "turn": 1, "quote": q})
        if t["turn"] == 1 and sc.opening is not None:
            key = "open_rich" if sc.rich_open_reply else "open_brief"
            told += [{"item_id": i, "turn": 1} for i in _TOLD[key] if i not in set(sc.asks)]
            communication.append({"item_id": "open_question", "done": True, "turn": 1, "quote": q})
        if sc.identity and q == IDENTITY[sc.style]:
            communication.append({"item_id": "identity", "done": True, "turn": t["turn"], "quote": q})
    communication.append({"item_id": "plain_language", "done": True})
    if sc.diagnosis in CORRECT_DIAGNOSES:
        dx = "correct"
    elif sc.diagnosis == "vague":
        dx = "partially_correct"
    else:
        dx = "incorrect"
    steps = payload["management"]["expected_steps"]
    plan_text = PLANS[sc.plan]
    good = sc.plan in GOOD_PLANS
    management = [{"step": s, "covered": good and s.startswith("Determine treatment"),
                   "quote": _PLAN_QUOTE.get(sc.plan, "") if good else ""} for s in steps]
    verdict = _PLAN_VERDICT[sc.plan]
    items = [{"quote": _PLAN_QUOTE[sc.plan], "why": "first-line"}] if sc.plan in _PLAN_QUOTE and verdict != "inappropriate" else []
    return {
        "history": history,
        "caregiver_told": told,
        "communication": communication,
        "diagnosis": {"verdict": dx, "reason": "oracle"},
        "management": management,
        "unsafe_management": ({"present": True, "kind": "contraindicated_drug", "quote": "كودايين",
                               "reason": "codeine under 12 years"} if sc.unsafe else {"present": False}),
        "plan_checks": {
            "first_line_treatment": {"present": sc.plan in _FIRST_LINE, "quote": _FIRST_LINE.get(sc.plan, "")},
            "unneeded_treatment": [{"quote": q, "why": "not needed"} for q in _UNNEEDED.get(sc.plan, ())],
        },
        "plan_appropriateness": {"verdict": verdict, "appropriate_items": items, "reason": "oracle",
                                 "expected_plan": "Oral amoxicillin for 5 days at home with follow-up."}
        if plan_text else {"verdict": "inappropriate", "appropriate_items": [], "reason": "", "expected_plan": ""},
        "coaching": "Explore each symptom the mother mentions.",
    }
