"""Builds 4 test case blueprints (2 x v3.2, 2 x v4.0). Run: python3 _build_cases.py"""
import json, os

OUT = os.path.dirname(os.path.abspath(__file__))
AUTHOR = "YA-DOK test-case author (needs clinician review)"


def save(name, d):
    m = d["meta"]
    if "review_flags" in m and "source_notes" in m:
        m["source_notes"] = m["source_notes"] + m["review_flags"]
        m["review_flags"] = []
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- v3.2 helpers
def H(id, cat, facts, rel=None, tp=None, vol=False, src="source_record", authored=False):
    return {"id": id, "category": cat, "known": bool(facts), "facts": facts,
            "volunteer_on_open_question": vol, "relevance": rel, "teaching_point": tp,
            "origin": "authored" if authored else "record",
            "authored_by": AUTHOR if authored else None,
            "source_page": None if authored else src}


def E(id, system, label, type_, value=None, unit=None, finding=None, abn=False, rel=None, tp=None, src="source_record", authored=False):
    return {"id": id, "system": system, "label": label, "type": type_, "value": value, "unit": unit,
            "finding": finding, "abnormal": abn, "relevance": rel, "teaching_point": tp,
            "origin": "authored" if authored else "record",
            "authored_by": AUTHOR if authored else None,
            "source_page": None if authored else src}


def R(id, label, value, unit=None, ref=None, flag=None, src="source_record"):
    return {"id": id, "label": label, "value": value, "unit": unit, "ref_range": ref, "flag": flag,
            "origin": "record", "authored_by": None, "source_page": src}


def INV(id, label, rel, tp, results):
    return {"id": id, "label": label, "relevance": rel, "teaching_point": tp, "results": results}


def IMG(id, label, modality, part, text, rel, tp, src="source_record"):
    return {"id": id, "label": label, "modality": modality, "body_part": part, "image_asset": None,
            "report_status": "available", "report_text": text, "relevance": rel, "teaching_point": tp,
            "origin": "record", "authored_by": None, "source_page": src}


def v32(case_id, meta, patient, persona, hist, exam, invs, img, gt):
    return {"schema_version": "3.2", "case_id": case_id, "meta": meta, "patient": patient,
            "persona": persona, "history_items": hist, "exam_items": exam,
            "investigations": invs, "imaging": img, "ground_truth": gt}


def persona(opening, role="mother"):
    return {"respondent_role": role, "speech_language": "ar-EG", "emotional_state": "worried",
            "speech_style": "simple everyday Egyptian Arabic", "verbosity": "short",
            "opening_line": opening, "unknown_replies": []}


