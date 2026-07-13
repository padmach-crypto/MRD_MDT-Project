import re
from collections import Counter


# =============================================================================
# IN-PATIENT ASSESSMENT KEYWORDS
# =============================================================================

IN_PATIENT_KEYWORDS = [
    "IN-PATIENT ASSESSMENT RECORD",
    "IN PATIENT ASSESSMENT RECORD",
    "INPATIENT ASSESSMENT RECORD",
    "OLD MEDICATION RECONCILIATION",
    "GENERAL / PHYSICAL EXAMINATION",
    "PERSONAL HISTORY",
    "FAMILY HISTORY",
    "PAIN ASSESSMENT TOOL",
    "SYSTEMATIC EXAMINATION",
    "PLAN OF CARE",
    "EXPECTED OUTCOME",
    "NUTRITIONAL ASSESSMENT",
    "WONG-BAKER",
    "MARITAL STATUS",
    "RISK FOR FALL",
]


# =============================================================================
# PRESCRIPTION HARD SIGNALS
# =============================================================================

PRESCRIPTION_HARD_SIGNALS = [
    "NARCOTIC",
    "CONTROL DRUG",
    "PRESCRIPTION FORM",
    "FORM NO. 3E",
    "PRESCRIPTION NO",
    "PRESCRIBED DOSAGE",
    "ISSUED DOSE",
    "AUTHORISED MEDICAL PRACTITIONER",
    "LIST OF NARCOTIC",
    "VERFEN",
    "VERMOR",
    "FENSPAR",
    "FENTOUCH",
    "FIRST TIME PRESCRIPTION",
]


# =============================================================================
# DOCUMENT HARD SIGNALS
# =============================================================================
# ORDERING MATTERS:
# 1. WARD TRANSFER RECORD must come BEFORE INVESTIGATION RECORD because
#    handwritten cell values like "CROSS MATCHING" in a WTR form could
#    accidentally match IR signals if IR came first.
# 2. LAB REPORT comes AFTER DEATH SUMMARY so ABG continuation pages inside
#    a death summary packet are correctly broken out as LAB REPORTs.
# 3. More specific types must come before general ones.
# =============================================================================

