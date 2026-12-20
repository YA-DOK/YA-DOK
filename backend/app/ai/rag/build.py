"""Build the local knowledge index from source documents.

Examples
    python -m app.ai.rag.build --input ~/clinical_cases_paediatrics.json \\
        --source-id clinical-cases-paediatrics --source-type textbook
    python -m app.ai.rag.build --input ~/imci-chart-booklet.pdf \\
        --source-id who-imci-chart-booklet --source-type guideline \\
        --title "WHO IMCI Chart Booklet" --author "World Health Organization" \\
        --edition "March 2014"
    python -m app.ai.rag.build --input ~/pocket-book.pdf --layout --page-offset 24 \
        --pages 1-404 --source-id who-pocket-book-hospital-care-children \
        --source-type guideline --title "WHO Pocket Book of Hospital Care for Children" \
        --author "World Health Organization" --edition "2nd edition, 2013"

Output goes to ``data/knowledge/<source-id>.chunks.jsonl`` (override with --out-dir).
Re-running replaces that source's file; other sources are left untouched.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .chunker import chunk_pages, chunk_plain_text, dedupe
from .layout_pdf import extract_layout_pages
from .pdf_reader import extract_pdf_pages
from .retriever import write_chunks

IMCI_CHAPTERS: list[dict[str, Any]] = [
    {"title": "Front Matter and Overview", "start_page": 1},
    {"title": "Sick Child Age 2 Months up to 5 Years: Assess and Classify — General Danger Signs", "start_page": 5},
    {"title": "Sick Child Age 2 Months up to 5 Years: Cough or Difficult Breathing", "start_page": 6},
    {"title": "Sick Child Age 2 Months up to 5 Years: Diarrhoea and Dehydration", "start_page": 7},
    {"title": "Sick Child Age 2 Months up to 5 Years: Fever and Malaria / Measles", "start_page": 8},
    {"title": "Sick Child Age 2 Months up to 5 Years: Ear Problem", "start_page": 9},
    {"title": "Sick Child Age 2 Months up to 5 Years: Acute Malnutrition", "start_page": 10},
    {"title": "Sick Child Age 2 Months up to 5 Years: Anaemia", "start_page": 11},
    {"title": "Sick Child Age 2 Months up to 5 Years: HIV Infection and Immunization", "start_page": 12},
    {"title": "Treat the Child: Oral Antibiotics, Salbutamol, Antimalarials, Iron, Vitamin A", "start_page": 16},
    {"title": "Treat the Child: Prevent Low Blood Sugar and Dehydration Plans A, B, C & SAM", "start_page": 22},
    {"title": "Treat the Child: Paediatric Antiretroviral Therapy (ART) and Pain Relief", "start_page": 26},
    {"title": "Follow-Up Care for the Sick Child", "start_page": 32},
    {"title": "Counsel the Mother: Appetite, Feeding Recommendations, When to Return", "start_page": 37},
    {"title": "Sick Young Infant Age up to 2 Months: Assess and Classify", "start_page": 44},
    {"title": "Sick Young Infant Age up to 2 Months: Treat and Counsel", "start_page": 51},
    {"title": "Sick Young Infant Age up to 2 Months: Follow-Up Care", "start_page": 56},
    {"title": "Annex: Skin Problems, Recording Forms, and WHO Child Growth Standards", "start_page": 59},
]


# WHO Pocket Book of Hospital Care for Children, 2nd ed. (2013): sections from
# its contents pages (3 levels), at PRINTED page numbers (PDF page = printed + 24).
# Sections that start on the same page: the deeper one names that page.
POCKET_BOOK_CHAPTERS: list[dict[str, Any]] = [
    {"title": "1 Triage and emergency conditions", "start_page": 1},
    {"title": "1.1 Triage", "start_page": 2},
    {"title": "1.2 Summary of steps in emergency triage assessment and treatment", "start_page": 3},
    {"title": "1.3 Assessment of emergency and priority signs", "start_page": 4},
    {"title": "1.4 Emergency treatment for a child with severe malnutrition", "start_page": 19},
    {"title": "1.5 Diagnostic considerations for children with emergency conditions", "start_page": 20},
    {"title": "1.5.1 Child presenting with an airway or severe breathing problem", "start_page": 20},
    {"title": "1.5.2 Child presenting with shock", "start_page": 21},
    {"title": "1.6 Common poisoning", "start_page": 26},
    {"title": "1.6.1 Principles for ingested poisons", "start_page": 27},
    {"title": "1.6.2 Principles for poisons in contact with skin or eyes", "start_page": 29},
    {"title": "1.6.3 Principles for inhaled poisons", "start_page": 29},
    {"title": "1.6.4 Specific poisons", "start_page": 29},
    {"title": "1.6.5 Prevention of poisoning", "start_page": 33},
    {"title": "1.7 Drowning", "start_page": 33},
    {"title": "1.8 Electrocution", "start_page": 34},
    {"title": "1.9 Common causes of envenoming", "start_page": 34},
    {"title": "1.9.1 Snake bite", "start_page": 34},
    {"title": "1.9.2 Scorpion sting", "start_page": 37},
    {"title": "1.9.3 Other sources of envenoming", "start_page": 38},
    {"title": "1.10 Trauma and injuries", "start_page": 38},
    {"title": "1.10.1 Primary survey or initial assessment", "start_page": 38},
    {"title": "1.10.2 Secondary survey", "start_page": 39},
    {"title": "2 Diagnostic approaches to the sick child", "start_page": 41},
    {"title": "2.1 Relationship to the IMCI approach and stages of hospital care", "start_page": 41},
    {"title": "2.2 Taking history", "start_page": 42},
    {"title": "2.3 Approach to the sick child and clinical examination", "start_page": 43},
    {"title": "2.4 Laboratory investigations", "start_page": 43},
    {"title": "2.5 Differential diagnoses", "start_page": 44},
    {"title": "3 Problems of the neonate and young infant", "start_page": 45},
    {"title": "3.1 Essential newborn care at delivery", "start_page": 46},
    {"title": "3.2 Neonatal resuscitation", "start_page": 46},
    {"title": "3.2.1 Post resuscitation care", "start_page": 50},
    {"title": "3.2.2 Cessation of resuscitation", "start_page": 50},
    {"title": "3.3 Routine care for all newborns after delivery", "start_page": 50},
    {"title": "3.4 Prevention of neonatal infections", "start_page": 51},
    {"title": "3.5 Management of the infant with hypoxic ischaemic encephalopathy", "start_page": 51},
    {"title": "3.6 Danger signs in newborns and young infants", "start_page": 52},
    {"title": "3.7 Convulsions or fits", "start_page": 53},
    {"title": "3.8 Serious bacterial infection", "start_page": 54},
    {"title": "3.9 Meningitis", "start_page": 55},
    {"title": "3.10 Supportive care for sick neonates", "start_page": 56},
    {"title": "3.10.1 Thermal environment", "start_page": 56},
    {"title": "3.10.2 Fluid management", "start_page": 57},
    {"title": "3.10.3 Oxygen therapy", "start_page": 58},
    {"title": "3.10.4 High fever", "start_page": 58},
    {"title": "3.11 Preterm and low-birth-weight infants", "start_page": 58},
    {"title": "3.11.3 Common problems of low-birth-weight infants", "start_page": 61},
    {"title": "3.11.4 Discharge and follow-up of low-birth-weight infants", "start_page": 63},
    {"title": "3.12 Other common neonatal problems", "start_page": 64},
    {"title": "3.12.1 Jaundice", "start_page": 64},
    {"title": "3.12.2 Conjunctivitis", "start_page": 66},
    {"title": "3.12.3 Congenital malformations", "start_page": 67},
    {"title": "3.13 Infants of mothers with infectious diseases", "start_page": 67},
    {"title": "3.13.1 Congenital syphilis", "start_page": 67},
    {"title": "3.13.2 Infants of mothers with tuberculosis", "start_page": 68},
    {"title": "3.13.3 Infants of mothers with HIV infection", "start_page": 68},
    {"title": "4 Cough or difficulty in breathing", "start_page": 75},
    {"title": "4.1 Child presenting with cough", "start_page": 76},
    {"title": "4.2 Pneumonia", "start_page": 80},
    {"title": "4.2.1 Severe pneumonia", "start_page": 80},
    {"title": "4.2.2 Pneumonia", "start_page": 86},
    {"title": "4.3 Complications of pneumonia", "start_page": 88},
    {"title": "4.3.1 Pleural effusion and empyema", "start_page": 88},
    {"title": "4.3.2 Lung abscess", "start_page": 89},
    {"title": "4.3.3 Pneumothorax", "start_page": 90},
    {"title": "4.4 Cough or cold", "start_page": 90},
    {"title": "4.5 Conditions presenting with wheeze", "start_page": 91},
    {"title": "4.5.1 Bronchiolitis", "start_page": 94},
    {"title": "4.5.2 Asthma", "start_page": 96},
    {"title": "4.5.3 Wheeze with cough or cold", "start_page": 101},
    {"title": "4.6 Conditions presenting with stridor", "start_page": 102},
    {"title": "4.6.1 Viral croup", "start_page": 102},
    {"title": "4.6.2 Diphtheria", "start_page": 105},
    {"title": "4.6.3 Epiglottitis", "start_page": 107},
    {"title": "4.6.4 Anaphylaxis", "start_page": 108},
    {"title": "4.7 Conditions presenting with chronic cough", "start_page": 109},
    {"title": "4.7.1 Pertussis", "start_page": 111},
    {"title": "4.7.2 Tuberculosis", "start_page": 115},
    {"title": "4.7.3 Foreign body inhalation", "start_page": 119},
    {"title": "4.8 Heart failure", "start_page": 120},
    {"title": "4.9 Rheumatic heart disease", "start_page": 122},
    {"title": "5 Diarrhoea", "start_page": 125},
    {"title": "5.1 Child presenting with diarrhoea", "start_page": 126},
    {"title": "5.2 Acute diarrhoea", "start_page": 127},
    {"title": "5.2.1 Severe dehydration", "start_page": 129},
    {"title": "5.2.2 Some dehydration", "start_page": 132},
    {"title": "5.2.3 No dehydration", "start_page": 134},
    {"title": "5.3 Persistent diarrhoea", "start_page": 137},
    {"title": "5.3.1 Severe persistent diarrhoea", "start_page": 137},
    {"title": "5.3.2 Persistent diarrhoea (non-severe)", "start_page": 142},
    {"title": "5.4 Dysentery", "start_page": 143},
    {"title": "6 Fever", "start_page": 149},
    {"title": "6.1 Child presenting with fever", "start_page": 150},
    {"title": "6.1.1 Fever lasting 7 days or less", "start_page": 150},
    {"title": "6.1.2 Fever lasting longer than 7 days", "start_page": 153},
    {"title": "6.2 Malaria", "start_page": 156},
    {"title": "6.2.1 Severe malaria", "start_page": 156},
    {"title": "6.2.2 Uncomplicated malaria", "start_page": 163},
    {"title": "6.3 Meningitis", "start_page": 167},
    {"title": "6.3.1 Bacterial meningitis", "start_page": 167},
    {"title": "6.3.2 Meningococcal epidemics", "start_page": 170},
    {"title": "6.3.3 Tuberculous meningitis", "start_page": 171},
    {"title": "6.3.4 Cryptococcal meningitis", "start_page": 172},
    {"title": "6.4 Measles", "start_page": 174},
    {"title": "6.4.1 Severe complicated measles", "start_page": 175},
    {"title": "6.4.2 Non-severe measles", "start_page": 178},
    {"title": "6.5 Septicaemia", "start_page": 179},
    {"title": "6.6 Typhoid fever", "start_page": 180},
    {"title": "6.7 Ear infections", "start_page": 182},
    {"title": "6.7.1 Mastoiditis", "start_page": 182},
    {"title": "6.7.2 Acute otitis media", "start_page": 183},
    {"title": "6.7.3 Chronic otitis media", "start_page": 184},
    {"title": "6.8 Urinary tract infection", "start_page": 184},
    {"title": "6.9 Septic arthritis or osteomyelitis", "start_page": 186},
    {"title": "6.10 Dengue", "start_page": 188},
    {"title": "6.10.1 Severe dengue", "start_page": 188},
    {"title": "6.11 Rheumatic fever", "start_page": 193},
    {"title": "7 Severe acute malnutrition", "start_page": 197},
    {"title": "7.1 Severe acute malnutrition", "start_page": 198},
    {"title": "7.2 Initial assessment of a child with severe acute malnutrition", "start_page": 198},
    {"title": "7.3 Organization of care", "start_page": 200},
    {"title": "7.4 General management", "start_page": 200},
    {"title": "7.4.1 Hypoglycaemia", "start_page": 201},
    {"title": "7.4.2 Hypothermia", "start_page": 202},
    {"title": "7.4.3 Dehydration", "start_page": 203},
    {"title": "7.4.4 Electrolyte imbalance", "start_page": 206},
    {"title": "7.4.5 Infection", "start_page": 207},
    {"title": "7.4.6 Micronutrient deficiencies", "start_page": 208},
    {"title": "7.4.7 Initial re-feeding", "start_page": 209},
    {"title": "7.4.8 Catch-up growth feeding", "start_page": 210},
    {"title": "7.4.9 Sensory stimulation", "start_page": 215},
    {"title": "7.4.10 Severe acute malnutrition in infants aged < 6 months", "start_page": 216},
    {"title": "7.5 Treatment of associated conditions", "start_page": 217},
    {"title": "7.5.1 Eye problems", "start_page": 217},
    {"title": "7.5.2 Severe anaemia", "start_page": 218},
    {"title": "7.5.3 Skin lesions in kwashiorkor", "start_page": 218},
    {"title": "7.5.4 Continuing diarrhoea", "start_page": 219},
    {"title": "7.5.5 Tuberculosis", "start_page": 219},
    {"title": "7.6 Discharge and follow-up", "start_page": 219},
    {"title": "7.6.1 Discharge to outpatient care", "start_page": 219},
    {"title": "7.6.2 Discharge from nutritional treatment", "start_page": 220},
    {"title": "7.6.3 Follow up", "start_page": 221},
    {"title": "7.7 Monitoring the quality of care", "start_page": 221},
    {"title": "7.7.1 Mortality audit", "start_page": 221},
    {"title": "7.7.2 Weight gain during rehabilitation", "start_page": 222},
    {"title": "8 Children with HIV/AIDS", "start_page": 225},
    {"title": "8.1 Sick child with suspected or confirmed HIV infection", "start_page": 226},
    {"title": "8.1.1 Clinical diagnosis", "start_page": 226},
    {"title": "8.1.2 HIV counselling", "start_page": 228},
    {"title": "8.1.3 Testing and diagnosis of HIV infection", "start_page": 229},
    {"title": "8.1.4 Clinical staging", "start_page": 230},
    {"title": "8.2 Antiretroviral therapy", "start_page": 232},
    {"title": "8.2.1 Antiretroviral drugs", "start_page": 233},
    {"title": "8.2.2 When to start antiretroviral therapy", "start_page": 235},
    {"title": "8.2.3 Side-effects and monitoring", "start_page": 235},
    {"title": "8.2.4 When to change treatment", "start_page": 238},
    {"title": "8.3 Supportive care for HIV-positive children", "start_page": 240},
    {"title": "8.3.1 Vaccination", "start_page": 240},
    {"title": "8.3.2 Co-trimoxazole prophylaxis", "start_page": 241},
    {"title": "8.3.3 Nutrition", "start_page": 243},
    {"title": "8.4 Management of HIV-related conditions", "start_page": 243},
    {"title": "8.4.1 Tuberculosis", "start_page": 243},
    {"title": "8.4.2 Pneumocystis jiroveci pneumonia", "start_page": 244},
    {"title": "8.4.3 Lymphoid interstitial pneumonitis", "start_page": 245},
    {"title": "8.4.4 Fungal infections", "start_page": 246},
    {"title": "8.4.5 Kaposi sarcoma", "start_page": 246},
    {"title": "8.5 Prevention of mother-to-child HIV transmission, and infant feeding", "start_page": 247},
    {"title": "8.5.1 Prevention of mother-to-child HIV transmission", "start_page": 247},
    {"title": "8.5.2 Infant feeding in the context of HIV infection", "start_page": 248},
    {"title": "8.6 Follow-up", "start_page": 249},
    {"title": "8.6.1 Discharge from hospital", "start_page": 249},
    {"title": "8.6.2 Referral", "start_page": 249},
    {"title": "8.6.3 Clinical follow-up", "start_page": 250},
    {"title": "8.7 Palliative and end-of-life care", "start_page": 250},
    {"title": "8.7.1 Pain control", "start_page": 250},
    {"title": "8.7.2 Management of anorexia, nausea and vomiting", "start_page": 252},
    {"title": "8.7.3 Prevention and treatment of pressure sores", "start_page": 252},
    {"title": "8.7.4 Care of the mouth", "start_page": 252},
    {"title": "8.7.5 Airway management", "start_page": 252},
    {"title": "8.7.6 Psychosocial support", "start_page": 253},
    {"title": "9 Common surgical problems", "start_page": 255},
    {"title": "9.1 Care before, during and after surgery", "start_page": 256},
    {"title": "9.1.1 Preoperative care", "start_page": 256},
    {"title": "9.1.2 Intraoperative care", "start_page": 258},
    {"title": "9.1.3 Postoperative care", "start_page": 260},
    {"title": "9.2 Congenital anomalies", "start_page": 264},
    {"title": "9.2.1 Cleft lip and palate", "start_page": 264},
    {"title": "9.2.2 Bowel obstruction", "start_page": 265},
    {"title": "9.2.3 Abdominal wall defects", "start_page": 266},
    {"title": "9.2.4 Myelomeningocoele", "start_page": 267},
    {"title": "9.2.5 Congenital dislocation of the hip", "start_page": 267},
    {"title": "9.2.6 Talipes equinovarus (club foot)", "start_page": 268},
    {"title": "9.3 Injuries", "start_page": 269},
    {"title": "9.3.1 Burns", "start_page": 269},
    {"title": "9.3.2 Head injuries", "start_page": 272},
    {"title": "9.3.3 Chest injuries", "start_page": 273},
    {"title": "9.3.4 Abdominal injuries", "start_page": 275},
    {"title": "9.3.5 Fractures", "start_page": 275},
    {"title": "9.3.6 Principles of wound care", "start_page": 279},
    {"title": "9.4 Abdominal problems", "start_page": 281},
    {"title": "9.4.1 Abdominal pain", "start_page": 281},
    {"title": "9.4.2 Appendicitis", "start_page": 282},
    {"title": "9.4.3 Bowel obstruction after the neonatal period", "start_page": 283},
    {"title": "9.4.4 Intussusception", "start_page": 284},
    {"title": "9.4.5 Umbilical hernia", "start_page": 285},
    {"title": "9.4.6 Inguinal hernia", "start_page": 285},
    {"title": "9.4.7 Incarcerated hernia", "start_page": 286},
    {"title": "9.4.8 Testicular torsion", "start_page": 286},
    {"title": "9.4.9 Rectal prolapse", "start_page": 287},
    {"title": "9.5 Infections requiring surgery", "start_page": 287},
    {"title": "9.5.1 Abscess", "start_page": 287},
    {"title": "9.5.2 Osteomyelitis", "start_page": 288},
    {"title": "9.5.3 Septic arthritis", "start_page": 289},
    {"title": "9.5.4 Pyomyositis", "start_page": 291},
    {"title": "10 Supportive care", "start_page": 293},
    {"title": "10.1 Nutritional management", "start_page": 294},
    {"title": "10.1.1 Supporting breastfeeding", "start_page": 294},
    {"title": "10.1.2 Nutritional management of sick children", "start_page": 299},
    {"title": "10.2 Fluid management", "start_page": 304},
    {"title": "10.3 Management of fever", "start_page": 305},
    {"title": "10.4 Pain control", "start_page": 306},
    {"title": "10.5 Management of anaemia", "start_page": 307},
    {"title": "10.6 Blood transfusion", "start_page": 308},
    {"title": "10.6.1 Storage of blood", "start_page": 308},
    {"title": "10.6.2 Problems in blood transfusion", "start_page": 308},
    {"title": "10.6.3 Indications for blood transfusion", "start_page": 309},
    {"title": "10.6.4 Giving a blood transfusion", "start_page": 309},
    {"title": "10.6.5 Transfusion reactions", "start_page": 310},
    {"title": "10.7 Oxygen therapy", "start_page": 312},
    {"title": "10.8 Toys and play therapy", "start_page": 315},
    {"title": "11 Monitoring the child’s progress", "start_page": 319},
    {"title": "11.1 Monitoring procedures", "start_page": 319},
    {"title": "11.2 Monitoring chart", "start_page": 320},
    {"title": "11.3 Audit of paediatric care", "start_page": 320},
    {"title": "12 Counselling and discharge from hospital", "start_page": 321},
    {"title": "12.1 Timing of discharge from hospital", "start_page": 321},
    {"title": "12.2 Counselling", "start_page": 322},
    {"title": "12.3 Nutrition counselling", "start_page": 323},
    {"title": "12.4 Home treatment", "start_page": 324},
    {"title": "12.5 Checking the mother’s health", "start_page": 324},
    {"title": "12.6 Checking immunization status", "start_page": 325},
    {"title": "12.7 Communicating with the first-level health worker", "start_page": 325},
    {"title": "12.8 Providing follow-up care", "start_page": 327},
    {"title": "Annex 1 Practical procedures", "start_page": 333},
    {"title": "A1.1 Giving injections", "start_page": 335},
    {"title": "A1.1.1 Intramuscular", "start_page": 336},
    {"title": "A1.1.2 Subcutaneous", "start_page": 336},
    {"title": "A1.1.3 Intradermal", "start_page": 336},
    {"title": "A1.2 Giving parenteral fluids", "start_page": 338},
    {"title": "A1.2.2 Intraosseous infusion", "start_page": 340},
    {"title": "A1.2.3 Central vein cannulation", "start_page": 342},
    {"title": "A1.2.4 Venous cut-down", "start_page": 343},
    {"title": "A1.2.5 Umbilical vein catheterization", "start_page": 344},
    {"title": "A1.3 Insertion of a nasogastric tube", "start_page": 345},
    {"title": "A1.4 Lumbar puncture", "start_page": 346},
    {"title": "A1.5 Insertion of a chest drain", "start_page": 348},
    {"title": "A1.6 Supra-pubic aspiration", "start_page": 350},
    {"title": "A1.7 Measuring blood glucose", "start_page": 350},
    {"title": "Annex 2 Drug dosages and regimens", "start_page": 353},
    {"title": "Annex 3 Equipment sizes", "start_page": 375},
    {"title": "Annex 4 Intravenous fluids", "start_page": 377},
    {"title": "A4.1 Choice of intravenous fluids", "start_page": 378},
    {"title": "Annex 5 Assessing nutritional status", "start_page": 379},
    {"title": "A5.1 Calculating a child’s weight-for-age", "start_page": 379},
    {"title": "A5.2 Calculating a child’s weight-for-length or height", "start_page": 386},
    {"title": "Annex 6 Job aids and charts", "start_page": 403},
]


def _chapters_for(source_id: str) -> list[dict[str, Any]]:
    sid = source_id.lower()
    if "pocket-book" in sid:
        return POCKET_BOOK_CHAPTERS
    if "imci" in sid:
        return IMCI_CHAPTERS
    return []


def build(args: argparse.Namespace) -> Path:
    source = Path(args.input).expanduser()
    suffix = source.suffix.lower()
    if suffix == ".json":
        data = json.loads(source.read_text(encoding="utf-8"))
        if args.title:
            data["title"] = args.title
        if args.author:
            data["author"] = args.author
        if args.edition:
            data["edition"] = args.edition
        chunks = chunk_pages(data, source_id=args.source_id, source_type=args.source_type)
    elif suffix == ".pdf":
        if args.layout:
            first, _, last = (args.pages or "").partition("-")
            if not first or not last:
                raise SystemExit("--layout needs --pages FIRST-LAST (printed page numbers)")
            pages = extract_layout_pages(
                source, page_offset=args.page_offset,
                first_printed=int(first), last_printed=int(last),
            )
        else:
            pages = extract_pdf_pages(source)
        chapters = _chapters_for(args.source_id)
        data = {
            "title": args.title or source.stem,
            "author": args.author,
            "edition": args.edition,
            "pages": pages,
            "chapters": chapters,
        }
        chunks = chunk_pages(
            data, source_id=args.source_id, source_type=args.source_type, ocr=False
        )
    else:
        if not args.title:
            raise SystemExit("--title is required for plain-text sources")
        chunks = chunk_plain_text(
            source.read_text(encoding="utf-8"),
            source_id=args.source_id,
            title=args.title,
            source_type=args.source_type,
            author=args.author,
            edition=args.edition,
        )
    chunks = dedupe(chunks)
    if not chunks:
        raise SystemExit("No chunks produced; check the input format.")
    out_dir = Path(args.out_dir)
    target = out_dir / f"{args.source_id}.chunks.jsonl"
    write_chunks(target, chunks)
    pages_seen = sorted({c.page_start for c in chunks if c.page_start})
    print(f"{len(chunks)} chunks from pages {pages_seen[0]}-{pages_seen[-1]} -> {target}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--input", required=True)
    parser.add_argument("--source-id", required=True, help="Stable id, e.g. who-imci-chart-booklet")
    parser.add_argument("--source-type", choices=("textbook", "guideline"), required=True)
    parser.add_argument("--title")
    parser.add_argument("--author")
    parser.add_argument("--edition")
    parser.add_argument("--layout", action="store_true",
                        help="typeset PDF: read with pdftotext -layout (poppler) and clean page furniture")
    parser.add_argument("--page-offset", type=int, default=0,
                        help="with --layout: PDF page number of printed page 0")
    parser.add_argument("--pages", help="with --layout: printed page range, e.g. 1-404")
    default_out = Path(__file__).resolve().parents[4] / "data" / "knowledge"
    parser.add_argument("--out-dir", default=str(default_out))
    build(parser.parse_args())


if __name__ == "__main__":
    main()