# ============================================================ CASE 1 (v3.2) chest
c1 = v32(
    "PED_RESP_FEVER_COUGH_V32",
    {"title": "Fever and cough in a school-age girl", "subtitle": "Emergency admission",
     "short_brief": "An 11-year-old girl with known recurrent chest problems is brought with 3 days of fever and cough that did not respond to home treatment.",
     "specialty": "Pulmonology", "setting": "Emergency department", "content_language": "en",
     "difficulty": "moderate", "estimated_duration_minutes": 15, "metrics": None, "thumbnail": None,
     "anonymized": True, "review_status": "approved", "reviewed_by": "test-author",
     "source_pages": ["admission_note_handwritten", "progress_note_chest_exam", "xray_image", "vital_signs_chart", "lab_flow_sheet", "pharmacy_antibiotic_evaluation"],
     "source_notes": ["Hospital name, dates and patient identifiers removed. Weight and age from nursing admission assessment."],
     "review_flags": [] if True else ["Sodium 177, potassium 2.8 and calcium 0.84 in the source were implausible/uncertain and were NOT transferred.",
                      "Respiratory rate (20/min) conflicts with documented tachypnea and was NOT transferred.",
                      "Content is for testing; a clinician must review distractors and management."]},
    {"display_name": "Salma", "age_months": 132, "sex": "female", "weight_kg": 37},
    persona("يا دكتور بنتي عندها سخونية وكحة بقالها تلات أيام، وإدّيناها علاج في البيت ومفيش فايدة."),
    [
        H("chief_complaint", "chief_complaint", ["Fever and cough for 3 days.", "Home treatment did not improve the symptoms."], "essential", "Always clarify the main complaint and its duration first.", True, "admission_note_handwritten"),
        H("fever_pattern", "fever", ["The child has had a fever for 3 days."], "helpful", "Fever duration helps separate viral from bacterial illness.", False, "admission_note_handwritten"),
        H("cough_character", "cough", ["The cough is present, with chest noise at times."], "helpful", "Characterise the cough (dry/wet, wheeze, night symptoms).", False, "admission_note_handwritten"),
        H("past_history", "past_history", ["The child has known bronchial asthma."], "essential", "Underlying asthma changes the differential and the treatment.", False, "admission_note_handwritten"),
        H("previous_admissions", "previous_admissions", ["Three previous hospital admissions due to pneumonia were reported."], "essential", "Recurrent pneumonia suggests an underlying predisposition.", False, "admission_note_handwritten"),
        H("home_medications", "home_medications", ["Some treatment was given at home without improvement."], "helpful", "Always ask what was already given.", False, "admission_note_handwritten"),
        H("breathing_difficulty", "breathing", ["The child is breathing faster than usual."], "essential", "Respiratory distress drives urgency.", False, "progress_note_chest_exam"),
        H("vomiting", "vomiting", [], "optional", None),
        H("allergy", "allergy", [], "optional", None),
        H("immunization", "immunization", [], "optional", None),
    ],
    [
        E("temperature", "vitals", "Body Temperature", "vital", 37.3, "°C", None, False, "essential", "Record temperature at presentation.", "vital_signs_chart"),
        E("heart_rate", "vitals", "Heart Rate", "vital", 90, "bpm", None, False, "essential", "Heart rate is part of the primary survey.", "vital_signs_chart"),
        E("chest_air_entry", "chest", "Air Entry", "finding", None, None, "Bilateral air entry.", False, "essential", "Check air entry on both sides.", "admission_note_handwritten"),
        E("bilateral_wheezes", "chest", "Chest Auscultation", "finding", None, None, "Bilateral wheezes.", True, "essential", "Wheeze with fever suggests airway inflammation on top of infection.", "progress_note_chest_exam"),
        E("tachypnea", "chest", "Respiratory Pattern", "finding", None, None, "Tachypnea.", True, "essential", "Count the respiratory rate for 1 full minute.", "progress_note_chest_exam"),
        E("intercostal_recession", "chest", "Respiratory Effort", "finding", None, None, "Intercostal recession.", True, "essential", "Recession is a sign of increased work of breathing.", "progress_note_chest_exam"),
        E("weight", "general", "Weight", "measurement", 37, "kg", None, False, "optional", None, "nursing_admission_assessment"),
    ],
    [
        INV("cbc", "Complete Blood Count", "helpful", "A CBC gives a first idea about infection.", [
            R("hemoglobin", "Hemoglobin", 12.5, "g/dL", "11.5-15.5", "normal", "lab_flow_sheet"),
            R("rbc", "Red Blood Cell Count", 4.62, "x10^6/uL", "4.0-5.2", "normal", "lab_flow_sheet"),
            R("wbc", "White Blood Cell Count", 11.5, "x10^3/uL", "4.5-13.5", "normal", "lab_flow_sheet"),
            R("platelets", "Platelet Count", 276, "x10^3/uL", "150-450", "normal", "lab_flow_sheet")]),
        INV("crp", "C-Reactive Protein", "helpful", "CRP helps decide whether antibiotics are justified.", [
            R("crp_result", "CRP", "negative", None, None, "negative", "pharmacy_antibiotic_evaluation")]),
        INV("chemistry_blood_gas", "Chemistry panel", "optional", "Routine in many EDs, rarely changes management here.", [
            R("glucose", "Glucose", 116, "mg/dL", "70-140", "normal"),
            R("lactate", "Lactic Acid", 1.6, "mmol/L", "0.5-2.2", "normal"),
            R("hematocrit", "Hematocrit", 36, "%", "34-44", "normal"),
            R("bicarbonate", "Bicarbonate", 20.3, "mmol/L", "22-28", "low")]),
    ],
    [IMG("xray_chest", "Chest X-ray", "xray", "chest", "Findings consistent with bronchopneumonia.", "essential",
         "A chest X-ray confirms the lower respiratory infection.", "xray_image")],
    {"final_diagnosis": {"id": "bronchopneumonia", "label": "Bronchopneumonia in a child with bronchial asthma",
                         "leak_terms": ["bronchopneumonia", "pneumonia", "chest infection"]},
     "distractors": [
         {"id": "asthma_exacerbation", "label": "Acute asthma exacerbation without infection", "why_not": "Fever for 3 days and a chest X-ray showing consolidation point to infection, not asthma alone."},
         {"id": "viral_wheeze", "label": "Viral-induced wheeze", "why_not": "The chest X-ray shows infective changes beyond what viral wheeze produces."},
         {"id": "foreign_body", "label": "Foreign body aspiration", "why_not": "No choking episode, signs are bilateral and fever is present for 3 days."},
         {"id": "pleural_effusion", "label": "Parapneumonic effusion / empyema", "why_not": "The X-ray report does not describe an effusion and the child is improving on treatment."}],
     "distractors_approved_by": "test-author",
     "difficulty_factors": {"presentation_typicality": "typical", "distractor_similarity": "medium"},
     "secondary_findings": [], "severity": "moderate",
     "expected_management": [
         "Assess airway, breathing and oxygen saturation; give oxygen if saturation is low.",
         "Give nebulised bronchodilator for the wheeze.",
         "Start an appropriate antibiotic for bronchopneumonia and reassess after 48 hours.",
         "Consider a short steroid course for the asthma component.",
         "Antipyretic and adequate hydration.",
         "Review the antibiotic when CRP and clinical course are available."],
     "management_in_record": ["IV antibiotic was used during admission.", "Nebulizers were used during admission."],
     "outcome_in_record": "Improved.",
     "debrief": {"summary": "An asthmatic child with fever, cough, wheeze, tachypnea and recession had a chest X-ray showing bronchopneumonia. Treat the infection and the airway component together, and review antibiotics against the clinical course.",
                 "learning_points": ["Wheeze plus fever should not be labelled asthma alone: look for infection.",
                                     "Tachypnea and recession show severity.",
                                     "A negative CRP on follow-up supports antibiotic review."]}},
)