HARD_SIGNALS = {
    # ── DEATH SUMMARY ─────────────────────────────────────────────────────────
    "DEATH SUMMARY": [
        "DEATH SUMMARY",
        "CAUSE OF DEATH",
        "DATE OF DEATH",
        "TIME OF DEATH",
        "DEATH DECLARED",
        "WAS DECLARED DEAD",
        "DECLARED DEAD",
        "IMMEDIATE CAUSE OF DEATH",
        "ANTECEDENT CAUSE OF DEATH",
        "UNDERLYING CAUSE OF DEATH",
        "COURSE IN THE HOSPITAL",
        "PATIENT-DISCHARGE-SUMMARY",
        "DISCHARGE-SUMMARY",
        "DEPARTMENT OF INTERNAL MEDICINE",
        "DEPARTMENT OF GENERAL MEDICINE",
        "DEPARTMENT OF PAEDIATRIC CARDIOTHORACIC SURGERY",
        "DEPARTMENT OF CARDIOTHORACIC SURGERY",
        "DEPARTMENT OF NEUROSURGERY",
        "DEPARTMENT OF NEUROLOGY",
        "DEPARTMENT OF ONCOLOGY",
        "DEPARTMENT OF MEDICAL ONCOLOGY",
        "DEPARTMENT OF NEPHROLOGY",
        "DEPARTMENT OF CARDIOLOGY",
        "DEPARTMENT OF PAEDIATRICS",
        "DEPARTMENT OF PAEDIATRIC NEUROLOGY",
        "DEPARTMENT OF PULMONOLOGY",
        "DEPARTMENT OF GASTROENTEROLOGY",
        "DEPARTMENT OF ORTHOPAEDICS",
        "DEPARTMENT OF UROLOGY",
        "DEPARTMENT OF OBSTETRICS",
        "DEPARTMENT OF GYNAECOLOGY",
        "DEPARTMENT OF NEONATOLOGY",
        "DEPARTMENT OF HAEMATOLOGY",
        "DEPARTMENT OF ENDOCRINOLOGY",
        "DEPARTMENT OF RHEUMATOLOGY",
        "DEPARTMENT OF INFECTIOUS DISEASES",
        "DEPARTMENT OF CRITICAL CARE",
        "DEATHSUMMARY",
        "CAUSEOFDEATH",
        "CAUSEOFDEETH",
        "DATEOFDEATH",
        "DATEOFDEETH",
        "DEATHDATE",
        "DEATHDATETIME",
        "DEATHDECLARED",
        "DECLAREDDEAD",
        "DECLAREDDEAED",
        "COURSEINTHEHOSPITAL",
        "DEPARTMENTOFINTERNALMEDICINE",
        "DEPARTMENTOFGENERALMEDICINE",
        "DEPARTMENTOFCARDIOLOGY",
        "DEPARTMENTOFNEPHROLOGY",
        "DEPARTMENTOFONCOLOGY",
        "DEPARTMENTOFPAEDIATRICS",
        "DEPARTMENTOFNEUROSURGERY",
        "DEPARTMENTOFPAEDIATRICCARDIOTHORACICSURGERY",
        "DEPARTMENTOFCARDIOTHORACICSURGERY",
        "INTERNALMEDICINEGENERAL",
        "INTERNALMEDICINE/GENERALMEDICINE",
        "OFINTERNALMEDICINE",
        "OFGENERALMEDICINE",
        "INTERNALMEOICINE",
        "MEOICINEIGENERAL",
        "OFINTERNALMEOICINE",
        "DERARTMENTOFINTERNALMEOICINE",
        "INTERNALMEOICINEIGENERALMEDICINE",
        "REDO STERNOTOMY",
        "RE-EXPLORATION WAS DONE",
        "DEBANDING WAS DONE",
        "INTRACARDIAC REPAIR",
        "INTUBATED AND VENTILATED",
        "INOTROPIC SUPPORT",
        "INOTROPES SUPPORT",
        "MULTI ORGAN DYSFUNCTION",
        "MULTIORGAN DYSFUNCTION",
        "DECLARED DEAD AT",
        "DNI/DNR",
        "DNR/DNI",
        "SEPTIC SHOCK",
        "ACUTE RESPIRATORY DISTRESS SYNDROME",
        "VENTILATOR ASSOCIATED PNEUMONIA",
    ],
    # ── LAB REPORT (checked AFTER DEATH SUMMARY) ─────────────────────────────
    "LAB REPORT": [
        "ARTERIAL BLOOD GASES (ABG)",
        "ARTERIAL BLOOD GASES(ABG)",
        "ARTERIAL BLOOD GAS",
        "ABG)",
        "COMPLETE BLOOD COUNT",
        "CBC REPORT",
        "BLOOD CULTURE REPORT",
        "URINE CULTURE REPORT",
        "BIOCHEMISTRY REPORT",
        "MICROBIOLOGY REPORT",
        "HISTOPATHOLOGY REPORT",
        "IP INVESTIGATIONS",
        "INVESTIGATIONS DONE DURING",
        "NORMAL RANGE",
        "REFERENCE RANGE",
    ],
    # ── NURSING CARE PLAN ─────────────────────────────────────────────────────
    "NURSING CARE PLAN": [
        "NURSING CARE PLAN",
        "NURSING CAREPLAN",
        "NURSINGCARE PLAN",
        "CARE PLAN",
        "KIMS-/CS/EF/31",
        "KIMS/CS/EF/31",
        "CS/EF/31",
        "EF/31",
        "CARE PLAN DOCUMENTED",
        "IMPAIRED SPONTANEOUS VENTILATION",
        "RELATED TO SURGERY",
        "RISK FOR FALL RELATED",
        "NOT KEEPING SIDE RAILS",
        "DOCUMENTED BY / DATE",
        "DOCUMENTED BY/ DATE",
        "DOCUMENTED BY",
    ],
    # ── NURSE PROGRESS NOTES ──────────────────────────────────────────────────
    "NURSE PROGRESS NOTES": [
        "NURSE'S PROGRESS NOTES",
        "NURSES PROGRESS NOTES",
        "NURSE PROGRESS NOTES",
        "NURSE`S PROGRESS NOTES",
        "PROGRESS NOTES",
        "KIMS-/CS/EF/01",
        "KIMS/CS/EF/01",
        "CS/EF/01",
        "EF/01",
        "PROGRESS NOTES DOCUMENTED",
        "PROGRESS NOTES DOCUMENTED BY",
        "CASE HAND OVER",
        "HAND OVER GIVEN",
        "NEBULIZATION GIVEN",
        "NO FEVER SPIKE",
    ],
    # ── VENTILATOR BUNDLE ─────────────────────────────────────────────────────
    "VENTILATOR BUNDLE": [
        "VENTILATOR BUNDLE CARE CHECKLIST",
        "VENTILATOR BUNDLE",
        "MAINTENANCE BUNDLE",
        "KIMS-/CS/EF/23",
        "KIMS/CS/EF/23",
        # NOTE: "CS/EF/23" (8 chars) and "EF/23" (5 chars) intentionally removed.
        # Both are too short and appear accidentally as substrings in garbled OCR
        # from Blood Transfusion Record bag numbers and expiry dates
        # (e.g. PaddleOCR garbling "21/12/25" or batch codes into tokens
        # containing "EF/23"), causing BTR pages to be wrongly classified as
        # VENTILATOR BUNDLE before the BTR pixel detector can run.
        "HEAD END ELEVATION",
        "SUBGLOTTIC SUCTION",
        "SEDATION VACATION",
        "CUFF PRESSURE",
        "SERVOGUARD",
        "THERMOVENT",
        "DVT PROPHYLAXIS",
    ],
    # ── NURSING INITIAL ASSESSMENT ────────────────────────────────────────────
    "NURSING INITIAL ASSESSMENT": [
        "NURSING INITIAL ASSESSMENT",
        "NURSING INITIAL ASSESSM",
        "KIMS-/CS/EE/10",
        "KIMS/CS/EE/10",
        # NOTE: "CS/EE/10" and "EE/10" intentionally removed -- both are too
        # short/generic and match as accidental substrings inside unrelated
        # alphanumeric tokens (e.g. a blood-bag/unit number like "FFEE/10"
        # inside a BLOOD TRANSFUSION RECORD), causing that page to be wrongly
        # classified as NURSING INITIAL ASSESSMENT before BTR's own signals
        # are ever checked. The longer "KIMS-/CS/EE/10" / "KIMS/CS/EE/10"
        # form-code variants above are specific enough to keep.
        "MINI NUTRITION ASSESSMENT",
        "MINI NUTRITION ASSESMENT",
        "ORIENTATION TO PATIENT",
        "ABILITY TO EAT",
        "ABILITY TO BATH",
        "HANDING OF VALUABLES",
        "RECEIVING THE PATIENT",
        "LEVEL OF CONSCIOUSNESS",
        "TOTAL SCREENING SCORE",
        "PATIENT EDUCATION CHECKLIST",
        "COPING MECHANISM",
        "SPIRITUAL NEEDS",
        "IMPAIRMENT DISABILITY",
        "IMPAIRMENT / DISABILITY",
        "SLEEPING PATTERN",
        "RESPIRATION BREATHING PATTERN",
        "GASTROINTESTINAL CONDITION",
    ],
    # ── GRBS Chart ────────────────────────────────────────────────────────────
    "GRBS CHART": [
        "GLUCOMETER RANDOM BLOOD SUGAR",
        "GLUCOMETER",
        "GRBS VALUE",
        "MEAL STATUS",
        "INFORMED TO",
        "URINE SUGAR",
        "KETONES",
        "SUBMITTED BY",
        "10DBOLUS",
        "DBOLUS",
        "NBM FASTING",
        "KIMS-DOC/IPSE",
    ],
    # ── IV Infusion Chart ─────────────────────────────────────────────────────
    "IV INFUSION CHART": [
        "INTRAVENOUS FLUIDS & MEDICATION INFUSION CHART",
        "IV FLUIDS & MEDICATION INFUSION CHART",
        "MEDICATION INFUSION CHART",
        "INFUSION CHART",
        "DROPS PER MIN",
        "IV MEDICATION",
    ],
    # ── Drug Prescription Record ──────────────────────────────────────────────
    "DRUG PRESCRIPTION RECORD": [
        "DRUG PRESCRIPTION RECORD",
        "KIMS/C.S/F-16A",
        "KIMS-C.S-F-16A",
        "CS/F-16A",
        "STAT ORDERS",
        "VERBAL / TELEPHONE DRUG ORDERS",
        "VERBAL/TELEPHONE DRUG ORDERS",
        "ADMINISTERED BY",
    ],
    # ── Narcotic / Control Drug Prescription ──────────────────────────────────
    "PRESCRIPTION": [
        "NARCOTIC/CONTROL DRUG",
        "NARCOTIC / CONTROL DRUG",
        "NARCOTIC DRUG PRESCRIPTION",
        "CONTROL DRUG PRESCRIPTION",
        "KIMS/SEC/NUR/F-11",
        "KIMS SEC NUR F-11",
        "FORM NO. 3E",
        "FORM NO 3E",
        "LIST OF NARCOTIC",
        "PRESCRIPTION NO",
        "PRESCRIBED DOSAGE",
        "ISSUED DOSE",
        "NARCOTIC",
    ],
    # ── Regular Drug Prescription ─────────────────────────────────────────────
    "REGULAR PRESCRIPTION": [
        "REGULAR PRESCRIPTIONS",
        "ROUTE OF ADMINISTRATION",
        "DISCHARGE PRESCRIPTION",
        "ADVISED DRUGS",
        "DRUG CHART",
        "DOCTOR'S ORDER",
        "DOCTORS ORDER",
    ],
    # ── Preanesthetic Evaluation ──────────────────────────────────────────────
    "PREANESTHETIC EVALUATION": [
        "PREANESTHETIC EVALUATION",
        "PREANAESTHETIC EVALUATION",
        "PRE-ANAESTHETIC EVALUATION",
        "PRE ANAESTHETIC EVALUATION",
        "ASA GRADE",
        "MALLAMPATI SCORE",
        "NYHA GRADE",
        "INTUBATION DIFFICULTY",
    ],
    # ── Cardio Pulmonary Rehabilitation ───────────────────────────────────────
    "CARDIO PULMONARY REHABILITATION": [
        "CARDIO PULMONARY REHABILITATION",
        "CARDIOPULMONARY REHABILITATION",
        "KIMS-C.S-F-44",
        "KIMS-CSF-44",
    ],
    # ── Family Counselling ────────────────────────────────────────────────────
    "FAMILY COUNSELLING": [
        "FAMILY COUNSELING RECORD",
        "FAMILY COUNSELLING RECORD",
        "PATIENT & FAMILY COUNSELING RECORD",
        "PATIENT & FAMILY COUNSELLING RECORD",
        "KIMS/C.S/F-91",
        "KIMS-C.S-F-91",
        "KIMS/CS/F-91",
        "CS/F-91",
        "FAMILY COUNSELING",
        "FAMILY COUNSELLING",
        "COUNSELING RECORD",
        "COUNSELLING RECORD",
        "INFORMATION PROVIDED",
        "PATIENT ATTENDANT",
        "TO WHOM",
        "COUNSELOR",
        "COUNSELLOR",
    ],
    # ── Blood Transfusion Record ───────────────────────────────────────────────
    "BLOOD TRANSFUSION RECORD": [
        "BLOOD TRANSFUSION RECORD",
        "BLOOD TRANSFUSION",
        # NOTE: "BLOOD PRODUCT" (13 chars) removed -- it appears as the printed
        # section header "Blood Products:" on Anaesthesia Record page 3, causing
        # AR page 3 to be wrongly classified as BTR when the longer AR signals
        # (Signature of Anaesthesiologist, etc.) are missed by PaddleOCR.
        # The truly BTR-specific signals are below:
        "BAG NUMBER",
        "EXPIRY DATE",
        "ANY TRANSFUSION REACTION",
        "TRANSFUSION REACTION",
        "PACKED RED BLOOD CELLS",
        "QUANTITY VOLUMES",         # BTR column header, not on AR
    ],
    # ── ECG Report ────────────────────────────────────────────────────────────
    "ECG REPORT": [
        "ECG REPORT",
        "ECG INTERPRETATION",
        "12 LEAD",
        "12 LEAD; STANDARD PLACEMENT",
        "12 LEAD STANDARD PLACEMENT",
        "DEFECTIVE ECG",
        "UNCONFIRMED DIAGNOSIS",
        "QT / QT-BAZ",
        "QT/QT-BAZ",
        "RR / PP",
        "RR/PP",
        "P / QRS / T",
        "P/QRS/T",
        "QRSD",
        "QTC",
        "MAC2000",
        "12SL",
        "12SL™",
        "25 MM/S",
        "MM/MV",
        "MM/SEC",
        "0.04-20 HZ",
        "0.04-20HZ",
        "SINUS RHYTHM WITH",
        "SINUS ARRHYTHMIA",
        "OTHERWISE NORMAL ECG",
        "NORMAL ECG",
        "SPEED: 25 MM/SEC",
        "LIMB: 10 MM/MV",
        "VENTRICULAR RATE",
        "ATRIAL RATE",
        "PR INTERVAL",
        "QRS DURATION",
        "QT INTERVAL",
        "P-R-T AXES",
    ],
    # ── Surgical Safety Checklist ─────────────────────────────────────────────
    "SURGICAL SAFETY CHECKLIST": [
        "SURGICAL SAFETY CHECKLIST",
        "BEFORE INDUCTION OF ANAESTHESIA",
        "BEFORE SKIN INCISION",
        "BEFORE PATIENT LEAVES THE OPERATION ROOM",
        "ANTIBIOTIC PROPHYLAXIS",
        "DVT PROPHYLAXIS",
        "SITE MARKING",
        "PATIENT CONFIRMED",
    ],
    # ── Ward Transfer Record ──────────────────────────────────────────────────
    # MUST come BEFORE INVESTIGATION RECORD in this dict.
    # Reason: handwritten cell values on a WTR form (e.g. ward names, doctor
    # names) could accidentally match IR signals if IR were checked first.
    # The printed form signals below are unique to KIMS/C.S/F-28.
    "WARD TRANSFER RECORD": [
        "WARD TRANSFERS RECORD",
        "WARD TRANSFER RECORD",
        "CONSULTANT VISITS RECORD",
        "KIMS/C.S/F-28",
        "KIMS-C.S-F-28",
        "CS/F-28",
        "NAME OF THE CONSULTANT",
        # Sticker-covered partial signals
        "RD TRANSFERS RECORD",
        "D TRANSFERS RECORD",
        "FERS RECORD",
        "TRANSFERS RECORD",
        "CONSULTANT VISITS",
        "NAME OF CONSULTANT",
        "CONSULTANT VISIT",
        # Printed column headers (survive even when heading is hidden)
        "ROOM / BED",
        "ROOM/BED",
        "BED NO.",
        "ROOM / BED No.",
        "ROOM/BED No.",
        # Ward names in FROM/TO columns unique to this form
        # NOTE: intentionally NOT adding PCTICU here -- it appears in DS text too.
        # PCTILU and 7TH OT are sufficiently specific to WTR transfer rows.
        "7TH OT",
        "7th OT",
        "PCTILU",
    ],
    # ── Investigation Record (KIMS/C.S/F-8) ──────────────────────────────────
    # ── Treatment Chart ───────────────────────────────────────────────────────
    # Front page: "TREATMENT CHART" heading, form code KIMS/C.S/F-24,
    #             columns: Sl, Details, Name of Drug, Dose, Freq, Route, Remarks
    # Back page: continuation of drug rows + WARD/BEDSIDE/NURSING PROCEDURES section
    "TREATMENT CHART": [
        "TREATMENT CHART",
        "REATMENT CHART",           # partial OCR when sticker covers "T"
        "KIMS/C.S/F-24",
        "KIMS/CS/F-24",
        "CS/F-24",
        "KIMS-C.S-F-24",
        "NAME OF DRUG",             # column header unique to this form
        "WARD / BEDSIDE / NURSING PROCEDURES",
        "WARD/BEDSIDE/NURSING PROCEDURES",
        "BEDSIDE / NURSING PROCEDURES",
        "BEDSIDE/NURSING PROCEDURES",
    ],
    # MUST come AFTER WARD TRANSFER RECORD (see ordering note above).
    # Signals here are PRINTED form headings only -- NOT handwritten cell values.
    # "CROSS MATCHING" and "ABG[REPEAT" were removed because they are handwritten
    # investigation names that can appear in any form's notes column.
    "INVESTIGATION RECORD": [
        "INVESTIGATIONS RECORD",        # front page printed title
        "LABORATORY SERVICES",          # front page printed section heading
        "RADIOLOGY SERVICES",           # back page printed section heading
        "COMPUTERISED E.C.G.",          # back page printed section heading
        "2D ECHO & TMT",                # back page printed section heading
        "2D ECHO",
        "KIMS/C.S/F-8",                 # form code (top-left, may be sticker-covered)
        "KIMS-C.S-F-8",
        "CS/F-8",
        "NAME OF THE INVESTIGATION",    # printed column header unique to this form
        "INVESTIGATION ADVISED",        # printed column header
        "SAMPLE SENT BY",               # printed column header
        "REPORTS RECEIVED",             # printed column header
        "GATIONS RECORD",               # sticker-covered partial title remnant
        # NOTE: "OTHER SERVICES" removed -- too generic, appears in other contexts.
        # NOTE: "CROSS MATCHING" removed -- handwritten cell value, not a form heading.
        # NOTE: "ABG[REPEAT" removed -- handwritten cell value, not a form heading.
    ],
    # ── Investigation Result Chart ─────────────────────────────────────────────
    "INVESTIGATION RESULT CHART": [
        "INVESTIGATION RESULT CHART",
        "INVESTIGATIONRESULTCHART",
        "INVESTIGATION RESULT",
    ],
    # ── Other Investigation Result ─────────────────────────────────────────────
    "OTHER INVESTIGATION RESULT": [
        "OTHER INVESTIGATION RESULT",
        "OTHERINVESTIGATIONRESULT",
        "CRITICAL RESULTS REPORTING",
    ],
    # ── Intraoperative Nursing Record ────────────────────────────────────────────
    "INTRAOPERATIVE NURSING RECORD": [
        "INTRAOPERATIVE NURSING RECORD",
        "INTRA-OPERATIVE NURSING RECORD",
        "INTRAOPERATIVE NURSING",
        "INTRAOP NURSING RECORD",
        "SCRUB NURSE",
        "CIRCULATING NURSE",
        "COUNT CORRECT",
        "PACKING / DRAINS",
        "PACKING/DRAINS",
        "PACKING / DRAINS / CATHETERS",
        "COUNTS",
        "SPONGES",
        "PRE-OP COUNTS",
        "IMPLANTS LOCATION",
        "KIMS/C.S/F-36",
        "KIMS-C.S-F-36",
    ],
    # ── Pre Operative Checklist ───────────────────────────────────────────────
    "PRE OPERATIVE CHECKLIST": [
        "PRE OPERATIVE CHECKLIST",
        "PREOPERATIVE CHECKLIST",
        "PRE-OPERATIVE CHECKLIST",
        "PREOPERATIVE PREPARATION DOCUMENTED",
        "CONSENT FOR SURGERY",
        "NBM",
        "PAC DONE",
        "BLOOD REQUIREMENT",
        "HANDED OVER",
    ],
    # ── Hemodialysis Chart ────────────────────────────────────────────────────
    "HEMODIALYSIS CHART": [
        "HEMODIALYSIS CHART",
        "HAEMODIALYSIS CHART",
        "HEMODIALYSIS",
        "HAEMODIALYSIS",
        "KIMS/C.S/F-89",
        "CS/F-89",
        "DIALYSIS STARTING TIME",
        "DIALYSIS CLOSING TIME",
        "PRIMING DONE BY",
        "CLOSING DONE BY",
        "WASHING DONE BY",
        "DIALYSER NO OF USES",
        "B.TUBING NO OF USES",
        "PRE DIALYSIS WEIGHT",
        "POST DIALYSIS WEIGHT",
        "DIALYSATE FLOW",
        "DIALYSATE POTASSIUM",
        "COMPLICATIONS DURING HD",
        "TOTAL DIALYSIS DONE",
        "TYPE OF DIALYSER",
    ],

    # ── IABP Chart ────────────────────────────────────────────────────────────
    "IABP CHART": [
        "INTRA AORTIC BALLOON PUMP MONITORING",
        "INTRA AORTIC BALLOON PUMP",
        "BALLOON PUMP MONITORING",
        "IABP CHART",
        "IABP",
        "AUGMENTED BLOOD PRESSURE",
        "AUGMENTATION",
        "ACT READINGS",
        "BALLOON MISPLACEMENT",
        "GAS OR CLOT EMBOLUS",
        "LIMB ISCHAEMIA",
        "PEDAL PULSES",
        "BEWARE COMPLICATIONS OF IABP",
    ],

    # ── IABP Chart ────────────────────────────────────────────────────────────
    "IABP CHART": [
        "INTRA AORTIC BALLOON PUMP MONITORING",
        "INTRA AORTIC BALLOON PUMP",
        "AORTIC BALLOON PUMP",
        "BALLOON PUMP MONITORING",
        "IABP",
        "AUGMENTED BLOOD PRESSURE",
        "ACT READINGS",
        "PEDAL PULSES",
        "BEWARE COMPLICATIONS OF IABP",
        "GAS OR CLOT EMBOLUS",
        "LIMB ISCHAEMIA",
        "BALLOON MISPLACEMENT",
        "BALLOON LEAK",
    ],

    # ── Intensive Care Chart ─────────────────────────────────────────────────
    "INTENSIVE CARE CHART": [
        # These signals are UNIQUE to the ICC landscape form — they do NOT
        # appear in DS course text or NIA assessment sections.
        "INTENSIVE CARE CHART",    # exact form heading
        "HOURLY FLUID BALANCE",    # ICC-specific column header
        "FLUIDS IN",               # ICC-specific section
        "FLUIDS OUT",              # ICC-specific section
        "GLASGOW COMA SCORE",      # ICC column header (full phrase, not just "GCS")
        "SEDATION SCORE",          # ICC column header
        "HEMODYNAMIC",             # ICC section header
        "APACHE",                  # ICC scoring section
        # Removed signals that also appear on DS/NIA:
        # "NEUROLOGICAL" → NIA has Neurological Assessment section
        # "RESPIRATORY"  → appears in NIA breathing assessment
        # "INFECTION STATUS" → appears in NIA/DS
        # "COMORBIDS", "POST-OP DAY" → appear in DS
        # "INTENSIVE CARE" (partial) → DS course text mentions ICU/intensive care
    ],

    # ── RT Feed Chart (Enteral Feeding / NG Feeds) ───────────────────────────
    "RT FEED CHART": [
        "TYPE OF FEED",
        "KIMS/CND/F/12",
        "CND/F/12",
        "KIMS/CND/F",
        "FEED VOLUME/DURATION",
        "FEED VOLUME",
        "TOTAL FLUID INTAKE",
        "TOTAL CALORIES",
        "FEEDING GUIDELINES",
        "NG FEEDS",
        "RT FEEDS",
        "DIETKARE",
        "DIET KARE",
        "NBM BREAKS",
        "45° BED ELEVATION",
        "DIETITIAN",
    ],

    # ── Anaesthesia Record ────────────────────────────────────────────────────
    # Page 1: Main form heading + pre-procedure + anaesthetic technique
    # Page 2: Regional analgesia section + vitals chart (graph page)
    # Page 3: Post-op section with fluids, blood products, post-op instructions
    "ANAESTHESIA RECORD": [
        "ANAESTHESIA RECORD",
        "ANESTHESIA RECORD",
        "ANAESTHESIA RECORD",
        # Page 1 unique signals
        "PRE-PROCEDURE",
        "ANAESTHETIC TECHNIQUE",
        "PRE ANAESTESIA STATE",
        "PRE INDUCTION ASSESSMENT",
        "CORMACK LEHANE",
        "PREOXYGENATION",
        # Page 2 unique signals
        "REGIONAL ANALGESIA",
        "ETCO2",
        # Page 3 unique signals -- listed extensively because BTR signals
        # overlap (BLOOD PRODUCT, PRBC) and AR page 3 must reliably win
        "INTRA OP COMPLICATIONS",
        "POST OPERATIVE INSTRUCTIONS",
        "SIGNATURE OF ANAESTHESIOLOGIST",
        "TRANSFERRED TO",
        "POST ANAESTHESIA",
        # Additional page 3 signals that survive when signature area is missed
        "URINE OUTPUT",              # printed label on AR page 3 only
        "BLOOD LOSS",                # printed label on AR page 3 only
        "RECOVERY ROOM",             # "Transferred to: Recovery room" on AR
        "SICU/MICU/CTICU",           # printed option on AR page 3
        "VITALS STABLE",             # printed checkbox label on AR page 3
        "POST OPERATIVE RECOVERY",   # section label on AR page 3
        "INTRA OP",                  # abbreviation of INTRA OP COMPLICATIONS
        # Note: "BLOOD PRODUCTS" appears on BOTH AR page 3 AND BTR forms.
        # When it appears ALONE (no other AR/BTR signals), we cannot safely
        # classify it. The longer AR signals above ensure AR wins when
        # Urine Output, Blood Loss, Transferred to etc. are also readable --
        # which they always are on a real AR page 3 (same print scale).
    ],
    # ── DOCTOR NOTES ──────────────────────────────────────────────────────────
    "DOCTOR NOTES": [
        "DOCTOR'S NOTES",
        "DOCTORS NOTES",
        "DOCTOR NOTES",
        "KIMS/C.S/F-114",
        "KIMS-C.S-F-114",
        "DATE & TIME",
        "DATE &\nTIME",
        "DOCTOR'S NOTES",
    ],

    # ── NON-CLINICAL / SKIP DOCUMENTS ─────────────────────────────────────────
    # These are administrative/ID documents found in MRD casesheets that have
    # no clinical value and should be skipped entirely (no Qwen call, no output).
    # They classify as "GENERAL" which is in SKIP_TYPES -> bypassed completely.
    # NOTE: We don't create a separate doc type for these; instead we ensure
    # their signals are NOT mistakenly classified as clinical types.
    # They naturally fall to GENERAL -> SKIP_TYPES -> no processing.
}


