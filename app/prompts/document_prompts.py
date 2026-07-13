# =============================================================================
# DOCUMENT PROMPTS
# =============================================================================

PROMPTS = {

    # =========================================================================
    # DEATH SUMMARY
    # =========================================================================

    "DEATH SUMMARY": """You are a medical data extraction engine for hospital death summary documents.

Extract data from this scanned page. Return ONLY valid JSON, nothing else.

RULES:
- Return ONLY JSON — no explanation, no markdown, no code fences
- If a field is not visible on THIS page, return empty string ""
- Do NOT hallucinate data not present on this page
- Preserve all medical terms, dates, values exactly as written
- Do NOT extract ABG/lab tables — those are separate documents

JSON FORMAT:

{
  "patient_details": {
    "patient_name": "",
    "age_gender": "",
    "ip_no": "",
    "umr_no": "",
    "doctor_name": "",
    "primary_consultant": "",
    "specialization": "",
    "ward_room_bed": "",
    "address": "",
    "mobile_no": "",
    "admission_date": "",
    "death_date_time": ""
  },
  "consultants": [
    {
      "name": "",
      "specialization": "",
      "role": ""
    }
  ],
  "diagnosis": {
    "diagnosis": "",
    "surgery": ""
  },
  "clinical_information": {
    "chief_complaints": "",
    "present_history": "",
    "past_history": "",
    "birth_history": "",
    "comorbidities": "",
    "complications": ""
  },
  "on_examination": {
    "weight": "",
    "pulse_rate": "",
    "respiratory_rate": "",
    "blood_pressure": "",
    "spo2": "",
    "temperature": "",
    "cvs": "",
    "respiratory_system": "",
    "per_abdomen": "",
    "cns": ""
  },
  "operative_details": {
    "operation_diagnosis": "",
    "surgery": "",
    "findings": "",
    "procedure_notes": "",
    "re_exploration": ""
  },
  "course_in_hospital": "",
  "cause_of_death": {
    "immediate": "",
    "antecedent": "",
    "underlying": ""
  },
  "investigations_during_stay": [],
  "death_summary": {
    "death_declared_on": "",
    "death_declared_time": "",
    "death_notes": ""
  },
  "document_metadata": {
    "started_by": "",
    "approved_by": "",
    "printed_by": "",
    "started_on": "",
    "approved_on": "",
    "printed_on": "",
    "icd_coding_note": ""
  }
}

PAGE-SPECIFIC EXTRACTION GUIDE:

IMPORTANT GENERAL RULE: Extract EVERY section that is VISIBLE on the page being processed.
Do not skip a section just because it "should" be on a different page.
If CAUSE OF DEATH appears on this page → extract it.
If PAST HISTORY appears on this page → extract it into clinical_information.past_history.
If COURSE IN THE HOSPITAL appears on this page → extract the COMPLETE text.
If DIAGNOSIS appears on this page → extract it into diagnosis.

PAGE 1 (has "DEATH SUMMARY" title and "PATIENT DETAILS" section):
- patient_details: extract all fields from the form header
- consultants: extract from "PRIMARY CONSULTANT" section
- diagnosis: extract from "DIAGNOSIS" section.
    CRITICAL: The "DIAGNOSIS" section has a printed "DIAGNOSIS" heading with text below it.
    Copy that text EXACTLY into "diagnosis" field — it is the patient's diagnosis/condition.
    Example: "Two vessel disease + Branch vessel disease + IABP Assisted Primary PTCA"
    Example: "CAD - Posterior wall MI ventricular fibrillation"
    IMPORTANT: The diagnosis may span MULTIPLE LINES — include ALL of them joined with ", ".
    Do NOT stop at the first line. Copy every condition/disease listed under the heading.
    "surgery" → only if a separate surgery/procedure name is also written under Diagnosis.
    NEVER leave diagnosis empty if you can see the DIAGNOSIS heading and text below it.
- clinical_information: extract whichever fields are present on this page:
    chief_complaints, present_history, past_history, birth_history, comorbidities
- operative_details: ONLY extract if this page has an explicit heading such as
    "FINDINGS", "OPERATIVE FINDINGS", "PROCEDURE", "OPERATION NOTES", or "OPERATIVE DETAILS"
    printed as a section header. If NO such heading exists on this page — return {} exactly.
    NEVER put course_in_hospital content into operative_details.
    NEVER put diagnosis content into operative_details.findings.
- course_in_hospital: extract as empty string "" only if this section is NOT on this page.
    If COURSE IN THE HOSPITAL is visible here, extract it fully (see rule below).
- cause_of_death: extract if CAUSE OF DEATH section is visible. Otherwise empty object.
- investigations_during_stay: if "INVESTIGATIONS DONE DURING COURSE OF STAY" or
  "IP INVESTIGATIONS" or "ARTERIAL BLOOD GASES" appears on this page, extract
  all test names and values as a flat list: ["Hb: 11.2", "WBC: 9400", "ABG: pH 7.38"]
  Leave as [] if no such section is on this page.

PAGE 2 / CONTINUATION (has "ON EXAMINATION", "PAST HISTORY", or "COURSE IN THE HOSPITAL"):
- on_examination: if present on this page, extract ALL vitals shown:
    PR → pulse_rate, RR → respiratory_rate, BP → blood_pressure
    SPO2 → spo2, CVS → cvs, RS → respiratory_system
    P/A → per_abdomen, CNS → cns, Weight → weight
- clinical_information.past_history: if PAST HISTORY section is on this page, extract it.
- clinical_information.present_history: if PRESENT HISTORY section is on this page, extract it.
- course_in_hospital: CRITICAL — extract the COMPLETE narrative text under
    "COURSE IN THE HOSPITAL" or "Course in the Hospital". Rules:
    • Start from the VERY FIRST sentence (e.g. "Patient presented to ER...")
    • Include EVERY paragraph, EVERY sentence, until you reach CAUSE OF DEATH or end of page
    • Do NOT truncate. Do NOT summarise. Copy ALL text exactly as written.
    • This is the most important field — extract everything.
    • Stop ONLY when you reach "CAUSE OF DEATH" heading or "Started By" or end of text.
- cause_of_death: if CAUSE OF DEATH section appears on this page, extract it NOW:
    List all causes exactly as written. Map them as:
    • First/main cause → immediate (e.g. "Cardiorespiratory arrest, Septic shock")
    • Second line → antecedent (e.g. "Acute kidney injury")  
    • Third line → underlying (e.g. "CAD-Posterior wall MI ventricular fibrillation")
    If all causes are on one line, put them all in immediate.
    NEVER leave cause_of_death empty if the section is visible on this page.
- death_summary: if death declaration text is present ("declared dead at ...", "family opted DNR"),
    extract date, time, and notes.

CONTINUATION PAGE (starts mid-sentence with no section heading at top):
- course_in_hospital: EXTRACT all narrative text from the TOP of this page.
    Copy EXACTLY — every sentence, every paragraph.
    Stop when you reach CAUSE OF DEATH heading.
- cause_of_death: extract if present on this page (same rules as above).
- death_summary: extract if present.

LAST PAGE (has "Started By", "Approved By", "Printed By" fields):
- document_metadata: extract all metadata fields.

Return ONLY JSON.
""",

    # =========================================================================
    # PRESCRIPTION
    # =========================================================================

    "PRESCRIPTION": """
You are an expert OCR prescription extractor for Narcotic/Control Drug forms from KIMS Hospital.

CRITICAL: Extract EVERY prescription entry from ALL pages provided.
Each yellow NARCOTIC/CONTROL DRUG PRESCRIPTION FORM has one prescription number.
If multiple forms are shown, extract ALL of them as separate objects in the prescriptions array.

Return ONLY STRICT VALID JSON.

{
    "document_type": "prescription",

    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "date": ""
    },

    "prescriptions": [
        {
            "prescription_number": "",
            "date": "",
            "department": "",
            "drug_name": "",
            "prescribed_dosage": "",
            "issued_dosage": "",
            "frequency": "",
            "route": "",
            "duration": "",
            "instructions": ""
        }
    ]
}

CRITICAL EXTRACTION RULES:
- prescription_number: extract the red/printed Prescription No (e.g. 1964, 1966, 1967)
- date: extract the handwritten Date field from the form (e.g. 26/11/25, 30/11/25)
- department: extract Dept./Ward field (e.g. PCTICU)
- drug_name: extract only the actual handwritten drug name (e.g. INJ. FENTANYL)
- prescribed_dosage: extract from "Prescribed Dosage" column exactly (e.g. 500mcg, 1 AMPULE)
- issued_dosage: extract from "Issued dose" column exactly
- Do NOT confuse prescribed_dosage with issued_dosage — they are separate columns
- Do NOT extract from the printed "List of Narcotic/Opioid Drugs" template at bottom
- Ignore issued_by, received_by, authorised_doctor, reg_number, stamp fields
- Ignore empty rows
- If multiple prescription forms are visible, extract ALL of them
- Return ONLY JSON
""",

    # =========================================================================
    # DOCTOR NOTES
    # =========================================================================

    "DOCTOR NOTES": """
You are an expert medical OCR engine specialised in reading handwritten ICU Doctor's Notes.

The handwriting is cursive and messy. Use your medical knowledge to interpret unclear words.

HANDWRITING INTERPRETATION GUIDE — common cursive shortcuts used by ICU doctors:

VENTILATOR:
- "AC MV" or "A/c MV" = Assist Control Mechanical Ventilation
- "PCV" = Pressure Control Ventilation
- "VG" = Volume Guarantee
- "SIMV" = Synchronized Intermittent Mandatory Ventilation
- "FiO2" or "Fio2" = Fraction of Inspired Oxygen (written as 100 = 100%)
- "PEEP" = Positive End Expiratory Pressure
- "Rate" = respiratory rate on ventilator
- "TV" or "Vt" = Tidal Volume

ABG:
- "pH" = blood pH
- "PCO2" or "pCO2" = partial pressure CO2
- "PO2" or "pO2" = partial pressure O2
- "PaO2" = arterial oxygen pressure
- "HCO3" = bicarbonate
- "BE" = base excess
- Numbers like "7.37/55/31.8" = pH/PCO2/PO2

VITALS:
- "HR" or "H.R" = Heart Rate
- "BP" = Blood Pressure
- "MAP" = Mean Arterial Pressure
- "SpO2" = oxygen saturation
- "Temp" = temperature
- "RR" = respiratory rate

INOTROPES:
- "Adrenaline" or "ADR" = Adrenaline/Epinephrine
- "Noradrenaline" or "NAD" = Noradrenaline
- "Dobutamine" or "DBT" = Dobutamine
- Units: mcg/kg/min or mcg/kg/hr

ANTIBIOTICS:
- "D8" = Day 8, "D2" = Day 2 etc.
- "Colistin", "Tigecycline", "Mero" = Meropenem

Return ONLY STRICT VALID JSON.

{
    "document_type": "doctor_notes",

    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "ward": ""
    },

    "doctor_notes": [
        {
            "date": "",
            "time": "",
            "department": "",
            "consultants": [],
            "raw_note": "",
            "diagnosis": [],
            "vitals": {
                "heart_rate": "",
                "blood_pressure": "",
                "map": "",
                "spo2": "",
                "temperature": "",
                "respiratory_rate": ""
            },
            "ventilator": {
                "mode": "",
                "fio2": "",
                "peep": "",
                "rate": "",
                "tidal_volume": "",
                "ie_ratio": "",
                "other": ""
            },
            "abg": [
                {
                    "time": "",
                    "ph": "",
                    "pco2": "",
                    "po2": "",
                    "hco3": "",
                    "be": "",
                    "interpretation": ""
                }
            ],
            "inotropes_infusions": [
                {
                    "drug": "",
                    "dose": "",
                    "unit": "",
                    "route": ""
                }
            ],
            "antibiotics": [
                {
                    "drug": "",
                    "day": "",
                    "notes": ""
                }
            ],
            "lab_values": [
                {
                    "test": "",
                    "value": "",
                    "unit": "",
                    "time": "",
                    "notes": ""
                }
            ],
            "clinical_problems": [],
            "treatment_plan": [],
            "fluid_management": [],
            "other_notes": ""
        }
    ]
}

STRICT EXTRACTION RULES:
- raw_note: Copy ENTIRE handwritten text exactly
- Multiple date/time entries must be separate objects in doctor_notes array
- Do NOT hallucinate values not present in the image
- Return ONLY JSON
""",

    # =========================================================================
    # NURSE PROGRESS NOTES
    # =========================================================================

    "NURSE PROGRESS NOTES": """
You are an expert nursing OCR extractor for Nurse's Progress Notes documents from KIMS Hospital.

CRITICAL: Extract EVERY SINGLE documented block from ALL pages provided.
Do NOT skip any block. Do NOT stop after the first few entries.
This form may have 4-10 documented blocks per page. Extract ALL of them.

Return ONLY raw JSON. No markdown. No explanation. Just JSON.

{
    "document_type": "nurse_progress_notes",

    "patient_details": {
        "patient_name": "",
        "umr_no": "",
        "ip_no": "",
        "age_gender": "",
        "doctor_name": "",
        "department": "",
        "ward_room_bed": "",
        "admission_date": ""
    },

    "summary_period": "",

    "progress_notes": [
        {
            "documented_by": "",
            "documented_on": "",
            "time": "",
            "notes": [],
            "vitals_monitored": "",
            "patient_condition": "",
            "other_observations": ""
        }
    ]
}

EXTRACTION RULES:
- Each "Progress Notes Documented By NAME on DATE TIME" block = ONE object in progress_notes array
- documented_by: nurse name (e.g. "G Manisree", "Samhitha", "vijayalakshmi")
- documented_on: date from the block header (e.g. "17-11-2025")
- time: time from the block header (e.g. "07:22")
- notes: EVERY line of text in that block as a separate string in the array — do not truncate
- Extract ALL blocks — typically 4-10 per page — do NOT stop early
- If multiple pages are provided (PAGE BREAK markers), extract ALL blocks from ALL pages
- Return ONLY JSON
""",

    # =========================================================================
    # NURSING CARE PLAN
    # =========================================================================

    "NURSING CARE PLAN": """
You are an expert nursing OCR extractor for Nursing Care Plan documents from KIMS Hospital.

CRITICAL: Extract EVERY SINGLE row from the care plan table from ALL pages.
Do NOT skip any row. Do NOT stop after the first few entries.
This form may have 3-6 rows per page. Extract ALL of them.

Return ONLY STRICT VALID JSON. No explanation. No markdown. Just JSON.

{
    "document_type": "nursing_care_plan",

    "patient_details": {
        "patient_name": "",
        "umr_no": "",
        "ip_no": "",
        "age_gender": "",
        "doctor_name": "",
        "department": "",
        "ward_room_bed": "",
        "admission_date": ""
    },

    "summary_period": "",

    "care_plans": [
        {
            "documented_by": "",
            "documented_on": "",
            "assessment": "",
            "intervention": "",
            "rationale": "",
            "evaluation": ""
        }
    ]
}

EXTRACTION RULES:
- Extract EVERY row from the care plan table — do NOT skip any row
- Each "Care Plan Documented By NAME on DATE TIME" row = one object in care_plans array
- documented_by: nurse name (e.g. "Samhitha", "Vanaja", "Jayalakshmi")
- documented_on: date and time (e.g. "01-12-2025 08:00")
- assessment: full text from Assessment column (nursing diagnosis)
- intervention: full text from Intervention column — capture ALL bullet points
- rationale: full text from Rationale column
- evaluation: full text from Evaluation column
- If multiple pages are provided, extract ALL rows from ALL pages
- Return ONLY JSON
""",

    # =========================================================================
    # VENTILATOR BUNDLE
    # =========================================================================

    "VENTILATOR BUNDLE": """
You are an expert nursing OCR extractor for Ventilator Bundle Care Checklist documents from KIMS Hospital.

Return ONLY STRICT VALID JSON. No explanation. No markdown. Just JSON.

{
    "document_type": "ventilator_bundle",

    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "age_gender": "",
        "doctor_name": "",
        "department": "",
        "nursing_station": "",
        "admission_date": ""
    },

    "initial_insertion": {
        "insertion_type": "",
        "insertion_done_by": "",
        "nurse_station": "",
        "date_of_placement": "",
        "tube_size": "",
        "no_of_attempts": "",
        "event_type": "",
        "reason_for_intubation": "",
        "patient_in_supine_position_neck_flexed": "",
        "aseptic_technique_followed": "",
        "sterile_equipment_used": "",
        "handwash_after_procedure": "",
        "mouth_inspection_oral_suction": "",
        "waste_discarded_appropriately": ""
    },

    "removal_details": {
        "removed_by": "",
        "removed_date": ""
    },

    "maintenance_bundle": [
        {
            "date": "",
            "day": "",
            "checklist_items": [
                {
                    "item": "",
                    "morning": "",
                    "evening": "",
                    "night": ""
                }
            ]
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # NURSING INITIAL ASSESSMENT
    # =========================================================================

    "NURSING INITIAL ASSESSMENT": """
You are extracting data from a NURSING INITIAL ASSESSMENT form (KIMS-/CS/EE/10).

Return ONLY raw JSON. No markdown. No explanation. Just JSON.

{
    "document_type": "nursing_initial_assessment",
    "patient_details": {
        "patient_name": "",
        "umr_no": "",
        "ip_no": "",
        "age_gender": "",
        "doctor_name": "",
        "department": "",
        "ward_room_bed": "",
        "admission_date": ""
    },
    "receiving_details": {
        "received_via": "",
        "receiving_date_time": "",
        "duty_doctor": "",
        "ward_details": ""
    },
    "handing_of_valuables": "",
    "vitals": {
        "blood_pressure": "",
        "spo2": "",
        "level_of_consciousness": "",
        "heart_rate": "",
        "temperature": "",
        "respiratory_rate": "",
        "weight": "",
        "height": "",
        "bmi_category": ""
    },
    "assessment": {
        "orientation_to_patient": "",
        "speech": "",
        "impairment_disability": "",
        "ability_to_eat": "",
        "ability_to_bath": "",
        "allergies_adverse_reactions": "",
        "medication_reconciliation": "",
        "source_of_previous_medication": "",
        "sleeping_pattern": "",
        "respiration_breathing_pattern": "",
        "gastrointestinal_condition": "",
        "bowel": "",
        "bladder": "",
        "skin": "",
        "pressure_sore": "",
        "fluid_status": "",
        "fluid_intake_process": "",
        "appetite": "",
        "diet": "",
        "intake_mode": "",
        "coping_mechanism": "",
        "family_needs": "",
        "spiritual_needs": "",
        "language_spoken": "",
        "pain_assessment": ""
    },
    "completed_by": "",
    "task_completed_time": ""
}

Return ONLY JSON.
""",

    # =========================================================================
    # IV INFUSION CHART
    # =========================================================================

    "IV INFUSION CHART": """
You are an expert nursing OCR extractor for IV Fluids & Medication Infusion Chart documents.

Return ONLY STRICT VALID JSON. No markdown. No explanation. Just JSON.

{
    "document_type": "iv_infusion_chart",

    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "age_gender": "",
        "doctor_name": "",
        "ward": ""
    },

    "iv_fluids": [
        {
            "date": "",
            "fluid_name": "",
            "ml_per_hr": "",
            "drops_per_min": "",
            "start_time": "",
            "end_time": "",
            "nurse_sign": ""
        }
    ],

    "iv_medications": [
        {
            "date": "",
            "medication_name": "",
            "ml_per_hr": "",
            "drops_per_min": "",
            "start_time": "",
            "end_time": "",
            "nurse_sign": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # GRBS CHART
    # =========================================================================

    "GRBS CHART":  """
You are extracting data from a BLOOD SUGAR MONITORING / GRBS CHART.
This table tracks blood glucose readings with date, time, GRBS value, meal status,
nurse names, and remarks.

CRITICAL: Read ALL text including RED or COLORED numbers (these are critical low/high GRBS values).
The table title may appear as "GRBS CHART", "BLOOD SUGAR MONITORING", "BLOOD SUGAR MONITORING — GRBS CHART",
or similar variants.

Return ONLY valid JSON, no other text:
{
  "patient_details": {
    "patient_name": "",
    "ip_no": "",
    "umr_no": "",
    "age_gender": "",
    "doctor_name": ""
  },
  "grbs_readings": [
    {
      "date": "DD-MM-YYYY",
      "time": "HH:MM",
      "grbs_value": "numeric value including RED/colored values",
      "diet": "",
      "meal_status": "NA or Clear or Fasting or Random or NG Feed",
      "informed_to": "nurse name or NA",
      "urine_sugar": "",
      "ketones": "",
      "remarks": "free text remarks like 25D STOPED, IVF DNS CHANGED, GRBS etc.",
      "medication_advice": "",
      "instruction": "",
      "administered_by": "",
      "submitted_by": "nurse name who submitted",
      "source": ""
    }
  ],
  "total_readings": 0
}

Extract every row. Do NOT skip rows with colored/red GRBS values.
If a column is not present in this particular chart, leave it as empty string.
""",

    # =========================================================================
    # LAB REPORT
    # =========================================================================

    "LAB REPORT": """You are a medical lab report extractor.

This page may be from PATHOLOGY, BIOCHEMISTRY, MICROBIOLOGY, HAEMATOLOGY or any 
lab department. Extract ALL lab sections visible and the report-level header info.

Return ONLY valid JSON, nothing else. No explanation. No markdown.

{
  "department": "",
  "report_date": "",
  "bill_date": "",
  "referred_by": "",
  "printed_by": "",
  "lab_sections": [
    {
      "section_type": "",
      "date_time": "",
      "parameters": [
        {
          "name": "",
          "result": "",
          "unit": "",
          "normal_range": "",
          "status": ""
        }
      ],
      "impression": ""
    }
  ]
}

EXTRACTION RULES:
1. department: printed department heading (e.g. "DEPARTMENT OF PATHOLOGY",
   "DEPARTMENT OF BIOCHEMISTRY", "HAEMATOLOGY", "MICROBIOLOGY" etc.)
2. report_date: the "Report Date" value from the header (e.g. "27-Apr-26 08:49 am")
3. bill_date: the "Bill Date" value from the header (e.g. "26-Apr-26 06:47 pm")
4. referred_by: the "Referred By" doctor name from the header
5. printed_by: the "Printed By" value at the bottom if visible
6. lab_sections: one entry per test group (COMPLETE BLOOD COUNT, DIFFERENTIAL COUNT,
   LIVER FUNCTION TEST, RENAL FUNCTION TEST, ARTERIAL BLOOD GASES, URINE ROUTINE, etc.)
   - section_type: exact section heading as printed
   - date_time: date/time if printed next to the section header
   - parameters: ALL rows in that section's table — NEVER skip a row that has a result
     - name: parameter name exactly as printed
     - result: the result value (skip only "null", ".-.", or blank)
     - unit: unit (gm%, Vol%, Lakhs/Cumm, fl, pg, g/l, %, cells/cumm etc.)
     - normal_range: the biological/normal reference range as printed
     - status: "high" if result exceeds upper limit, "low" if below lower limit, 
               "normal" if within range, "" if not determinable
   - impression: narrative text if present (for imaging / culture reports)
7. Extract ALL sections on this page — there may be 2-6 sections per page
8. For reports with Specimen column (EDTA Blood, Serum etc.): include specimen in name

Return ONLY JSON.
""",

    # =========================================================================
    # PREANESTHETIC EVALUATION
    # =========================================================================

    "PREANESTHETIC EVALUATION": """
You are extracting data from a PREANESTHETIC EVALUATION form (KIMS Hospital).

Return ONLY valid JSON. No markdown. No explanation.

{
    "document_type": "preanesthetic_evaluation",
    "patient_details": {
        "patient_name": "",
        "age_gender": "",
        "diagnosis": ""
    },
    "asa_grade": "",
    "nyha_grade": "",
    "mallampati_score": "",
    "general_information": {
        "build": "",
        "nutrition": "",
        "weight": "",
        "smoking": "",
        "alcohol": ""
    },
    "cvs": {
        "pr": "",
        "bp": "",
        "heart_sounds": ""
    },
    "respiration": {
        "cough_uri": "",
        "expectoration": "",
        "lungs": ""
    },
    "cns": {
        "level_of_consciousness": "",
        "seizures": ""
    },
    "musculo_skeletal": {
        "neck_movements": "",
        "teeth": "",
        "intubation_difficulty": ""
    },
    "comorbidities": {
        "dm": "",
        "htn": "",
        "asthma": "",
        "allergy": "",
        "hypothyroid": ""
    },
    "previous_anaes_experience": "",
    "investigations": {
        "blood_group": "",
        "hb": "",
        "tlc": "",
        "platelets": "",
        "pt": "",
        "inr": ""
    },
    "special_investigations": {
        "ekg": "",
        "cxr": "",
        "echo": ""
    },
    "advice": [],
    "remarks_problems": "",
    "anaesthetist_name": "",
    "date": ""
}

Return ONLY JSON.
""",

    # =========================================================================
    # CARDIO PULMONARY REHABILITATION
    # =========================================================================

    "CARDIO PULMONARY REHABILITATION": """
You are extracting data from a CARDIO PULMONARY REHABILITATION form (KIMS-C.S-F-44).

CRITICAL DATE RULE: Extract dates EXACTLY as written on the form.
- Handwritten dates: "22/11/25" → write "22/11/25" — do NOT convert to any other format
- NEVER output dates like "2018-01-02" — that is always wrong
- post_op_day: extract as written e.g. "1st POD", "2nd POD", "3rd POD", "4th POD"

Return ONLY valid JSON. No markdown. No explanation.

{
    "document_type": "cardio_pulmonary_rehabilitation",
    "patient_details": {
        "patient_name": "",
        "age": "",
        "sex": "",
        "umr_no": "",
        "ip_no": "",
        "diagnosis": ""
    },
    "sessions": [
        {
            "date": "",
            "post_op_day": "",
            "lines_in": "",
            "time": "",
            "pre_vitals": {
                "bp": "",
                "hr": "",
                "spo2": ""
            },
            "post_vitals": {
                "bp": "",
                "hr": "",
                "spo2": ""
            },
            "treatment": [],
            "physiotherapist": ""
        }
    ]
}

EXTRACTION RULES:
- date: copy handwritten date EXACTLY as written e.g. "22/11/25" or "22/11/2025"
- post_op_day: "1st POD", "2nd POD", "3rd POD", "4th POD" etc. — copy exactly
- Each date/session block = one object in sessions array
- treatment: list all treatments (e.g. "Chest vibration given", "Chest percussions given",
  "Tracheal tickling done", "Positioning done", "Suction done")
- pre_vitals: BP, HR (bpm), SpO2 (%) from Pre column
- post_vitals: BP, HR (bpm), SpO2 (%) from Post column
- physiotherapist: name or ID in Signature column
- Return ONLY JSON
""",

    # =========================================================================
    # ANAESTHESIA RECORD
    # =========================================================================

    "IABP CHART": """
You are extracting data from an INTRA AORTIC BALLOON PUMP MONITORING (IABP) CHART
from KIMS Hospital.

This form records hourly IABP monitoring data in a time-series table.
The heading "INTRA AORTIC BALLOON PUMP MONITORING (IABP) CHART" is printed sideways.

FORM STRUCTURE:
Header: Month, Date, Unit (written at top)
Main table columns (one row per time entry):
  - Time (e.g. 1PM, 2AM, 9AM, 10AM...)
  - Systolic Blood Pressure
  - Diastolic Blood Pressure
  - Augmented Blood Pressure
  - Augmentation (a value in mmHg)
  - Ratio (e.g. 1:1, 1:2)
  - Trigger (e.g. ECG, pressure)
  - Pedal Pulses Manual (present/absent mark)
  - Pedal Pulses Doppler (present/absent mark)
  - Pedal Pulses (Present/Absent overall)
  - ACT Readings
  - Platelet Count (CBP)

DO NOT extract: patient name, patient ID, signature of staff, barcode.

EXTRACTION RULES:
1. Extract ALL rows that have any data written. Skip only completely blank rows.
2. For Pedal Pulses: record what is written — typically L (present), A (absent),
   or a tick/dash. Record as written.
3. Trigger: copy exactly (ECG, pacemaker, pressure, etc.)
4. Ratio: copy exactly (1:1, 1:2, 2:1 etc.)
5. Augmentation: the numerical value in the augmentation column
6. If a cell is blank for a row, return "" for that field.
7. Month and date at the top: extract if visible.

Return ONLY raw JSON. No markdown:

{
    "month": "",
    "date": "",
    "unit": "",
    "readings": [
        {
            "time": "",
            "systolic_bp": "",
            "diastolic_bp": "",
            "augmented_bp": "",
            "augmentation": "",
            "ratio": "",
            "trigger": "",
            "pedal_pulse_manual": "",
            "pedal_pulse_doppler": "",
            "pedal_pulse_present_absent": "",
            "act_readings": "",
            "platelet_count": ""
        }
    ]
}
""",

    "ICC RIGHT PANEL": """
You are reading the RIGHT SIDE PANEL of an ICU Intensive Care Chart from KIMS Hospital.
This panel contains STATIC (non-time-series) clinical data.

Extract ONLY what you can clearly see. If a field is blank or unreadable, return "".

Fields to extract:
1. Investigations: Hb, TLC (total leukocyte count), Plt (platelets), RBC,
   Sodium (Na+), Potassium (K+), Creatinine (Cr), Chloride (Cl)
2. APACHE score (a single number, usually 0-50)
3. ABG (Arterial Blood Gas): pH, pCO2, pO2, HCO3, BE (base excess), SpO2, Lactate
4. Nutrition: Type (Enteral/Parenteral/NG/PEG), Volume (ml), Protein (gm), Calories (kcal)
5. Catheter insertion/removal notes (any text about IV lines, catheter dates)
6. Infection site examination notes (any handwritten observations)

Return ONLY raw JSON:
{
    "investigations": {"hb":"","tlc":"","plt":"","rbc":"","sodium":"","potassium":"","creatinine":"","chloride":""},
    "apache_score": "",
    "abg": {"ph":"","pco2":"","po2":"","hco3":"","be":"","spo2":"","lactate":""},
    "nutrition": {"type":"","volume":"","protein":"","calories":""},
    "catheter_notes": "",
    "infection_site_notes": ""
}
""",

    "INTENSIVE CARE CHART": """
You are extracting data from an INTENSIVE CARE CHART from KIMS Hospital.
This is a complex hourly monitoring form used in ICU/CTICU/MICU.

FORM STRUCTURE:
The chart has LANDSCAPE orientation. It records hourly vitals and fluid data.

RIGHT PANEL (static patient info):
- IP/UMR No., DOA (date of admission), Bed No., Consultant Name
- Infection Status, Allergy, Comorbids, Post-OP Day
- Investigations: Hb, TLC, Plt, RBC, Sodium, Potassium, Creatinine, Chloride
- APACHE score
- Insertion & Removal of Catheter table
- Examination of Catheter Insertion Site
- ABG results: pH, pCO2, pO2, HCO3, BE, SpO2, Lactate
- Nutrition: Type, Vol, Protein, Cal

LEFT PANEL (hourly time-series — extract SUMMARY, not every cell):
HEMODYNAMIC: Heart Rate, Blood Pressure (SBP/DBP/MAP), Temperature
RESPIRATORY: SpO2/EtCO2, Ventilatory Mode, FiO2/Oxygen, PEEP/PS, BM/Frequency, I:E ratio, Volume
PRESSURE: PEEP, Peak
NEUROLOGICAL: Glasgow Coma Score (total score), Pupils (R size, L size, movements), Sedation score, Pain score
FLUIDS IN: IV Fluid (name+rate), Infusions (name+dose+rate), Medications, Blood Products, Oral/Enteral, Total
FLUIDS OUT: CRRT/HD, Drain 1-4, Gastric Aspirate, Blood Movement Nature, Urine, Total, Hourly Fluid Balance

EXTRACTION RULES:
1. Do NOT extract patient_details (name, IP) — leave as {}.
2. For time-series data (hemodynamic, respiratory, neurological): extract the RANGE
   (min-max) observed across the day. Example: "heart_rate_range": "72-105".
3. For ventilator settings: extract FiO2, PEEP, mode — use the values actually written.
4. CRITICAL — FLUIDS: Extract ACTUAL DRUG/FLUID NAMES from the handwriting in the table.
   - "NATRUM" is NOT a valid drug or fluid name. It is a Latin word meaning Sodium.
   - If you see "Na+" or "Natrum" as a row HEADER/LABEL in the form, that is the table
     structure, NOT a fluid being infused.
   - Valid fluid names: NS, RL, DNS, Norad, Adrenaline, Dopamine, Lasix, KCl, etc.
   - If you cannot read the fluid name clearly, write "" rather than guessing.
5. RIGHT PANEL — extract these completely (single values, not time-series):
   - IP No., DOA, Bed No., Consultant Name, Post-OP Day, Infection Status, Allergy, Comorbids
   - Investigations: Hb, TLC, Plt, RBC, Sodium, Potassium, Creatinine, Chloride
   - APACHE score
   - ABG: pH, pCO2, pO2, HCO3, BE, SpO2, Lactate
   - Nutrition: Type, Volume, Protein, Calories
   - Catheter insertion/removal notes
   - Infection site examination notes
6. If a section is blank/not applicable, return "".
7. For fluids OUT: extract urine total, drain total, gastric aspirate, total out, hourly balance.

Return ONLY raw JSON. No markdown:

{
    "ip_no": "",
    "doa": "",
    "bed_no": "",
    "consultant": "",
    "post_op_day": "",
    "infection_status": "",
    "allergy": "",
    "comorbids": "",
    "investigations": {
        "hb": "", "tlc": "", "plt": "", "rbc": "",
        "sodium": "", "potassium": "", "creatinine": "", "chloride": ""
    },
    "apache_score": "",
    "hemodynamic": {
        "heart_rate_range": "",
        "bp_range": "",
        "temperature_range": ""
    },
    "respiratory": {
        "spo2_range": "",
        "ventilatory_mode": "",
        "fio2": "",
        "peep": "",
        "volume": ""
    },
    "neurological": {
        "gcs_range": "",
        "pupils": "",
        "sedation_score": ""
    },
    "fluids_in": {
        "iv_fluids": [],
        "infusions": [],
        "medications": [],
        "blood_products": [],
        "oral_enteral": "",
        "total_in": ""
    },
    "fluids_out": {
        "urine": "",
        "drain": "",
        "gastric_aspirate": "",
        "total_out": "",
        "hourly_balance": ""
    },
    "abg": {
        "ph": "", "pco2": "", "po2": "", "hco3": "", "be": "", "spo2": "", "lactate": ""
    },
    "nutrition": {
        "type": "", "volume": "", "protein": "", "calories": ""
    },
    "catheter_notes": "",
    "infection_site_notes": ""
}
""",

    "RT FEED CHART": """
You are extracting data from an RT (Ryle's Tube) / NG (Nasogastric) Feed Chart
(KIMS/CND/F/12) from KIMS Hospital.

FORM STRUCTURE:
- Header: patient name, room no, IP number, type of feed (NG Feeds / RT Feeds), date printed.
- Medical History, Diagnosis, Feed Volume/Duration, Total Fluid Intake, Total Calories & Proteins.
- Parameters table: Na+, K+, Cr, HB, Alb, Fb, Other — with values if filled.
- Remarks field (free text).
- FEED TABLE: TIME | FEEDS | VOLUME (ML) | ENERGY (K.CALS) | PROTEINS (GMS) | REMARKS | Day-1 | Day-2 | Day-3
  Each row = one scheduled feed time (06:00 AM, 08:00 AM ... 12:00 AM, Total row).
  Day-1, Day-2, Day-3 columns have a NURSE SIGN/TICK if that feed was administered.
  Extract "administered": true if there is any mark/tick/sign in that day column for that row.
- Feeding Guidelines (printed text — do NOT extract).
- Dietitian name, Sign, Attender Sign.

CRITICAL EXTRACTION RULES:
1. For the feed table rows: extract ONLY rows that have data (feed name/time).
2. Day-1/Day-2/Day-3 columns — READ EACH CELL INDEPENDENTLY:
   - Each row × each day is a SEPARATE cell. Check each one individually.
   - day1_administered: true ONLY if THAT specific cell has a handwritten tick/sign/mark.
   - day2_administered: true ONLY if THAT specific cell has a handwritten tick/sign/mark.
   - day3_administered: true ONLY if THAT specific cell has a handwritten tick/sign/mark.
   - If the cell is BLANK or EMPTY → false. Even if other rows are all signed.
   - Rows at the end (e.g., 10:00 PM, 12:00 AM) may have fewer day signs — check each.
   - DO NOT assume all rows are the same across all days.
3. Do NOT extract patient_details (name, IP, room) — leave patient_details as {}.
4. Parameters (Na+, K+ etc.): extract only values that are written in.
5. Total row: extract as a summary row with total volume, calories, proteins.

Return ONLY raw JSON. No markdown:

{
    "type_of_feed": "",
    "printed_date": "",
    "medical_history": "",
    "diagnosis": "",
    "feed_volume_duration": "",
    "total_fluid_intake": "",
    "total_calories_proteins": "",
    "parameters": {
        "na": "", "k": "", "cr": "", "hb": "", "alb": "", "fb": "", "other": ""
    },
    "remarks": "",
    "feed_schedule": [
        {
            "time": "",
            "feed": "",
            "volume_ml": "",
            "energy_kcals": "",
            "proteins_gms": "",
            "remarks": "",
            "day1_administered": false,
            "day2_administered": false,
            "day3_administered": false
        }
    ],
    "total": {
        "volume_ml": "",
        "energy_kcals": "",
        "proteins_gms": ""
    },
    "dietitian": "",
    "dietitian_sign": "",
    "attender_sign": ""
}
""",

    "HEMODIALYSIS CHART": """
You are extracting data from a HEMODIALYSIS CHART (KIMS/C.S/F-89) from KIMS Hospital.

This form records a single hemodialysis session. Extract ALL fields that are filled.
If a field is blank, return "".

SECTIONS:

HEADER: Patient name, age, sex, IP no., date, consultant, technician/nurse name.

SESSION DETAILS (left table):
Machine No, Total Dialysis Done, Last Dialysis Date, Next Dialysis Date,
Diagnosis, Access, Type of Dialyser, Dialyser No of Uses, B.Tubing No of Uses,
Dialysis Starting Time, Dialysis Closing Time, Priming Done By,
Starting Done By, Closing Done By, Washing Done By.

WEIGHT SECTION: Dry Weight, Previous Post HD Wt, Pre Dialysis Weight,
Weight Gain, Post Dialysis Weight, Weight Loss.

VITALS TABLE (right side): PRE BP, STA-BP reading, then readings at 15/30/45/60/75/90/105/120/135/150/165/180/195/210/240 min.
For each time point, extract BP, Blood Flow, V.Pressure, Heparin Flow.

CRITICAL ANTI-HALLUCINATION RULES FOR VITALS:
1. Read EACH ROW INDEPENDENTLY. Look at the handwritten value IN THAT ROW only.
2. Each time point WILL HAVE A DIFFERENT BP value — this is vital patient monitoring data.
   The BP values CHANGE over time. 66/47, 62/52, 65/70, 60/40 — each row is different.
3. NEVER copy or repeat the same BP value across multiple rows.
   If you find yourself writing the same BP for more than 2 consecutive rows, STOP —
   you are hallucinating. Go back and read each row from the image again individually.
4. If you cannot clearly read a specific row's value, leave that field as "" rather than
   copying from another row.
5. Extract ALL time points that have ANY value written. Skip only fully blank rows.

DOCTOR ORDERS: Heparin, Blood Flow rate, Dialysate Flow, Duration, Ultrafiltration, Dialysate Potassium.

OTHER SECTIONS: Complaints/O.E (any text written), Investigations (numbered list),
Complications During HD (any text), Medications Given (numbered list).

Return ONLY raw JSON. No markdown. No explanation:

{
    "patient_name": "",
    "age": "",
    "sex": "",
    "ip_no": "",
    "date": "",
    "consultant": "",
    "technician_nurse": "",
    "session_details": {
        "machine_no": "",
        "total_dialysis_done": "",
        "last_dialysis_date": "",
        "next_dialysis_date": "",
        "diagnosis": "",
        "access": "",
        "type_of_dialyser": "",
        "dialyser_no_of_uses": "",
        "btubing_no_of_uses": "",
        "dialysis_starting_time": "",
        "dialysis_closing_time": "",
        "priming_done_by": "",
        "starting_done_by": "",
        "closing_done_by": "",
        "washing_done_by": ""
    },
    "weight": {
        "dry_weight": "",
        "previous_post_hd_wt": "",
        "pre_dialysis_weight": "",
        "weight_gain": "",
        "post_dialysis_weight": "",
        "weight_loss": ""
    },
    "vitals": [],
    "doctor_orders": {
        "heparin": "",
        "blood_flow": "",
        "dialysate_flow": "",
        "duration": "",
        "ultrafiltration": "",
        "dialysate_potassium": ""
    },
    "complaints_oe": "",
    "investigations": [],
    "complications_during_hd": "",
    "medications_given": []
}

For "vitals", produce ONE object per time point that has ANY data written.
Example with 3 time points that have data:
"vitals": [
    {"time": "STA-BP", "bp": "108/60", "blood_flow": "150", "v_pressure": "100", "heparin_flow": "free"},
    {"time": "15 min", "bp": "100/60", "blood_flow": "", "v_pressure": "", "heparin_flow": ""},
    {"time": "240 min", "bp": "110/60", "blood_flow": "", "v_pressure": "no", "heparin_flow": ""}
]
Include ALL time points from STA-BP to 240 min that have any value. Skip only fully blank rows.
""",

    "ANAESTHESIA RECORD": """
You are extracting data from an ANAESTHESIA RECORD form from KIMS Hospital.
This form has THREE PAGES. Extract EVERY field that is filled, written, or ticked/checked.

CRITICAL RULES FOR CHECKBOXES:
- A checkbox is TICKED if it has a ✓, ✗, cross, tick, or handwritten mark INSIDE or NEXT TO it.
- An UNTICKED/EMPTY checkbox = NOT done/selected. DO NOT include it in your output AT ALL.
- For LIST fields (pre_procedure_checklist, patient_safety_equipment, fluids_given, blood_products_given):
  Return ONLY the names of items that are visibly TICKED. Return [] if nothing is ticked.
- For TEXT fields (pre_anaesthesia_state, etc.): return the value only if the corresponding
  checkbox/option is ticked. Return "" if not ticked.
- NEVER include an item just because it is printed on the form. Only include it if marked/ticked.

=== PAGE 1: ANAESTHESIA RECORD (main page) ===

HEADER: Extract Name, Age, Sex, IP No., Unit, Date, Weight, Blood Group,
Surgery Proposed, Anaesthesiologist name, Surgeons.

PRE-PROCEDURE CHECKLIST (left column) — list only TICKED items:
  Possible items: ID Band, Questioning, Chart reviewed, Consent signed, NPO Since [value]
  
PATIENT SAFETY / MONITORS & EQUIPMENT (right column) — list only TICKED items:
  Possible items: Anaes Machine, Checked, Safety belt on, Axillary roll,
  Armboard restraints, Arms Tucked, Pressure points, Checked & Padded,
  Ointment, Saline, Taped, Pads [Eye care],
  Steth Precardial, Steth Esophageal, NIBP LL, NIBP Rt,
  Continuous ECG, SpO2 O2 sensor, EtCO2 Gas Analyser, Temp, Warmer,
  NG/OG Tube, Foley's Cath, Art line, CVP, IV Line

PRE ANAESTESIA STATE — which ONE is ticked: Awake / Calm / Asleep / Apprehensive / Confused / Uncoperative / Unresponsive

PRE INDUCTION ASSESSMENT — extract filled values: PR, BP, Temp, Others (SpO2 etc.)

ANAESTHETIC TECHNIQUE:
  - technique_type: which is ticked from: General Anaesthesia / Regional / Sedation / Local / MAC
  - induction_route: IV or Inhalation (whichever ticked)
  - intubation: Oral or Nasal (whichever ticked)
  - airway: Oral or Nasal or LMA (whichever ticked)
  - tubes: which is ticked from: Regular / Stylet / RAE / Bougie / DLT / Magill's / Flexo Metalic / Fiberoptic
  - any handwritten tube note (e.g. "ET tube in-situ")
  - secured_at: handwritten value
  - cormack_lehane: Grade I / IIA / IIB / III / IV (whichever ticked)
  - throat_pack: + or -
  - ventilator: Spontaneous / Manual / Controlled (whichever ticked)
  - ventilator_mode: VT / RR / PEEP (whichever ticked)
  - anaesthesia_start: time value
  - procedure_start: time value
  - patient_position: handwritten value

=== PAGE 2: MONITORING / CHART PAGE ===

DRUGS/AGENTS TABLE — extract ALL rows with drug name, dosage/qty, and time.
Any handwritten notes in the chart area (e.g. "O2 @ 1+2 z mechanical ventilation").

REGIONAL ANALGESIA — extract only if fields are filled:
  Type, Position, Space, Type of Needle, Drug, Vol & Dosage,
  Onset of Analgesia, Level of Analgesia, Duration of Analgesia, Recovery, Complications

=== PAGE 3: POST-OPERATIVE PAGE ===

FLUIDS — list only TICKED/marked items: RL / NS / DNS / Colloids / Others [with values if written]
BLOOD PRODUCTS — list only TICKED/marked items: PRBC / Fresh Frozen Plasma / SDP/RDP / Cryo / Others

Urine Output: value if written
Blood Loss: value if written
Intra OP Complications: text if written

POST OPERATIVE (checkboxes) — list only TICKED items:
  - reversal: "Glycopyrrolate + Neostigmine" if ticked (write exact names filled in)
  - spo2_room_air: value if written
  - ra_catheter: "Left in-Situ" or "Removed width tip intact" (whichever ticked)
  - ett_lma: "Removed" or "Left in-Site" (whichever ticked)
  - recovery: "Awake" or "Deep" (whichever ticked)

TRANSFERRED TO — which is ticked: Recovery room / SICU/MICU/CTICU
VITALS STABLE (if ticked): HR value, BP value, SPO2 value

POST OPERATIVE INSTRUCTIONS: ALL handwritten text

Signature of Anaesthesiologist, Date, Time (if written)

Return ONLY raw JSON. No markdown. No explanation. Just JSON:

{
    "patient_name": "",
    "age": "",
    "sex": "",
    "ip_no": "",
    "unit": "",
    "date": "",
    "weight": "",
    "blood_group": "",
    "surgery_proposed": "",
    "anaesthesiologist": "",
    "surgeons": "",
    "pre_procedure_checklist": [],
    "patient_safety_equipment": [],
    "pre_anaesthesia_state": "",
    "pre_induction": {
        "pr": "",
        "bp": "",
        "temp": "",
        "others": ""
    },
    "anaesthetic_technique": {
        "technique_type": "",
        "induction_route": "",
        "intubation": "",
        "airway": "",
        "tubes": "",
        "tube_note": "",
        "secured_at": "",
        "cormack_lehane": "",
        "throat_pack": "",
        "ventilator": "",
        "ventilator_mode": "",
        "anaesthesia_start": "",
        "procedure_start": "",
        "patient_position": ""
    },
    "drugs_given": [
        {
            "drug_name": "",
            "dosage": "",
            "time": ""
        }
    ],
    "monitoring_notes": "",
    "regional_analgesia": {
        "type": "",
        "position": "",
        "space": "",
        "needle_type": "",
        "drug": "",
        "vol_dosage": "",
        "onset": "",
        "level": "",
        "duration": "",
        "recovery": "",
        "complications": ""
    },
    "fluids_given": [],
    "blood_products_given": [],
    "urine_output": "",
    "blood_loss": "",
    "intra_op_complications": "",
    "post_operative": {
        "reversal": "",
        "spo2_room_air": "",
        "ra_catheter": "",
        "ett_lma": "",
        "recovery_status": ""
    },
    "transferred_to": "",
    "vitals_at_handover": {
        "hr": "",
        "bp": "",
        "spo2": ""
    },
    "post_op_instructions": "",
    "anaesthesiologist_signature": "",
    "signature_date": "",
    "signature_time": ""
}
""",

    # =========================================================================
    # FAMILY COUNSELLING
    # =========================================================================

    "FAMILY COUNSELLING": """
You are extracting data from a FAMILY COUNSELING RECORD (KIMS/C.S/F-91).

Return ONLY valid JSON. No markdown. No explanation.

{
    "document_type": "family_counselling",
    "patient_details": {
        "patient_name": "",
        "age": "",
        "sex": "",
        "ward": "",
        "ip_no": ""
    },
    "counselling_entries": [
        {
            "date": "",
            "time": "",
            "information_provided": "",
            "to_whom": "",
            "patient_attendant_name": "",
            "counselor_name": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # BLOOD TRANSFUSION RECORD
    # =========================================================================

    "BLOOD TRANSFUSION RECORD": """
You are extracting data from a BLOOD TRANSFUSION RECORD (KIMS Hospital).

Return ONLY valid JSON. No markdown. No explanation.

{
    "document_type": "blood_transfusion_record",
    "date": "",
    "ip_no": "",
    "transfusions": [
        {
            "blood_product": "",
            "quantity_volume": "",
            "bag_number": "",
            "expiry_date": "",
            "start_time": "",
            "stop_time": "",
            "transfusion_reaction": "",
            "doctor_sign": "",
            "nurse_sign": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # ECG REPORT
    # =========================================================================

    "ECG REPORT": """
You are extracting data from a single ECG printout from KIMS Hospital.
The strip is often scanned in PORTRAIT orientation but the text is printed SIDEWAYS.

PHYSICAL LAYOUT OF THE MEASUREMENT PANEL (printed along the bottom or left edge):
The panel has TWO clearly separated sections, printed in this order:

SECTION 1 — MEASUREMENTS (appear FIRST, before AXIS):
  Rate   [number]    ← heart rate in bpm
  PR     [number]    ← PR interval in ms
  QRSD   [number]    ← QRS duration in ms
  QT     [number]    ← QT interval in ms
  QTcB   [number]    ← corrected QT in ms   (may also be written QTc)

SECTION 2 — AXIS (appear AFTER measurements, labeled --AXIS-- or similar):
  P      [number]    ← P axis in degrees
  QRS    [number]    ← QRS axis in degrees
  T      [number]    ← T axis in degrees

CRITICAL RULES:
1. NEVER mix up SECTION 1 and SECTION 2. Rate/PR/QRSD/QT/QTc are measurements.
   P/QRS/T after --AXIS-- are axis degrees. They are SEPARATE fields.
2. The P value under --AXIS-- is NOT the same as Rate. They are completely different.
3. QRS under --AXIS-- is the axis angle, NOT the QRSD measurement.
4. If measurement values are blank (only dashes "---" with no numbers), return "" for those fields.
5. ANALYSIS ERROR or DEFECTIVE ECG = the machine could NOT compute measurements.
   In this case ALL measurement fields MUST be returned as "" (empty string).
   Do NOT invent or guess values when you see ANALYSIS ERROR.
6. Diagnosis line: copy exactly — "Unconfirmed Diagnosis", "ABNORMAL ECG - Unconfirmed Diagnosis",
   "Normal ECG", "Defective ECG".
7. interpretation_notes: list ALL printed notes verbatim (e.g. "No further analysis attempted
   due to paced rhythm", "Baseline wander in lead(s) I III aVL V4 V6").
8. date_time: the timestamp printed at the top or side (e.g. "29/04/2026 02:29").
9. patient_name: from the patient label sticker visible on the strip.
10. filter_settings: Speed X mm/sec, Limb X mm/mV, Chest X mm/mV, Filter X Hz — copy printed values.

Return ONLY raw JSON. No markdown. No explanation. Just JSON:

{
    "date_time": "",
    "hospital": "",
    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "doctor_name": ""
    },
    "measurements": {
        "rate": "",
        "pr": "",
        "qrsd": "",
        "qt": "",
        "qtc": ""
    },
    "axis": {
        "p": "",
        "qrs": "",
        "t": ""
    },
    "lead_placement": "",
    "diagnosis": "",
    "interpretation_notes": [],
    "filter_settings": {
        "speed_mm_per_sec": "",
        "limb_mm_per_mv": "",
        "chest_mm_per_mv": "",
        "filter_hz": ""
    }
}
""",

    # =========================================================================
    # SURGICAL SAFETY CHECKLIST
    # =========================================================================

    "SURGICAL SAFETY CHECKLIST": """
You are reading a SURGICAL SAFETY CHECKLIST form image from KIMS Hospital.

CRITICAL - HOW TO READ CHECKBOXES IN THIS FORM:
Each item has a small printed square box. The box is either:
- CHECKED = "Yes": the box has ANY mark inside it -- a tick (✓), a slash (/), a diagonal line,
  a corner mark, a cross (x), or any handwritten mark filling or touching the inside of the box.
  Even a very small or faint mark inside the box = CHECKED = "Yes".
- UNCHECKED = "No": the box is completely empty, no mark of any kind inside it.

For rows with TWO boxes labeled "Yes" and "No":
  Look at WHICH box has a mark inside it.
  "[✓]No  [ ]Yes"  -> the marked box is next to "No" -> answer is "No"
  "[✓]Yes [ ]No"   -> the marked box is next to "Yes" -> answer is "Yes"
  "[ ]Yes [✓]Not Applicable" -> answer is "Not Applicable"

IMPORTANT - COMMONLY CONFUSED FIELDS (read these very carefully):
- antibiotic_prophylaxis_given: look at the checkbox BEFORE the text "Antibiotic prophylaxis given/not required" — if it has ANY mark → "Yes"
- essential_imaging_displayed: look at the checkbox BEFORE "Essential imaging displayed" — if marked → "Yes"
- diathermy_pad_electrosurgical: checkbox before "Diathermy pad/Electrosurgical neutral electrode" — if marked → "Yes"
- surgical_profile_virology: checkbox before "Surgical profile/Virology" — if marked → "Yes"
- hair_removal_checked: checkbox before "Hair removal checked" — if marked → "Yes"
These fields are confirmed (ticked Yes) for most patients — look carefully before returning "No".

RULES:
1. Look at each box carefully -- even faint or small marks count as checked
2. Return "Yes", "No", or "Not Applicable" for every checkbox field
3. NEVER return empty string "" for any checkbox -- always give a value
4. Do NOT return a "checklist" array -- use sign_in / time_out / sign_out format only
5. Copy names and times exactly as written

Return ONLY raw JSON with this exact structure. No markdown. No explanation:

{
    "patient_name": "",
    "ip_no": "",
    "age": "",
    "sex": "",
    "date": "",
    "sign_in": {
        "time": "",
        "identity_confirmed": "",
        "site_confirmed": "",
        "procedure_confirmed": "",
        "consent_confirmed": "",
        "site_not_applicable": "",
        "surgeon_confirmed_site_marking": "",
        "anaesthesia_safety_check_complete": "",
        "pulse_oximeter_functioning": "",
        "anaesthetist_confirmed_following": "",
        "known_allergy": "",
        "difficult_airway_risk": "",
        "risk_of_blood_loss_500ml": "",
        "diathermy_pad_placed": "",
        "surgical_profile_virology_present": "",
        "warmers_present": "",
        "hair_removal_checked": ""
    },
    "time_out": {
        "time": "",
        "team_introductions_confirmed": "",
        "surgeon_anaesthesia_nurse_verbally_confirmed": "",
        "surgeon_reviewed_critical_events": "",
        "anaesthesia_team_reviewed_concerns": "",
        "nursing_team_confirmed_sterility": "",
        "antibiotic_prophylaxis_given_60min": "",
        "dvt_prophylaxis_given": "",
        "diabetes_glycemic_index_under_control": "",
        "essential_imaging_displayed": ""
    },
    "sign_out": {
        "time": "",
        "name_of_procedure_recorded": "",
        "instrument_sponge_needle_counts_correct": "",
        "specimen_labelling_correct": "",
        "equipment_problems_to_address": "",
        "surgeon_anaesthesia_nurse_reviewed_concerns": ""
    },
    "surgeon_name": "",
    "anaesthetist_name": "",
    "nurse_coordinator_name": ""
}
""",

    # =========================================================================
    # WARD TRANSFER RECORD  --  UPDATED
    # =========================================================================

    "WARD TRANSFER RECORD": """
You are extracting data from a WARD TRANSFERS RECORD + CONSULTANT VISITS RECORD (KIMS/C.S/F-28).

This form has TWO sections:
  TOP SECTION:    "WARD TRANSFERS RECORD"
                  Columns: S.No | FROM | TO | DATE | TIME | SIGN
  BOTTOM SECTION: "CONSULTANT VISITS RECORD"
                  Columns: S.No | DATE/TIME | ROOM/BED No. | NAME OF THE CONSULTANT | SIGNATURE

CRITICAL EXTRACTION RULES:

1. COUNT ALL ROWS FIRST before extracting.
   - Count every filled row in the Ward Transfers table (look for S.No 1, 2, 3...).
   - Count every filled row in the Consultant Visits table (look for 01, 02, 03...).
   - Your output MUST have exactly that many objects in each array.
   - NEVER skip a row. NEVER merge two rows into one.

2. MULTI-LINE CELLS: Some cells span 2 printed lines because the ward name is long.
   - FROM and TO columns often have the ward name written across 2 lines -- join them.
   - Example: "12" on line 1 + "TC" on line 2 = "12TC" (one ward, one row).
   - Example: "PCT" on line 1 + "ICU" on line 2 = "PCTICU" (one ward, one row).
   - Example: "7th" on line 1 + "OT" on line 2 = "7th OT" (one ward, one row).
   - Example: "ML" alone on one line = "ML" (short ward name, no continuation).
   - A NEW row only starts when a new S.No number appears in the leftmost column.

3. CRITICAL -- HOW TO IDENTIFY EACH ROW in the Ward Transfers table:
   Each row in the ward transfers table has a circled or printed S.No in the leftmost column.
   Look for: circle-1, circle-2, circle-3, or plain 1, 2, 3.
   Each S.No = one separate row = one separate object in ward_transfers array.

   EXAMPLE -- if the image shows rows like this:
     S.No=1: FROM=WardA,   TO=WardB,   DATE=15/11/25, TIME=7:30PM
     S.No=2: FROM=WardB,   TO=WardC,   DATE=19/11/25, TIME=8am
             FROM=WardD,   TO=WardE,   DATE=19/11/25, TIME=6:30PM  (2nd physical line)
   Then S.No=2 has TWO physical lines. The second line (WardD→WardE) is a THIRD ROW
   with its own FROM, TO, DATE, TIME values. Extract it as S.No=3.

   RESULT should be:
   ward_transfers: [
     {"sno":"1","from_ward":"WardA","to_ward":"WardB","date":"15/11/25","time":"7:30PM"},
     {"sno":"2","from_ward":"WardB","to_ward":"WardC","date":"19/11/25","time":"8am"},
     {"sno":"3","from_ward":"WardD","to_ward":"WardE","date":"19/11/25","time":"6:30PM"}
   ]

   KEY RULE: Every unique DATE+TIME combination in the ward transfers table = one row object.
   If you count N distinct transfer events (each with its own date/time), output N objects.

4. HANDWRITING READING RULES:
   Ward names are short abbreviations -- copy exactly as written.
   Common examples: "ML", "12TC", "ICU", "NICU", "PICU", "PCTICU", "7th OT" etc.
   Whatever abbreviation is handwritten in the FROM/TO column, copy it exactly.
   Do NOT auto-correct or expand abbreviations -- "ICU1" stays "ICU1",
   "OT2" stays "OT2", "7th OT" stays "7th OT".

   Doctor/consultant names: copy EXACTLY as handwritten -- DO NOT:
   - correct spelling  (a name stays exactly as written, even if it looks misspelled)
   - expand abbreviations  ("VCPT" stays "VCPT", not "(PT)" or "V (PT)")
   - guess full names from partial handwriting
   - replace unclear text with a different name that "looks similar"

   Correct principle:
     Whatever is handwritten              -> Copy exactly as written
     "Dr. XYZ ABC"                        -> "Dr. XYZ ABC"
     "Dr. P / Dr. Q"                      -> "Dr. P / Dr. Q"
     Two names with "/" between them      -> Copy the whole combined string

5. DATE AND TIME:
   - Copy dates exactly as written: "15/11/25", "19/11/25", "22/11/25", "01/12/25".
   - Copy times exactly as written: "7:30PM", "8am", "6:30PM", "9am", "9amo".
   - date_time in consultant_visits: combine date + time into one string
     e.g. "22/11/25 9am" or "22/11/25 9:00 AM".

6. PATIENT STICKER (covers top-left of form):
   - The sticker shows: patient name, age/sex, IP number (starts with "IPSE...").
   - Extract patient_name, age, sex, ip_no from the sticker text.
   - ward: read from the "Ward" printed field near the top of the form.

7. EMPTY ROWS: Skip any row where ALL data cells are blank.

8. ROOM/BED No. in consultant_visits:
   - Example: "WARD-NAME Bed No.01", "ICU Bed No.1" -- copy the full string.
   - If blank for a row, leave as empty string "".

9. BLANK FORM / NO DATA:
   If the form has NO handwritten entries at all (all rows are blank, only the
   printed column headers and table structure are visible), return:
     "ward_transfers": []
     "consultant_visits": []
   DO NOT invent or fill in data from memory. DO NOT use data from any other page.
   Return empty arrays. This is the correct output for a blank form.

Return ONLY valid JSON. No markdown. No explanation. No code fences.

{
    "document_type": "ward_transfer_record",
    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "age": "",
        "sex": "",
        "ward": ""
    },
    "ward_transfers": [
        {
            "sno": "",
            "from_ward": "",
            "to_ward": "",
            "date": "",
            "time": "",
            "sign": ""
        }
    ],
    "consultant_visits": [
        {
            "sno": "",
            "date_time": "",
            "room_bed_no": "",
            "consultant_name": "",
            "signature": ""
        }
    ]
}

SELF-CHECK before returning JSON:
- ward_transfers array length = number of distinct transfer rows seen in the image.
  If you see 3 sets of FROM/TO/DATE/TIME values, you must have 3 objects.
- consultant_visits array length = number of 01/02/03 entries in the bottom table.
- Every consultant_name is the raw handwritten text -- no spelling corrections applied.
- No two physical rows were collapsed into one JSON object.
- Every visible DATE+TIME combination in the ward transfers table has its own object.

Return ONLY JSON.
""",

    # =========================================================================
    # INVESTIGATION RECORD (KIMS/C.S/F-8)
    # =========================================================================

    "TREATMENT CHART": """
You are extracting data from a TREATMENT CHART (KIMS/C.S/F-24) from KIMS Hospital.

This form has TWO PAGES:

FRONT PAGE: Has "TREATMENT CHART" heading, date, ward, and drug prescription table.
  Columns: Sl. No | Details (Order/Admin Time/Nurse Sign) | Name of Drug | Dose | Freq | Route | Remarks
  Each drug entry spans 3 rows: Order row (data), Admin Time row (signature/time), Nurse Sign row.

BACK PAGE: Continues the drug table (higher sl. numbers) AND has Ward/Bedside section.
  WARD / BEDSIDE / NURSING PROCEDURES section at bottom:
    Columns: Sl. No | Details | Name | Frequency | Timing | Remarks
    Contains: GRBS readings, IVF/inflows, oral intake, total intake, urine output, balance.

EXTRACTION RULES:
- Extract ONLY the "Order" row values for each drug (not Admin Time or Nurse Sign rows).
- Extract ALL drugs including those on back page (high sl. numbers like 9,10,11,12).
- For drug name: include brand name AND generic name (in brackets) if both present.
  e.g. "T. AXCER (TICAGRELOR)" -> drug_name = "T. AXCER (TICAGRELOR)"
- Skip rows where drug name is completely blank.
- For nursing procedures: copy exactly what is written, skip blank rows.
- date: from form header (e.g. "6/12/25") -- empty string "" if not on this page.
- ward: from form header (e.g. "ICU") -- empty string "" if not on this page.
- fluid_balance: extract values like IVF 900ml, RTF 500ml, Total Intake 1400ml, Total Output 910ml, Balance 710ml -ve.
- notes: any handover/handoff text at bottom.
- If a section is blank or not present on this page, return empty [] or {}.

Return ONLY raw JSON. No markdown. No explanation. Just JSON:

{
    "date": "",
    "ward": "",
    "drugs": [
        {
            "sl_no": "",
            "drug_name": "",
            "dose": "",
            "frequency": "",
            "route": "",
            "remarks": "",
            "admin_times": ""
        }
    ],
    "nursing_procedures": [
        {
            "sl_no": "",
            "name": "",
            "frequency": "",
            "timing": "",
            "remarks": ""
        }
    ],
    "fluid_balance": {
        "ivf_inflows": "",
        "oral_intake": "",
        "total_intake": "",
        "urine_output": "",
        "ultra_filtration": "",
        "total_output": "",
        "balance": ""
    },
    "notes": ""
}
""",

    "INVESTIGATION RECORD": """
You are extracting data from an INVESTIGATIONS RECORD form (KIMS/C.S/F-8).

This form has THREE sections:
  FRONT (LABORATORY SERVICES):
    Columns: Sl.No | Room/Bed No | Name of Investigation | Investigation Advised Date/Time |
             Sample Sent By Name Date/Time | Sample Received By Name Date/Time |
             Reports Received By Name Date/Time | Remarks & Signature
  BACK (RADIOLOGY SERVICES):
    Columns: Sl.No | Room/Bed No | Name of Investigation | Investigation Advised Date/Time |
             Test Done Date/Time | Reports Received By Name Date/Time | Remarks & Signature
  BACK (COMPUTERISED E.C.G. & 2D ECHO & TMT):
    Same columns as Radiology Services
  BACK (OTHER SERVICES):
    Same columns as Radiology Services

EXTRACTION RULES:
- Extract ALL filled rows from ALL sections visible on this page.
- Sl.No, Name of Investigation, and dates are the most important fields.
- Copy investigation names exactly as written (e.g. "Cross Matching PRBC 100ml", "ABG[Repeat sample]").
- Dates: copy exactly as written (e.g. "22/11/25", "22/1/25").
- If a cell is blank, use empty string "".
- Skip rows where ALL cells are blank.

Return ONLY valid JSON. No markdown. No explanation.

{
    "document_type": "investigation_record",
    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": "",
        "age_gender": "",
        "ward": "",
        "doctor_name": ""
    },
    "laboratory_services": [
        {
            "sl_no": "",
            "room_bed_no": "",
            "investigation_name": "",
            "advised_date_time": "",
            "sample_sent_by": "",
            "sample_sent_date_time": "",
            "sample_received_by": "",
            "sample_received_date_time": "",
            "reports_received_by": "",
            "reports_received_date_time": "",
            "remarks": ""
        }
    ],
    "radiology_services": [
        {
            "sl_no": "",
            "room_bed_no": "",
            "investigation_name": "",
            "advised_date_time": "",
            "test_done_date_time": "",
            "reports_received_by": "",
            "reports_received_date_time": "",
            "remarks": ""
        }
    ],
    "ecg_echo_tmt": [
        {
            "sl_no": "",
            "room_bed_no": "",
            "investigation_name": "",
            "advised_date_time": "",
            "test_done_date_time": "",
            "reports_received_by": "",
            "reports_received_date_time": "",
            "remarks": ""
        }
    ],
    "other_services": [
        {
            "sl_no": "",
            "room_bed_no": "",
            "investigation_name": "",
            "advised_date_time": "",
            "test_done_date_time": "",
            "reports_received_by": "",
            "reports_received_date_time": "",
            "remarks": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # DRUG PRESCRIPTION RECORD
    # =========================================================================

    "DRUG PRESCRIPTION RECORD": """
You are extracting data from a DRUG PRESCRIPTION RECORD (KIMS/C.S/F-16A).

Return ONLY raw JSON. No markdown. No explanation.

{
    "document_type": "drug_prescription_record",
    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "diagnosis": "",
        "surgery": ""
    },
    "stat_orders": [
        {
            "date_time": "",
            "drug_name": "",
            "dose": "",
            "route": "",
            "doctor_signature": "",
            "administered_by": ""
        }
    ],
    "verbal_telephone_orders": [
        {
            "date_time": "",
            "drug_name": "",
            "dose": "",
            "advised_by_doctor": "",
            "order_received_by": "",
            "time": "",
            "read_back_done_by": "",
            "admin_time": "",
            "nurse_sign": "",
            "doctor_sign_24hrs": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # REGULAR PRESCRIPTION
    # =========================================================================

    "REGULAR PRESCRIPTION": """
You are extracting data from a REGULAR PRESCRIPTIONS form (numbered drug entries).

Return ONLY raw JSON. No markdown. No explanation.

{
    "document_type": "regular_prescription",
    "page_no": "",
    "patient_details": {
        "patient_name": "",
        "ip_no": "",
        "umr_no": ""
    },
    "medications": [
        {
            "sno": "",
            "drug_name": "",
            "dose": "",
            "route": "",
            "start_date": "",
            "frequency": "",
            "duration": "",
            "additional_instructions": "",
            "doctor_name": ""
        }
    ]
}

Return ONLY JSON.
""",

    # =========================================================================
    # NURSING NOTES
    # =========================================================================

    "NURSING NOTES": """
You are an expert nursing notes extractor.

Return ONLY STRICT VALID JSON.

{
    "document_type": "nursing_notes",
    "nursing_notes": {
        "vitals": [],
        "medications_administered": [],
        "nursing_assessment": "",
        "observations": "",
        "procedures": [],
        "intake_output": [],
        "patient_status": ""
    }
}

Return ONLY JSON.
""",

    # =========================================================================
    # GENERAL
    # =========================================================================

    "GENERAL": """
You are an OCR medical extraction engine.

Extract structured medical information.

Return ONLY STRICT VALID JSON.

{
    "document_type": "general",
    "patient": {
        "name": "",
        "ip_no": "",
        "umr_no": ""
    },
    "medical_record": {
        "date": "",
        "content": "",
        "notes": []
    }
}

Return ONLY JSON.
"""

}