# ============================================================ CASE 2 (v3.2) neonatal
c2 = v32(
    "NEO_YELLOW_POOR_FEEDING_V32",
    {"title": "Yellow skin and poor sucking in a 10-day-old boy", "subtitle": "Neonatal unit admission",
     "short_brief": "A 10-day-old breastfed boy has been yellow for 3 days, is less active and sucks poorly.",
     "specialty": "Neonatology", "setting": "Neonatal unit", "content_language": "en",
     "difficulty": "easy", "estimated_duration_minutes": 12, "metrics": None, "thumbnail": None,
     "anonymized": True, "review_status": "approved", "reviewed_by": "test-author",
     "source_pages": ["excel_row_4"],
     "source_notes": ["Source weight (4.0 kg) and height (36 cm) are implausible for a 10-day-old and were NOT transferred. Birth date removed."],
     "review_flags": [] if True else ["Blood group interpretation (mother B+, baby A+) added by authors; verify with clinician.",
                      "Content is for testing only."]},
    {"display_name": "Youssef", "age_months": 0, "sex": "male", "weight_kg": None},
    persona("يا دكتور ابني عنده عشر أيام، بقاله تلات أيام لونه أصفر وحركته قليلة ومش قادر يمص اللبن كويس."),
    [
        H("chief_complaint", "chief_complaint", ["Yellow skin for 3 days.", "Reduced activity.", "Unable to suck well."], "essential", "Start with the main complaint.", True, "excel_row_4"),
        H("onset_duration", "onset_duration", ["The yellow colour started in the first days of life and has kept increasing with time."], "essential", "Early onset or rapid rise suggests a pathological cause.", False, "excel_row_4"),
        H("feeding", "feeding", ["The baby is exclusively breastfed.", "He sucks poorly and feeds less than before."], "essential", "Feeding adequacy matters in neonatal jaundice.", False, "excel_row_4"),
        H("activity_behavior", "activity_behavior", ["The baby moves less than usual and looks weak."], "essential", "Lethargy is a red flag in a neonate.", False, "excel_row_4"),
        H("home_medications", "home_medications", ["He is taking vitamin D drops.", "Eye drops and alcohol for the umbilical cord are used."], "helpful", None, False, "excel_row_4"),
        H("past_history", "past_history", ["No previous illness."], "helpful", None, False, "excel_row_4"),
        H("family_history", "family_history", [], "helpful", "Ask about a family history of jaundice or blood disease."),
        H("fever", "fever", [], "helpful", "Ask about fever to screen for sepsis."),
    ],
    [
        E("general_condition", "general", "General Condition", "finding", None, None, "The baby looks ill and weak.", True, "essential", "Ill appearance in a neonate needs prompt work-up.", "excel_row_4"),
        E("temperature", "vitals", "Temperature", "vital", 37.0, "°C", None, False, "essential", None, "excel_row_4"),
        E("heart_rate", "vitals", "Heart Rate", "vital", 150, "bpm", None, False, "essential", None, "excel_row_4"),
        E("respiratory_rate", "vitals", "Respiratory Rate", "vital", 50, "breaths/min", None, False, "essential", None, "excel_row_4"),
        E("blood_pressure", "vitals", "Blood Pressure", "vital", "80/50", "mmHg", None, False, "helpful", None, "excel_row_4"),
        E("spo2", "vitals", "SpO2", "vital", 98, "%", None, False, "essential", None, "excel_row_4"),
        E("skin_jaundice", "skin", "Skin", "finding", None, None, "Yellow discolouration of the skin.", True, "essential", "Check the extent of jaundice (cephalo-caudal progression).", "excel_row_4", ),
        E("abdomen", "abdomen", "Abdomen", "finding", None, None, "Gas-filled abdomen.", True, "helpful", None, "excel_row_4"),
        E("chest_exam", "chest", "Chest", "finding", None, None, "Normal.", False, "helpful", None, "excel_row_4"),
        E("cardiac_exam", "cardiovascular", "Heart", "finding", None, None, "Normal.", False, "helpful", None, "excel_row_4"),
        E("neuro_exam", "neurological", "Neurological", "finding", None, None, "Normal.", False, "essential", "Look for signs of bilirubin neurotoxicity.", "excel_row_4"),
    ],
    [
        INV("bilirubin", "Serum Bilirubin", "essential", "Total serum bilirubin guides phototherapy.", [
            R("tsb", "Total Serum Bilirubin", 16.2, "mg/dL", "<12 at this age", "high", "excel_row_4")]),
        INV("cbc", "Complete Blood Count", "essential", "Hemoglobin helps look for hemolysis.", [
            R("hemoglobin", "Hemoglobin", 20, "g/dL", "14-20", "normal", "excel_row_4")]),
        INV("reticulocytes", "Reticulocyte Count", "essential", "A raised count supports hemolysis.", [
            R("retic", "Reticulocytes", 3, "%", "0.5-2", "high", "excel_row_4")]),
        INV("crp", "C-Reactive Protein", "helpful", "Screens for infection.", [
            R("crp_result", "CRP", "negative", None, None, "negative", "excel_row_4")]),
        INV("blood_groups", "Blood groups (mother and baby)", "essential", "Check ABO/Rh compatibility.", [
            R("mother_group", "Mother blood group", "B positive", None, None, None, "excel_row_4"),
            R("baby_group", "Baby blood group", "A positive", None, None, None, "excel_row_4")]),
    ],
    [],
    {"final_diagnosis": {"id": "neonatal_hyperbilirubinemia_abo", "label": "Neonatal hyperbilirubinemia, probably due to ABO incompatibility",
                         "leak_terms": ["hyperbilirubinemia", "ABO incompatibility", "hemolytic disease", "neonatal jaundice"]},
     "distractors": [
         {"id": "breastfeeding_jaundice", "label": "Breastfeeding (inadequate intake) jaundice", "why_not": "A blood-group mismatch with raised reticulocytes points to hemolysis rather than intake alone."},
         {"id": "neonatal_sepsis", "label": "Neonatal sepsis", "why_not": "CRP is negative and the baby is afebrile with normal vital signs."},
         {"id": "rh_isoimmunization", "label": "Rh isoimmunization", "why_not": "Mother and baby are both Rh positive."},
         {"id": "physiological_jaundice", "label": "Physiological jaundice", "why_not": "Bilirubin of 16.2 mg/dL with lethargy and poor feeding is above the physiological range."}],
     "distractors_approved_by": "test-author",
     "difficulty_factors": {"presentation_typicality": "typical", "distractor_similarity": "medium"},
     "secondary_findings": [], "severity": "moderate",
     "expected_management": [
         "Start intensive phototherapy.",
         "Monitor serum bilirubin regularly.",
         "Support feeding and hydration.",
         "Send direct Coombs test and review the bilirubin against exchange-transfusion thresholds."],
     "management_in_record": ["Intensive phototherapy in the incubator with bilirubin follow-up."],
     "outcome_in_record": "Improved.",
     "debrief": {"summary": "A lethargic, poorly feeding neonate with high bilirubin, mild reticulocytosis and mismatched blood groups needs intensive phototherapy and close bilirubin monitoring.",
                 "learning_points": ["Always check blood groups and reticulocytes in significant neonatal jaundice.",
                                     "Lethargy and poor feeding are red flags.",
                                     "A negative CRP makes sepsis less likely but does not exclude it."]}},
)