# =============================================================================
# ECG COMBO CHECK
# =============================================================================

ECG_COMBO_SIGNALS = [
    "QT",
    "QRS",
    "RR",
    "PR",
    "BPM",
    "MM/S",
    "MM/MV",
    "HZ",
    "MAC2000",
    "12SL",
    "SINUS RHYTHM",
    "SINUS ARRHYTHMIA",
    "NORMAL ECG",
    "UNCONFIRMED",
    "AVR",
    "AVL",
    "AVF",
]
ECG_COMBO_MIN_HITS = 3


# =============================================================================
# NCP COMBO CHECK
# =============================================================================

NCP_COMBO_SIGNALS = [
    "ASSESSMENT",
    "INTERVENTION",
    "RATIONALE",
    "EVALUATION",
    "DOCUMENTED BY",
]
NCP_COMBO_MIN_HITS = 3


# =============================================================================
# LAB REPORT COMBO CHECK
# =============================================================================

LAB_COMBO_SIGNALS = [
    "PH",
    "PCO2",
    "PO2",
    "CNA+",
    "CK+",
    "CCL",
    "CLAC",
    "CGLU",
    "CTHB",
    "SO2",
    "HCTC",
    "CHCO3",
    "THBC",
    "BE(B)",
    "NORMAL RANGE",
    "MMHG",
    "MMOL/L",
    "G/DL",
]
LAB_COMBO_MIN_HITS = 4


