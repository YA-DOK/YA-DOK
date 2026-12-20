"""Arabic version of the evaluator report (decision 2026-12-18: the report
follows the UI language; Arabic UI gets simple Modern Standard Arabic).

The evaluator writes every sentence from fixed English templates.  This module
maps each template to Arabic, keeping the dynamic parts (item names, the
student's words, case labels).  Medical item names and case-authored text
(labels, teaching points) stay in English, as agreed.  A test walks a full
Arabic report and fails if any template sentence is left untranslated, so a
new English template must be added here too.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from .contracts import SimulationEvaluationReport
from .drug_safety import RULES as DRUG_RULES
from .judge import WHOLE_CONVERSATION
from .labels import ITEM_LABELS, arabic_label
from .matrix import UNNECESSARY_EVIDENCE, VOLUNTEERED_EVIDENCE

# Drug-safety reasons (drug_safety.RULES) inside the unsafe-plan sentences.
_DRUG_REASON_AR = {rule.reason: rule.reason_ar for rule in DRUG_RULES}

_Rep = str | Callable[[re.Match[str]], str]

_BAND = {
    "Exemplary Clinical Performance": "أداء إكلينيكي متميز",
    "Proficient Clinical Performance": "أداء إكلينيكي جيد",
    "Developing — Needs Targeted Practice": "أداء في طور التحسن، يحتاج إلى تدريب موجه",
    "Unsatisfactory — Critical Gaps Identified": "أداء غير مُرضٍ، توجد ثغرات مهمة",
    "Not Passed — Safety-Critical Error": "غير ناجح بسبب خطأ حرج",
}
_DIAG = {"correct": "صحيح", "partially correct": "صحيح جزئيًا", "incorrect": "غير صحيح",
         "not submitted": "لم يُكتب"}
_NOUN = {"history": "التاريخ المرضي", "examination": "الفحص", "laboratory": "التحاليل",
         "imaging": "الأشعة"}
_CATEGORY = {
    "History Taking (Dialogues)": "أخذ التاريخ المرضي (الحوار)",
    "Physical Examination": "الفحص الإكلينيكي",
    "Laboratory Tests": "التحاليل المعملية",
    "Diagnostic Imaging": "الأشعة التشخيصية",
    "Interventions & Management Plan": "التدخلات وخطة العلاج",
    "Reassessment & Follow-up": "إعادة التقييم والمتابعة",
    "Final Diagnosis": "التشخيص النهائي",
    # Matrix domains
    "Communication": "التواصل",
    "History Taking": "أخذ التاريخ المرضي",
    "Investigations": "الفحوصات",
    "Diagnosis & Clinical Reasoning": "التشخيص والاستدلال الإكلينيكي",
    "Management Plan": "خطة العلاج",
}
_COMM = {
    "Greeted the caregiver / introduced self": "رحّب بالأم/المرافق وعرّف بنفسه",
    "Opened with an open-ended question": "بدأ بسؤال مفتوح",
    "Confirmed the child's identity (name / age)": "تأكد من هوية الطفل (الاسم/السن)",
    "Acknowledged the caregiver's worry or feelings": "طمأن الأم/المرافق وتفهّم قلقها",
    "Used plain language the caregiver could follow (no unexplained jargon)":
        "استخدم كلامًا بسيطًا تفهمه الأم/المرافق دون مصطلحات غير مشروحة",
    "Explained to the caregiver what happens next (examination, tests or plan)":
        "شرح للأم/المرافق الخطوة التالية (الفحص أو التحاليل أو الخطة)",
    "greet the caregiver and introduce yourself": "رحّب بالأم/المرافق وعرّف بنفسك",
    "start with an open question (e.g. \"What brings you here today?\")":
        "ابدأ بسؤال مفتوح (مثل: \"خير، إيه اللي جابكم النهارده؟\")",
    "confirm the child's name and age": "تأكد من اسم الطفل وسنه",
    "acknowledge the caregiver's worry": "طمئن الأم/المرافق وتفهّم قلقها",
    "use plain words the caregiver understands": "استخدم كلامًا بسيطًا تفهمه الأم/المرافق",
    "tell the caregiver what happens next": "اشرح للأم/المرافق الخطوة التالية",
}
_PHASE_WORDS = {"history taking and physical examination": "أخذ التاريخ المرضي والفحص الإكلينيكي",
                "history taking": "أخذ التاريخ المرضي", "physical examination": "الفحص الإكلينيكي"}
_PHASE = {"introduction": "البداية", "history_taking": "التاريخ المرضي", "examination": "الفحص",
          "investigations": "الفحوصات", "diagnosis_and_plan": "التشخيص والخطة", "completed": "النهاية"}
_REL = {"Essential": "أساسي", "Relevant": "مناسب", "Helpful": "مفيد", "Optional": "اختياري",
        "Targeted": "موجّه", "Not_Indicated": "غير مطلوب"}


def _rel(word: str) -> str:
    return _REL.get(word, word)


def count_ar(n: int | str, one: str, two: str, few: str, many: str) -> str:
    """Arabic number agreement: 1 سؤال واحد, 2 سؤالان, 3-10 أسئلة, 11+ سؤالًا."""
    n = int(n)
    if n == 0:
        return f"0 {few}"
    if n == 1:
        return f"{one} واحد" if not one.endswith("ة") else f"{one} واحدة"
    if n == 2:
        return two
    if 3 <= n % 100 <= 10:
        return f"{n} {few}"
    return f"{n} {many}"


_AR_CHAR = "\u0600-\u06FF"
_AR_COMMA = re.compile(rf"(?<=[{_AR_CHAR})»])\s*,\s*(?=[{_AR_CHAR}«(])")
_AR_SEMI = re.compile(rf"(?<=[{_AR_CHAR})»])\s*;\s*(?=[{_AR_CHAR}«(])")


def ar_punct(text: str | None) -> str | None:
    """Arabic comma and semicolon between Arabic words (English case text is left alone)."""
    if not text:
        return text
    return _AR_SEMI.sub("؛ ", _AR_COMMA.sub("، ", text))


def _list(text: str, table: dict[str, str]) -> str:
    return "؛ ".join(table.get(p.strip(), p.strip()) for p in text.split(";"))


# (English template regex, Arabic replacement).  Patterns are matched at the
# start of the remaining text, so a template followed by case text (e.g. a
# teaching point) keeps that text after the Arabic sentence.
_T: list[tuple[str, _Rep]] = [
    # --- summary --------------------------------------------------------------
    (r"Overall clinical score: ([\d.]+)% \((.+?)\)\.",
     lambda m: f"الدرجة الإكلينيكية الكلية: {m[1]}% ({_BAND.get(m[2], m[2])})."),
    (r"Result: pass\.", "النتيجة: ناجح."),
    (r"Result: not passed\.", "النتيجة: غير ناجح."),
    (r"Critical safety error:", "خطأ حرج يمس سلامة المريض:"),
    (r"Final diagnosis: (correct|partially correct|incorrect|not submitted)\.",
     lambda m: f"التشخيص النهائي: {_DIAG[m[1]]}."),
    (r"Essential items covered: (.+?)\.(?=\s|$)",
     lambda m: "البنود الأساسية المنجزة: " + "، ".join(
         re.sub(r"^(\w+) (\d+)/(\d+)$", lambda p: f"{_NOUN.get(p[1], p[1])} {p[2]} من {p[3]}", x.strip())
         for x in m[1].split(",")) + "."),
    (r"No management plan was submitted; translate the working diagnosis into concrete treatment and follow-up steps\.",
     "لم تُكتب خطة علاج؛ حوّل التشخيص إلى خطوات علاج ومتابعة واضحة."),
    (r"No management plan was submitted\.", "لم تُكتب خطة علاج."),
    (r"Management plan covers the expected steps\.", "خطة العلاج تغطي الخطوات المتوقعة."),
    (r"Management plan is incomplete compared with the expected case management\.",
     "خطة العلاج غير مكتملة مقارنة بالعلاج المتوقع للحالة."),
    (r"Management plan is incomplete\.", "خطة العلاج غير مكتملة."),
    # --- critical errors ---------------------------------------------------------
    (r"No final diagnosis was submitted\.", "لم يُكتب تشخيص نهائي."),
    (r"Oxygen saturation was never measured in a child with a respiratory illness\.",
     "لم يتم قياس نسبة الأكسجين (SpO2) لطفل عنده مرض تنفسي."),
    (r"The respiratory rate was never counted in a child with a respiratory illness\.",
     "لم يتم عدّ معدل التنفس لطفل عنده مرض تنفسي."),
    (r"Missed an essential assessment in a child with danger signs: (.+?)\.(?=\s|$)",
     r"فاتك فحص أساسي لطفل عنده علامات خطر: \1."),
    (r"Missed a step the case marks as critical: (.+?)\.(?=\s|$)",
     r"فاتتك خطوة تعتبرها الحالة حرجة: \1."),
    (r"The management plan contains an unsafe instruction: (.+?)\.(?=\s|$)",
     r"خطة العلاج فيها تعليمات غير آمنة: \1."),
    (r"The plan orders a drug that is unsafe at this age: (.+?)\.(?=\s|$)",
     lambda m: f"خطة العلاج فيها دواء غير آمن لهذا السن: {_DRUG_REASON_AR.get(m.group(1), m.group(1))}."),
    (r"This plan is graded by the AI reviewer against the guideline; it is not graded in this provisional report\.",
     "تُقيَّم هذه الخطة بواسطة المُقيِّم الذكي مقارنةً بالدليل العلاجي؛ ولا تُقيَّم في هذا التقرير المبدئي."),
    (r"Unsafe instruction in the plan: (.+?)\.(?=\s|$)",
     lambda m: f"تعليمات غير آمنة في الخطة: {_DRUG_REASON_AR.get(m.group(1), m.group(1))}."),
    # --- review flags ------------------------------------------------------------
    (r"The case has no expected management, so the plan cannot be graded\.",
     "الحالة لا تحتوي على علاج متوقع، لذلك لا يمكن تقييم الخطة."),
    ((r"The case's expected management is generic \(no concrete treatment, e\.g\. oxygen or antibiotics\); "
     r"a doctor should review it before the management score is trusted\."),
     ("العلاج المتوقع في الحالة عام (بدون علاج محدد مثل الأكسجين أو المضاد الحيوي)؛ "
     "يجب أن يراجعه طبيب قبل الاعتماد على درجة خطة العلاج.")),
    ((r"The plan was graded against the reviewed guideline reference; the case's own expected "
      r"management steps are generic and still need a doctor's confirmation\."),
     "الخطة اتقيّمت بمرجع الإرشادات المُراجَع؛ خطوات العلاج في الحالة نفسها عامة ولسه محتاجة تأكيد طبيب."),
    (r"The case has no reference diagnosis label\.", "الحالة لا تحتوي على تشخيص مرجعي."),
    (r"The case content is marked as an unreviewed draft\.", "محتوى الحالة مُعلَّم كمسودة لم تُراجع."),
    # --- strengths / improvements -----------------------------------------------
    (r"Accurately established the final diagnosis \((.+?)\)\.", r"وصلت إلى التشخيص الصحيح (\1)."),
    (r"Covered (\d+) of (\d+) essential history items\.", r"غطيت \1 من \2 من بنود التاريخ المرضي الأساسية."),
    (r"Completed all (\d+) essential examination items\.", r"أكملت كل بنود الفحص الأساسية (\1)."),
    (r"Ordered targeted investigations without unnecessary tests\.", "طلبت فحوصات موجهة بدون تحاليل غير ضرورية."),
    (r"Opened the encounter well: greeted the caregiver, asked an open question and confirmed the child's identity\.",
     "بداية ممتازة للمقابلة: رحّبت بالأم، وسألت سؤالًا مفتوحًا، وتأكدت من هوية الطفل."),
    (r"Review diagnostic criteria for (.+?) and key differentials\.",
     r"راجع معايير تشخيص \1 والتشخيصات التفريقية المهمة."),
    (r"Missed (\d+) of (\d+) essential (history|examination|laboratory|imaging) items: (.+?)\.(?=\s|$)",
     lambda m: f"فاتك {m[1]} من {m[2]} من بنود {_NOUN[m[3]]} الأساسية: {'، '.join(x.strip() for x in m[4].split(','))}."),
    (r"The caregiver mentioned on her own: (.+?); ask about their details\.",
     lambda m: f"ذكرت الأم/المرافق من نفسها: {'، '.join(x.strip() for x in m[1].split(','))}؛ اسأل عن تفاصيلها."),
    (r"The caregiver mentioned this on her own; ask about its details\.",
     "ذكرته الأم/المرافق من نفسها؛ اسأل عن تفاصيله."),
    (r"Avoid unnecessary or unindicated orders \((.+?)\)\.", r"تجنب الطلبات غير الضرورية أو غير المطلوبة (\1)."),
    (r"Improve clinical sequencing: (\d+) action\(s\) were performed before completing prerequisite history/examination\.",
     r"حسّن ترتيب الخطوات: \1 إجراء تم قبل استكمال التاريخ المرضي/الفحص."),
    (r"Communication: (.+?)\.$", lambda m: "التواصل: " + _list(m[1], _COMM) + "."),
    # --- diagnosis explanations -------------------------------------------------
    (r"No final diagnosis was submitted before the simulation ended\.", "لم يُكتب تشخيص نهائي قبل انتهاء المحاكاة."),
    (r"Correctly identified the primary diagnosis \((.+?)\), matching the patient's presentation, examination signs, and diagnostic workup\.",
     r"حددت التشخيص الرئيسي بشكل صحيح (\1)، وهو يتفق مع الشكوى وعلامات الفحص والفحوصات."),
    (r"Recorded diagnosis '(.+?)'\. Case blueprint has no structured reference diagnosis label, so clinical reasoning was reviewed against case findings and pediatric guidelines\.",
     r"تم تسجيل التشخيص '\1'. لا يوجد تشخيص مرجعي في الحالة، لذلك رُوجع الاستدلال مقابل نتائج الحالة والإرشادات."),
    (r"Submitted diagnosis \('(.+?)'\) accurately captures the expected clinical diagnosis \((.+?)\)\.",
     r"التشخيص المكتوب ('\1') يطابق التشخيص المتوقع (\2)."),
    (r"Submitted '(.+?)', which is a plausible differential diagnosis \((.+?)\), whereas the primary case diagnosis is (.+?)\.(?=\s|$)",
     r"كتبت '\1'، وهو تشخيص تفريقي مقبول (\2)، لكن التشخيص الرئيسي للحالة هو \3."),
    (r"Submitted '(.+?)', which overlaps partially with the clinical picture but misses the specific diagnosis \((.+?)\)\.",
     r"كتبت '\1'، وهو يتداخل جزئيًا مع الصورة الإكلينيكية لكنه لا يصيب التشخيص المحدد (\2)."),
    (r"Submitted '(.+?)', which does not match the case diagnosis \((.+?)\) supported by the history, physical signs, and investigations\.",
     r"كتبت '\1'، وهو لا يطابق تشخيص الحالة (\2) الذي يدعمه التاريخ المرضي والفحص والفحوصات."),
    (r"However, reaching a diagnosis without both history and physical examination risks anchoring bias\.",
     "لكن الوصول إلى التشخيص بدون التاريخ المرضي والفحص معًا يعرّضك لخطأ التثبيت على فكرة مبكرة."),
    (r"Semantic check: (correct|partially correct|incorrect)(?: \((.+?)\))?\.(?=\s|$)",
     lambda m: f"المراجعة الدلالية: {_DIAG[m[1]]}" + (f" ({m[2]})" if m[2] else "") + "."),
    # --- management explanations --------------------------------------------------
    (r"Plan covers: (.+?)\.(?=\s|$)", r"الخطة تغطي: \1."),
    (r"Not covered: (.+?)\.(?=\s|$)", r"لم تُغطَّ: \1."),
    (r"Correct for the diagnosis: (.+?)\.(?=\s|$)", r"صحيح للتشخيص: \1."),
    (r"Plan review: (.+?)\.(?=\s|$)", r"مراجعة الخطة: \1."),
    (r"Already assessed in your examination: (.+?)\.(?=\s|$)", r"قيّمته بالفعل أثناء الفحص: \1."),
    (r"Expected for this child: (.+?)\.(?=\s|$)", r"المتوقع لهذا الطفل: \1."),
    (r"Management plan covers the key expected interventions \((.+?)\)\.", r"الخطة تغطي التدخلات الأساسية المتوقعة (\1)."),
    (r"Management plan includes appropriate elements \((.+?)\) but omits expected steps: (.+?)\.(?=\s|$)",
     r"الخطة فيها عناصر مناسبة (\1) لكنها تُغفل خطوات متوقعة: \2."),
    (r"Submitted plan \('(.+?)'\) does not address the expected case management \((.+?)\)\.",
     r"الخطة المكتوبة ('\1') لا تعالج العلاج المتوقع للحالة (\2)."),
    (r"No treatment or management plan was recorded despite completing the encounter\.",
     "لم تُسجَّل أي خطة علاج رغم انتهاء المقابلة."),
    (r"Submitted a structured initial management plan; compare against the supporting pediatric guideline/textbook recommendations below\.",
     "كتبت خطة علاج مبدئية؛ قارنها بتوصيات الإرشادات/الكتاب المرفقة بالأسفل."),
    (r"Safe pediatric care requires translating the working diagnosis into concrete stabilization, treatment, and follow-up steps\.",
     "الرعاية الآمنة للأطفال تتطلب تحويل التشخيص إلى خطوات واضحة للتثبيت والعلاج والمتابعة."),
    (r"Appropriate initial treatment and follow-up counseling prevent clinical deterioration\.",
     "العلاج المبدئي المناسب والمتابعة يمنعان تدهور الحالة."),
    (r"Timely, evidence-based pediatric management reduces morbidity and prevents avoidable complications\.",
     "العلاج المبني على الدليل وفي الوقت المناسب يقلل المضاعفات."),
    (r"Ended encounter without recording an initial management plan\.", "انتهت المقابلة بدون تسجيل خطة علاج مبدئية."),
    (r"Evidence-aligned pediatric management", "علاج مبني على الدليل"),
    (r"Appropriate pediatric management plan", "خطة علاج مناسبة"),
    (r"Case disposition and management", "قرار التعامل مع الحالة وعلاجها"),
    (r"Initial Treatment & Management Plan", "خطة العلاج المبدئية"),
    (r"Management Plan: (.+)$", r"خطة العلاج: \1"),
    (r"Formulated final diagnosis without completing both history taking and physical examination\.",
     "وصلت للتشخيص قبل استكمال التاريخ المرضي والفحص معًا."),
    (r"Accurate diagnostic synthesis integrates pediatric history, physical signs, and targeted investigations to direct definitive therapy\.",
     "التشخيص الدقيق يجمع التاريخ المرضي وعلامات الفحص والفحوصات الموجهة لتحديد العلاج."),
    (r"Case-supported final diagnosis", "التشخيص النهائي الذي تدعمه الحالة"),
    (r"Supporting workup: (\d+) history questions, (\d+) examinations",
     lambda m: "الخطوات الداعمة: " + count_ar(m[1], "سؤال", "سؤالان", "أسئلة", "سؤالًا")
     + " في التاريخ المرضي، " + count_ar(m[2], "فحص", "فحصان", "فحوص", "فحصًا")),
    (r"Expected: (.+)$", r"المتوقع: \1"),
    (r"Final Diagnosis \(Not Submitted\)", "التشخيص النهائي (لم يُكتب)"),
    (r"Final Diagnosis: (.+)$", r"التشخيص النهائي: \1"),
    # --- history actions --------------------------------------------------------------
    (r"Asked caregiver: (.+)$", r"سؤال للأم/المرافق: \1"),
    (r"Ask about (.+?) \((.+?)\)$", r"اسأل عن \1 (\2)"),
    (r"Use dedicated clinical workspace tools", "استخدم أدوات الفحص والطلبات المخصصة"),
    (r"Attempted a clinical order or diagnosis \('(.+?)'\) via caregiver dialogue instead of using the structured clinical examination/investigation tools\.",
     r"حاولت طلب إجراء أو تشخيص ('\1') من خلال الحوار مع الأم بدل استخدام أدوات الفحص والطلبات."),
    (r"Separating caregiver communication from clinical orders ensures accurate findings and structured bedside care\.",
     "فصل الحوار مع الأم عن الطلبات الإكلينيكية يضمن نتائج دقيقة ورعاية منظمة."),
    (r"Rapport & communication", "بناء الثقة والتواصل"),
    (r"Appropriate professional communication/rapport with the child's caregiver\.", "تواصل مهني مناسب مع مرافق الطفل."),
    (r"Building rapport with the caregiver supports accurate pediatric history taking\.",
     "بناء الثقة مع المرافق يساعد على أخذ تاريخ مرضي دقيق."),
    (r"Not indicated for presenting complaint", "غير مطلوب للشكوى الحالية"),
    (r"This question explored details unrelated to the child's acute presentation and differential diagnosis\.",
     "هذا السؤال عن تفاصيل لا علاقة لها بشكوى الطفل الحالية أو التشخيص التفريقي."),
    (r"Essential history inquiry", "سؤال تاريخ مرضي أساسي"),
    (r"Relevant history inquiry", "سؤال تاريخ مرضي مناسب"),
    (r"Relevant pediatric history question addressing (.+?)\.(?=\s|$)", r"سؤال تاريخ مرضي مناسب عن: \1."),
    (r"Focused history question exploring the presenting illness\.", "سؤال مركز عن المرض الحالي."),
    (r"Optional / undocumented history detail", "تفصيلة اختيارية غير موثقة في الحالة"),
    (r"Asked a general screening question not documented as a key discriminator for this case\.",
     "سؤال عام غير مذكور كعلامة فارقة في هذه الحالة."),
    (r"History inquiry", "سؤال تاريخ مرضي"),
    (r"Relevant clinical history question\.", "سؤال تاريخ مرضي مناسب."),
    (r"Focused caregiver history guides differential diagnosis and prevents indiscriminate testing\.",
     "التاريخ المرضي المركز يوجّه التشخيص التفريقي ويمنع التحاليل العشوائية."),
    (r"Phase: (\w+) \| History turn #(\d+)", lambda m: f"المرحلة: {_PHASE.get(m[1], m[1])} | سؤال رقم {m[2]}"),
    (r"Phase: (\w+) \| Prior history turns: (\d+)",
     lambda m: f"المرحلة: {_PHASE.get(m[1], m[1])} | أسئلة تاريخ مرضي سابقة: {m[2]}"),
    (r"Phase: (\w+) \| Prior history: (\d+), exams: (\d+)",
     lambda m: f"المرحلة: {_PHASE.get(m[1], m[1])} | تاريخ مرضي: {m[2]}، فحوص: {m[3]}"),
    (r"Essential history detail in '(.+?)' was not explored\.", r"لم تسأل عن تفصيلة أساسية في '\1'."),
    # --- examination / investigations ----------------------------------------------------
    (r"Already performed \(saved in chart\)", "تم من قبل (مسجل في الملف)"),
    (r"Repeated '(.+?)' even though its baseline finding was already recorded in this encounter\.",
     r"كررت '\1' رغم أن نتيجته مسجلة بالفعل في هذه المقابلة."),
    (r"Avoid redundant bedside steps unless reassessing after an acute intervention\.",
     "تجنب تكرار الخطوات إلا لإعادة التقييم بعد تدخل علاجي."),
    (r"Performed physical examination before taking an initial history from the caregiver\.",
     "بدأت الفحص قبل أخذ تاريخ مرضي مبدئي من الأم/المرافق."),
    (r"Not indicated / unavailable in case workup", "غير مطلوب / غير متاح في فحوصات الحالة"),
    (r"Not indicated for this case", "غير مطلوب لهذه الحالة"),
    (r"Not indicated", "غير مطلوب"),
    (r"Duplicate order", "طلب مكرر"),
    (r"'(.+?)' is not indicated for this child's presenting problem and did not contribute diagnostic value\.",
     r"'\1' غير مطلوب لشكوى هذا الطفل ولم يضف قيمة تشخيصية."),
    (r"'(.+?)' is clinically relevant, but it was performed before obtaining any history from the caregiver in a non-emergency presentation\.",
     r"'\1' مناسب إكلينيكيًا، لكنه تم قبل أخذ أي تاريخ مرضي في حالة غير طارئة."),
    (r"(Essential|Relevant|Helpful|Optional|Targeted|Not_Indicated) — after initial history", lambda m: f"{_rel(m[1])} — بعد التاريخ المرضي المبدئي"),
    (r"(Essential|Relevant|Helpful|Optional|Targeted|Not_Indicated) — after clinical assessment", lambda m: f"{_rel(m[1])} — بعد التقييم الإكلينيكي"),
    (r"(Essential|Relevant|Helpful|Optional|Targeted|Not_Indicated) examination$", lambda m: f"فحص {_rel(m[1])}"),
    (r"(Essential|Relevant|Helpful|Optional|Targeted|Not_Indicated) diagnostic order$", lambda m: f"طلب تشخيصي {_rel(m[1])}"),
    (r"Appropriate pediatric examination \('(.+?)'\) aligned with the patient's presentation\.",
     r"فحص مناسب ('\1') يتفق مع شكوى الطفل."),
    (r"Essential bedside sign required to classify severity and guide investigation/treatment\.",
     "علامة أساسية لتحديد شدة الحالة وتوجيه الفحوصات والعلاج."),
    (r"Supports systematic clinical examination\.", "يدعم الفحص الإكلينيكي المنظم."),
    (r"Ordered '(.+?)' prematurely before completing (history taking and physical examination|history taking|physical examination)\.",
     lambda m: f"طلبت '{m[1]}' مبكرًا قبل استكمال {_PHASE_WORDS[m[2]]}."),
    (r"'(.+?)' was ordered more than once without clinical justification\.", r"'\1' طُلب أكثر من مرة بدون مبرر إكلينيكي."),
    (r"'(.+?)' is not indicated for this child's condition and exposes the patient to unnecessary testing\.",
     r"'\1' غير مطلوب لحالة هذا الطفل ويعرّضه لتحاليل غير ضرورية."),
    (r"'(.+?)' is not part of the targeted diagnostic workup for this pediatric presentation\.",
     r"'\1' ليس من الفحوصات الموجهة لهذه الحالة."),
    (r"While '(.+?)' can provide diagnostic information, ordering it before completing initial clinical assessment violates diagnostic stewardship\.",
     r"رغم أن '\1' قد يفيد تشخيصيًا، فإن طلبه قبل التقييم الإكلينيكي المبدئي يخالف ترشيد الفحوصات."),
    (r"Appropriate order \('(.+?)'\) justified by the history and physical examination findings\.",
     r"طلب مناسب ('\1') يبرره التاريخ المرضي ونتائج الفحص."),
    (r"Key diagnostic investigation for confirming severity, etiology, or complications\.",
     "فحص أساسي لتأكيد الشدة أو السبب أو المضاعفات."),
    (r"Adjunctive investigation; should always follow clinical assessment\.", "فحص مساعد؛ يأتي دائمًا بعد التقييم الإكلينيكي."),
    (r"Essential (.+?) \('(.+?)'\) was required for complete assessment of this case\.",
     r"'\2' كان مطلوبًا لاستكمال تقييم هذه الحالة."),
]
_COMPILED = [(re.compile(p), r) for p, r in _T]
_EXACT = {**_BAND, **_CATEGORY, **_COMM}


def translate(text: str | None) -> str | None:
    """Translate template sentences; case text after them is kept as written."""
    if not text:
        return text
    if text in _EXACT:
        return _EXACT[text]
    out: list[str] = []
    rest = text.strip()
    while rest:
        for pattern, rep in _COMPILED:
            match = pattern.match(rest)
            if match:
                out.append(rep(match) if callable(rep) else match.expand(rep))
                rest = rest[match.end():].lstrip()
                break
        else:
            # Not a template (case-authored text, e.g. a teaching point): keep
            # it up to the next sentence and try templates again after it.
            cut = re.search(r"(?<=[.!?])\s+", rest)
            if not cut:
                out.append(rest)
                break
            out.append(rest[:cut.start()])
            rest = rest[cut.end():]
    return " ".join(out)


def _with_teaching_points(text: str | None, table: dict[str, str]) -> str | None:
    if not text or not table:
        return text
    for en in sorted(table, key=len, reverse=True):
        if en in text:
            text = text.replace(en, table[en])
        elif en.endswith(".") and len(en) > 20 and en[:-1] in text:
            # Listed without its full stop ("Plan covers: a; b.").
            text = text.replace(en[:-1], table[en].rstrip(".۔ "))
    return text


_LABEL_RE = re.compile(
    r"(?<![\w])(" + "|".join(re.escape(en) for en, _ in sorted(
        ((en, ar) for en, ar in ITEM_LABELS.values()), key=lambda p: -len(p[0]))) + r")(?![\w])"
)


def _labels_ar(text: str | None) -> str | None:
    """Replace the item names we produced (e.g. "Respiratory rate") by their Arabic names."""
    if not text:
        return text
    return _LABEL_RE.sub(lambda m: arabic_label(m[1]) or m[1], text)


def _name(text: str) -> str:
    return arabic_label(text) or _labels_ar(translate(text)) or text


def localize_report(
    report: SimulationEvaluationReport, *, teaching_points: dict[str, str] | None = None
) -> SimulationEvaluationReport:
    """Arabic report.  ``teaching_points`` maps case teaching points (English) to
    Arabic translations made by the judge; untranslated ones stay English."""
    tp = teaching_points or {}
    r = report.model_copy(deep=True)
    r.language = "ar"
    r.clinical_competency_band = translate(r.clinical_competency_band) or ""
    r.summary_feedback = _labels_ar(translate(r.summary_feedback)) or ""
    r.strengths = [_labels_ar(translate(s)) or "" for s in r.strengths]
    r.areas_for_improvement = [_labels_ar(translate(s)) or "" for s in r.areas_for_improvement]
    r.diagnosis_evaluation.explanation = translate(r.diagnosis_evaluation.explanation) or ""
    for b in r.category_breakdown:
        b.label = translate(b.label) or b.label
    for a in r.evaluated_actions:
        a.action_name = _name(a.action_name)
        a.expected_status = _with_teaching_points(translate(a.expected_status), tp) or a.expected_status
        a.clinical_context = translate(a.clinical_context) or a.clinical_context
        a.related_findings = translate(a.related_findings) if a.related_findings and a.related_findings.startswith("Expected:") else a.related_findings
        a.explanation = _labels_ar(_with_teaching_points(translate(a.explanation), tp)) or a.explanation
        a.clinical_importance = translate(a.clinical_importance) or a.clinical_importance
        a.timing_note = translate(a.timing_note)
    for m in r.missed_critical_and_high_actions:
        m.action_name = _name(m.action_name)
        m.clinical_rationale = _with_teaching_points(translate(m.clinical_rationale), tp) or m.clinical_rationale
    for d in r.domain_scores:
        d.label = translate(d.label) or d.label
        for item in d.items:
            item.evidence = ("(طوال المحادثة)" if item.evidence == WHOLE_CONVERSATION
                             else "(ذكرته الأم/المرافق، ولم تسأل عن تفاصيله)" if item.evidence == VOLUNTEERED_EVIDENCE
                             else "(غير ضروري لهذه الحالة)" if item.evidence == UNNECESSARY_EVIDENCE
                             else arabic_label(item.evidence) or item.evidence)
            item.label = _name(item.label)
    for c in r.critical_errors:
        c.message = _labels_ar(translate(c.message)) or c.message
    for f in r.review_flags:
        f.message = translate(f.message) or f.message
    _punctuate(r)
    return r


def _punctuate(r: SimulationEvaluationReport) -> None:
    r.summary_feedback = ar_punct(r.summary_feedback) or ""
    r.strengths = [ar_punct(x) or "" for x in r.strengths]
    r.areas_for_improvement = [ar_punct(x) or "" for x in r.areas_for_improvement]
    r.diagnosis_evaluation.explanation = ar_punct(r.diagnosis_evaluation.explanation) or ""
    for a in r.evaluated_actions:
        a.explanation = ar_punct(a.explanation) or a.explanation
        a.expected_status = ar_punct(a.expected_status) or a.expected_status
        a.clinical_context = ar_punct(a.clinical_context) or a.clinical_context
    for m in r.missed_critical_and_high_actions:
        m.clinical_rationale = ar_punct(m.clinical_rationale) or m.clinical_rationale
    for c in r.critical_errors:
        c.message = ar_punct(c.message) or c.message