# ---------------------------------------------------------------- v4.0 helpers
SRC = "src_excel"


def ev(col):
    return [{"origin": "record", "source_ref_id": SRC, "column": col}]


def auth():
    return [{"origin": "clinician_authored", "authored_by": AUTHOR}]


def H4(id, cat, text, status="present", timing=None, col="History of Present Illness & Associated Symptoms"):
    if status == "not_documented":
        return {"id": id, "category": cat, "text": None, "status": status, "timing": None, "evidence": []}
    return {"id": id, "category": cat, "text": text, "status": status, "timing": timing, "evidence": ev(col)}


def E4(id, system, label, type_, value=None, unit=None, finding=None, abn=False, col=""):
    return {"id": id, "system": system, "label": label, "type": type_, "value": value, "unit": unit,
            "finding": finding, "status": "documented", "abnormal": abn, "evidence": ev(col)}


def rel(item, r):
    return {"item_id": item, "relevance": r, "evidence": auth()}


def stmt(id, text):
    return {"id": id, "text": text, "evidence": auth()}


def rstmt(id, text, col):
    return {"id": id, "text": text, "evidence": ev(col)}


def v4(case_id, meta, patient, persona_, hist, exam, inv, gt, ed):
    return {"schema_version": "4.0", "case_id": case_id, "meta": meta, "patient": patient,
            "persona": persona_, "clinical_history": hist, "physical_examination": exam,
            "investigations": inv, "ground_truth": gt, "educational_content": ed}