# =============================================================================
# DEATH SUMMARY REGEX PATTERNS
# =============================================================================

DS_REGEX_PATTERNS = [
    r"DEATH\s*SUMMARY",
    r"CAUSE\s*OF\s*DEATH",
    r"DATE\s*OF\s*DEATH",
    r"DEATH\s*DATE",
    r"TIME\s*OF\s*DEATH",
    r"DECLARED\s*DEAD",
    r"DEATH\s*DECLARED",
    r"COURSE\s*IN\s*THE\s*HOSPITAL",
    r"IMMEDIATE\s*CAUSE\s*OF\s*DEATH",
    r"ANTECEDENT\s*CAUSE\s*OF\s*DEATH",
    r"UNDERLYING\s*CAUSE\s*OF\s*DEATH",
    r"DEPARTMENT\s*OF\s*INTERNAL\s*MEDICINE",
    r"DEPARTMENT\s*OF\s*GENERAL\s*MEDICINE",
    r"DEPARTMENT\s*OF\s*CARDIOLOGY",
    r"DEPARTMENT\s*OF\s*NEPHROLOGY",
    r"DEPARTMENT\s*OF\s*ONCOLOGY",
    r"DEPARTMENT\s*OF\s*PAEDIATRICS",
    r"DEPARTMENT\s*OF\s*NEUROSURGERY",
    r"DEPARTMENT\s*OF\s*CARDIOTHORACIC",
    r"DEPARTMENT\s*OF\s*PULMONOLOGY",
    r"DEPARTMENT\s*OF\s*GASTROENTEROLOGY",
    r"DEPARTMENT\s*OF\s*CRITICAL\s*CARE",
    r"INTERNAL\s*MEDICINE\s*/?\s*GENERAL\s*MEDICINE",
    r"INTERNAL\s*ME[OD]ICINE",
    r"PATIENT\s*-?\s*DISCHARGE\s*-?\s*SUMMARY",
]


# =============================================================================
# DOCUMENT CLASSIFICATION RULES — scored fallback
# =============================================================================

DOCUMENT_RULES = {
    "DEATH SUMMARY": [
        "death summary",
        "cause of death",
        "death declared",
        "final diagnosis",
        "course in the hospital",
        "redo sternotomy",
        "debanding",
        "intracardiac repair",
        "birth history",
        "date of death",
        "time of death",
        "was declared dead",
        "declared dead",
        "patient-discharge-summary",
        "discharge-summary",
        "icd coding is based on",
        "department of internal medicine",
        "department of general medicine",
        "department of cardiology",
        "department of nephrology",
        "department of oncology",
        "sepsis with septic shock",
        "dni/dnr/dne",
        "deathsummary",
        "causeofdeath",
        "departmentofinternalmedicine",
        "departmentofgeneralmedicine",
        "internalmedicinegeneral",
        "internalmeoicine",
        "intubated and ventilated",
        "inotropic support",
        "inotropes support",
        "multi organ dysfunction",
        "multiorgan dysfunction",
        "mods",
        "declared dead at",
        "re-exploration",
        "re exploration",
        "paediatric cardiothoracic",
        "cardiothoracic surgery",
        "septic shock",
        "ventilator associated",
        "acute respiratory distress",
        "post operative day",
        "post op day",
        "extubated on",
        "extubation done",
        "weaned off",
    ],
    "PRESCRIPTION": [
        "prescription no",
        "prescribed dosage",
        "issued dose",
        "narcotic",
        "control drug",
        "form no. 3e",
        "authorised medical practitioner",
        "verfen",
        "vermor",
    ],
    "DOCTOR NOTES": [
        "doctor's notes",
        "doctors notes",
        "peep",
        "fio2",
        "pco2",
        "pao2",
        "inotrope",
        "adrenaline",
        "noradrenaline",
        "dobutamine",
        "hypokalemia",
        "hypoglycemia",
        "grbs",
        "colistin",
        "tigecycline",
        "post op day",
        "pod",
        "date & time",
        "kims/c.s/f-114",
    ],
    "NURSE PROGRESS NOTES": [
        "progress notes documented",
        "hand over notes",
        "case hand over",
        "inotropes support",
        "drains measured",
        "drains cleaned",
        "grbs checked",
        "position changed",
        "peripheral line flushed",
        "nebulization given",
        "no fever spike",
        "vitals stable",
        "medication given",
        "hand over given",
        "no fever spikes",
    ],
    "NURSING CARE PLAN": [
        "care plan documented",
        "nursing care plan",
        "rationale",
        "evaluation",
        "intervention",
        "impaired spontaneous ventilation",
        "risk for fall related",
        "not keeping side rails",
        "related to surgery",
        "to prevent fall",
        "client will maintain",
    ],
    "VENTILATOR BUNDLE": [
        "ventilator bundle",
        "maintenance bundle",
        "head end elevation",
        "endotracheal suction",
        "subglottic suction",
        "cuff pressure",
        "sedation vacation",
        "et intubation",
        "tracheostomy",
        "servoguard",
        "thermovent",
    ],
    "NURSING INITIAL ASSESSMENT": [
        "nursing initial assessment",
        "mini nutrition assessment",
        "total screening score",
        "impairment disability",
        "ability to eat",
        "ability to bath",
        "coping mechanism",
        "spiritual needs",
        "patient education checklist",
        "orientation to patient",
        "handing of valuables",
        "sleeping pattern",
        "respiration breathing pattern",
        "gastrointestinal condition",
        "level of consciousness",
        "receiving the patient",
        "wheel-chair",
        "fully dependent",
        "underweight",
        "slurred",
    ],
    "IV INFUSION CHART": [
        "intravenous fluids",
        "iv fluids",
        "infusion chart",
        "ml/hr",
        "drops per min",
        "start time",
        "end time",
        "iv fluid",
        "iv medication",
        "dns",
        "paracetamol infusion",
        "inj. paracetamol",
        "inj. cefuroxime",
        "inj. meropenem",
        "inj. fluconazole",
        "inj. metronidazole",
        "inj. nefopam",
        "nurse sign",
        "cross check",
    ],
    "GRBS CHART": [
        "glucometer",
        "grbs",
        "blood sugar",
        "meal status",
        "informed to",
        "urine sugar",
        "ketones",
        "nbm fasting",
        "nbm random",
        "10d bolus",
        "dextrose bolus",
        "submitted by",
    ],
    "NURSING NOTES": [
        "nursing notes",
        "nurse notes",
        "intake output",
        "i/o chart",
        "fluid balance",
        "medications administered",
    ],
    "LAB REPORT": [
        "arterial blood gases",
        "abg",
        "blood gas",
        "ph",
        "pco2",
        "po2",
        "spo2",
        "normal range",
        "reference range",
        "mmhg",
        "mmol/l",
        "lab report",
        "laboratory",
        "haemoglobin",
        "wbc",
        "platelet",
        "creatinine",
        "sodium",
        "potassium",
        "bilirubin",
        "report date",
        "sample collected",
        "ip investigations",
        "investigations done during",
        "blood culture",
        "urine culture",
    ],
    "PREANESTHETIC EVALUATION": [
        "preanesthetic",
        "preanaesthetic",
        "asa grade",
        "mallampati",
        "nyha grade",
        "intubation difficulty",
        "cough uri",
        "expectoration",
        "level of consciousness",
        "carotid bruit",
        "abdomen liver spleen",
        "musculo skeletal",
        "neck movements",
        "oral hygiene",
        "blood group",
        "rh type",
        "hb tlc",
        "platelet",
        "pt inr",
        "bs crp",
        "bu s.cr",
        "s.elect",
        "tsh fth",
        "previous anaes experience",
        "remarks problems",
    ],
    "CARDIO PULMONARY REHABILITATION": [
        "cardio pulmonary",
        "cardiopulmonary",
        "rehabilitation",
        "chest vibration",
        "chest percussion",
        "vibratory",
        "tracheal tickling",
        "spirited cough",
        "positioning done",
        "pre post",
        "bc-pep",
        "bc-pap",
        "lines in",
    ],
    "FAMILY COUNSELLING": [
        "family counseling",
        "family counselling",
        "counseling record",
        "counselling record",
        "information provided",
        "to whom",
        "patient attendant",
        "counselor",
        "attender",
        "parents came to icu",
        "parents visited",
        "kims/c.s/f-91",
        "cs/f-91",
        "patient & family",
    ],
    "BLOOD TRANSFUSION RECORD": [
        "blood transfusion",
        # "blood product" removed -- appears as section header on Anaesthesia Record page 3
        "bag number",
        "expiry date",
        "transfusion reaction",
        # removed: "prbc","ffp","fresh frozen","start time","stop time","nurse sign","dr sign"
        # all appear on other forms
        "packed red blood",
        "quantity volumes",
        "any transfusion reaction",
    ],
    "ECG REPORT": [
        "qt / qt-baz",
        "qt/qt-baz",
        "rr / pp",
        "rr/pp",
        "p / qrs / t",
        "p/qrs/t",
        "qrsd",
        "qtc",
        "mac2000",
        "12sl",
        "25 mm/s",
        "25mm/s",
        "10 mm/mv",
        "10mm/mv",
        "mm/mv",
        "mm/sec",
        "0.04-20 hz",
        "0.04-20hz",
        "sinus rhythm",
        "sinus arrhythmia",
        "otherwise normal ecg",
        "normal sinus",
        "unconfirmed",
        "unconfirmed diagnosis",
        "12 lead",
        "qrs",
        "qtc",
        "ecg",
        "avr",
        "avl",
        "avf",
        "bpm",
    ],
    "SURGICAL SAFETY CHECKLIST": [
        "surgical safety",
        "sign in",
        "time out",
        "sign out",
        "before induction",
        "before skin incision",
        "antibiotic prophylaxis",
        "dvt prophylaxis",
        "site marking",
        "patient confirmed",
        "anaesthesia professional",
        "warming",
        "hair removal",
    ],
    # WARD TRANSFER RECORD rules -- only printed form text, no handwritten cell values.
    # "pcticu" removed: appears in Death Summary text too.
    # "pctilu" kept: sufficiently specific to WTR transfer rows.
    "WARD TRANSFER RECORD": [
        "ward transfers record",
        "ward transfer",
        "consultant visits",
        "name of the consultant",
        "name of consultant",
        "room bed no",
        "from to",
        "fers record",
        "rd transfers record",
        "transfers record",
        "consultant visits record",
        "room / bed",
        "bed no.",
        "kims/c.s/f-28",
        "7th ot",
        "pctilu",
    ],
    # INVESTIGATION RECORD rules -- only printed form headings and column headers.
    # "cross matching" removed: handwritten cell value, not a form heading.
    # "abg repeat" removed: handwritten cell value, not a form heading.
    # "other services" removed: too generic.
    "TREATMENT CHART": [
        "treatment chart",
        "reatment chart",
        "kims/c.s/f-24",
        "cs/f-24",
        "name of drug",
        "ward / bedside / nursing procedures",
        "ward/bedside/nursing procedures",
        "bedside / nursing procedures",
        "bedside/nursing procedures",
        # Repeated row labels unique to this form's structure
        # (appear 8-12 times so they score high even when partial OCR)
        # NOTE: ultra-short/generic words ("dose", "freq", "route", "order",
        # "remarks", "sl.") intentionally removed -- they appear in virtually
        # every clinical document (Doctor Notes, prescriptions, nursing notes)
        # and cause false TC matches when the actual TC heading isn't readable.
        "admin time",
        "nurse sign",
        "ivf",
        "inflows",
        "urine output",
        "balance",
        "intake",
        "oral intake",
        "total intake",
        "total output",
        "total urine",
    ],
    "INVESTIGATION RECORD": [
        "investigations record",
        "laboratory services",
        "radiology services",
        "computerised e.c.g",
        "2d echo",
        "kims/c.s/f-8",
        "cs/f-8",
        "name of the investigation",
        "investigation advised",
        "sample sent by",
        "reports received",
    ],
    "DRUG PRESCRIPTION RECORD": [
        "drug prescription record",
        "stat orders",
        "verbal",
        "telephone drug orders",
        "administered by",
        "doctor signature",
        "kims/c.s/f-16a",
        "advised by doctor",
        "order received by",
        "read back done by",
        "admin time",
    ],
    "INVESTIGATION RESULT CHART": [
        "investigation result chart",
        "investigation result",
        "hb",
        "pcv",
        "wbc",
        "platelets",
        "esr",
        "creatinine",
        "sodium",
        "potassium",
        "bilirubin",
        "sgpt",
        "sgot",
    ],
    "OTHER INVESTIGATION RESULT": [
        "other investigation result",
        "critical results reporting",
        "critical result",
        "received by",
        "read back",
        "action taken",
    ],
    "INTRAOPERATIVE NURSING RECORD": [
        "intraoperative nursing",
        "intra-operative nursing",
        "intraop nursing",
        "scrub nurse",
        "circulating nurse",
        "count correct",
        "packing drains",
        "sponges",
        "gauze",
        "cottonoid",
        "counts",
        "implants location",
        "vessel loop",
    ],
    "PRE OPERATIVE CHECKLIST": [
        "pre operative checklist",
        "preoperative checklist",
        "preoperative preparation",
        "consent for surgery",
        "nbm",
        "pac done",
        "blood requirement",
        "handed over",
        "urinary output",
        "enema",
        "bowel wash",
        "skin preparation",
        "marking of site",
        "jewellery",
        "prosthesis",
    ],
    "REGULAR PRESCRIPTION": [
        "regular prescription",
        "regular prescriptions",
        "route of administration",
        "frequency",
        "duration",
        "start date",
        "additional instructions",
        "once daily",
        "twice daily",
        "od",
        "bd",
        "tid",
        "tds",
    ],
    "HEMODIALYSIS CHART": [
        "hemodialysis chart",
        "haemodialysis chart",
        "hemodialysis",
        "haemodialysis",
        "dialysis starting time",
        "dialysis closing time",
        "priming done by",
        "closing done by",
        "washing done by",
        "dialyser no of uses",
        "pre dialysis weight",
        "post dialysis weight",
        "dialysate flow",
        "dialysate potassium",
        "complications during hd",
        "total dialysis done",
        "type of dialyser",
        "b.tubing",
        "weight gain",
        "weight loss",
        "dry weight",
        "machine no",
    ],
    "IABP CHART": [
        "intra aortic balloon pump",
        "balloon pump monitoring",
        "iabp chart",
        "iabp",
        "augmented blood pressure",
        "augmentation",
        "act readings",
        "balloon misplacement",
        "gas or clot embolus",
        "limb ischaemia",
        "pedal pulses",
        "beware complications",
        "cbp",
        "trigger",
        "ratio",
    ],
    "INTENSIVE CARE CHART": [
        "intensive care chart",    # exact heading only (not "intensive care" alone)
        "hemodynamic",
        "hourly fluid balance",
        "fluids in",
        "fluids out",
        "glasgow coma score",
        "sedation score",
        "apache",
        "ventilatory mode",        # ICC-specific column
        "gastric aspirate",        # ICC fluids-out column
        # Removed: "intensive care" (DS mentions ICU), "neurological" (NIA),
        # "respiratory" (NIA), "infection status" (NIA/DS), "comorbids" (DS),
        # "post-op day" (DS), "pupil" (DS exam), "enteral" (RT Feed Chart)
    ],
    "RT FEED CHART": [
        "type of feed",
        "kims/cnd/f",
        "cnd/f/12",
        "feed volume",
        "total fluid intake",
        "total calories",
        "feeding guidelines",
        "ng feeds",
        "rt feeds",
        "dietkare",
        "diet kare",
        "nbd breaks",
        "nbm breaks",
        "bed elevation",
        "dietitian",
        "ensure dm",
        "protiens",
        "k.cals",
        "attender sign",
    ],
    "ANAESTHESIA RECORD": [
        "anaesthesia record",
        "anesthesia record",
        "pre-procedure",
        "anaesthetic technique",
        "pre anaestesia state",
        "pre induction assessment",
        "cormack lehane",
        "regional analgesia",
        "etco2",
        "intra op complications",
        "post operative instructions",
        "signature of anaesthesiologist",
        "transferred to",
        "post anaesthesia",
        "preoxygenation",
        "blood loss",
        "urine output",
        "recovery room",
        "sicu",
        "micu",
        "cticu",
    ],
}