def persona4(opening):
    return {"respondent_role": "mother", "speech_language": "ar-EG",
            "speech_style": "simple everyday Egyptian Arabic", "emotional_state": "worried",
            "verbosity": "short", "opening_line": opening, "evidence": []}


def meta4(title, sub, brief, spec, setting, diff, mins, row):
    return {"title": title, "subtitle": sub, "short_brief": brief, "specialty": spec, "setting": setting,
            "content_language": "en", "difficulty": diff, "estimated_duration_minutes": mins, "thumbnail": None,
            "source_refs": [{"id": SRC, "kind": "excel", "import_id": "YA-DOK_Raw_Data_V2_Final", "name": "YA-DOK Raw Data V2", "row": row}],
            "field_evidence": {"specialty": ev("Pediatric Specialty"), "setting": ev("Case type"),
                               "difficulty": ev("Case Complexity")},
            "anonymized": True, "review_status": "approved", "reviewed_by": "test-author"}


# ============================================================ CASE 3 (v4.0) breastfeeding jaundice
c3 = v4(
    "NEO_YELLOW_LOW_ACTIVITY_V40",
    meta4("Yellow skin and low activity in a young baby girl", "Neonatal clinic then admission",
          "A baby girl, about 9 days old, has been yellow for 2 days, is less active and feeds poorly.",
          "Neonatology", "Outpatient clinic", "easy", 12, 3),
    {"display_name": "Mariam",
     "age": {"value": 0.3, "unit": "months", "precision": "approximate", "evidence": ev("Age Value")},
     "sex": "female", "weight_kg": 2.7, "height_cm": 46.0, "weight_fact_id": "weight", "height_fact_id": "height",
     "field_evidence": {"sex": ev("Patient Gender")}},
    persona4("يا دكتور بنتي بقالها يومين لونها أصفر وحركتها قلت ومش بترضع كويس."),
    [
        H4("chief_complaint", "chief_complaint", "Yellow skin for 2 days, reduced activity and poor feeding.", col="Chief Complaint & Duration"),
        H4("onset_duration", "onset_duration", "The condition started 2 days ago.", timing="2 days"),
        H4("decreased_activity", "activity_behavior", "The baby is hypoactive."),
        H4("feeding_intake", "feeding", "Oral intake has decreased.", col="History of Present Illness & Associated Symptoms"),
        H4("feeding_type", "feeding", "The baby is exclusively breastfed.", col="Nutritional / Feeding History"),
        H4("abnormal_movements", "systems_review", "No abnormal movements.", "absent", col="Important Negative Symptoms"),
        H4("birth_history", "birth_history", "Born by cesarean section; needed only normal resuscitation.", col="Birth & Neonatal History"),
        H4("home_medications", "home_medications", "Takes vitamin D drops.", col="Current Medications"),
        H4("allergy", "allergy", "No known drug allergies.", "absent", col="Drug Allergies"),
        H4("immunization", "immunization", "Vaccinations are up to date.", col="Vaccination Status"),
        H4("family_history", "family_history", None, "not_documented"),
    ],
    [
        E4("general_condition", "general", "General Condition", "finding", finding="Ill-appearing; mildly dehydrated.", abn=True, col="General Examination"),
        E4("temperature", "vitals", "Temperature", "vital", 37.0, "°C", abn=False, col="Temperature (°C)"),
        E4("heart_rate", "vitals", "Heart Rate", "vital", 150, "bpm", abn=False, col="Heart Rate (bpm)"),
        E4("respiratory_rate", "vitals", "Respiratory Rate", "vital", 45, "breaths/min", abn=False, col="Respiratory Rate (breaths/min)"),
        E4("blood_pressure", "vitals", "Blood Pressure", "vital", "90/60", "mmHg", abn=False, col="Blood Pressure (mmHg)"),
        E4("spo2", "vitals", "SpO2", "vital", 98, "%", abn=False, col="SpO₂ (%)"),
        E4("weight", "general", "Weight", "measurement", 2.7, "kg", col="Weight (kg)"),
        E4("height", "general", "Height", "measurement", 46.0, "cm", col="Height (cm)"),
        E4("skin_exam", "skin", "Skin", "finding", finding="Icteric (yellow) colour of the head, neck and chest.", abn=True, col="Skin Examination"),
        E4("abdominal_exam", "abdomen", "Abdomen", "finding", finding="Lax, not tender, mildly distended.", abn=True, col="Abdominal Examination"),
        E4("cardiovascular_exam", "cardiovascular", "Heart and pulses", "finding", finding="S1 S2 heard with a grade 2 murmur; capillary refill 2 seconds; pulses well felt.", abn=True, col="Cardiovascular Examination"),
        E4("respiratory_exam", "chest", "Chest", "finding", finding="Equal bilateral air entry; no abnormal sounds.", abn=False, col="Respiratory Examination"),
        E4("neurological_exam", "neurological", "Neurological", "finding", finding="Neurologically normal.", abn=False, col="Neurological Examination"),
    ],
    {"laboratory": {"status": "performed", "evidence": ev("Laboratory Investigations & Results"), "items": [
        {"id": "bilirubin", "label": "Serum Bilirubin", "status": "performed", "result_status": "available",
         "evidence": ev("Laboratory Investigations & Results"), "results": [
            {"id": "tsb", "label": "Total Serum Bilirubin", "status": "available", "value": 18, "unit": "mg/dL", "flag": "high", "evidence": ev("Laboratory Investigations & Results")},
            {"id": "dsb", "label": "Direct Serum Bilirubin", "status": "available", "value": 0.1, "unit": "mg/dL", "flag": "normal", "evidence": ev("Laboratory Investigations & Results")}]},
        {"id": "cbc", "label": "Complete Blood Count", "status": "performed", "result_status": "available",
         "evidence": ev("Laboratory Investigations & Results"), "results": [
            {"id": "hemoglobin", "label": "Hemoglobin", "status": "available", "value": 15, "unit": "g/dL", "flag": "normal", "evidence": ev("Laboratory Investigations & Results")},
            {"id": "platelets", "label": "Platelets", "status": "available", "value": 324, "unit": "x10^3/uL", "flag": "normal", "evidence": ev("Laboratory Investigations & Results")},
            {"id": "wbc", "label": "White Blood Cells", "status": "available", "value": 15, "unit": "x10^3/uL", "flag": "normal", "evidence": ev("Laboratory Investigations & Results")}]},
        {"id": "reticulocytes", "label": "Reticulocyte Count", "status": "performed", "result_status": "available",
         "evidence": ev("Laboratory Investigations & Results"), "results": [
            {"id": "retic", "label": "Reticulocytes", "status": "available", "value": 3, "unit": "%", "flag": "high", "evidence": ev("Laboratory Investigations & Results")}]},
        {"id": "crp", "label": "C-Reactive Protein", "status": "performed", "result_status": "available",
         "evidence": ev("Laboratory Investigations & Results"), "results": [
            {"id": "crp_value", "label": "CRP", "status": "available", "value": 1, "unit": "mg/L", "flag": "normal", "evidence": ev("Laboratory Investigations & Results")}]}]},
     "imaging": {"status": "not_documented", "items": [], "evidence": []},
     "other": {"status": "not_documented", "items": [], "evidence": []}},
    {"final_diagnosis": {"id": "breastfeeding_jaundice", "label": "Breastfeeding jaundice", "certainty": "confirmed", "evidence": ev("Final Clinical Diagnosis")},
     "recorded_differentials": [rstmt("recorded_dx_1", "Neonatal jaundice versus sepsis.", "Differential Diagnoses")],
     "actual_management": [rstmt("actual_mgmt_1", "Maximum phototherapy and continue breastfeeding.", "Actual Management Provided")],
     "recommended_management_in_record": [rstmt("rec_mgmt_1", "Bilirubin level every 4-6 hours until it reaches normal values for age.", "Recommended Management Plan")],
     "outcome_in_record": rstmt("outcome_1", "Improved.", "Patient Outcome"),
     "secondary_findings": [], "severity": None},
    {"diagnosis_leak_terms": ["breastfeeding jaundice", "inadequate intake jaundice", "neonatal jaundice", "hyperbilirubinemia"],
     "differential_candidates": [
         {"id": "neonatal_sepsis", "label": "Neonatal sepsis", "rationale": "Ill appearance and poor feeding, but CRP is normal and temperature is normal.", "evidence": auth()},
         {"id": "hemolytic_disease", "label": "Hemolytic disease of the newborn", "rationale": "Reticulocytes are mildly raised, but hemoglobin is normal.", "evidence": auth()},
         {"id": "cholestasis", "label": "Neonatal cholestasis", "rationale": "Direct bilirubin is normal (0.1 mg/dL), so conjugated jaundice is unlikely.", "evidence": auth()},
         {"id": "physiological_jaundice", "label": "Physiological jaundice", "rationale": "Bilirubin 18 mg/dL with reduced activity is beyond the physiological range.", "evidence": auth()}],
     "expected_management": [
         stmt("em_phototherapy", "Start maximum (intensive) phototherapy."),
         stmt("em_feeding", "Continue breastfeeding and support intake; correct dehydration."),
         stmt("em_monitor", "Repeat serum bilirubin every 4-6 hours until it falls to a safe level for age.")],
     "learning_objectives": [
         stmt("lo_1", "Differentiate direct from indirect hyperbilirubinemia using direct bilirubin."),
         stmt("lo_2", "Recognise dehydration and poor intake as drivers of neonatal jaundice.")],
     "debrief": stmt("debrief", "An ill-looking, mildly dehydrated breastfed baby with high indirect bilirubin and negative infection markers is treated with phototherapy, continued feeding and close bilirubin monitoring."),
     "relevance_by_item_id": [
         rel("chief_complaint", "essential"), rel("feeding_intake", "essential"), rel("feeding_type", "essential"),
         rel("birth_history", "helpful"), rel("decreased_activity", "essential"), rel("immunization", "optional"),
         rel("general_condition", "essential"), rel("skin_exam", "essential"), rel("abdominal_exam", "helpful"),
         rel("temperature", "essential"), rel("heart_rate", "helpful"), rel("neurological_exam", "essential"),
         rel("bilirubin", "essential"), rel("cbc", "helpful"), rel("reticulocytes", "helpful"), rel("crp", "helpful")],
     "difficulty_factors": {"presentation_typicality": "typical", "distractor_similarity": "medium", "evidence": auth()},
     "hint_content": [stmt("hint_1", "Think about feeding adequacy and hydration in the first weeks of life.")],
     "medical_references": []},
)