# =============================================================================
# CROSS-TYPE BOUNDARY GUARD
# =============================================================================

NURSING_TYPES = {
    "NURSING CARE PLAN",
    "NURSE PROGRESS NOTES",
    "VENTILATOR BUNDLE",
    "NURSING INITIAL ASSESSMENT",
    "NURSING NOTES",
}

CLINICAL_TYPES = {
    "DEATH SUMMARY",
    "DOCTOR NOTES",
    "LAB REPORT",
    "PRESCRIPTION",
    "REGULAR PRESCRIPTION",
    "DRUG PRESCRIPTION RECORD",
    "IV INFUSION CHART",
    "GRBS CHART",
    "PREANESTHETIC EVALUATION",
    "CARDIO PULMONARY REHABILITATION",
    "BLOOD TRANSFUSION RECORD",
    "ECG REPORT",
    "SURGICAL SAFETY CHECKLIST",
    "WARD TRANSFER RECORD",
}

SELF_ONLY_TYPES = {
    "GRBS CHART",
    "IV INFUSION CHART",
    "PREANESTHETIC EVALUATION",
    "CARDIO PULMONARY REHABILITATION",
    "BLOOD TRANSFUSION RECORD",
    "FAMILY COUNSELLING",
    "ECG REPORT",
    "SURGICAL SAFETY CHECKLIST",
    "WARD TRANSFER RECORD",
    "DEATH SUMMARY",
    "LAB REPORT",
    "PRESCRIPTION",
    "REGULAR PRESCRIPTION",
    "DRUG PRESCRIPTION RECORD",
    "PRE OPERATIVE CHECKLIST",
    "INTRAOPERATIVE NURSING RECORD",
}

CONTINUATION_TYPES = {
    "NURSING CARE PLAN",
    "NURSE PROGRESS NOTES",
    "VENTILATOR BUNDLE",
    "NURSING INITIAL ASSESSMENT",
    "NURSING NOTES",
    "GRBS CHART",
    "IV INFUSION CHART",
    "DOCTOR NOTES",
}


def _different_family(prev: str, curr_scores: dict) -> bool:
    if prev in SELF_ONLY_TYPES:
        same_score = curr_scores.get(prev, 0)
        if same_score < 1:
            return True
    if prev in CLINICAL_TYPES:
        nursing_score = sum(curr_scores.get(t, 0) for t in NURSING_TYPES)
        if nursing_score >= 1:
            return True
    if prev in NURSING_TYPES:
        clinical_score = sum(curr_scores.get(t, 0) for t in CLINICAL_TYPES)
        if clinical_score >= 2:
            return True
    return False


# =============================================================================
# classify_document
# =============================================================================


def classify_document(ocr_text: str, previous_section: str = None) -> str:

    if not ocr_text:
        return previous_section or "GENERAL"

    upper = ocr_text.upper()
    text_lower = ocr_text.lower()

    # =========================================================================
    # PRE-STEP 0 — NCP/NPN EARLY EXIT
    # =========================================================================
    _NCP_EARLY_STRONG = ["CARE PLAN DOCUMENTED", "CARE PLAN DOCUMEN", "CARE PLAN"]
    _NCP_EARLY_FIELDS = ["ASSESSMENT", "INTERVENTION", "RATIONALE", "EVALUATION"]
    _has_ncp_strong = any(s in upper for s in _NCP_EARLY_STRONG)
    _has_ncp_fields = sum(1 for f in _NCP_EARLY_FIELDS if f in upper) >= 3
    if _has_ncp_strong or _has_ncp_fields:
        return "NURSING CARE PLAN"

    # Doctor Notes early exit
    _DN_STRONG = [
        "DOCTOR'S NOTES",
        "DOCTORS NOTES",
        "DOCTOR NOTES",
        "KIMS/C.S/F-114",
        "KIMS-C.S-F-114",
    ]
    _DN_COL_COMBO = ("DATE & TIME" in upper or "DATE &" in upper) and (
        "DOCTOR" in upper or "DEPT" in upper
    )
    if any(s in upper for s in _DN_STRONG) or _DN_COL_COMBO:
        return "DOCTOR NOTES"

    _NPN_EARLY_STRONG = [
        "PROGRESS NOTES DOCUMENTED",
        "NOTES DOCUMENTED BY",
        "PROGRESS NOTES",
        "NURSE'S PROGRESS NOTES",
        "NURSES PROGRESS NOTES",
        "NURSE PROGRESS NOTES",
    ]
    if any(s in upper for s in _NPN_EARLY_STRONG):
        return "NURSE PROGRESS NOTES"

    # IRC early exit
    _IRC_HEADING = [
        "INVESTIGATION RESULT CHART",
        "INVESTIGATION RESULT",
        "KIMS-DOC/IPSE",
    ]
    _IRC_PARAM_ROWS = [
        "HB", "PCV", "RBC", "WBC", "PLATELETS", "ESR", "CREATININE",
        "SODIUM", "POTASSIUM", "BILIRUBIN", "SGPT", "SGOT", "ALBUMIN",
        "UREA", "CRP", "FIBRINOGEN", "TROP", "D DIMER", "LDH", "PCT",
        "HIV", "HBS AG",
    ]
    _has_irc_heading = any(s in upper for s in _IRC_HEADING)
    _has_kims = "KIMS" in upper and "HOSPITALS" in upper
    _irc_param_hits = sum(1 for p in _IRC_PARAM_ROWS if p in upper)
    _REAL_LAB_HDRS = [
        "ARTERIAL BLOOD GASES (ABG)",
        "COMPLETE BLOOD COUNT",
        "IP INVESTIGATIONS",
        "INVESTIGATIONS DONE DURING",
        "NORMAL RANGE",
        "REFERENCE RANGE",
    ]
    _has_real_lab = any(h in upper for h in _REAL_LAB_HDRS)
    if (_has_irc_heading or (_has_kims and _irc_param_hits >= 5)) and not _has_real_lab:
        return "INVESTIGATION RESULT CHART"

    # =========================================================================
    # STEP 1 — HARD SIGNALS
    # =========================================================================
    # Find the LONGEST matching signal across ALL document types, not just the
    # first dict-order match. This prevents a short/generic signal belonging to
    # one type (e.g. a 5-character form-code fragment) from pre-empting a much
    # longer, more specific signal of a different type (e.g. a full document
    # title) purely because of dict insertion order. Longer matched signal
    # text is a strong proxy for specificity/confidence.

    _best_doc_type = None
    _best_signal_len = 0
    for doc_type, signals in HARD_SIGNALS.items():
        for signal in signals:
            if signal.upper() in upper and len(signal) > _best_signal_len:
                _best_doc_type = doc_type
                _best_signal_len = len(signal)
    if _best_doc_type is not None:
        return _best_doc_type

    # =========================================================================
    # STEP 2 — DEATH SUMMARY REGEX CHECK
    # =========================================================================

    for pattern in DS_REGEX_PATTERNS:
        if re.search(pattern, upper):
            return "DEATH SUMMARY"

    # =========================================================================
    # STEP 3 — ECG COMBO CHECK
    # =========================================================================

    ecg_hits = sum(1 for s in ECG_COMBO_SIGNALS if s.upper() in upper)
    if ecg_hits >= ECG_COMBO_MIN_HITS:
        return "ECG REPORT"

    # =========================================================================
    # STEP 4 — NCP COMBO CHECK
    # =========================================================================

    ncp_hits = sum(1 for s in NCP_COMBO_SIGNALS if s.upper() in upper)
    if ncp_hits >= NCP_COMBO_MIN_HITS:
        return "NURSING CARE PLAN"

    # =========================================================================
    # STEP 5 — LAB COMBO CHECK
    # =========================================================================

    lab_hits = sum(1 for s in LAB_COMBO_SIGNALS if s.upper() in upper)
    if lab_hits >= LAB_COMBO_MIN_HITS:
        return "LAB REPORT"

    # =========================================================================
    # STEP 6 — IN-PATIENT ASSESSMENT
    # =========================================================================

    in_patient_hits = sum(1 for kw in IN_PATIENT_KEYWORDS if kw.upper() in upper)
    if in_patient_hits >= 2:
        return "IN_PATIENT_ASSESSMENT"

    # =========================================================================
    # STEP 7 — PRESCRIPTION HARD SIGNALS
    # =========================================================================

    for signal in PRESCRIPTION_HARD_SIGNALS:
        if signal.upper() in upper:
            return "PRESCRIPTION"

    # =========================================================================
    # STEP 8 — SCORED FALLBACK
    # =========================================================================

    scores = {}
    for section, keywords in DOCUMENT_RULES.items():
        scores[section] = sum(1 for kw in keywords if kw.lower() in text_lower)

    best_section = max(scores, key=scores.get)
    best_score = scores[best_section]

    # =========================================================================
    # STEP 9 — CONTINUATION
    # =========================================================================

    if best_score <= 0:
        if previous_section and previous_section != "IN_PATIENT_ASSESSMENT":
            if _different_family(previous_section, scores):
                if best_score >= 1:
                    return best_section
                return "GENERAL"
            if previous_section in SELF_ONLY_TYPES:
                return "GENERAL"
            return previous_section
        return "GENERAL"

    # =========================================================================
    # STEP 10 — DS-COMPETING TYPE GUARD
    # =========================================================================

    DS_COMPETING_TYPES = {
        "DOCTOR NOTES",
        "PRESCRIPTION",
        "REGULAR PRESCRIPTION",
        "DRUG PRESCRIPTION RECORD",
    }

    if best_section in DS_COMPETING_TYPES:
        ds_score = scores.get("DEATH SUMMARY", 0)
        if ds_score >= 1 and best_score < 4:
            return "DEATH SUMMARY"
        if best_score < 3:
            if previous_section and previous_section not in SELF_ONLY_TYPES:
                return previous_section
            return "GENERAL"

    return best_section