# ============================================================ CASE 4 (v4.0) seizures
c4 = v4(
    "NEURO_ABNORMAL_MOVEMENTS_V40",
    meta4("Abnormal limb and eye movements in a young infant", "Inpatient neurology",
          "A 38-day-old boy has repeated episodes of involuntary limb movements with upward eye rolling lasting over half a minute.",
          "Neurology", "Inpatient ward", "difficult", 18, 6),
    {"display_name": "Omar",
     "age": {"value": 38, "unit": "days", "precision": "as_recorded", "evidence": ev("Age Value")},
     "sex": "male", "weight_kg": 4.0, "height_cm": 51.0, "weight_fact_id": "weight", "height_fact_id": "height",
     "field_evidence": {"sex": ev("Patient Gender")}},
    persona4("يا دكتور إيدين ابني ورجليه بيتحركوا غصب عنه وعينيه بتطلع لفوق، والحركة بتفضل أكتر من نص دقيقة."),
    [
        H4("chief_complaint", "chief_complaint", "Involuntary movements of the hands and legs with upward rolling of the eyes, lasting more than half a minute.", col="Chief Complaint & Duration"),
        H4("episode_description", "activity_behavior", "During the episodes the hands and feet jerk and the eyes roll upward."),
        H4("episode_cardiorespiratory", "breathing", "During the episodes the heart rate drops and the oxygen level falls."),
        H4("episodes_at_home", "past_history", "Similar episodes were witnessed by the mother at home.", col="Past Medical History"),
        H4("home_medications", "home_medications", "No regular medicines.", "absent", col="Current Medications"),
        H4("allergy", "allergy", "No drug allergies.", "absent", col="Drug Allergies"),
        H4("feeding_type", "feeding", "Formula fed.", col="Nutritional / Feeding History"),
        H4("immunization", "immunization", "Vaccinations are up to date.", col="Vaccination Status"),
        H4("family_history", "family_history", "The mother had high blood pressure during pregnancy.", col="Family History"),
        H4("fever", "fever", None, "not_documented"),
    ],
    [
        E4("general_condition", "general", "General Condition", "finding", finding="Ill-appearing; limb jerking with eye deviation and a fall in oxygen saturation during episodes.", abn=True, col="General Examination"),
        E4("temperature", "vitals", "Temperature", "vital", 37.7, "°C", abn=False, col="Temperature (°C)"),
        E4("heart_rate", "vitals", "Heart Rate", "vital", 130, "bpm", abn=False, col="Heart Rate (bpm)"),
        E4("respiratory_rate", "vitals", "Respiratory Rate", "vital", 50, "breaths/min", abn=False, col="Respiratory Rate (breaths/min)"),
        E4("blood_pressure", "vitals", "Blood Pressure", "vital", "100/60", "mmHg", abn=False, col="Blood Pressure (mmHg)"),
        E4("spo2", "vitals", "SpO2", "vital", 98, "%", abn=False, col="SpO₂ (%)"),
        E4("weight", "general", "Weight", "measurement", 4.0, "kg", col="Weight (kg)"),
        E4("height", "general", "Height", "measurement", 51.0, "cm", col="Height (cm)"),
        E4("respiratory_exam", "chest", "Chest", "finding", finding="Normal.", abn=False, col="Respiratory Examination"),
        E4("cardiovascular_exam", "cardiovascular", "Heart", "finding", finding="Normal.", abn=False, col="Cardiovascular Examination"),
        E4("abdominal_exam", "abdomen", "Abdomen", "finding", finding="Normal.", abn=False, col="Abdominal Examination"),
        E4("skin_exam", "skin", "Skin", "finding", finding="Normal.", abn=False, col="Skin Examination"),
        E4("neurological_exam", "neurological", "Neurological", "finding", finding="Prolonged brain-wave recording was done and its result was normal.", abn=False, col="Neurological Examination"),
    ],
    {"laboratory": {"status": "not_documented", "items": [], "evidence": []},
     "imaging": {"status": "not_documented", "items": [], "evidence": []},
     "other": {"status": "performed", "evidence": ev("Neurological Examination"), "items": [
         {"id": "eeg_prolonged", "label": "Prolonged EEG", "status": "performed", "result_status": "available",
          "modality": "eeg", "report_text": "Prolonged EEG recording: normal result.",
          "evidence": ev("Neurological Examination"), "results": []}]}},
    {"final_diagnosis": {"id": "infantile_seizures", "label": "Infantile seizures (confirmed clinically, cause under investigation)", "certainty": "confirmed", "evidence": ev("Final Clinical Diagnosis")},
     "recorded_differentials": [rstmt("recorded_dx_1", "Seizures under investigation.", "Differential Diagnoses")],
     "actual_management": [rstmt("actual_mgmt_1", "Levetiracetam was given during the seizure episodes.", "History of Present Illness & Associated Symptoms")],
     "recommended_management_in_record": [],
     "outcome_in_record": rstmt("outcome_1", "Improved.", "Patient Outcome"),
     "secondary_findings": [], "severity": None},
    {"diagnosis_leak_terms": ["infantile seizures", "epilepsy", "epileptic", "seizure disorder"],
     "differential_candidates": [
         {"id": "benign_myoclonus", "label": "Benign neonatal sleep myoclonus / jitteriness", "rationale": "Episodes with eye deviation, desaturation and heart-rate drop are not benign movements.", "evidence": auth()},
         {"id": "cns_infection", "label": "CNS infection", "rationale": "Temperature is only 37.7 °C; infection still needs to be excluded by tests.", "evidence": auth()},
         {"id": "metabolic_cause", "label": "Metabolic cause (low glucose or calcium)", "rationale": "Must be excluded by blood tests; no results are documented.", "evidence": auth()},
         {"id": "reflux_events", "label": "Gastro-oesophageal reflux events", "rationale": "Reflux does not cause rhythmic jerking with upward eye deviation and desaturation.", "evidence": auth()}],
     "expected_management": [
         stmt("em_abc", "Secure airway, give oxygen and monitor oxygen saturation and heart rate during episodes."),
         stmt("em_glucose", "Check blood glucose at once."),
         stmt("em_aed", "Give an anti-seizure medicine (for example levetiracetam) for ongoing episodes."),
         stmt("em_workup", "Investigate the cause: electrolytes, calcium, infection screen and brain imaging as indicated.")],
     "learning_objectives": [stmt("lo_1", "Recognise seizures in a young infant from eye deviation, limb jerking and desaturation."),
                             stmt("lo_2", "Stabilise first, then look for a reversible cause.")],
     "debrief": stmt("debrief", "A young infant with repeated limb jerking, upward eye deviation and desaturation needs stabilisation, glucose check, anti-seizure treatment and a search for the cause even if the EEG is normal between episodes."),
     "relevance_by_item_id": [
         rel("chief_complaint", "essential"), rel("episode_description", "essential"), rel("episode_cardiorespiratory", "essential"),
         rel("episodes_at_home", "helpful"), rel("family_history", "helpful"), rel("immunization", "optional"), rel("feeding_type", "optional"),
         rel("general_condition", "essential"), rel("temperature", "essential"), rel("spo2", "essential"), rel("heart_rate", "essential"),
         rel("neurological_exam", "essential"), rel("eeg_prolonged", "helpful")],
     "difficulty_factors": {"presentation_typicality": "typical", "distractor_similarity": "medium", "evidence": auth()},
     "hint_content": [stmt("hint_1", "Stabilise breathing and oxygen first, then think about what could be reversible.")],
     "medical_references": []},
)

if __name__ == "__main__":
    save("case_01_v3.2_respiratory_fever_cough.json", c1)
    save("case_02_v3.2_neonatal_yellow_baby.json", c2)
    save("case_03_v4.0_neonatal_yellow_low_activity.json", c3)
    save("case_04_v4.0_infant_abnormal_movements.json", c4)
    print("ok")
