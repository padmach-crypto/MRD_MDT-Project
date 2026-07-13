"""
pdf_generator.py — MRD Case Sheet PDF Generator
Robust rendering of any nested JSON structure.
Handles str/dict/list/None safely at every level.
"""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, PageBreak,
    NextPageTemplate,
)
from reportlab.platypus.doctemplate import PageTemplate, BaseDocTemplate
from reportlab.platypus.frames import Frame

# ── Page geometry ─────────────────────────────────────────────────────────────
PAGE_W, PAGE_H = A4
L_MARGIN = R_MARGIN = 12 * mm
T_MARGIN = B_MARGIN = 12 * mm
CW = PAGE_W - L_MARGIN - R_MARGIN

# ── Colour palette ────────────────────────────────────────────────────────────
NAVY       = colors.HexColor("#1a3561")
BLUE_MID   = colors.HexColor("#2e5fa3")
BLUE_LITE  = colors.HexColor("#dce8f8")
LABEL_BG   = colors.HexColor("#c8d8f0")
ROW_ALT    = colors.HexColor("#f2f6fc")
GREY_LINE  = colors.HexColor("#c8d0d8")
GREEN_HDR  = colors.HexColor("#1a6b3c")
GREEN_LT   = colors.HexColor("#e8f5ee")
AMBER_HDR  = colors.HexColor("#7a4f00")
TEAL_HDR   = colors.HexColor("#006064")
PURPLE_HDR = colors.HexColor("#4a148c")
SLATE_HDR  = colors.HexColor("#37474f")
CRIMSON    = colors.HexColor("#b71c1c")
WHITE      = colors.white
BLACK      = colors.black

# ── Styles ────────────────────────────────────────────────────────────────────
_base = getSampleStyleSheet()

def _style(name, **kw):
    return ParagraphStyle(name, parent=_base["Normal"], **kw)

S_HOSP   = _style("HOSP",   fontName="Helvetica-Bold", fontSize=13, alignment=1, textColor=NAVY, spaceAfter=2)
S_DEPT   = _style("DEPT",   fontName="Helvetica-Bold", fontSize=9,  alignment=1, textColor=NAVY, spaceAfter=1)
S_ADDR   = _style("ADDR",   fontName="Helvetica",      fontSize=7.5, alignment=1, textColor=colors.HexColor("#555555"))
S_SEC    = _style("SEC",    fontName="Helvetica-Bold", fontSize=9,  textColor=WHITE)
S_SUBSEC = _style("SUBSEC", fontName="Helvetica-Bold", fontSize=8,  textColor=WHITE)
S_LABEL  = _style("LABEL",  fontName="Helvetica-Bold", fontSize=8,  textColor=BLACK)
S_VAL    = _style("VAL",    fontName="Helvetica",      fontSize=8,  textColor=BLACK, leading=11)
S_BODY   = _style("BODY",   fontName="Helvetica",      fontSize=8,  leading=12, spaceAfter=2)
S_SMALL  = _style("SMALL",  fontName="Helvetica",      fontSize=7.5, leading=11)
S_SMALLB = _style("SMALLB", fontName="Helvetica-Bold", fontSize=7.5, leading=11)
S_TH     = _style("TH",     fontName="Helvetica-Bold", fontSize=8,  textColor=WHITE)
S_BULLET = _style("BULLET", fontName="Helvetica",      fontSize=8,  leading=11, leftIndent=8)


# ══════════════════════════════════════════════════════════════════════════════
# SAFE HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _safe(v) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return s[:4000]

def _as_dict(v) -> dict:
    return v if isinstance(v, dict) else {}

def _as_list(v) -> list:
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip():
        return [v]
    return []

def _as_str(v) -> str:
    if isinstance(v, str):
        return v.strip()
    if v is None:
        return ""
    return str(v).strip()

def _try_parse(v):
    if not isinstance(v, str):
        return v
    stripped = v.strip()
    if (stripped.startswith("{") and stripped.endswith("}")) or \
       (stripped.startswith("[") and stripped.endswith("]")):
        import ast
        try:
            return ast.literal_eval(stripped)
        except Exception:
            pass
    return v

def _deep_parse(data):
    if isinstance(data, dict):
        return {k: _deep_parse(_try_parse(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [_deep_parse(_try_parse(i)) for i in data]
    return data

def _dget(d, key, default="") -> str:
    if not isinstance(d, dict):
        return default
    val = d.get(key, default)
    return _safe(val) if val not in (None, "") else default

def _p(text, style=S_VAL) -> Paragraph:
    return Paragraph(_safe(text), style)

def _sp(h=5):
    return Spacer(1, h)

def _hr(color=GREY_LINE, thickness=0.5):
    return HRFlowable(width="100%", thickness=thickness, color=color, spaceAfter=3, spaceBefore=2)

def _banner(title: str, color=NAVY) -> Table:
    t = Table([[_p(title, S_SEC)]], colWidths=[CW])
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), color),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
    ]))
    return t

def _sub_banner(title: str, color=BLUE_MID) -> Table:
    t = Table([[_p(title, S_SUBSEC)]], colWidths=[CW])
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), color),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
    ]))
    return t

def _kv_table(pairs: list, label_w=60 * mm):
    rows = [
        [_p(k, S_LABEL), _p(v, S_VAL)]
        for k, v in pairs
        if _safe(v)
    ]
    if not rows:
        return None
    t = Table(rows, colWidths=[label_w, CW - label_w], splitByRow=True)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), BLUE_LITE),
        ("BACKGROUND",    (0, 0), (0, -1),  LABEL_BG),
        ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
    ]))
    return t

def _data_table(rows: list, col_widths: list, has_header=True) -> Table:
    t = Table(rows, colWidths=col_widths, repeatRows=1 if has_header else 0,
              splitByRow=True)
    rules = [
        ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
    ]
    if has_header:
        rules += [
            ("BACKGROUND",     (0, 0), (-1, 0),  BLUE_MID),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, ROW_ALT]),
        ]
    else:
        rules += [("ROWBACKGROUNDS", (0, 0), (-1, -1), [WHITE, ROW_ALT])]
    t.setStyle(TableStyle(rules))
    return t


# ══════════════════════════════════════════════════════════════════════════════
# FALLBACK RENDERER
# ══════════════════════════════════════════════════════════════════════════════

def _flatten(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return "  |  ".join(
            f"{k.replace('_',' ').title()}: {_flatten(val)}"
            for k, val in v.items()
            if val not in (None, "", [], {})
        )
    if isinstance(v, list):
        return ",  ".join(_flatten(i) for i in v if i not in (None, "", [], {}))
    return _safe(v)

def _render_unknown(title: str, value) -> list:
    elems = [_sub_banner(title.replace("_", " ").title()), _sp(2)]
    if value is None or value == "" or value == [] or value == {}:
        return []
    if isinstance(value, str):
        elems.append(_p(value, S_BODY))
    elif isinstance(value, dict):
        pairs = []
        for k, v in value.items():
            if v in (None, "", [], {}):
                continue
            label = k.replace("_", " ").title()
            pairs.append((label, _flatten(v) if isinstance(v, (dict, list)) else _safe(v)))
        t = _kv_table(pairs)
        if t:
            elems.append(t)
    elif isinstance(value, list):
        if not value:
            return []
        first = value[0]
        if isinstance(first, dict):
            all_keys = []
            for item in value:
                if isinstance(item, dict):
                    for k in item:
                        if k not in all_keys:
                            all_keys.append(k)
            if all_keys:
                header = [_p(k.replace("_", " ").title(), S_TH) for k in all_keys]
                rows = [header]
                for item in value:
                    if not isinstance(item, dict):
                        continue
                    rows.append([
                        _p(_flatten(item.get(k, "")) if isinstance(item.get(k), (dict, list))
                           else _safe(item.get(k, "")), S_SMALL)
                        for k in all_keys
                    ])
                col_w = CW / len(all_keys)
                elems.append(_data_table(rows, [col_w] * len(all_keys)))
        else:
            for item in value:
                elems.append(_p(f"• {_safe(item)}", S_BULLET))
    elems.append(_sp(4))
    return elems


# ══════════════════════════════════════════════════════════════════════════════
# SECTION RENDERERS
# ══════════════════════════════════════════════════════════════════════════════

def _render_hospital_header() -> list:
    return [
        _p("KRISHNA INSTITUTE OF MEDICAL SCIENCES LIMITED", S_HOSP),
        _p("1-8-31/1, Minister Road, Krishna Nagar Colony, Secunderabad — 500 003", S_ADDR),
        _p("Phone: 040-44885000  |  Email: assistance@kimshospitals.com  |  www.kimshospitals.com", S_ADDR),
        _sp(4),
        _p("MRD CASE SHEET — PATIENT TREATMENT SUMMARY", S_DEPT),
        _hr(NAVY, 1.2),
        _sp(6),
    ]


def _render_patient_details(pd) -> list:
    if not isinstance(pd, dict):
        return [_banner("PATIENT DETAILS"), _sp(2), _p(_safe(pd), S_BODY), _sp(6)]

    fields = [
        ("Patient Name",       pd.get("patient_name", "")),
        ("Age / Gender",       pd.get("age_gender", "")),
        ("IP Number",          pd.get("ip_no", "")),
        ("UMR Number",         pd.get("umr_no", "")),
        ("Admission Date",     pd.get("admission_date", "")),
        ("Death Date / Time",  pd.get("death_date_time", "")),
        ("Primary Doctor",     pd.get("doctor_name", "") or pd.get("primary_consultant", "")),
        ("Specialization",     pd.get("specialization", "")),
        ("Ward / Room / Bed",  pd.get("ward_room_bed", "")),
        ("Mobile No.",         pd.get("mobile_no", "")),
        ("Address",            pd.get("address", "")),
    ]

    field_rows = []
    for i in range(0, len(fields), 2):
        l, lv = fields[i]
        r, rv = fields[i + 1] if i + 1 < len(fields) else ("", "")
        field_rows.append([_p(l, S_LABEL), _p(lv, S_VAL), _p(r, S_LABEL), _p(rv, S_VAL)])

    cw = CW / 4
    t = Table(field_rows, colWidths=[cw * 0.82, cw * 1.18, cw * 0.82, cw * 1.18], splitByRow=True)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), BLUE_LITE),
        ("BACKGROUND",    (0, 0), (0, -1),  LABEL_BG),
        ("BACKGROUND",    (2, 0), (2, -1),  LABEL_BG),
        ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
    ]))
    return [_banner("PATIENT DETAILS"), _sp(2), t, _sp(8)]


def _render_consultants(consultants) -> list:
    consultants = _as_list(consultants)
    if not consultants:
        return []
    rows = [[_p("Name", S_TH), _p("Specialization", S_TH), _p("Role", S_TH)]]
    for c in consultants:
        if isinstance(c, dict):
            rows.append([
                _p(c.get("name", ""), S_SMALLB),
                _p(c.get("specialization", ""), S_SMALL),
                _p(_as_str(c.get("role", "")).title(), S_SMALL),
            ])
        else:
            rows.append([_p(_safe(c), S_SMALL), _p("", S_SMALL), _p("", S_SMALL)])
    cws = [75 * mm, 70 * mm, CW - 145 * mm]
    return [_banner("CONSULTANTS"), _sp(2), _data_table(rows, cws), _sp(6)]


def _render_clinical_info(ci) -> list:
    if not isinstance(ci, dict):
        if ci:
            return [_banner("CLINICAL INFORMATION"), _sp(2), _p(_safe(ci), S_BODY), _sp(6)]
        return []
    if not any(_as_str(v) for v in ci.values() if v):
        return []

    elems = [_banner("CLINICAL INFORMATION"), _sp(3)]
    for key, label in [
        ("chief_complaints", "Chief Complaints"),
        ("present_history",  "Present History"),
        ("past_history",     "Past History"),
        ("birth_history",    "Birth History"),
        ("diagnosis",        "Diagnosis / Impression"),
        ("final_diagnosis",  "Final Diagnosis"),
        ("comorbidities",    "Comorbidities"),
        ("complications",    "Complications"),
    ]:
        val = ci.get(key, "")
        if isinstance(val, list):
            val = ", ".join(_safe(x) for x in val if x)
        val = _as_str(val)
        if val:
            elems.append(_p(f"{label}:", S_LABEL))
            elems.append(_p(val, S_BODY))
            elems.append(_sp(4))
    elems.append(_sp(3))
    return elems


def _render_on_examination(exam) -> list:
    if not isinstance(exam, dict):
        return []
    fields = ["weight", "pulse_rate", "respiratory_rate", "blood_pressure",
              "spo2", "temperature", "cvs", "respiratory_system", "per_abdomen", "cns",
              "pallor", "icterus", "oedema", "cyanosis"]
    if not any(_as_str(exam.get(f, "")) for f in fields):
        return []

    elems = [_banner("ON EXAMINATION", SLATE_HDR), _sp(3)]

    vitals_pairs = [
        ("Weight",             _dget(exam, "weight")),
        ("Pulse Rate",         _dget(exam, "pulse_rate")),
        ("Respiratory Rate",   _dget(exam, "respiratory_rate")),
        ("Blood Pressure",     _dget(exam, "blood_pressure")),
        ("SpO2",               _dget(exam, "spo2")),
        ("Temperature",        _dget(exam, "temperature")),
    ]
    sys_pairs = [
        ("CVS",                _dget(exam, "cvs")),
        ("Respiratory System", _dget(exam, "respiratory_system")),
        ("Per Abdomen",        _dget(exam, "per_abdomen")),
        ("CNS",                _dget(exam, "cns")),
        ("Pallor",             _dget(exam, "pallor")),
        ("Icterus",            _dget(exam, "icterus")),
        ("Oedema",             _dget(exam, "oedema")),
        ("Cyanosis",           _dget(exam, "cyanosis")),
    ]

    v_filtered = [(k, v) for k, v in vitals_pairs if v]
    s_filtered = [(k, v) for k, v in sys_pairs if v]

    if v_filtered:
        elems.append(_sub_banner("Vitals on Examination"))
        vital_rows = []
        for i in range(0, len(v_filtered), 2):
            l, lv = v_filtered[i]
            r, rv = v_filtered[i + 1] if i + 1 < len(v_filtered) else ("", "")
            vital_rows.append([_p(l, S_LABEL), _p(lv, S_VAL), _p(r, S_LABEL), _p(rv, S_VAL)])
        cw = CW / 4
        t = Table(vital_rows, colWidths=[cw*0.82, cw*1.18, cw*0.82, cw*1.18], splitByRow=True)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (-1,-1), BLUE_LITE),
            ("BACKGROUND", (0,0), (0,-1),  LABEL_BG),
            ("BACKGROUND", (2,0), (2,-1),  LABEL_BG),
            ("GRID", (0,0), (-1,-1), 0.3, GREY_LINE),
            ("VALIGN", (0,0), (-1,-1), "TOP"),
            ("TOPPADDING", (0,0), (-1,-1), 4),
            ("BOTTOMPADDING", (0,0), (-1,-1), 4),
            ("LEFTPADDING", (0,0), (-1,-1), 5),
        ]))
        elems += [t, _sp(4)]

    if s_filtered:
        elems.append(_sub_banner("Systemic Examination"))
        t = _kv_table(s_filtered, label_w=55*mm)
        if t:
            elems += [t, _sp(4)]

    elems.append(_sp(4))
    return elems


def _render_operative_details(op) -> list:
    if not isinstance(op, dict):
        return []

    all_fields = ["operation_diagnosis", "surgery", "findings",
                  "procedure_notes", "re_exploration", "postoperative_status",
                  "procedures_done"]
    if not any(_as_str(op.get(f, "")) for f in all_fields):
        return []

    elems = [_banner("OPERATIVE / SURGICAL DETAILS"), _sp(3)]

    op_diag = _as_str(op.get("operation_diagnosis", ""))
    if op_diag:
        elems.append(_p("Operation Diagnosis:", S_LABEL))
        elems.append(_p(op_diag, S_BODY))
        elems.append(_sp(4))

    surgery = _as_str(op.get("surgery", ""))
    if surgery:
        elems.append(_p("Surgery Performed:", S_LABEL))
        elems.append(_p(surgery, S_BODY))
        elems.append(_sp(4))

    findings = _as_str(op.get("findings", ""))
    if findings:
        elems.append(_p("Findings:", S_LABEL))
        elems.append(_p(findings, S_BODY))
        elems.append(_sp(4))

    proc_notes = _as_str(op.get("procedure_notes", ""))
    if proc_notes:
        elems.append(_p("Procedure Details:", S_LABEL))
        elems.append(_p(proc_notes, S_BODY))
        elems.append(_sp(4))

    re_expl = _as_str(op.get("re_exploration", ""))
    if re_expl:
        elems.append(_p("Re-exploration:", S_LABEL))
        elems.append(_p(re_expl, S_BODY))
        elems.append(_sp(4))

    procs = _as_list(op.get("procedures_done", []))
    if procs:
        elems.append(_p("Procedures Done:", S_LABEL))
        for pr in procs:
            elems.append(_p(f"• {_safe(pr)}", S_BULLET))
        elems.append(_sp(4))

    post = _as_str(op.get("postoperative_status", ""))
    if post:
        elems.append(_p("Postoperative Status:", S_LABEL))
        elems.append(_p(post, S_BODY))
        elems.append(_sp(4))

    return elems


def _render_diagnosis(ds_diag) -> list:
    if not isinstance(ds_diag, dict):
        return []
    diag   = _as_str(ds_diag.get("diagnosis", ""))
    surg   = _as_str(ds_diag.get("surgery", ""))
    if not diag and not surg:
        return []

    elems = [_banner("DIAGNOSIS", colors.HexColor("#1565c0")), _sp(3)]
    if diag:
        elems.append(_p("Diagnosis:", S_LABEL))
        elems.append(_p(diag, S_BODY))
        elems.append(_sp(4))
    if surg:
        elems.append(_p("Surgery:", S_LABEL))
        elems.append(_p(surg, S_BODY))
        elems.append(_sp(4))
    return elems


def _render_course_in_hospital(course) -> list:
    if not course:
        return []

    if isinstance(course, dict):
        parts = []
        for key in ("summary", "clinical_course", "icu_course"):
            v = course.get(key, "")
            if isinstance(v, list):
                parts.extend([_as_str(x) for x in v if x])
            elif _as_str(v):
                parts.append(_as_str(v))
        for k, v in course.items():
            if k not in ("summary", "clinical_course", "icu_course") and isinstance(v, str) and v.strip():
                parts.append(v.strip())
        course = " ".join(parts)

    course = _as_str(course)
    if not course:
        return []

    # ── Clean OCR-garbled text ────────────────────────────────────────────────
    # PaddleOCR merges words on scanned pages producing runs like
    # "correctonsweregivenand" or "maintenancawas.continud".
    import re

    def _clean_ocr_course(text: str) -> str:
        # Insert space at camelCase boundaries: "wereGiven" → "were Given"
        text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
        # Dots used as word separators: "upgraded.in" → "upgraded. in"
        text = re.sub(r'([a-z])\.([a-zA-Z])', r'\1. \2', text)
        # Colons used as word separators: "done:s/o" → "done: s/o"
        text = re.sub(r'([a-z]):([a-zA-Z])', r'\1: \2', text)
        # Slash as word separator: "baby/had" → "baby / had"
        text = re.sub(r'([a-z])/([a-z])', r'\1 / \2', text)
        # Fix missing space after sentence-ending punctuation before uppercase
        text = re.sub(r'([.!?])([A-Z])', r'\1 \2', text)
        # Collapse multiple spaces
        text = re.sub(r'  +', ' ', text)
        return text.strip()

    course = _clean_ocr_course(course)

    elems = [_banner("COURSE IN THE HOSPITAL", colors.HexColor("#1a6b3c")), _sp(3)]

    sentences = re.split(r'(?<=\.)\s+(?=[A-Z])', course)
    for sent in sentences:
        sent = sent.strip()
        if sent:
            elems.append(_p(sent, S_BODY))
            elems.append(_sp(2))

    elems.append(_sp(4))
    return elems


def _render_cause_of_death(cod) -> list:
    if not cod:
        return []

    elems = [_banner("CAUSE OF DEATH", CRIMSON), _sp(3)]

    if isinstance(cod, dict):
        immediate  = (_as_str(cod.get("immediate", ""))
                      or _as_str(cod.get("immediate_cause", "")))
        antecedent = (_as_str(cod.get("antecedent", ""))
                      or _as_str(cod.get("antecedent_cause", "")))
        underlying = (_as_str(cod.get("underlying", ""))
                      or _as_str(cod.get("underlying_cause", "")))
        causes     = _as_list(cod.get("causes", []))

        if immediate or antecedent or underlying:
            pairs = []
            if immediate:
                pairs.append(("Immediate Cause of Death", immediate))
            if antecedent:
                pairs.append(("Antecedent Cause of Death", antecedent))
            if underlying:
                pairs.append(("Underlying Cause of Death", underlying))

            t = Table(
                [[_p(k, S_LABEL), _p(v, S_VAL)] for k, v in pairs],
                colWidths=[75*mm, CW - 75*mm]
            )
            t.setStyle(TableStyle([
                ("BACKGROUND",    (0, 0), (-1, -1), colors.HexColor("#fce4e4")),
                ("BACKGROUND",    (0, 0), (0, -1),  colors.HexColor("#f8bbbb")),
                ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
                ("VALIGN",        (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING",    (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ]))
            elems += [t, _sp(4)]

        elif causes:
            for c in causes:
                elems.append(_p(f"• {_safe(c)}", S_BULLET))
            elems.append(_sp(4))

    elif isinstance(cod, list):
        for c in cod:
            elems.append(_p(f"• {_safe(c)}", S_BULLET))
        elems.append(_sp(4))

    elif isinstance(cod, str) and cod.strip():
        elems.append(_p(cod, S_BODY))
        elems.append(_sp(4))

    return elems


def _render_lab_reports(lab_reports) -> list:
    lab_reports = _as_list(lab_reports)
    if not lab_reports:
        return []

    LAB_COLOR = colors.HexColor("#006064")
    elems = [_banner("LAB REPORTS / INVESTIGATIONS", LAB_COLOR), _sp(3)]

    for report in lab_reports:
        if not isinstance(report, dict):
            continue

        # Show report-level metadata if present (department, date, patient)
        report_meta = []
        for _k, _label in [("department","Department"), ("report_date","Report Date"),
                           ("bill_date","Bill Date"), ("referred_by","Referred By"),
                           ("printed_by","Printed By")]:
            _v = _as_str(report.get(_k, ""))
            if _v:
                report_meta.append((_label, _v))
        if report_meta:
            t = _kv_table(report_meta, label_w=40*mm)
            if t: elems += [t, _sp(3)]

        sections = _as_list(report.get("lab_sections", []))

        if not sections and "lab_report" in report:
            old = _as_dict(report["lab_report"])
            if old:
                sections = [{
                    "section_type": old.get("test_name", "LAB REPORT"),
                    "date_time":    (old.get("test_date", "") + " " + old.get("test_time", "")).strip(),
                    "parameters":   old.get("parameters", []),
                    "impression":   old.get("impression", ""),
                }]

        if not sections and "parameters" in report:
            sections = [{
                "section_type": "LAB REPORT",
                "date_time":    "",
                "parameters":   report.get("parameters", []),
                "impression":   report.get("impression", ""),
            }]

        for sec in sections:
            if not isinstance(sec, dict):
                continue

            sec_type  = _as_str(sec.get("section_type", "Investigation"))
            date_time = _as_str(sec.get("date_time", ""))
            header    = f"{sec_type}  —  {date_time}" if date_time else sec_type
            impression = _as_str(sec.get("impression", ""))
            params     = _as_list(sec.get("parameters", []))

            elems.append(_sub_banner(header, LAB_COLOR))

            if "X-RAY" in sec_type.upper() or "XRAY" in sec_type.upper():
                if impression:
                    elems.append(_p(impression, S_BODY))
                elems.append(_sp(4))
                continue

            if params:
                rows = [[_p(h, S_TH) for h in
                         ["Parameter", "Result", "Unit", "Normal Range", "Status"]]]
                for param in params:
                    if not isinstance(param, dict):
                        continue
                    result_val = _as_str(param.get("result", "") or param.get("value", ""))
                    if not result_val or result_val.lower() in ("null", ".-.", ""):
                        continue
                    status = _as_str(param.get("status", ""))
                    val_style = S_SMALL
                    if status.lower() == "high":
                        val_style = _style("VHIGH", fontName="Helvetica-Bold",
                                           fontSize=7.5, textColor=colors.HexColor("#b71c1c"))
                    elif status.lower() == "low":
                        val_style = _style("VLOW", fontName="Helvetica-Bold",
                                           fontSize=7.5, textColor=colors.HexColor("#1565c0"))

                    rows.append([
                        _p(_as_str(param.get("name", "") or param.get("parameter", "")), S_SMALLB),
                        Paragraph(_safe(result_val), val_style),
                        _p(_as_str(param.get("unit", "")),         S_SMALL),
                        _p(_as_str(param.get("normal_range", "")), S_SMALL),
                        _p(status.title(),                          S_SMALL),
                    ])

                if len(rows) > 1:
                    cws = [55*mm, 30*mm, 25*mm, 40*mm, CW-150*mm]
                    t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                    t.setStyle(TableStyle([
                        ("GRID",           (0,0), (-1,-1), 0.3, GREY_LINE),
                        ("BACKGROUND",     (0,0), (-1,0),  LAB_COLOR),
                        ("ROWBACKGROUNDS", (0,1), (-1,-1), [WHITE, ROW_ALT]),
                        ("VALIGN",         (0,0), (-1,-1), "TOP"),
                        ("TOPPADDING",     (0,0), (-1,-1), 3),
                        ("BOTTOMPADDING",  (0,0), (-1,-1), 3),
                        ("LEFTPADDING",    (0,0), (-1,-1), 4),
                    ]))
                    elems += [t, _sp(4)]

            if impression and "X-RAY" not in sec_type.upper():
                elems.append(_p(f"Impression: {impression}", S_SMALL))
                elems.append(_sp(3))

        elems.append(_sp(3))

    return elems


def _render_document_metadata(meta) -> list:
    if not isinstance(meta, dict) or not any(meta.values()):
        return []

    elems = [_banner("DOCUMENT INFORMATION", SLATE_HDR), _sp(3)]

    pairs = [
        ("Started By",    _as_str(meta.get("started_by", ""))),
        ("Started On",    _as_str(meta.get("started_on", ""))),
        ("Approved By",   _as_str(meta.get("approved_by", ""))),
        ("Approved On",   _as_str(meta.get("approved_on", ""))),
        ("Printed By",    _as_str(meta.get("printed_by", ""))),
        ("Printed On",    _as_str(meta.get("printed_on", ""))),
    ]
    pairs = [(k, v) for k, v in pairs if v]
    if pairs:
        t = _kv_table(pairs, label_w=40*mm)
        if t:
            elems += [t, _sp(3)]

    icd = _as_str(meta.get("icd_coding_note", ""))
    if icd:
        elems.append(_p(icd, _style("ICD", fontName="Helvetica-Oblique",
                                    fontSize=7.5, textColor=colors.HexColor("#555555"))))
        elems.append(_sp(3))

    return elems


def _render_investigations(inv_list) -> list:
    inv_list = [x for x in _as_list(inv_list)
                if isinstance(x, dict) and any(v for v in x.values() if v)]
    if not inv_list:
        return []
    elems = [_banner("INVESTIGATIONS (by date)", BLUE_MID), _sp(3)]
    for entry in inv_list:
        if not isinstance(entry, dict):
            elems.append(_p(_safe(entry), S_BODY))
            continue
        date = _as_str(entry.get("date", ""))
        for inv in _as_list(entry.get("investigations", [])):
            if not isinstance(inv, dict):
                continue
            name  = _as_str(inv.get("investigation_name", "Investigation"))
            label = f"{name}  —  Date: {date}" if date else name
            elems.append(_sub_banner(label))
            params = _as_list(inv.get("parameters", []))
            if params:
                rows = [[_p("Parameter", S_TH), _p("Value", S_TH),
                         _p("Normal Range", S_TH)]]
                for p in params:
                    if isinstance(p, dict):
                        rows.append([
                            _p(p.get("parameter", ""), S_SMALLB),
                            _p(_safe(p.get("value", "")), S_SMALL),
                            _p(_safe(p.get("normal_range", "")), S_SMALL),
                        ])
                elems.append(_data_table(rows, [60*mm, 30*mm, CW-90*mm]))
            elems.append(_sp(5))
    elems.append(_sp(3))
    return elems


def _render_prescriptions(prescriptions) -> list:
    prescriptions = _as_list(prescriptions)
    if not prescriptions:
        return []
    AMBER2 = colors.HexColor("#e65100")
    elems = [_banner("NARCOTIC / CONTROL DRUG PRESCRIPTIONS", AMBER2), _sp(2)]
    rows = [[_p(h, S_TH) for h in [
        "Rx #", "Date", "Dept.", "Drug Name", "Prescribed", "Issued", "Freq.", "Route"
    ]]]
    for rx in prescriptions:
        if not isinstance(rx, dict):
            rows.append([_p(_safe(rx), S_SMALL)] + [_p("", S_SMALL)] * 7)
            continue
        rows.append([
            _p(_as_str(rx.get("prescription_number", "")), S_SMALL),
            _p(_as_str(rx.get("date", "")),                S_SMALL),
            _p(_as_str(rx.get("department", "")),          S_SMALL),
            _p(_as_str(rx.get("drug_name", "")),           S_SMALLB),
            _p(_as_str(rx.get("prescribed_dosage", "")),   S_SMALL),
            _p(_as_str(rx.get("issued_dosage", "")),       S_SMALL),
            _p(_as_str(rx.get("frequency", "")),           S_SMALL),
            _p(_as_str(rx.get("route", "")),               S_SMALL),
        ])
    cws = [13*mm, 16*mm, 18*mm, 40*mm, 22*mm, 20*mm, 18*mm, CW - 147*mm]
    t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
    t.setStyle(TableStyle([
        ("GRID",           (0,0), (-1,-1), 0.3, GREY_LINE),
        ("BACKGROUND",     (0,0), (-1,0),  AMBER2),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [WHITE, ROW_ALT]),
        ("VALIGN",         (0,0), (-1,-1), "TOP"),
        ("TOPPADDING",     (0,0), (-1,-1), 4),
        ("BOTTOMPADDING",  (0,0), (-1,-1), 4),
        ("LEFTPADDING",    (0,0), (-1,-1), 4),
    ]))
    elems += [t, _sp(6)]
    return elems


def _render_doctor_notes(notes_data) -> list:
    """
    Render DOCTOR NOTES — one entry per date/time block.
    Shows: Date & Time | Dept | raw handwritten note text | Sign
    Handles both structured (old) and raw_note (new) formats.
    """
    notes_data = _as_list(notes_data)
    if not notes_data:
        return []
    elems = [_banner("DOCTOR'S NOTES"), _sp(3)]

    for entry in notes_data:
        if not isinstance(entry, dict):
            elems.append(_p(_safe(entry), S_BODY))
            continue

        # Support both formats:
        # New: {"doctor_notes": [{"date_time":..., "dept":..., "raw_note":..., "sign":...}]}
        # Old: {"doctor_notes": [{"date":..., "raw_note":..., "treatment_plan":...}]}
        notes_list = _as_list(entry.get("doctor_notes", []))
        if not notes_list:
            # Flat structure — treat entry itself as a note
            notes_list = [entry]

        for note in notes_list:
            if not isinstance(note, dict):
                elems.append(_p(_safe(note), S_BODY))
                continue

            # Header: Date & Time + Dept
            date_time = _as_str(note.get("date_time") or note.get("date", ""))
            dept      = _as_str(note.get("dept") or note.get("department", ""))
            sign      = _as_str(note.get("sign", ""))

            header_parts = []
            if date_time: header_parts.append(f"Date & Time: {date_time}")
            if dept:      header_parts.append(f"Dept: {dept}")
            if sign:      header_parts.append(f"Sign: {sign}")

            if header_parts:
                elems.append(_p("  |  ".join(header_parts), S_SMALLB))

            # Raw note — primary field (new format)
            raw = _as_str(note.get("raw_note", ""))
            if raw:
                for line in raw.split("\n"):
                    line = line.strip()
                    if line:
                        elems.append(_p(line, S_BODY))
                elems.append(_sp(4))
                continue

            # Fallback: old structured format
            # clinical_problems / diagnosis
            for field in ("diagnosis", "clinical_problems"):
                items = _as_list(note.get(field, []))
                if items:
                    for item in items:
                        txt = _flatten(item) if isinstance(item, dict) else _safe(item)
                        elems.append(_p(f"• {txt}", S_BULLET))

            # vitals
            vitals = note.get("vitals", {})
            if isinstance(vitals, dict) and any(vitals.values()):
                v_parts = [f"{k.replace('_',' ').title()}: {v}"
                           for k, v in vitals.items() if v]
                if v_parts:
                    elems.append(_p("  |  ".join(v_parts), S_SMALL))

            # treatment_plan / antibiotics / other_notes
            for field in ("treatment_plan", "fluid_management"):
                for item in _as_list(note.get(field, [])):
                    txt = _flatten(item) if isinstance(item, dict) else _safe(item)
                    if txt: elems.append(_p(f"• {txt}", S_BULLET))

            for ab in _as_list(note.get("antibiotics", [])):
                if isinstance(ab, dict):
                    txt = f"{ab.get('drug','')} Day {ab.get('day','')}"
                else:
                    txt = _safe(ab)
                if txt.strip(): elems.append(_p(f"• {txt}", S_BULLET))

            other = _as_str(note.get("other_notes", ""))
            if other:
                for line in other.split("\n"):
                    if line.strip():
                        elems.append(_p(line.strip(), S_BODY))

            elems.append(_sp(4))

    elems.append(_sp(4))
    return elems


def _render_ventilator_bundle(bundles) -> list:
    bundles = _as_list(bundles)
    if not bundles:
        return []
    elems = [_banner("VENTILATOR / INTUBATION BUNDLE"), _sp(3)]
    for bundle in bundles:
        if not isinstance(bundle, dict):
            continue
        ins = _as_dict(bundle.get("initial_insertion", {}))
        rem = _as_dict(bundle.get("removal_details", {}))
        elems.append(_sub_banner("Intubation Details"))
        pairs = [
            ("Insertion Type",             _dget(ins, "insertion_type")),
            ("Done By",                    _dget(ins, "insertion_done_by")),
            ("Date of Placement",          _dget(ins, "date_of_placement")),
            ("Tube Size",                  _dget(ins, "tube_size")),
            ("No. of Attempts",            _dget(ins, "no_of_attempts")),
            ("Event Type",                 _dget(ins, "event_type")),
            ("Reason for Intubation",      _dget(ins, "reason_for_intubation")),
            ("Patient in Supine Position", _dget(ins, "patient_in_supine_position_neck_flexed")),
            ("Aseptic Technique",          _dget(ins, "aseptic_technique_followed")),
            ("Sterile Equipment",          _dget(ins, "sterile_equipment_used")),
            ("Handwash After Procedure",   _dget(ins, "handwash_after_procedure")),
            ("Mouth Inspection",           _dget(ins, "mouth_inspection_oral_suction")),
            ("Waste Discarded",            _dget(ins, "waste_discarded_appropriately")),
            ("Removed By",                 _dget(rem, "removed_by")),
            ("Removal Date",               _dget(rem, "removed_date")),
        ]
        t = _kv_table(pairs, label_w=65*mm)
        if t:
            elems += [t, _sp(4)]
        for day_entry in _as_list(bundle.get("maintenance_bundle", [])):
            if not isinstance(day_entry, dict):
                continue
            items_raw = _as_list(day_entry.get("checklist_items", []))
            has_data  = any(
                isinstance(i, dict) and
                _as_str(i.get("morning","") or i.get("evening","") or i.get("night","")).upper()
                in ("YES","NO","Y","N")
                for i in items_raw
            )
            if not has_data:
                continue
            date_label = _as_str(day_entry.get("date", ""))
            day_label  = _as_str(day_entry.get("day", ""))
            header_txt = f"Maintenance Bundle — {date_label}  ({day_label})" if day_label else f"Maintenance Bundle — {date_label}"
            elems.append(_sub_banner(header_txt))
            rows = [[_p("Care Item", S_TH), _p("Morning", S_TH), _p("Evening", S_TH), _p("Night", S_TH)]]
            for item in items_raw:
                if not isinstance(item, dict):
                    continue
                m = _as_str(item.get("morning",""))
                e = _as_str(item.get("evening",""))
                n = _as_str(item.get("night",""))
                def _yn(val):
                    return _p(val, S_SMALLB) if val.upper() == "NO" else _p(val, S_SMALL)
                rows.append([_p(item.get("item",""), S_SMALL), _yn(m), _yn(e), _yn(n)])
            t = Table(rows, colWidths=[CW-54*mm, 18*mm, 18*mm, 18*mm], splitByRow=True)
            t.setStyle(TableStyle([
                ("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                ("BACKGROUND",(0,0),(-1,0),BLUE_MID),
                ("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                ("TOPPADDING",(0,0),(-1,-1),3),("BOTTOMPADDING",(0,0),(-1,-1),3),
                ("LEFTPADDING",(0,0),(-1,-1),5),
                ("ALIGN",(1,0),(-1,-1),"CENTER"),
                ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
            ]))
            elems += [t, _sp(5)]
    elems.append(_sp(4))
    return elems



def _render_investigation_result_charts(charts_list) -> list:
    """Render INVESTIGATION RESULT CHART — grid of lab parameters × dates."""
    import re as _re

    charts_list = _as_list(charts_list)
    if not charts_list:
        return []
    elems = [_banner("INVESTIGATION RESULT CHART", colors.HexColor("#1a6b3c")), _sp(3)]

    # Values to treat as empty (no data)
    _SKIP_VALUES = {"non reactive", "non-reactive", "", "-", "--", "nil", "n/a",
                    "na", "not done", "nd", "0"}

    def _is_real_value(v):
        return v.lower().strip() not in _SKIP_VALUES

    def _fix_date(d):
        """Normalize date for display — keep DD/MM/YY format as written."""
        return str(d).strip()  # Display exactly as Qwen extracted it

    # Collect all unique dates and params across all chart pages
    all_dates_ordered = []
    all_params = {}  # param_name → {date → value}

    for chart in charts_list:
        if not isinstance(chart, dict):
            continue

        # Handle critical results (OTHER INVESTIGATION RESULT page)
        crit = _as_list(chart.get("critical_results", []))
        if crit:
            elems.append(_p("Critical Results Reporting", S_SMALLB))
            elems.append(_sp(2))
            has_crit = False
            for box in crit:
                if not isinstance(box, dict): continue
                cr = _as_str(box.get("critical_result","")).strip()
                if not cr: continue
                has_crit = True
                elems.append(_p(
                    f"Box {box.get('box_no','')}: {cr}  |  "
                    f"Received by: {box.get('received_by','')}  |  "
                    f"Date/Time: {box.get('date','')} {box.get('time','')}  |  "
                    f"Action: {box.get('action_taken','')}",
                    S_SMALL))
            if not has_crit:
                elems.append(_p("No critical results recorded.", S_SMALL))
            elems.append(_sp(3))
            continue

        for result in _as_list(chart.get("results", [])):
            raw_date = _as_str(result.get("date", "")).strip()
            date = _fix_date(raw_date) if raw_date else ""
            if date and date not in all_dates_ordered:
                all_dates_ordered.append(date)
            for param in _as_list(result.get("parameters", [])):
                name  = _as_str(param.get("name", "")).strip()
                value = _as_str(param.get("value", "")).strip()
                if name and value and _is_real_value(value):
                    if name not in all_params:
                        all_params[name] = {}
                    if date:
                        all_params[name][date] = value

    if not all_params:
        elems.append(_p("No investigation data extracted.", S_SMALL))
        elems.append(_sp(4))
        return elems

    # Sort dates chronologically
    def _date_key(d):
        m = _re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", d)
        if m:
            day, mon, yr = m.groups()
            yr_4 = ("20" + yr) if len(yr) == 2 else yr
            return f"{yr_4}-{mon.zfill(2)}-{day.zfill(2)}"
        return d
    all_dates_ordered.sort(key=_date_key)

    # Build table in chunks of MAX_DATE_COLS per row to fit A4 landscape
    MAX_DATE_COLS = 6
    for chunk_start in range(0, max(1, len(all_dates_ordered)), MAX_DATE_COLS):
        date_chunk = all_dates_ordered[chunk_start:chunk_start + MAX_DATE_COLS]

        # Only include params that have at least one real value in this chunk
        chunk_params = {
            name: vals for name, vals in all_params.items()
            if any(_is_real_value(vals.get(d, "")) for d in date_chunk)
        }
        if not chunk_params:
            continue

        # Header row
        header = [_p("Parameter", S_TH)] + [_p(d, S_TH) for d in date_chunk]
        rows = [header]

        for param_name, date_vals in chunk_params.items():
            row = [_p(param_name, S_SMALL)]
            for d in date_chunk:
                val = date_vals.get(d, "")
                row.append(_p(val if _is_real_value(val) else "", S_SMALL))
            rows.append(row)

        if len(rows) <= 1:
            continue

        # Column widths
        param_w = 42 * mm
        date_w  = (CW - param_w) / max(len(date_chunk), 1)
        cws = [param_w] + [date_w] * len(date_chunk)
        elems.append(_data_table(rows, cws))
        elems.append(_sp(4))

    return elems


def _render_nurse_progress(notes_list) -> list:
    notes_list = _as_list(notes_list)
    if not notes_list:
        return []
    elems = [_banner("NURSING PROGRESS NOTES"), _sp(2)]
    for entry in notes_list:
        if not isinstance(entry, dict):
            continue
        period = _as_str(entry.get("summary_period", ""))
        if period:
            elems.append(_p(f"Period: {_safe(period)}", S_BODY))
            elems.append(_sp(2))
        rows = [[_p("Date", S_TH), _p("Time", S_TH), _p("Nurse", S_TH), _p("Notes", S_TH)]]
        for note in _as_list(entry.get("progress_notes", [])):
            if not isinstance(note, dict):
                continue
            note_lines = _as_list(note.get("notes", []))
            note_text  = "\n".join(f"• {_safe(n)}" for n in note_lines)
            rows.append([
                _p(note.get("documented_on", ""), S_SMALL),
                _p(note.get("time", ""),          S_SMALL),
                _p(note.get("documented_by", ""), S_SMALLB),
                _p(note_text,                     S_SMALL),
            ])
        cws = [25*mm, 15*mm, 30*mm, CW-70*mm]
        elems.append(_data_table(rows, cws))
        elems.append(_sp(5))
    elems.append(_sp(3))
    return elems


def _render_nursing_care_plans(care_plans_list) -> list:
    care_plans_list = _as_list(care_plans_list)
    if not care_plans_list:
        return []
    elems = [_banner("NURSING CARE PLAN", TEAL_HDR), _sp(3)]
    for entry in care_plans_list:
        if not isinstance(entry, dict):
            continue
        period = _as_str(entry.get("summary_period", ""))
        if period:
            elems.append(_p(f"24Hr Summary Period: {_safe(period)}", S_BODY))
            elems.append(_sp(3))
        care_plans = _as_list(entry.get("care_plans", []))
        if not care_plans:
            continue
        col_widths = [28*mm, 42*mm, 42*mm, 35*mm, 30*mm]
        rows = [[_p(h, S_TH) for h in
                 ["Documented By / Date", "Assessment", "Intervention", "Rationale", "Evaluation"]]]
        for cp in care_plans:
            if not isinstance(cp, dict):
                continue
            by   = _as_str(cp.get("documented_by", ""))
            on   = _as_str(cp.get("documented_on", ""))
            by_on = f"{by}\n{on}" if by or on else ""
            rows.append([
                _p(by_on,                    S_SMALLB),
                _p(cp.get("assessment",""),  S_SMALL),
                _p(cp.get("intervention",""),S_SMALL),
                _p(cp.get("rationale",""),   S_SMALL),
                _p(cp.get("evaluation",""),  S_SMALL),
            ])
        t = Table(rows, colWidths=col_widths, repeatRows=1, splitByRow=True)
        t.setStyle(TableStyle([
            ("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
            ("BACKGROUND",(0,0),(-1,0),TEAL_HDR),
            ("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
            ("VALIGN",(0,0),(-1,-1),"TOP"),
            ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
            ("LEFTPADDING",(0,0),(-1,-1),4),("RIGHTPADDING",(0,0),(-1,-1),4),
        ]))
        elems += [t, _sp(6)]
    return elems


def _render_nursing_assessment(assessments) -> list:
    assessments = _as_list(assessments)
    if not assessments:
        return []
    elems = [_banner("NURSING INITIAL ASSESSMENT", PURPLE_HDR), _sp(3)]
    for a in assessments:
        if not isinstance(a, dict):
            continue
        rd = _as_dict(a.get("receiving_details", a.get("receiving_patient", {})))
        rp = [
            ("Received Via",         _dget(rd,"received_via") or _dget(rd,"mode")),
            ("Date / Time",          _dget(rd,"receiving_date_time") or _dget(rd,"doc_date")),
            ("Duty Doctor",          _dget(rd,"duty_doctor")),
            ("Handing of Valuables", _as_str(a.get("handing_of_valuables",""))),
        ]
        rp_filtered = [(k,v) for k,v in rp if v]
        if rp_filtered:
            elems.append(_sub_banner("Receiving Details"))
            t = _kv_table(rp_filtered, label_w=55*mm)
            if t: elems += [t, _sp(4)]
        vt  = _as_dict(a.get("vitals", {}))
        vitals_pairs = [
            ("Blood Pressure",       _dget(vt,"blood_pressure") or _as_str(a.get("blood_pressure",""))),
            ("SpO2",                 _dget(vt,"spo2") or _as_str(a.get("spo2",""))),
            ("Level of Consc.",      _dget(vt,"level_of_consciousness") or _as_str(a.get("level_of_consciousness",""))),
            ("Heart Rate",           _dget(vt,"heart_rate") or _as_str(a.get("heart_rate",""))),
            ("Temperature",          _dget(vt,"temperature") or _as_str(a.get("temperature",""))),
            ("Respiratory Rate",     _dget(vt,"respiratory_rate") or _as_str(a.get("respiratory_rate",""))),
            ("Weight",               _dget(vt,"weight") or _as_str(a.get("weight",""))),
            ("Height",               _dget(vt,"height") or _as_str(a.get("height",""))),
            ("BMI",                  _dget(vt,"bmi_category") or _as_str(a.get("bmi_category",""))),
        ]
        v_filtered = [(k,v) for k,v in vitals_pairs if v]
        if v_filtered:
            elems.append(_sub_banner("Vitals"))
            vital_rows = []
            for i in range(0, len(v_filtered), 2):
                l, lv = v_filtered[i]
                r, rv = v_filtered[i+1] if i+1 < len(v_filtered) else ("","")
                vital_rows.append([_p(l,S_LABEL),_p(lv,S_VAL),_p(r,S_LABEL),_p(rv,S_VAL)])
            cw = CW/4
            t = Table(vital_rows, colWidths=[cw*0.82,cw*1.18,cw*0.82,cw*1.18], splitByRow=True)
            t.setStyle(TableStyle([
                ("BACKGROUND",(0,0),(-1,-1),BLUE_LITE),("BACKGROUND",(0,0),(0,-1),LABEL_BG),
                ("BACKGROUND",(2,0),(2,-1),LABEL_BG),("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                ("VALIGN",(0,0),(-1,-1),"TOP"),
                ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                ("LEFTPADDING",(0,0),(-1,-1),5),
            ]))
            elems += [t, _sp(4)]
        asmt = _as_dict(a.get("assessment", {}))
        def _af(key):
            return _as_str(a.get(key,"")) or _dget(asmt, key)
        # Helper: skip NA/N/A values in PDF (they mean "not on this page")
        _NA_SKIP = {"na", "n/a", "nil", "-", "--"}
        def _af_clean(key):
            v = _as_str(a.get(key,"")) or _dget(asmt, key)
            return "" if v.strip().lower() in _NA_SKIP else v
        assess_pairs = [
            ("Orientation to Patient",_af_clean("orientation_to_patient")),
            ("Speech",_af_clean("speech")),
            ("Impairment/Disability",_af_clean("impairment_disability")),
            ("Ability to Eat",_af_clean("ability_to_eat")),
            ("Ability to Bath",_af_clean("ability_to_bath")),
            ("Allergies",_af_clean("allergies_adverse_reactions")),
            ("Medication Reconciliation",_af_clean("medication_reconciliation")),
            ("Previous Medication Source",_af_clean("source_of_previous_medication")),
            ("Sleeping Pattern",_af_clean("sleeping_pattern")),
            ("Respiration/Breathing",_af_clean("respiration_breathing_pattern")),
            ("GI Condition",_af_clean("gastrointestinal_condition")),
            ("Bowel",_af_clean("bowel")),
            ("Bladder",_af_clean("bladder")),
            ("Skin",_af_clean("skin")),
            ("Pressure Sore",_af_clean("pressure_sore")),
            ("Fluid Intake",_af_clean("fluid_intake_process")),
            ("Appetite",_af_clean("appetite")),
            ("Diet",_af_clean("diet")),
            ("Intake Mode",_af_clean("intake_mode")),
            ("Coping Mechanism",_af_clean("coping_mechanism")),
            ("Family Needs",_af_clean("family_needs")),
            ("Spiritual Needs",_af_clean("spiritual_needs")),
            ("Language Spoken",_af_clean("language_spoken")),
            ("Pain Assessment",_af_clean("pain_assessment")),
        ]
        a_filtered = [(k,v) for k,v in assess_pairs if v]
        if a_filtered:
            elems.append(_sub_banner("Assessment"))
            t = _kv_table(a_filtered, label_w=60*mm)
            if t: elems += [t, _sp(4)]
        cb = _as_str(a.get("completed_by",""))
        ct = _as_str(a.get("task_completed_time",""))
        if cb or ct:
            elems.append(_sub_banner("Completed By"))
            t = _kv_table([("Staff",cb),("Time",ct)], label_w=40*mm)
            if t: elems += [t, _sp(4)]
        elems.append(_sp(6))
    return elems


def _render_iv_infusion_charts(charts_list) -> list:
    charts_list = _as_list(charts_list)
    if not charts_list:
        return []
    AMBER_DARK = colors.HexColor("#e65100")
    elems = [_banner("IV FLUIDS & MEDICATION INFUSION CHART", AMBER_DARK), _sp(3)]
    for chart in charts_list:
        if not isinstance(chart, dict):
            continue
        iv_fluids = _as_list(chart.get("iv_fluids", []))
        if iv_fluids:
            elems.append(_sub_banner("IV Fluids", AMBER_DARK))
            rows = [[_p(h,S_TH) for h in ["Date","IV Fluid","ML/HR","Drops/Min","Start","End","Nurse"]]]
            for f in iv_fluids:
                if not isinstance(f, dict): continue
                rows.append([_p(f.get("date",""),S_SMALL),_p(f.get("fluid_name",""),S_SMALLB),
                             _p(f.get("ml_per_hr",""),S_SMALL),_p(f.get("drops_per_min",""),S_SMALL),
                             _p(f.get("start_time",""),S_SMALL),_p(f.get("end_time",""),S_SMALL),
                             _p(f.get("nurse_sign",""),S_SMALL)])
            elems += [_data_table(rows,[20*mm,50*mm,18*mm,20*mm,20*mm,20*mm,CW-148*mm]), _sp(4)]
        iv_meds = _as_list(chart.get("iv_medications", []))
        if iv_meds:
            elems.append(_sub_banner("IV Medications", AMBER_DARK))
            rows = [[_p(h,S_TH) for h in ["Date","Medication","ML/HR","Drops/Min","Start","End","Nurse"]]]
            for m in iv_meds:
                if not isinstance(m, dict): continue
                rows.append([_p(m.get("date",""),S_SMALL),_p(m.get("medication_name",""),S_SMALLB),
                             _p(m.get("ml_per_hr",""),S_SMALL),_p(m.get("drops_per_min",""),S_SMALL),
                             _p(m.get("start_time",""),S_SMALL),_p(m.get("end_time",""),S_SMALL),
                             _p(m.get("nurse_sign",""),S_SMALL)])
            elems += [_data_table(rows,[20*mm,50*mm,18*mm,20*mm,20*mm,20*mm,CW-148*mm]), _sp(4)]
    elems.append(_sp(4))
    return elems


def _render_grbs_charts(charts_list) -> list:
    """
    Renders GRBS chart on LANDSCAPE pages so all 15 columns fit without overflow.
    Switches to landscape before the table and back to portrait after.
    """
    charts_list = _as_list(charts_list)
    if not charts_list:
        return []

    # Check if there are any readings at all
    total = sum(
        len(_as_list(c.get("grbs_readings", [])))
        for c in charts_list if isinstance(c, dict)
    )
    if not total:
        return []

    TEAL_DARK = colors.HexColor("#004d40")

    # ── Landscape content width: A4 rotated = 297mm wide, minus margins ──────
    LW, LH = landscape(A4)
    CW_L = LW - 2 * L_MARGIN   # ~273mm

    # ── Styles (slightly larger font since we have more space) ────────────────
    S_GH  = _style("GH",  fontName="Helvetica-Bold", fontSize=7.5, textColor=WHITE, leading=10)
    S_GD  = _style("GD",  fontName="Helvetica",      fontSize=7.5, leading=10)
    S_GDB = _style("GDB", fontName="Helvetica-Bold", fontSize=7.5, leading=10)

    def _gp(text, st=S_GD):
        return Paragraph(_safe(text), st)

    # ── Column widths summing to CW_L ─────────────────────────────────────────
    # 15 columns across 273mm
    cws = [
        10*mm,          # S.No
        20*mm,          # Date
        12*mm,          # Time
        12*mm,          # GRBS Value
        16*mm,          # Diet
        16*mm,          # Meal Status
        38*mm,          # Informed To  (doctor name)
        14*mm,          # Urine Sugar
        14*mm,          # Ketones
        28*mm,          # Remarks
        18*mm,          # Medication Advice
        16*mm,          # Instruction
        18*mm,          # Administered By
        22*mm,          # Submitted By
        CW_L - 254*mm,  # Source (~19mm)
    ]

    headers = [
        "S.No", "Date", "Time", "GRBS\nValue", "Diet",
        "Meal\nStatus", "Informed To", "Urine\nSugar", "Ketones",
        "Remarks", "Medication\nAdvice", "Instruction",
        "Administered\nBy", "Submitted By", "Source"
    ]

    # ── Switch to landscape, build banner + table, switch back ────────────────
    elems = [
        NextPageTemplate("landscape"),
        PageBreak(),
        _banner_cw("BLOOD SUGAR MONITORING — GRBS CHART", TEAL_DARK, CW_L),
        _sp(3),
        _p(f"Total readings: {total}", S_SMALL),
        _sp(3),
    ]

    for chart in charts_list:
        if not isinstance(chart, dict):
            continue
        readings = _as_list(chart.get("grbs_readings", []))
        if not readings:
            continue

        rows = [[_gp(h, S_GH) for h in headers]]

        for r in readings:
            if not isinstance(r, dict):
                continue
            grbs_val = _as_str(r.get("grbs_value", ""))
            try:
                gv = float(grbs_val)
                gstyle = _style("GRED2", fontName="Helvetica-Bold", fontSize=7.5,
                                textColor=colors.HexColor("#b71c1c")) \
                         if gv < 70 or gv > 300 else S_GD
            except Exception:
                gstyle = S_GD

            rows.append([
                _gp(_as_str(r.get("sno",               "")),),
                _gp(_as_str(r.get("date",              "")),),
                _gp(_as_str(r.get("time",              "")),),
                Paragraph(_safe(grbs_val), gstyle),
                _gp(_as_str(r.get("diet",              "")),),
                _gp(_as_str(r.get("meal_status",       "")),),
                _gp(_as_str(r.get("informed_to",       "")),),
                _gp(_as_str(r.get("urine_sugar",       "")),),
                _gp(_as_str(r.get("ketones",           "")),),
                _gp(_as_str(r.get("remarks",           "")),),
                _gp(_as_str(r.get("medication_advice", "")),),
                _gp(_as_str(r.get("instruction",       "")),),
                _gp(_as_str(r.get("administered_by",   "")),),
                _gp(_as_str(r.get("submitted_by",      "")), S_GDB),
                _gp(_as_str(r.get("source",            "")),),
            ])

        t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
        t.setStyle(TableStyle([
            ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
            ("BACKGROUND",    (0, 0), (-1,  0), TEAL_DARK),
            ("ROWBACKGROUNDS",(0, 1), (-1, -1), [WHITE, ROW_ALT]),
            ("VALIGN",        (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING",    (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING",   (0, 0), (-1, -1), 3),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 3),
            ("ALIGN",         (0, 0), (3,  -1), "CENTER"),
        ]))
        elems += [t, _sp(6)]

    # Switch back to portrait for remaining sections
    elems += [
        NextPageTemplate("portrait"),
        PageBreak(),
    ]
    return elems


def _banner_cw(title: str, color=NAVY, cw=None) -> Table:
    """Banner with explicit content width (for landscape pages)."""
    if cw is None:
        cw = CW
    t = Table([[_p(title, S_SEC)]], colWidths=[cw])
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), color),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
    ]))
    return t


def _kv_table_cw(pairs: list, cw: float, label_w=60*mm):
    """kv_table with explicit content width (for landscape pages)."""
    rows = [
        [_p(k, S_LABEL), _p(v, S_VAL)]
        for k, v in pairs if _safe(v)
    ]
    if not rows:
        return None
    t = Table(rows, colWidths=[label_w, cw - label_w], splitByRow=True)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), BLUE_LITE),
        ("BACKGROUND",    (0, 0), (0, -1),  LABEL_BG),
        ("GRID",          (0, 0), (-1, -1), 0.3, GREY_LINE),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
    ]))
    return t


def _render_iabp_charts(charts_list) -> list:
    """Render IABP (Intra Aortic Balloon Pump) Monitoring Chart."""
    charts_list = [c for c in (charts_list or []) if isinstance(c, dict)]
    if not charts_list:
        return []
    IABP_COLOR = colors.HexColor("#4a148c")
    elems = [_banner("INTRA AORTIC BALLOON PUMP MONITORING (IABP) CHART", IABP_COLOR), _sp(3)]

    for chart in charts_list:
        # Header info
        hdr = [
            ("Month",  _as_str(chart.get("month", ""))),
            ("Date",   _as_str(chart.get("date", ""))),
            ("Unit",   _as_str(chart.get("unit", ""))),
        ]
        t = _kv_table([(k, v) for k, v in hdr if v])
        if t: elems += [t, _sp(3)]

        # Readings table
        readings = [r for r in _as_list(chart.get("readings", []))
                    if isinstance(r, dict) and _as_str(r.get("time", ""))]
        if readings:
            headers = ["Time", "Sys BP", "Dia BP", "Aug BP", "Aug", "Ratio",
                       "Trigger", "Pedal M", "Pedal D", "Pedal P/A",
                       "ACT", "Platelet"]
            rows = [[_p(h, S_TH) for h in headers]]
            for r in readings:
                rows.append([
                    _p(_as_str(r.get("time",                    "")), S_SMALLB),
                    _p(_as_str(r.get("systolic_bp",             "")), S_SMALL),
                    _p(_as_str(r.get("diastolic_bp",            "")), S_SMALL),
                    _p(_as_str(r.get("augmented_bp",            "")), S_SMALL),
                    _p(_as_str(r.get("augmentation",            "")), S_SMALL),
                    _p(_as_str(r.get("ratio",                   "")), S_SMALL),
                    _p(_as_str(r.get("trigger",                 "")), S_SMALL),
                    _p(_as_str(r.get("pedal_pulse_manual",      "")), S_SMALL),
                    _p(_as_str(r.get("pedal_pulse_doppler",     "")), S_SMALL),
                    _p(_as_str(r.get("pedal_pulse_present_absent","")),S_SMALL),
                    _p(_as_str(r.get("act_readings",            "")), S_SMALL),
                    _p(_as_str(r.get("platelet_count",          "")), S_SMALL),
                ])
            if len(rows) > 1:
                # Fit 12 columns into available width
                cws = [14*mm, 13*mm, 13*mm, 13*mm, 13*mm, 12*mm,
                       16*mm, 13*mm, 13*mm, 16*mm, 13*mm, 14*mm]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0,0),(-1,-1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0,0),(-1, 0), IABP_COLOR),
                    ("ROWBACKGROUNDS", (0,1),(-1,-1), [WHITE, ROW_ALT]),
                    ("VALIGN",         (0,0),(-1,-1), "MIDDLE"),
                    ("ALIGN",          (1,0),(-1,-1), "CENTER"),
                    ("TOPPADDING",     (0,0),(-1,-1), 2),
                    ("BOTTOMPADDING",  (0,0),(-1,-1), 2),
                    ("LEFTPADDING",    (0,0),(-1,-1), 3),
                ]))
                elems += [t, _sp(4)]
        elems.append(_sp(6))
    return elems


def _render_intensive_care_charts(charts_list) -> list:
    """Render INTENSIVE CARE CHART (ICU hourly monitoring form)."""
    charts_list = [c for c in (charts_list or []) if isinstance(c, dict)]
    if not charts_list:
        return []
    ICC_COLOR = colors.HexColor("#b71c1c")
    elems = [_banner("INTENSIVE CARE CHART", ICC_COLOR), _sp(3)]

    for chart in charts_list:
        # Patient / header info
        hdr = [
            ("IP / UMR No.",     _as_str(chart.get("ip_no",""))),
            ("DOA",              _as_str(chart.get("doa",""))),
            ("Bed No.",          _as_str(chart.get("bed_no",""))),
            ("Consultant",       _as_str(chart.get("consultant",""))),
            ("Post-OP Day",      _as_str(chart.get("post_op_day",""))),
            ("Infection Status", _as_str(chart.get("infection_status",""))),
            ("Allergy",          _as_str(chart.get("allergy",""))),
            ("Comorbids",        _as_str(chart.get("comorbids",""))),
            ("APACHE Score",     _as_str(chart.get("apache_score",""))),
        ]
        t = _kv_table([(k,v) for k,v in hdr if v])
        if t: elems += [t, _sp(3)]

        # Investigations
        inv = _as_dict(chart.get("investigations", {}))
        inv_pairs = [(k.upper(), _as_str(v)) for k,v in inv.items() if _as_str(v)]
        if inv_pairs:
            elems.append(_sub_banner("Investigations", ICC_COLOR))
            t = _kv_table(inv_pairs, label_w=30*mm)
            if t: elems += [t, _sp(3)]

        # Hemodynamic
        hemo = _as_dict(chart.get("hemodynamic", {}))
        hemo_pairs = [
            ("Heart Rate",    _as_str(hemo.get("heart_rate_range",""))),
            ("Blood Pressure",_as_str(hemo.get("bp_range",""))),
            ("Temperature",   _as_str(hemo.get("temperature_range",""))),
        ]
        hemo_pairs = [(k,v) for k,v in hemo_pairs if v]
        if hemo_pairs:
            elems.append(_sub_banner("Hemodynamic", ICC_COLOR))
            t = _kv_table(hemo_pairs)
            if t: elems += [t, _sp(3)]

        # Respiratory
        resp = _as_dict(chart.get("respiratory", {}))
        resp_pairs = [
            ("SpO2",             _as_str(resp.get("spo2_range",""))),
            ("Ventilatory Mode", _as_str(resp.get("ventilatory_mode",""))),
            ("FiO2",             _as_str(resp.get("fio2",""))),
            ("PEEP",             _as_str(resp.get("peep",""))),
            ("Volume",           _as_str(resp.get("volume",""))),
        ]
        resp_pairs = [(k,v) for k,v in resp_pairs if v]
        if resp_pairs:
            elems.append(_sub_banner("Respiratory", ICC_COLOR))
            t = _kv_table(resp_pairs)
            if t: elems += [t, _sp(3)]

        # Neurological
        neuro = _as_dict(chart.get("neurological", {}))
        neuro_pairs = [
            ("GCS",           _as_str(neuro.get("gcs_range",""))),
            ("Pupils",        _as_str(neuro.get("pupils",""))),
            ("Sedation Score",_as_str(neuro.get("sedation_score",""))),
        ]
        neuro_pairs = [(k,v) for k,v in neuro_pairs if v]
        if neuro_pairs:
            elems.append(_sub_banner("Neurological", ICC_COLOR))
            t = _kv_table(neuro_pairs)
            if t: elems += [t, _sp(3)]

        # Fluids In
        fi = _as_dict(chart.get("fluids_in", {}))
        fi_rows = []
        for key, label in [("iv_fluids","IV Fluids"),("infusions","Infusions"),
                           ("medications","Medications"),("blood_products","Blood Products")]:
            items = _as_list(fi.get(key, []))
            items_str = " | ".join([_as_str(i) for i in items if _as_str(i)])
            if items_str: fi_rows.append((label, items_str))
        for key, label in [("oral_enteral","Oral / Enteral"),("total_in","Total In")]:
            v = _as_str(fi.get(key,""))
            if v: fi_rows.append((label, v))
        if fi_rows:
            elems.append(_sub_banner("Fluids In", ICC_COLOR))
            t = _kv_table(fi_rows)
            if t: elems += [t, _sp(3)]

        # Fluids Out
        fo = _as_dict(chart.get("fluids_out", {}))
        fo_pairs = [
            ("Urine",          _as_str(fo.get("urine",""))),
            ("Drain",          _as_str(fo.get("drain",""))),
            ("Gastric Aspirate",_as_str(fo.get("gastric_aspirate",""))),
            ("Total Out",      _as_str(fo.get("total_out",""))),
            ("Hourly Balance", _as_str(fo.get("hourly_balance",""))),
        ]
        fo_pairs = [(k,v) for k,v in fo_pairs if v]
        if fo_pairs:
            elems.append(_sub_banner("Fluids Out", ICC_COLOR))
            t = _kv_table(fo_pairs)
            if t: elems += [t, _sp(3)]

        # ABG
        abg = _as_dict(chart.get("abg", {}))
        abg_pairs = [(k.upper(), _as_str(v)) for k,v in abg.items() if _as_str(v)]
        if abg_pairs:
            elems.append(_sub_banner("ABG", ICC_COLOR))
            t = _kv_table(abg_pairs, label_w=25*mm)
            if t: elems += [t, _sp(3)]

        # Nutrition
        nut = _as_dict(chart.get("nutrition", {}))
        nut_pairs = [(k.title(), _as_str(v)) for k,v in nut.items() if _as_str(v)]
        if nut_pairs:
            elems.append(_sub_banner("Nutrition", ICC_COLOR))
            t = _kv_table(nut_pairs)
            if t: elems += [t, _sp(3)]

        # Notes
        for key, label in [("catheter_notes","Catheter Notes"),
                           ("infection_site_notes","Infection Site Notes")]:
            val = _as_str(chart.get(key,""))
            if val:
                elems.append(_sub_banner(label, ICC_COLOR))
                elems.append(_p(val, S_BODY))
                elems.append(_sp(2))

        elems.append(_sp(6))
    return elems


def _render_rt_feed_charts(charts_list) -> list:
    """Render RT/NG Feed Chart (KIMS/CND/F/12)."""
    charts_list = [c for c in (charts_list or []) if isinstance(c, dict)]
    if not charts_list:
        return []
    FEED_COLOR = colors.HexColor("#1a237e")
    elems = [_banner("RT / NG FEED CHART (KIMS/CND/F/12)", FEED_COLOR), _sp(3)]
    for chart in charts_list:
        # Header info
        hdr = [
            ("Type of Feed",           _as_str(chart.get("type_of_feed", ""))),
            ("Printed Date",           _as_str(chart.get("printed_date", ""))),
            ("Medical History",        _as_str(chart.get("medical_history", ""))),
            ("Diagnosis",              _as_str(chart.get("diagnosis", ""))),
            ("Feed Volume / Duration", _as_str(chart.get("feed_volume_duration", ""))),
            ("Total Fluid Intake",     _as_str(chart.get("total_fluid_intake", ""))),
            ("Total Calories & Proteins", _as_str(chart.get("total_calories_proteins", ""))),
            ("Remarks",                _as_str(chart.get("remarks", ""))),
            ("Dietitian",              _as_str(chart.get("dietitian", ""))),
        ]
        t = _kv_table([(k, v) for k, v in hdr if v])
        if t: elems += [t, _sp(3)]

        # Parameters
        params = _as_dict(chart.get("parameters", {}))
        param_pairs = [(k.upper(), _as_str(v)) for k, v in params.items() if _as_str(v)]
        if param_pairs:
            elems.append(_sub_banner("Lab Parameters", FEED_COLOR))
            t = _kv_table(param_pairs, label_w=25*mm)
            if t: elems += [t, _sp(3)]

        # Feed Schedule table
        schedule = [r for r in _as_list(chart.get("feed_schedule", []))
                    if isinstance(r, dict) and _as_str(r.get("time", ""))]
        if schedule:
            elems.append(_sub_banner("Feed Schedule", FEED_COLOR))
            headers = ["Time", "Feed", "Vol (mL)", "Energy (kCal)", "Protein (gm)",
                       "Remarks", "Day 1", "Day 2", "Day 3"]
            rows = [[_p(h, S_TH) for h in headers]]
            for row in schedule:
                def _tick(key):
                    val = row.get(key, False)
                    if val is True or str(val).lower() in ('true','yes','✓','1'):
                        return _p("✓", S_SMALLB)
                    return _p("", S_SMALL)
                rows.append([
                    _p(_as_str(row.get("time", "")),         S_SMALL),
                    _p(_as_str(row.get("feed", "")),         S_SMALL),
                    _p(_as_str(row.get("volume_ml", "")),    S_SMALL),
                    _p(_as_str(row.get("energy_kcals", "")), S_SMALL),
                    _p(_as_str(row.get("proteins_gms", "")), S_SMALL),
                    _p(_as_str(row.get("remarks", "")),      S_SMALL),
                    _tick("day1_administered"),
                    _tick("day2_administered"),
                    _tick("day3_administered"),
                ])
            # Add total row
            tot = _as_dict(chart.get("total", {}))
            if tot and any(_as_str(v) for v in tot.values()):
                rows.append([
                    _p("Total", S_SMALLB), _p("", S_SMALL),
                    _p(_as_str(tot.get("volume_ml", "")),    S_SMALLB),
                    _p(_as_str(tot.get("energy_kcals", "")), S_SMALLB),
                    _p(_as_str(tot.get("proteins_gms", "")), S_SMALLB),
                    _p("", S_SMALL), _p("", S_SMALL), _p("", S_SMALL), _p("", S_SMALL),
                ])
            if len(rows) > 1:
                cws = [18*mm, 55*mm, 16*mm, 20*mm, 18*mm, 20*mm, 12*mm, 12*mm, 12*mm]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0,0),(-1,-1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0,0),(-1, 0), FEED_COLOR),
                    ("ROWBACKGROUNDS", (0,1),(-1,-1), [WHITE, ROW_ALT]),
                    ("BACKGROUND",     (0,len(rows)-1),(-1,-1), colors.HexColor("#e8eaf6"))
                        if any(_as_str(v) for v in tot.values()) else ("SPAN",(0,0),(0,0)),
                    ("ALIGN",          (6,0),(8,-1), "CENTER"),
                    ("VALIGN",         (0,0),(-1,-1), "TOP"),
                    ("TOPPADDING",     (0,0),(-1,-1), 3),
                    ("BOTTOMPADDING",  (0,0),(-1,-1), 3),
                    ("LEFTPADDING",    (0,0),(-1,-1), 3),
                ]))
                elems += [t, _sp(4)]
        elems.append(_sp(6))
    return elems


def _render_hemodialysis_charts(charts_list) -> list:
    """Render HEMODIALYSIS CHART (KIMS/C.S/F-89)."""
    charts_list = [c for c in (charts_list or []) if isinstance(c, dict)]
    if not charts_list:
        return []
    HD_COLOR = colors.HexColor("#006064")
    elems = [_banner("HEMODIALYSIS CHART (KIMS/C.S/F-89)", HD_COLOR), _sp(3)]
    for chart in charts_list:
        # Header
        hdr = [
            ("Patient Name", _as_str(chart.get("patient_name",""))),
            ("Age / Sex",    " / ".join(filter(None,[_as_str(chart.get("age","")),_as_str(chart.get("sex",""))]))),
            ("IP No.",       _as_str(chart.get("ip_no",""))),
            ("Date",         _as_str(chart.get("date",""))),
            ("Consultant",   _as_str(chart.get("consultant",""))),
            ("Technician / Nurse", _as_str(chart.get("technician_nurse",""))),
        ]
        t = _kv_table([(k,v) for k,v in hdr if v])
        if t: elems += [t, _sp(4)]
        # Session details
        sd = _as_dict(chart.get("session_details",{}))
        sd_pairs = [(k.replace("_"," ").title(), _as_str(v)) for k,v in sd.items() if _as_str(v)]
        if sd_pairs:
            elems.append(_sub_banner("Session Details", HD_COLOR))
            t = _kv_table(sd_pairs); 
            if t: elems += [t, _sp(3)]
        # Weight
        wt = _as_dict(chart.get("weight",{}))
        wt_pairs = [(k.replace("_"," ").title(), _as_str(v)) for k,v in wt.items() if _as_str(v)]
        if wt_pairs:
            elems.append(_sub_banner("Weight", HD_COLOR))
            t = _kv_table(wt_pairs)
            if t: elems += [t, _sp(3)]
        # Vitals table
        vitals = [v for v in _as_list(chart.get("vitals",[])) 
                  if isinstance(v,dict) and any(_as_str(v.get(f,"")) for f in ("bp","blood_flow","v_pressure","heparin_flow"))]
        if vitals:
            elems.append(_sub_banner("Vitals During Dialysis", HD_COLOR))
            rows = [[_p(h, S_TH) for h in ["Time","BP","Blood Flow","V. Pressure","Heparin Flow"]]]
            for v in vitals:
                rows.append([_p(_as_str(v.get("time","")),S_SMALL),
                             _p(_as_str(v.get("bp","")),S_SMALL),
                             _p(_as_str(v.get("blood_flow","")),S_SMALL),
                             _p(_as_str(v.get("v_pressure","")),S_SMALL),
                             _p(_as_str(v.get("heparin_flow","")),S_SMALL)])
            if len(rows) > 1:
                cws = [CW*0.18, CW*0.22, CW*0.2, CW*0.2, CW*0.2]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                    ("BACKGROUND",(0,0),(-1,0),HD_COLOR),
                    ("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                    ("TOPPADDING",(0,0),(-1,-1),3),("BOTTOMPADDING",(0,0),(-1,-1),3),
                    ("LEFTPADDING",(0,0),(-1,-1),4)]))
                elems += [t, _sp(3)]
        # Doctor orders
        do = _as_dict(chart.get("doctor_orders",{}))
        do_pairs = [(k.replace("_"," ").title(), _as_str(v)) for k,v in do.items() if _as_str(v)]
        if do_pairs:
            elems.append(_sub_banner("Doctor Orders", HD_COLOR))
            t = _kv_table(do_pairs)
            if t: elems += [t, _sp(3)]
        # Other sections
        for label, key in [("Complaints / O.E","complaints_oe"),
                           ("Complications During HD","complications_during_hd")]:
            val = _as_str(chart.get(key,""))
            if val:
                elems.append(_sub_banner(label, HD_COLOR))
                elems.append(_p(val, S_BODY)); elems.append(_sp(2))
        for label, key in [("Investigations","investigations"),("Medications Given","medications_given")]:
            items = [_as_str(i) for i in _as_list(chart.get(key,[])) if _as_str(i)]
            if items:
                elems.append(_sub_banner(label, HD_COLOR))
                for i, item in enumerate(items, 1):
                    elems.append(_p(f"{i}. {item}", S_BODY))
                elems.append(_sp(2))
        elems.append(_sp(6))
    return elems


def _render_anaesthesia_records(records_list) -> list:
    """Render ANAESTHESIA RECORD (3-page form: pre-procedure + chart + post-op)."""
    records_list = [r for r in (records_list or []) if isinstance(r, dict)]
    if not records_list:
        return []
    AR_COLOR = colors.HexColor("#1b5e20")
    elems = [_banner("ANAESTHESIA RECORD", AR_COLOR), _sp(3)]

    for rec in records_list:
        # ── Patient / Surgery header ──────────────────────────────────────────
        hdr_pairs = [
            ("Patient Name",    _as_str(rec.get("patient_name", ""))),
            ("Age / Sex",       " / ".join(filter(None, [
                                    _as_str(rec.get("age", "")),
                                    _as_str(rec.get("sex", ""))]))),
            ("IP No.",          _as_str(rec.get("ip_no", ""))),
            ("Unit / Date",     " | ".join(filter(None, [
                                    _as_str(rec.get("unit", "")),
                                    _as_str(rec.get("date", ""))]))),
            ("Weight",          _as_str(rec.get("weight", ""))),
            ("Blood Group",     _as_str(rec.get("blood_group", ""))),
            ("Surgery Proposed",_as_str(rec.get("surgery_proposed", ""))),
            ("Anaesthesiologist",_as_str(rec.get("anaesthesiologist", ""))),
            ("Surgeons",        _as_str(rec.get("surgeons", ""))),
        ]
        hdr_pairs = [(k, v) for k, v in hdr_pairs if v]
        t = _kv_table(hdr_pairs)
        if t:
            elems += [t, _sp(4)]

        # ── Pre-procedure checklist ───────────────────────────────────────────
        pre_chk = _as_list(rec.get("pre_procedure_checklist", []))
        # Backward compat: also handle old schema dict
        pre_dict = _as_dict(rec.get("pre_procedure", {}))
        if pre_dict:
            pairs_old = [(k.replace("_"," ").title(), _as_str(v))
                         for k, v in pre_dict.items() if _as_str(v)]
            if pairs_old:
                elems.append(_sub_banner("Pre-Procedure", AR_COLOR))
                t = _kv_table(pairs_old)
                if t: elems += [t, _sp(3)]
        elif pre_chk:
            elems.append(_sub_banner("Pre-Procedure Checklist (Ticked)", AR_COLOR))
            items_str = " | ".join([_as_str(i) for i in pre_chk if _as_str(i)])
            if items_str:
                elems.append(_p(items_str, S_BODY))
                elems.append(_sp(3))

        # ── Patient safety / equipment ────────────────────────────────────────
        equip = _as_list(rec.get("patient_safety_equipment", []))
        if equip:
            elems.append(_sub_banner("Patient Safety / Equipment (Ticked)", AR_COLOR))
            items_str = " | ".join([_as_str(i) for i in equip if _as_str(i)])
            if items_str:
                elems.append(_p(items_str, S_BODY))
                elems.append(_sp(3))

        # ── Pre-anaesthesia state + induction ─────────────────────────────────
        state_pairs = []
        pa_state = _as_str(rec.get("pre_anaesthesia_state", ""))
        if pa_state:
            state_pairs.append(("Pre-Anaesthesia State", pa_state))
        pre_ind = _as_dict(rec.get("pre_induction", {}))
        if pre_ind:
            for k, label in [("pr","PR"), ("bp","BP"), ("temp","Temp"), ("others","Others")]:
                v = _as_str(pre_ind.get(k, ""))
                if v:
                    state_pairs.append((f"Pre-Induction {label}", v))
        if state_pairs:
            elems.append(_sub_banner("Pre-Anaesthesia Assessment", AR_COLOR))
            t = _kv_table(state_pairs)
            if t: elems += [t, _sp(4)]

        # ── Anaesthetic technique ─────────────────────────────────────────────
        tech = _as_dict(rec.get("anaesthetic_technique", {}))
        tech_pairs = []
        field_map = [
            ("technique_type",   "Technique"),
            ("induction_route",  "Induction Route"),
            ("intubation",       "Intubation"),
            ("airway",           "Airway"),
            ("tubes",            "Tube Type"),
            ("tube_note",        "Tube Note"),
            ("secured_at",       "Secured At"),
            ("cormack_lehane",   "Cormack Lehane"),
            ("throat_pack",      "Throat Pack"),
            ("ventilator",       "Ventilator"),
            ("ventilator_mode",  "Ventilator Mode"),
            ("anaesthesia_start","Anaesthesia Start"),
            ("procedure_start",  "Procedure Start"),
            ("patient_position", "Patient Position"),
            # backward compat with old schema
            ("type",             "Technique"),
            ("induction",        "Induction"),
            ("anaesthesia_start","Anaesthesia Start"),
        ]
        seen_labels = set()
        for k, label in field_map:
            v = _as_str(tech.get(k, ""))
            if v and label not in seen_labels:
                seen_labels.add(label)
                tech_pairs.append((label, v))
        if tech_pairs:
            elems.append(_sub_banner("Anaesthetic Technique", AR_COLOR))
            t = _kv_table(tech_pairs)
            if t: elems += [t, _sp(4)]

        # ── Drugs given ───────────────────────────────────────────────────────
        drugs = _as_list(rec.get("drugs_given", []))
        drugs = [d for d in drugs if isinstance(d, dict) and d.get("drug_name", "").strip()]
        if drugs:
            elems.append(_sub_banner("Drugs / Agents Administered", AR_COLOR))
            rows = [[_p(h, S_TH) for h in ["Drug Name", "Dosage / Qty", "Time"]]]
            for d in drugs:
                rows.append([
                    _p(_as_str(d.get("drug_name", "")), S_SMALLB),
                    _p(_as_str(d.get("dosage",    "")), S_SMALL),
                    _p(_as_str(d.get("time",      "")), S_SMALL),
                ])
            if len(rows) > 1:
                cws = [CW * 0.5, CW * 0.3, CW * 0.2]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0,0),(-1,-1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0,0),(-1, 0), AR_COLOR),
                    ("ROWBACKGROUNDS", (0,1),(-1,-1), [WHITE, ROW_ALT]),
                    ("VALIGN",         (0,0),(-1,-1), "TOP"),
                    ("TOPPADDING",     (0,0),(-1,-1), 3),
                    ("BOTTOMPADDING",  (0,0),(-1,-1), 3),
                    ("LEFTPADDING",    (0,0),(-1,-1), 4),
                ]))
                elems += [t, _sp(3)]

        mon_note = _as_str(rec.get("monitoring_notes", ""))
        if mon_note:
            elems.append(_p(f"Monitoring note: {mon_note}", S_SMALL))
            elems.append(_sp(3))

        # ── Regional analgesia ────────────────────────────────────────────────
        reg = _as_dict(rec.get("regional_analgesia", {}))
        reg_pairs = [(k.replace("_"," ").title(), _as_str(v))
                     for k, v in reg.items() if _as_str(v)]
        if reg_pairs:
            elems.append(_sub_banner("Regional Analgesia", AR_COLOR))
            t = _kv_table(reg_pairs)
            if t: elems += [t, _sp(4)]

        # ── Intraoperative: fluids, blood products ────────────────────────────
        # New schema: fluids_given = list; Old schema: fluids = dict
        fl_list = _as_list(rec.get("fluids_given", []))
        fl_dict = _as_dict(rec.get("fluids", {}))
        bp_list = _as_list(rec.get("blood_products_given", []))
        bp_dict = _as_dict(rec.get("blood_products", {}))

        fl_str = " | ".join([_as_str(i) for i in fl_list if _as_str(i)])
        if not fl_str:
            fl_str = " | ".join([f"{k.upper()}: {_as_str(v)}"
                                  for k, v in fl_dict.items() if _as_str(v)])
        bp_str = " | ".join([_as_str(i) for i in bp_list if _as_str(i)])
        if not bp_str:
            bp_str = " | ".join([f"{k.replace('_',' ').upper()}: {_as_str(v)}"
                                  for k, v in bp_dict.items() if _as_str(v)])

        io_pairs = []
        if fl_str:
            io_pairs.append(("Fluids Administered", fl_str))
        if bp_str:
            io_pairs.append(("Blood Products", bp_str))
        if _as_str(rec.get("urine_output", "")):
            io_pairs.append(("Urine Output", _as_str(rec["urine_output"])))
        if _as_str(rec.get("blood_loss", "")):
            io_pairs.append(("Blood Loss", _as_str(rec["blood_loss"])))
        if _as_str(rec.get("intra_op_complications", "")):
            io_pairs.append(("Intra-OP Complications", _as_str(rec["intra_op_complications"])))
        if io_pairs:
            elems.append(_sub_banner("Intraoperative Data", AR_COLOR))
            t = _kv_table(io_pairs)
            if t: elems += [t, _sp(4)]

        # ── Post-operative ────────────────────────────────────────────────────
        po = _as_dict(rec.get("post_operative", {}))
        po_field_map = [
            ("reversal",          "Reversal Agent"),
            ("reversal_agent",    "Reversal Agent"),
            ("spo2_room_air",     "SpO2 on Room Air"),
            ("ra_catheter",       "RA Catheter"),
            ("ett_lma",           "ETT / LMA"),
            ("ett_lma_status",    "ETT / LMA"),
            ("recovery_status",   "Recovery"),
            ("recovery",          "Recovery"),
        ]
        po_pairs = []
        seen_po = set()
        for k, label in po_field_map:
            v = _as_str(po.get(k, ""))
            if v and label not in seen_po:
                seen_po.add(label)
                po_pairs.append((label, v))

        transferred = _as_str(rec.get("transferred_to", ""))
        if transferred:
            po_pairs.append(("Transferred To", transferred))

        vit = _as_dict(rec.get("vitals_at_handover", {}))
        for k, label in [("hr","HR at Handover"), ("bp","BP at Handover"), ("spo2","SpO2 at Handover")]:
            v = _as_str(vit.get(k, ""))
            if v:
                po_pairs.append((label, v))

        if po_pairs:
            elems.append(_sub_banner("Post-Operative", AR_COLOR))
            t = _kv_table(po_pairs)
            if t: elems += [t, _sp(3)]

        instr = _as_str(rec.get("post_op_instructions", ""))
        if instr:
            elems.append(_sub_banner("Post-Operative Instructions", AR_COLOR))
            elems.append(_p(instr, S_BODY))
            elems.append(_sp(3))

        sig_pairs = [
            ("Anaesthesiologist", _as_str(rec.get("anaesthesiologist_signature", ""))),
            ("Date",              _as_str(rec.get("signature_date", ""))),
            ("Time",              _as_str(rec.get("signature_time", ""))),
        ]
        sig_pairs = [(k, v) for k, v in sig_pairs if v]
        if sig_pairs:
            t = _kv_table(sig_pairs)
            if t: elems += [t, _sp(3)]

        elems.append(_sp(6))
    return elems


def _render_preanesthetic_evaluation(evals_list) -> list:
    evals_list = [e for e in (evals_list or []) if isinstance(e, dict)]
    if not evals_list:
        return []
    PURP = colors.HexColor("#4a148c")
    elems = [_banner("PREANESTHETIC EVALUATION", PURP), _sp(3)]

    def _section(title, data_dict, keys):
        """Render a named section as key-value pairs."""
        if not isinstance(data_dict, dict): return
        pairs = []
        for key in keys:
            v = _as_str(data_dict.get(key, ""))
            if v:
                label = key.replace("_", " ").title()
                pairs.append((label, v))
        if pairs:
            elems.append(_sub_banner(title, PURP))
            t = _kv_table(pairs, label_w=45*mm)
            if t: elems.append(t)
            elems.append(_sp(3))

    for ev in evals_list:
        # Patient & Grades
        pd = _as_dict(ev.get("patient_details", {}))
        diag = _as_str(pd.get("diagnosis", "") or ev.get("diagnosis", ""))
        name = _as_str(pd.get("patient_name", ""))
        age  = _as_str(pd.get("age_gender", ""))
        hdr_pairs = [(k,v) for k,v in [("Patient", name), ("Age/Gender", age),
                      ("Diagnosis", diag), ("ASA Grade", _as_str(ev.get("asa_grade",""))),
                      ("NYHA Grade", _as_str(ev.get("nyha_grade",""))),
                      ("Mallampati", _as_str(ev.get("mallampati_score","")))] if v]
        if hdr_pairs:
            t = _kv_table(hdr_pairs, label_w=45*mm)
            if t: elems += [t, _sp(3)]

        # General Information + Comorbidities (side by side)
        gen = _as_dict(ev.get("general_information", {}))
        com = _as_dict(ev.get("comorbidities", {}))
        gen_pairs = [(k.replace("_"," ").title(), _as_str(v)) for k,v in gen.items() if v]
        com_pairs = [(k.replace("_"," ").title(), _as_str(v)) for k,v in com.items() if v]

        if gen_pairs or com_pairs:
            elems.append(_sub_banner("General Information & Comorbidities", PURP))
            if gen_pairs:
                t = _kv_table(gen_pairs, label_w=40*mm)
                if t: elems.append(t)
            if com_pairs:
                t = _kv_table(com_pairs, label_w=40*mm)
                if t: elems.append(t)
            prev = _as_str(ev.get("previous_anaes_experience", ""))
            med  = _as_str(ev.get("medication", ""))
            if prev: elems.append(_p(f"Previous Anaes Experience: {prev}", S_SMALL))
            if med:  elems.append(_p(f"Medication: {med}", S_SMALL))
            elems.append(_sp(3))

        # Examination sections
        _section("CVS", ev.get("cvs", {}),
                 ["pr","pp","bp","heart_sounds","cyanosis","clubbing","stress_tolerance"])
        _section("Respiration", ev.get("respiration", {}),
                 ["cough_uri","expectoration","trachea","lungs"])
        _section("CNS", ev.get("cns", {}),
                 ["level_of_consciousness","cva","carotid_bruit","seizures"])
        _section("GIT", ev.get("git", {}),
                 ["abdomen","liver","spleen"])
        _section("Musculo Skeletal", ev.get("musculo_skeletal", {}),
                 ["neck_movements","teeth","oral_hygiene","spine","tmj","intubation_difficulty"])

        # Investigations
        inv = _as_dict(ev.get("investigations", {}))
        inv_pairs = [(k.replace("_"," ").upper(), _as_str(v)) for k,v in inv.items() if v]
        if inv_pairs:
            elems.append(_sub_banner("Investigations", PURP))
            t = _kv_table(inv_pairs, label_w=45*mm)
            if t: elems += [t, _sp(3)]

        # Special Investigations
        sp_inv = _as_dict(ev.get("special_investigations", {}))
        sp_pairs = [(k.replace("_"," ").upper(), _as_str(v)) for k,v in sp_inv.items() if v]
        if sp_pairs:
            elems.append(_sub_banner("Special Investigations", PURP))
            t = _kv_table(sp_pairs, label_w=40*mm)
            if t: elems += [t, _sp(3)]

        # Advice
        advice = _as_list(ev.get("advice", []))
        if advice:
            elems.append(_sub_banner("Advice / Plan", PURP))
            for a in advice:
                if a: elems.append(_p(f"  ▶  {_safe(a)}", S_BODY))
            elems.append(_sp(3))

        # Remarks
        remarks = _as_str(ev.get("remarks_problems", ""))
        anaes   = _as_str(ev.get("anaesthetist_name", ""))
        date_v  = _as_str(ev.get("date", ""))
        foot_pairs = [(k,v) for k,v in [("Remarks/Problems", remarks),
                       ("Anaesthetist", anaes), ("Date", date_v)] if v]
        if foot_pairs:
            t = _kv_table(foot_pairs, label_w=45*mm)
            if t: elems += [t, _sp(3)]

    elems.append(_sp(4))
    return elems


def _render_cardio_pulmonary_rehab(rehab_list) -> list:
    rehab_list = [r for r in (rehab_list or []) if isinstance(r, dict)]
    if not rehab_list:
        return []
    TEAL2 = colors.HexColor("#006064")
    elems = [_banner("CARDIO PULMONARY REHABILITATION", TEAL2), _sp(3)]
    for rehab in rehab_list:
        for sess in _as_list(rehab.get("sessions",[])):
            if not isinstance(sess, dict): continue
            date   = _as_str(sess.get("date",""))
            pod    = _as_str(sess.get("post_op_day",""))
            label  = date + (f" — {pod}" if pod else "")
            pre    = _as_dict(sess.get("pre_vitals",{}))
            post   = _as_dict(sess.get("post_vitals",{}))
            tx     = _as_list(sess.get("treatment",[]))
            elems.append(_sub_banner(f"Session — {label}", TEAL2))
            param_rows = [[_p("Parameter",S_TH),_p("Pre",S_TH),_p("Post",S_TH)]]
            for pname,pval,qval in [("BP",_dget(pre,"bp"),_dget(post,"bp")),
                                    ("HR",_dget(pre,"hr"),_dget(post,"hr")),
                                    ("SpO2",_dget(pre,"spo2"),_dget(post,"spo2"))]:
                if pval or qval:
                    param_rows.append([_p(pname,S_SMALLB),_p(pval,S_SMALL),_p(qval,S_SMALL)])
            if len(param_rows) > 1:
                t = Table(param_rows,colWidths=[40*mm,CW/2-20*mm,CW/2-20*mm], splitByRow=True)
                t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#455a64")),
                    ("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,colors.HexColor("#f5f5f5")]),
                    ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
                    ("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5),
                    ("LEFTPADDING",(0,0),(-1,-1),8)]))
                elems += [t, _sp(4)]
            if tx:
                elems.append(_p("Treatment Given:", S_SMALLB))
                for item in tx:
                    if item: elems.append(_p(f"  • {_safe(item)}", S_BODY))
                elems.append(_sp(2))
            elems.append(_sp(8))
    return elems


def _render_family_counselling(counselling_list) -> list:
    counselling_list = [c for c in (counselling_list or []) if isinstance(c, dict)]
    if not counselling_list:
        return []
    GRNN = colors.HexColor("#1b5e20")
    elems = [_banner("FAMILY COUNSELLING RECORD", GRNN), _sp(3)]
    for counsel in counselling_list:
        entries = _as_list(counsel.get("counselling_entries",[]))
        if not entries: continue
        rows = [[_p(h,S_TH) for h in ["Date","Time","Information Provided","To Whom","Patient/Attendant","Counselor"]]]
        for e in entries:
            if not isinstance(e, dict): continue
            rows.append([_p(_as_str(e.get("date","")),S_SMALL),_p(_as_str(e.get("time","")),S_SMALL),
                         _p(_as_str(e.get("information_provided",""))[:120],S_SMALL),
                         _p(_as_str(e.get("to_whom","")),S_SMALL),
                         _p(_as_str(e.get("patient_attendant_name","")),S_SMALL),
                         _p(_as_str(e.get("counselor_name","")),S_SMALL)])
        cws = [18*mm,14*mm,CW-130*mm,22*mm,32*mm,44*mm]
        t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
        t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
            ("BACKGROUND",(0,0),(-1,0),GRNN),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
            ("VALIGN",(0,0),(-1,-1),"TOP"),
            ("TOPPADDING",(0,0),(-1,-1),3),("BOTTOMPADDING",(0,0),(-1,-1),3),
            ("LEFTPADDING",(0,0),(-1,-1),3)]))
        elems += [t, _sp(4)]
    return elems


def _render_blood_transfusion_records(records_list) -> list:
    records_list = [r for r in (records_list or []) if isinstance(r, dict)]
    if not records_list:
        return []
    RED_DK = colors.HexColor("#b71c1c")
    elems = [_banner("BLOOD TRANSFUSION RECORD", RED_DK), _sp(3)]
    for rec in records_list:
        transfusions = _as_list(rec.get("transfusions",[]))
        if not transfusions: continue
        rows = [[_p(h,S_TH) for h in ["Blood Product","Volume","Bag No.","Expiry Date","Start","Stop","Reaction","Dr","Nurse"]]]
        for tx in transfusions:
            if not isinstance(tx, dict): continue
            rows.append([_p(_as_str(tx.get("blood_product","")),S_SMALLB),
                         _p(_as_str(tx.get("quantity_volume","")),S_SMALL),
                         _p(_as_str(tx.get("bag_number","")),S_SMALL),
                         _p(_as_str(tx.get("expiry_date","")),S_SMALL),
                         _p(_as_str(tx.get("start_time","")),S_SMALL),
                         _p(_as_str(tx.get("stop_time","")),S_SMALL),
                         _p(_as_str(tx.get("transfusion_reaction","")),S_SMALL),
                         _p(_as_str(tx.get("doctor_sign","")),S_SMALL),
                         _p(_as_str(tx.get("nurse_sign","")),S_SMALL)])
        cws = [22*mm,16*mm,18*mm,22*mm,16*mm,16*mm,18*mm,16*mm,CW-144*mm]
        t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
        t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
            ("BACKGROUND",(0,0),(-1,0),RED_DK),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
            ("VALIGN",(0,0),(-1,-1),"TOP"),
            ("TOPPADDING",(0,0),(-1,-1),3),("BOTTOMPADDING",(0,0),(-1,-1),3),
            ("LEFTPADDING",(0,0),(-1,-1),3)]))
        elems += [t, _sp(4)]
    return elems


def _render_ecg_reports(ecg_list) -> list:
    ecg_list = [e for e in (ecg_list or []) if isinstance(e, dict)]
    if not ecg_list:
        return []
    RED2 = colors.HexColor("#880e4f")
    elems = []
    for i, ecg in enumerate(ecg_list, 1):
        # Each ECG gets its own banner when there are multiple
        if len(ecg_list) == 1:
            elems += [_banner("ECG REPORT", RED2), _sp(3)]
        else:
            label = f"ECG REPORT {i}"
            dt = _as_str(ecg.get("date_time",""))
            if dt:
                label += f"  —  {dt}"
            elems += [_banner(label, RED2), _sp(3)]
            dt = ""  # already shown in banner, don't repeat below
        dt_val = _as_str(ecg.get("date_time",""))
        if dt_val and len(ecg_list) == 1:
            elems.append(_p(f"Date / Time: {dt_val}", S_BODY))
            elems.append(_sp(3))
        meas = _as_dict(ecg.get("measurements",{}))
        axis = _as_dict(ecg.get("axis",{}))
        meas_pairs = [
            ("Rate (bpm)",_as_str(meas.get("rate",""))),("PR (ms)",_as_str(meas.get("pr",""))),
            ("QRSD (ms)",_as_str(meas.get("qrsd",""))),("QT (ms)",_as_str(meas.get("qt",""))),
            ("QTc (ms)",_as_str(meas.get("qtc",""))),("Axis P (°)",_as_str(axis.get("p",""))),
            ("Axis QRS (°)",_as_str(axis.get("qrs",""))),("Axis T (°)",_as_str(axis.get("t",""))),
        ]
        meas_pairs = [(k,v) for k,v in meas_pairs if v]
        if meas_pairs:
            elems.append(_sub_banner("ECG Measurements", RED2))
            rows = []
            for j in range(0, len(meas_pairs), 4):
                row = []
                for jj in range(4):
                    if j+jj < len(meas_pairs):
                        k, v = meas_pairs[j+jj]
                        row += [_p(k, S_LABEL), _p(v, S_VAL)]
                    else:
                        row += [_p("",S_LABEL),_p("",S_VAL)]
                rows.append(row)
            t = Table(rows,colWidths=[CW/8*0.95]*8, splitByRow=True)
            t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),BLUE_LITE),
                ("BACKGROUND",(0,0),(0,-1),LABEL_BG),("BACKGROUND",(2,0),(2,-1),LABEL_BG),
                ("BACKGROUND",(4,0),(4,-1),LABEL_BG),("BACKGROUND",(6,0),(6,-1),LABEL_BG),
                ("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                ("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5),
                ("LEFTPADDING",(0,0),(-1,-1),6),("VALIGN",(0,0),(-1,-1),"MIDDLE")]))
            elems += [t, _sp(4)]
        diag  = _as_str(ecg.get("diagnosis",""))
        notes = _as_list(ecg.get("interpretation_notes",[]))
        if diag or notes:
            elems.append(_sub_banner("Interpretation", RED2))
            if diag: elems.append(_p(f"Diagnosis: {_safe(diag)}", S_BODY))
            for n in notes:
                if n: elems.append(_p(f"  ▶  {_safe(n)}", S_SMALL))
            elems.append(_sp(3))
        # Filter settings
        fs = _as_dict(ecg.get("filter_settings", {}))
        fs_pairs = [(k.replace("_"," ").title(), _as_str(v))
                    for k, v in fs.items() if _as_str(v)]
        if fs_pairs:
            t = _kv_table(fs_pairs)
            if t: elems += [t, _sp(3)]
        elems.append(_sp(6))
    return elems



def _render_intraoperative_nursing_records(records) -> list:
    """Render INTRAOPERATIVE NURSING RECORD — procedure times, drains, counts, notes."""
    records = [r for r in (records or []) if isinstance(r, dict)]
    if not records:
        return []
    TEAL_INR = colors.HexColor("#004d40")
    elems = [_banner("INTRAOPERATIVE NURSING RECORD", TEAL_INR), _sp(3)]

    for rec in records:
        # Times
        time_pairs = [(k, v) for k, v in [
            ("Procedure Start Time", _as_str(rec.get("procedure_start_time", ""))),
            ("End Time",             _as_str(rec.get("end_time", ""))),
            ("Specimen",             _as_str(rec.get("specimen", ""))),
            ("Pathology Type",       _as_str(rec.get("pathology_type", ""))),
            ("Time Sent",            _as_str(rec.get("time_sent", ""))),
            ("Time of Report",       _as_str(rec.get("time_of_report", ""))),
            ("Implants Location",    _as_str(rec.get("implants_location", ""))),
        ] if v]
        if time_pairs:
            t = _kv_table(time_pairs, label_w=50*mm)
            if t: elems += [t, _sp(3)]

        # Packing / Drains / Catheters
        drains = _as_list(rec.get("packing_drains_catheters", []))
        if drains:
            elems.append(_sub_banner("Packing / Drains / Catheters", TEAL_INR))
            headers = ["Type", "Size", "Site", "Drain Type", "Drain Size", "Amount", "Sign"]
            rows = [[_p(h, S_TH) for h in headers]]
            for d in drains:
                if not isinstance(d, dict): continue
                row = [_p(_as_str(d.get(k, "")), S_SMALL) for k in
                       ["type","size","site","drain_type","drain_size","amount","sign"]]
                if any(cell.text for cell in row):
                    rows.append(row)
            if len(rows) > 1:
                cw7 = CW / 7
                elems += [_data_table(rows, [cw7]*7), _sp(3)]

        # Counts table
        counts = _as_dict(rec.get("counts", {}))
        if counts:
            elems.append(_sub_banner("Surgical Counts", TEAL_INR))
            cnt_fields = ["sponges","gauze","peanut","cottonoid","vessel_loop",
                          "roller_gauze","instrument","needle","circ_nurse","scrub_nurse"]
            cnt_hdrs = ["Row","Sponges","Gauze","Peanut","Cottonoid","Vessel Loop",
                        "Roller Gauze","Instrument","Needle","Circ Nurse","Scrub Nurse"]
            rows = [[_p(h, S_TH) for h in cnt_hdrs]]
            row_labels = [("pre_op","Pre-Op"),("relief","Relief"),
                          ("at_close","At Close"),("final","Final")]
            for key, label in row_labels:
                rd = _as_dict(counts.get(key, {}))
                if not rd: continue
                row = [_p(label, S_SMALLB)] + [_p(_as_str(rd.get(f, "")), S_SMALL) for f in cnt_fields]
                rows.append(row)
            if len(rows) > 1:
                cw11 = [20*mm] + [((CW - 20*mm) / 10)] * 10
                elems += [_data_table(rows, cw11), _sp(3)]

        # Count correct + notes
        cc = _as_str(rec.get("count_correct", ""))
        sit = _as_str(rec.get("surgeon_informed_time", ""))
        notes = _as_str(rec.get("notes", ""))
        nurses = [(k, v) for k, v in [
            ("Count Correct",        cc),
            ("Surgeon Informed Time",sit),
            ("Scrub Nurse",          _as_str(rec.get("scrub_nurse_name",""))),
            ("Circulating Nurse",    _as_str(rec.get("circulating_nurse_name",""))),
        ] if v]
        if nurses:
            t = _kv_table(nurses, label_w=50*mm)
            if t: elems += [t, _sp(3)]
        if notes:
            elems.append(_sub_banner("Notes", TEAL_INR))
            for line in notes.split("\n"):
                if line.strip():
                    elems.append(_p(line.strip(), S_BODY))
            elems.append(_sp(3))
        elems.append(_sp(4))
    return elems


def _render_pre_op_checklists(checklists) -> list:
    """Render PRE OPERATIVE CHECKLIST — numbered items with Yes/No/N/A status."""
    checklists = [c for c in (checklists or []) if isinstance(c, dict)]
    if not checklists:
        return []
    TEAL = colors.HexColor("#006064")
    elems = [_banner("PRE OPERATIVE CHECKLIST", TEAL), _sp(3)]
    for ck in checklists:
        # Patient info — only show date (patient details come from Death Summary)
        dt = _as_str(ck.get("date", ""))
        if dt:
            elems.append(_p(f"Date: {dt}", S_SMALL))
            elems.append(_sp(2))

        # Vitals
        vt = _as_dict(ck.get("vitals", {}))
        vt_pairs = [(k.replace("_"," ").title(), _as_str(v))
                    for k, v in vt.items() if v]
        if vt_pairs:
            elems.append(_sub_banner("Vitals", TEAL))
            t = _kv_table(vt_pairs, label_w=50*mm)
            if t: elems += [t, _sp(3)]

        # Checklist items as table
        # Normalize checkbox status values: ■/✓/Y/Yes → 'Yes'; □/N/No → 'No'
        _CB_YES_POC = {'■','▪','✓','✔','☑','x','X','y','Y','yes','YES','Yes',
                       '1','true','True','checked','ticked','done','√'}
        _CB_NO_POC  = {'□','☐','✗','✘','n','N','no','NO','No','0','false','False'}
        _CB_NA_POC  = {'na','N/A','n/a','NA','not applicable','Not Applicable',
                       'N A','not done','ND'}
        def _norm_status(v):
            s = _as_str(v).strip()
            if s in _CB_YES_POC: return 'Yes'
            if s in _CB_NO_POC:  return 'No'
            if s in _CB_NA_POC:  return 'N/A'
            # Fuzzy: Qwen may return "■ Yes" or "No ✓" combined strings
            sl = s.lower()
            # Check No/N/A FIRST — 'No ✓' means No box is ticked
            if sl.startswith('no ') or sl == 'no': return 'No'
            if sl.startswith('n/a') or 'not applicable' in sl: return 'N/A'
            if any(sym in s for sym in ('■','▪','✓','✔','☑','√')): return 'Yes'
            if 'yes' in sl or 'checked' in sl or 'ticked' in sl: return 'Yes'
            if any(sym in s for sym in ('□','☐','✗','✘')): return 'No'
            if sl in ('none',): return 'No'
            return s  # keep as-is (e.g. "3PCU 2FFP", "2am")

        items = _as_list(ck.get("checklist", []))
        if items:
            elems.append(_sub_banner("Checklist", TEAL))
            rows = [[_p(h, S_TH) for h in ["#", "Item", "Status", "Details"]]]
            for item in items:
                if not isinstance(item, dict): continue
                no      = _as_str(item.get("item_no", ""))
                desc    = _as_str(item.get("description", ""))
                status  = _norm_status(item.get("status", ""))
                details = _as_str(item.get("details", "") or item.get("time", ""))
                if not desc: continue  # skip completely empty rows
                # Show all items that have a description, mark blank status as "—"
                display_status = status if status else "—"
                rows.append([
                    _p(str(no), S_SMALL),
                    _p(desc, S_SMALL),
                    _p(display_status, S_SMALLB),
                    _p(details, S_SMALL),
                ])
            if len(rows) > 1:
                cws = [10*mm, CW - 75*mm, 25*mm, 40*mm]
                elems += [_data_table(rows, cws), _sp(3)]

        # Done by / Handed over signatures not shown (user preference)
        elems.append(_sp(4))
    return elems

def _render_surgical_safety_checklists(checklists) -> list:
    """Render SURGICAL SAFETY CHECKLIST with all three phases: Sign In / Time Out / Sign Out."""
    checklists = [c for c in (checklists or []) if isinstance(c, dict)]
    if not checklists:
        return []
    ORANGE   = colors.HexColor("#bf360c")
    BLUE_SSC = colors.HexColor("#0d47a1")
    GREEN_SSC= colors.HexColor("#1b5e20")

    # Human-readable labels for all checklist fields
    SIGN_IN_LABELS = {
        "time":                               "Time",
        "patient_confirmed_identity":         "Patient Confirmed: Identity",
        "patient_confirmed_site":             "Patient Confirmed: Site",
        "patient_confirmed_procedure":        "Patient Confirmed: Procedure",
        "patient_confirmed_consent":          "Patient Confirmed: Consent",
        "surgeon_confirmed_marking":          "Surgeon Confirmed Marking of Site",
        "anaesthetist_confirmed_completeness":"Anaesthetist Confirmed Completeness",
        "anaesthetist_confirmed_pulse_oximeter":"Pulse Oximeter Functioning",
        "anaesthetist_confirmed_following":   "Anaesthetist Confirmed Following",
        "known_allergy":                      "Known Allergy",
        "difficult_airway_aspiration_risk":   "Difficult Airway / Aspiration Risk",
        "risk_of_blood_loss":                 "Risk of Blood Loss > 500ml",
        "diathermy_pad_electrosurgical":      "Diathermy Pad / Electrosurgical Equipment",
        "surgical_profile_virology":          "Surgical Profile / Virology Present",
        "warmers_present":                    "Warmers Present",
        "hair_removal_checked":               "Hair Removal Checked",
    }
    TIME_OUT_LABELS = {
        "time":                               "Time",
        "team_introductions_confirmed":       "Team Introductions Confirmed",
        "surgeon_anaes_nurse_verbally_confirmed_patient":   "Verbally Confirmed: Patient",
        "surgeon_anaes_nurse_verbally_confirmed_site":      "Verbally Confirmed: Site",
        "surgeon_anaes_nurse_verbally_confirmed_procedure": "Verbally Confirmed: Procedure",
        "surgeon_reviewed_critical_steps":    "Surgeon Reviewed Critical Steps",
        "anaesthesia_team_reviewed_concerns": "Anaesthesia Team Reviewed Concerns",
        "nursing_team_confirmed_sterility":   "Nursing Team Confirmed Sterility",
        "antibiotic_prophylaxis_given":       "Antibiotic Prophylaxis Given",
        "dvt_prophylaxis_given":              "DVT Prophylaxis Given",
        "diabetes_glycemic_control":          "Diabetes / Glycemic Index under Control",
        "essential_imaging_displayed":        "Essential Imaging Displayed",
    }
    SIGN_OUT_LABELS = {
        "time":                               "Time",
        "procedure_name_recorded":            "Procedure Name Recorded",
        "instrument_sponge_needle_counts_correct": "Instrument / Sponge / Needle Counts Correct",
        "specimen_labelling_confirmed":       "Specimen Labelling Confirmed",
        "equipment_problems_addressed":       "Equipment Problems Addressed",
        "surgeon_anaes_nurse_reviewed_recovery_concerns": "Key Concerns for Recovery Reviewed",
    }

    elems = [_banner("SURGICAL SAFETY CHECKLIST", ORANGE), _sp(3)]
    for ck in checklists:
        # Only show date (patient details come from Death Summary)
        dt = _as_str(ck.get("date", ""))
        if dt:
            elems.append(_p(f"Date: {dt}", S_SMALL))
            elems.append(_sp(2))

        # Render each phase
        for phase_name, phase_key, phase_color, labels in [
            ("SIGN IN",   "sign_in",   BLUE_SSC, SIGN_IN_LABELS),
            ("TIME OUT",  "time_out",  ORANGE,   TIME_OUT_LABELS),
            ("SIGN OUT",  "sign_out",  GREEN_SSC,SIGN_OUT_LABELS),
        ]:
            pd = _as_dict(ck.get(phase_key, {}))
            if not pd:
                continue
            # Normalize checkbox symbols: ■/✓/☑/Y/Yes → 'Yes'; □/☐/✗/N/No → 'No'
            # Only show items that are TICKED (value normalizes to 'Yes')
            _CB_YES = {'■','▪','✓','✔','☑','x','X','y','Y','yes','YES','Yes',
                       '1','true','True','checked','ticked','done','√'}
            _CB_NO  = {'□','☐','✗','✘','n','N','no','NO','No','0','false','False','unchecked'}
            _CB_NA  = {'na','n/a','NA','N/A','not applicable','Not Applicable','N A'}
            def _norm_cb(v):
                s = _as_str(v).strip()
                if s in _CB_YES: return 'Yes'
                if s in _CB_NA:  return 'N/A'  # check N/A before No
                if s in _CB_NO:  return 'No'
                sl = s.lower()
                # Check N/A and No BEFORE symbols — 'No ✓' or '✓ No' means No box ticked
                if sl.startswith('n/a') or sl.startswith('not appl'): return 'N/A'
                if ('n/a' in sl or 'not applicable' in sl) and \
                        any(sym in s for sym in ('✓','✔','☑','■','▪','√')): return 'N/A'
                if 'no' in sl and any(sym in s for sym in ('✓','✔','☑','■','▪','√')):
                    return 'No'  # e.g. 'No ✓' or '✓ No'
                if sl.startswith('no'): return 'No'
                # Now check for yes symbols
                if any(sym in s for sym in ('■','▪','✓','✔','☑','√')): return 'Yes'
                if 'yes' in sl or 'checked' in sl or 'ticked' in sl: return 'Yes'
                if any(sym in s for sym in ('□','☐','✗','✘')): return 'No'
                if sl in ('n/a','na','not applicable'): return 'N/A'
                return s  # free text (e.g. '10:12', '3PCU', '2am')

            elems.append(_sub_banner(phase_name, phase_color))
            pairs = []
            for key, label in labels.items():
                raw = _as_str(pd.get(key, ""))
                val = _norm_cb(raw)
                # Show time fields as-is
                if key == 'time' and val:
                    pairs.append((label, val))
                # Show Yes items with tick
                elif val == 'Yes':
                    pairs.append((label, '✔ Yes'))
                # Show No items with cross — these are meaningful (e.g. Known Allergy=No)
                elif val == 'No':
                    pairs.append((label, '✗ No'))
                # Skip empty/unclear items
            # Also catch any extra fields not in the label map
            for k, v in pd.items():
                if k not in labels:
                    val = _norm_cb(_as_str(v))
                    if val == 'Yes':
                        pairs.append((k.replace('_',' ').title(), '✔ Yes'))
                    elif val == 'No':
                        pairs.append((k.replace('_',' ').title(), '✗ No'))
                    elif val and k == 'time':
                        pairs.append((k.replace('_',' ').title(), val))
            if pairs:
                t = _kv_table(pairs, label_w=80*mm)
                if t: elems += [t, _sp(3)]

        # Signatories — not shown (user preference)
        elems.append(_sp(4))
    return elems


def _render_ward_transfer_records(records) -> list:
    records = [r for r in (records or []) if isinstance(r, dict)]
    if not records:
        return []
    GREEN2 = colors.HexColor("#1b5e20")
    elems = [_banner("WARD TRANSFER & CONSULTANT VISITS RECORD", GREEN2), _sp(3)]
    for rec in records:
        transfers = _as_list(rec.get("ward_transfers",[]))
        if transfers:
            elems.append(_sub_banner("Ward Transfers", GREEN2))
            rows = [[_p(h,S_TH) for h in ["S.No","From","To","Date","Time"]]]
            for te in transfers:
                if not isinstance(te, dict): continue
                rows.append([_p(_as_str(te.get("sno","")),S_SMALL),
                             _p(_as_str(te.get("from_ward","")),S_SMALLB),
                             _p(_as_str(te.get("to_ward","")),S_SMALLB),
                             _p(_as_str(te.get("date","")),S_SMALL),
                             _p(_as_str(te.get("time","")),S_SMALL)])
            cws = [14*mm,40*mm,40*mm,25*mm,CW-119*mm]
            t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
            t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                ("BACKGROUND",(0,0),(-1,0),GREEN2),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                ("VALIGN",(0,0),(-1,-1),"TOP"),
                ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                ("LEFTPADDING",(0,0),(-1,-1),4)]))
            elems += [t, _sp(5)]
        visits = _as_list(rec.get("consultant_visits",[]))
        if visits:
            elems.append(_sub_banner("Consultant Visits", PURPLE_HDR))
            rows = [[_p(h,S_TH) for h in ["S.No","Date / Time","Room / Bed","Consultant Name"]]]
            for ve in visits:
                if not isinstance(ve, dict): continue
                rows.append([_p(_as_str(ve.get("sno","")),S_SMALL),
                             _p(_as_str(ve.get("date_time","")),S_SMALL),
                             _p(_as_str(ve.get("room_bed_no","")),S_SMALL),
                             _p(_as_str(ve.get("consultant_name","")),S_BODY)])
            cws = [14*mm,35*mm,30*mm,CW-79*mm]
            t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
            t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                ("BACKGROUND",(0,0),(-1,0),PURPLE_HDR),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                ("VALIGN",(0,0),(-1,-1),"TOP"),
                ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                ("LEFTPADDING",(0,0),(-1,-1),4)]))
            elems += [t, _sp(4)]
    return elems


def _render_regular_prescriptions(presc_list) -> list:
    presc_list = [p for p in (presc_list or []) if isinstance(p, dict)]
    if not presc_list:
        return []
    INDIGO = colors.HexColor("#283593")
    elems = [_banner("REGULAR PRESCRIPTIONS", INDIGO), _sp(3)]
    for presc in presc_list:
        meds = _as_list(presc.get("medications", []))
        if not meds:
            continue
        # Render as a full table with all columns including Start Date & Frequency
        headers = ["#", "Drug Name", "Dose", "Route", "Start Date",
                   "Frequency", "Duration", "Instructions", "Dr. Name"]
        rows = [[_p(h, S_TH) for h in headers]]
        for m in meds:
            if not isinstance(m, dict):
                continue
            drug = _as_str(m.get("drug_name", ""))
            if not drug:
                continue
            rows.append([
                _p(_as_str(m.get("sno",     "")), S_SMALL),
                _p(drug,                           S_SMALLB),
                _p(_as_str(m.get("dose",     "")), S_SMALL),
                _p(_as_str(m.get("route",    "")), S_SMALL),
                _p(_as_str(m.get("start_date","")),S_SMALL),
                _p(_as_str(m.get("frequency","")), S_SMALL),
                _p(_as_str(m.get("duration", "")), S_SMALL),
                _p(_as_str(m.get("additional_instructions","")), S_SMALL),
                _p(_as_str(m.get("doctor_name","")),             S_SMALL),
            ])
        if len(rows) > 1:
            cws = [8*mm, 48*mm, 16*mm, 14*mm, 20*mm, 20*mm, 16*mm,
                   CW - 162*mm, 20*mm]
            t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
            t.setStyle(TableStyle([
                ("GRID",           (0, 0), (-1, -1), 0.3, GREY_LINE),
                ("BACKGROUND",     (0, 0), (-1,  0), INDIGO),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, ROW_ALT]),
                ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING",     (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING",  (0, 0), (-1, -1), 4),
                ("LEFTPADDING",    (0, 0), (-1, -1), 4),
            ]))
            elems += [t, _sp(5)]
    elems.append(_sp(4))
    return elems


def _render_drug_prescription_records(records_list) -> list:
    records_list = [r for r in (records_list or []) if isinstance(r, dict)]
    if not records_list:
        return []
    DPR_COLOR = colors.HexColor("#004d00")
    elems = [_banner("DRUG PRESCRIPTION RECORD", DPR_COLOR), _sp(3)]
    for rec in records_list:
        stat = _as_list(rec.get("stat_orders",[]))
        if stat:
            elems.append(_sub_banner("STAT ORDERS", DPR_COLOR))
            rows = [[_p(h,S_TH) for h in ["Date/Time","Drug","Dose","Route","Doctor","Administered By"]]]
            for s in stat:
                if not isinstance(s, dict): continue
                rows.append([_p(_as_str(s.get("date_time","")),S_SMALL),
                             _p(_as_str(s.get("drug_name","")),S_SMALLB),
                             _p(_as_str(s.get("dose","")),S_SMALL),
                             _p(_as_str(s.get("route","")),S_SMALL),
                             _p(_as_str(s.get("doctor_signature","")),S_SMALL),
                             _p(_as_str(s.get("administered_by","")),S_SMALL)])
            if len(rows) > 1:
                cws = [22*mm,50*mm,18*mm,14*mm,30*mm,CW-134*mm]
                t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                    ("BACKGROUND",(0,0),(-1,0),DPR_COLOR),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                    ("VALIGN",(0,0),(-1,-1),"TOP"),
                    ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                    ("LEFTPADDING",(0,0),(-1,-1),4)]))
                elems += [t, _sp(5)]
        verbal = _as_list(rec.get("verbal_telephone_orders",[]))
        if verbal:
            elems.append(_sub_banner("VERBAL / TELEPHONE DRUG ORDERS", DPR_COLOR))
            rows = [[_p(h,S_TH) for h in ["Date/Time","Drug","Dose","Advised By","Received By","Admin Time","Nurse"]]]
            for v in verbal:
                if not isinstance(v, dict): continue
                rows.append([_p(_as_str(v.get("date_time","")),S_SMALL),
                             _p(_as_str(v.get("drug_name","")),S_SMALLB),
                             _p(_as_str(v.get("dose","")),S_SMALL),
                             _p(_as_str(v.get("advised_by_doctor","")),S_SMALL),
                             _p(_as_str(v.get("order_received_by","")),S_SMALL),
                             _p(_as_str(v.get("admin_time","")),S_SMALL),
                             _p(_as_str(v.get("nurse_sign","")),S_SMALL)])
            if len(rows) > 1:
                cws = [22*mm,44*mm,16*mm,30*mm,30*mm,20*mm,CW-162*mm]
                t = Table(rows,colWidths=cws,repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
                    ("BACKGROUND",(0,0),(-1,0),DPR_COLOR),("ROWBACKGROUNDS",(0,1),(-1,-1),[WHITE,ROW_ALT]),
                    ("VALIGN",(0,0),(-1,-1),"TOP"),
                    ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                    ("LEFTPADDING",(0,0),(-1,-1),4)]))
                elems += [t, _sp(4)]
    elems.append(_sp(4))
    return elems


def _render_investigation_records(records_list) -> list:
    """Render INVESTIGATION RECORD (KIMS/C.S/F-8) — Lab, Radiology, ECG/Echo, Other."""
    records_list = [r for r in (records_list or []) if isinstance(r, dict)]
    if not records_list:
        return []
    IR_COLOR = colors.HexColor("#1a237e")
    elems = [_banner("INVESTIGATION RECORD (KIMS/C.S/F-8)", IR_COLOR), _sp(3)]

    SECTION_MAP = [
        ("laboratory_services",  "Laboratory Services",
         ["sl_no","room_bed_no","investigation_name","advised_date_time",
          "sample_sent_by","sample_sent_date_time","sample_received_by",
          "sample_received_date_time","reports_received_by",
          "reports_received_date_time","remarks"],
         ["#","Room/Bed","Investigation","Advised","Sent By","Sent Time",
          "Rcvd By","Rcvd Time","Report By","Report Time","Remarks"]),
        ("radiology_services",   "Radiology Services",
         ["sl_no","room_bed_no","investigation_name","advised_date_time",
          "test_done_date_time","reports_received_by",
          "reports_received_date_time","remarks"],
         ["#","Room/Bed","Investigation","Advised","Done","Report By",
          "Report Time","Remarks"]),
        ("ecg_echo_tmt",         "Computerised ECG / 2D Echo / TMT",
         ["sl_no","room_bed_no","investigation_name","advised_date_time",
          "test_done_date_time","reports_received_by",
          "reports_received_date_time","remarks"],
         ["#","Room/Bed","Investigation","Advised","Done","Report By",
          "Report Time","Remarks"]),
        ("other_services",       "Other Services",
         ["sl_no","room_bed_no","investigation_name","advised_date_time",
          "test_done_date_time","reports_received_by",
          "reports_received_date_time","remarks"],
         ["#","Room/Bed","Investigation","Advised","Done","Report By",
          "Report Time","Remarks"]),
    ]

    for rec in records_list:
        for sec_key, sec_label, fields, headers in SECTION_MAP:
            entries = _as_list(rec.get(sec_key, []))
            if not entries:
                continue
            elems.append(_sub_banner(sec_label, IR_COLOR))
            rows = [[_p(h, S_TH) for h in headers]]
            for e in entries:
                if not isinstance(e, dict):
                    continue
                if not any(_as_str(e.get(f, "")) for f in fields[2:]):
                    continue  # skip blank rows
                rows.append([_p(_as_str(e.get(f, "")), S_SMALL) for f in fields])
            if len(rows) > 1:
                n = len(fields)
                # Fixed widths: #(10), Room(18), Inv(40), rest distributed
                fixed = [10*mm, 18*mm, 40*mm]
                rest  = (CW - sum(fixed)) / max(n - 3, 1)
                cws   = fixed + [rest] * (n - 3)
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0, 0), (-1, -1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0, 0), (-1,  0), IR_COLOR),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, ROW_ALT]),
                    ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING",     (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
                    ("LEFTPADDING",    (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING",   (0, 0), (-1, -1), 3),
                ]))
                elems += [t, _sp(4)]
    elems.append(_sp(4))
    return elems


def _render_treatment_charts(charts_list) -> list:
    """Render TREATMENT CHART (KIMS/C.S/F-24) — drugs + ward/bedside procedures."""
    charts_list = [c for c in (charts_list or []) if isinstance(c, dict)]
    if not charts_list:
        return []
    TC_COLOR = colors.HexColor("#004d40")
    elems = [_banner("TREATMENT CHART (KIMS/C.S/F-24)", TC_COLOR), _sp(3)]

    for chart in charts_list:
        date = _as_str(chart.get("date", ""))
        ward = _as_str(chart.get("ward", ""))
        hdr  = f"Date: {date}" + (f"  |  Ward: {ward}" if ward else "")
        if hdr.strip():
            elems.append(_p(hdr, S_SMALLB))
            elems.append(_sp(2))

        # ── Drug prescription table ──────────────────────────────────────────
        drugs = _as_list(chart.get("drugs", []))
        if drugs:
            elems.append(_sub_banner("Drug Prescription", TC_COLOR))
            rows = [[_p(h, S_TH) for h in
                     ["#", "Drug Name", "Dose", "Freq", "Route", "Admin Times", "Remarks"]]]
            for d in drugs:
                if not isinstance(d, dict):
                    continue
                drug_name = _as_str(d.get("drug_name", ""))
                if not drug_name:
                    continue
                rows.append([
                    _p(_as_str(d.get("sl_no",       "")), S_SMALL),
                    _p(drug_name,                         S_SMALLB),
                    _p(_as_str(d.get("dose",         "")), S_SMALL),
                    _p(_as_str(d.get("frequency",    "")), S_SMALL),
                    _p(_as_str(d.get("route",        "")), S_SMALL),
                    _p(_as_str(d.get("admin_times",  "")), S_SMALL),
                    _p(_as_str(d.get("remarks",      "")), S_SMALL),
                ])
            if len(rows) > 1:
                cws = [10*mm, 60*mm, 18*mm, 16*mm, 16*mm, 22*mm, CW - 142*mm]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0, 0), (-1, -1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0, 0), (-1,  0), TC_COLOR),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, ROW_ALT]),
                    ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING",     (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
                    ("LEFTPADDING",    (0, 0), (-1, -1), 4),
                ]))
                elems += [t, _sp(4)]

        # ── Nursing procedures table ─────────────────────────────────────────
        nursing = _as_list(chart.get("nursing_procedures", []))
        if nursing:
            elems.append(_sub_banner("Ward / Bedside / Nursing Procedures", TC_COLOR))
            rows = [[_p(h, S_TH) for h in ["#", "Name", "Frequency", "Timing", "Remarks"]]]
            for n in nursing:
                if not isinstance(n, dict):
                    continue
                name = _as_str(n.get("name", ""))
                if not name:
                    continue
                rows.append([
                    _p(_as_str(n.get("sl_no",     "")), S_SMALL),
                    _p(name,                            S_SMALLB),
                    _p(_as_str(n.get("frequency", "")), S_SMALL),
                    _p(_as_str(n.get("timing",    "")), S_SMALL),
                    _p(_as_str(n.get("remarks",   "")), S_SMALL),
                ])
            if len(rows) > 1:
                cws = [10*mm, 60*mm, 30*mm, 30*mm, CW - 130*mm]
                t = Table(rows, colWidths=cws, repeatRows=1, splitByRow=True)
                t.setStyle(TableStyle([
                    ("GRID",           (0, 0), (-1, -1), 0.3, GREY_LINE),
                    ("BACKGROUND",     (0, 0), (-1,  0), TC_COLOR),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, ROW_ALT]),
                    ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING",     (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
                    ("LEFTPADDING",    (0, 0), (-1, -1), 4),
                ]))
                elems += [t, _sp(4)]

        # ── Fluid balance ────────────────────────────────────────────────────
        fb = _as_dict(chart.get("fluid_balance", {}))
        fb_pairs = [
            ("IVF / Inflows",      _as_str(fb.get("ivf_inflows",      ""))),
            ("Oral Intake",        _as_str(fb.get("oral_intake",       ""))),
            ("Total Intake",       _as_str(fb.get("total_intake",      ""))),
            ("Urine Output",       _as_str(fb.get("urine_output",      ""))),
            ("Ultra Filtration",   _as_str(fb.get("ultra_filtration",  ""))),
            ("Total Output",       _as_str(fb.get("total_output",      ""))),
            ("Balance",            _as_str(fb.get("balance",           ""))),
        ]
        fb_pairs = [(k, v) for k, v in fb_pairs if v]
        if fb_pairs:
            elems.append(_sub_banner("Fluid Balance", TC_COLOR))
            fb_rows = []
            for i in range(0, len(fb_pairs), 2):
                l, lv = fb_pairs[i]
                r, rv = fb_pairs[i + 1] if i + 1 < len(fb_pairs) else ("", "")
                fb_rows.append([_p(l, S_LABEL), _p(lv, S_VAL),
                                 _p(r, S_LABEL), _p(rv, S_VAL)])
            cw4 = CW / 4
            t = Table(fb_rows, colWidths=[cw4*0.82, cw4*1.18]*2, splitByRow=True)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), BLUE_LITE),
                ("BACKGROUND", (0, 0), (0, -1),  LABEL_BG),
                ("BACKGROUND", (2, 0), (2, -1),  LABEL_BG),
                ("GRID",       (0, 0), (-1, -1), 0.3, GREY_LINE),
                ("VALIGN",     (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING",   (0, 0), (-1, -1), 5),
            ]))
            elems += [t, _sp(4)]

        # ── Handover notes ───────────────────────────────────────────────────
        notes = _as_str(chart.get("notes", ""))
        if notes:
            elems.append(_sub_banner("Notes / Handover", TC_COLOR))
            elems.append(_p(notes, S_BODY))
            elems.append(_sp(3))

        elems.append(_sp(6))
    return elems


def _render_nursing_notes(notes_list) -> list:
    """Render NURSING NOTES — simple key-value fallback."""
    notes_list = _as_list(notes_list)
    if not notes_list:
        return []
    elems = [_banner("NURSING NOTES", BLUE_MID), _sp(3)]
    for entry in notes_list:
        if not isinstance(entry, dict):
            elems.append(_p(_safe(entry), S_BODY))
            continue
        nn = _as_dict(entry.get("nursing_notes", entry))
        pairs = [(k.replace("_", " ").title(), _flatten(v))
                 for k, v in nn.items() if v]
        t = _kv_table(pairs)
        if t:
            elems += [t, _sp(4)]
    elems.append(_sp(4))
    return elems


def _render_timeline(data: dict) -> list:
    if not isinstance(data, dict):
        return []
    import re as _re
    events = []
    ds      = _as_dict(_as_list(data.get("death_summaries",[])) and _as_list(data.get("death_summaries",[]))[0] or {})
    pd_main = _as_dict(ds.get("patient_details",{}))
    op      = _as_dict(ds.get("operative_details",{}))
    diag    = _as_dict(ds.get("diagnosis",{}))

    adm = _dget(pd_main, "admission_date")
    if adm:
        events.append(("ADMISSION", adm, "Patient admitted"))

    surg = _as_str(op.get("surgery","") or diag.get("surgery",""))
    if surg:
        date_match = _re.search(r'(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})', surg)
        surg_date = date_match.group(1) if date_match else ""
        if not surg_date:
            surg_date = _as_str(op.get("surgery_date","") or op.get("date_of_surgery",""))
        events.append(("SURGERY", surg_date, surg[:80]))

    ddt = _dget(pd_main, "death_date_time")
    if ddt:
        events.append(("DEATH", ddt, "Patient expired"))

    if not events:
        return []

    COLOR_MAP = {
        "ADMISSION": colors.HexColor("#1565c0"),
        "SURGERY":   colors.HexColor("#6a1b9a"),
        "DEATH":     colors.HexColor("#b71c1c"),
    }
    rows = [[_p("Event",S_TH), _p("Date / Time",S_TH), _p("Details",S_TH)]]
    for ev, dt, detail in events:
        rows.append([_p(ev, S_TH), _p(dt, S_SMALL), _p(detail, S_SMALL)])
    t = Table(rows, colWidths=[28*mm, 42*mm, CW-70*mm], splitByRow=True)
    rules = [
        ("GRID",(0,0),(-1,-1),0.3,GREY_LINE),
        ("BACKGROUND",(0,0),(-1,0),BLUE_MID),
        ("TOPPADDING",(0,0),(-1,-1),4),
        ("BOTTOMPADDING",(0,0),(-1,-1),4),
        ("LEFTPADDING",(0,0),(-1,-1),5),
        ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
    ]
    for i,(ev,_,_) in enumerate(events,1):
        rules.append(("BACKGROUND",(0,i),(0,i),COLOR_MAP.get(ev,BLUE_MID)))
    t.setStyle(TableStyle(rules))
    return [_banner("TREATMENT TIMELINE", GREEN_HDR), _sp(3), t, _sp(8)]


# ══════════════════════════════════════════════════════════════════════════════
# PAGE FOOTER
# ══════════════════════════════════════════════════════════════════════════════

def _make_page_callbacks(patient_name: str, ip_no: str):
    def _draw(canvas, doc):
        canvas.saveState()
        w, h = A4
        canvas.setStrokeColor(NAVY)
        canvas.setLineWidth(0.5)
        canvas.line(L_MARGIN, 10*mm, w-R_MARGIN, 10*mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(L_MARGIN, 7*mm, f"Patient: {patient_name}  |  IP No: {ip_no}")
        canvas.drawRightString(w-R_MARGIN, 7*mm, f"Page {doc.page}")
        canvas.restoreState()
    return _draw, _draw


# ══════════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

def generate_case_sheet_pdf(json_data: dict, output_path: str) -> None:
    try:
        if not isinstance(json_data, dict):
            raise ValueError(f"json_data must be a dict, got {type(json_data).__name__}")

        json_data = _deep_parse(json_data)

        death_summaries = _as_list(json_data.get("death_summaries", []))
        ds              = _as_dict(death_summaries[0] if death_summaries else {})
        pd_main         = _as_dict(ds.get("patient_details", {}))

        patient_name = _as_str(pd_main.get("patient_name", "")) or "Unknown Patient"
        ip_no        = _as_str(pd_main.get("ip_no", "") or pd_main.get("ip_number", ""))

        import os
        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        # ── Page footer callback factory ──────────────────────────────────────
        def _make_footer(pname, ipno):
            def _draw(canvas, doc):
                canvas.saveState()
                w, h = canvas._pagesize
                canvas.setStrokeColor(NAVY)
                canvas.setLineWidth(0.5)
                canvas.line(L_MARGIN, 10*mm, w - R_MARGIN, 10*mm)
                canvas.setFont("Helvetica", 7)
                canvas.setFillColor(colors.HexColor("#555555"))
                canvas.drawString(L_MARGIN, 7*mm, f"Patient: {pname}  |  IP No: {ipno}")
                canvas.drawRightString(w - R_MARGIN, 7*mm, f"Page {doc.page}")
                canvas.restoreState()
            return _draw

        footer = _make_footer(patient_name, ip_no)

        # ── Portrait page template ────────────────────────────────────────────
        portrait_frame = Frame(
            L_MARGIN, 18*mm,
            PAGE_W - L_MARGIN - R_MARGIN,
            PAGE_H - T_MARGIN - 18*mm,
            id="portrait_body"
        )
        portrait_tpl = PageTemplate(
            id="portrait",
            frames=[portrait_frame],
            onPage=footer,
            pagesize=A4,
        )

        # ── Landscape page template ───────────────────────────────────────────
        LW, LH = landscape(A4)
        landscape_frame = Frame(
            L_MARGIN, 18*mm,
            LW - L_MARGIN - R_MARGIN,
            LH - T_MARGIN - 18*mm,
            id="landscape_body"
        )
        landscape_tpl = PageTemplate(
            id="landscape",
            frames=[landscape_frame],
            onPage=footer,
            pagesize=landscape(A4),
        )

        # ── Build document ────────────────────────────────────────────────────
        doc = BaseDocTemplate(
            output_path,
            pagesize=A4,
            leftMargin=L_MARGIN, rightMargin=R_MARGIN,
            topMargin=T_MARGIN,  bottomMargin=18*mm,
        )
        doc.addPageTemplates([portrait_tpl, landscape_tpl])

        story = []
        story += _render_hospital_header()
        story += _render_patient_details(pd_main)
        story += _render_timeline(json_data)
        story += _render_consultants(ds.get("consultants", []))
        story += _render_diagnosis(_as_dict(ds.get("diagnosis", {})))
        story += _render_clinical_info(_as_dict(ds.get("clinical_information", {})))
        story += _render_on_examination(_as_dict(ds.get("on_examination", {})))
        story += _render_operative_details(_as_dict(ds.get("operative_details", {})))
        story += _render_course_in_hospital(ds.get("course_in_hospital", ""))
        story += _render_cause_of_death(ds.get("cause_of_death", {}))
        # Render "INVESTIGATIONS DONE DURING COURSE OF STAY" from the DS page
        _ds_inv = ds.get("investigations_during_stay")
        if _ds_inv:
            story.append(_banner("INVESTIGATIONS DONE DURING COURSE OF STAY",
                                 colors.HexColor("#006064")))
            story.append(_sp(3))
            if isinstance(_ds_inv, list) and _ds_inv:
                if isinstance(_ds_inv[0], str):
                    # Qwen returned flat list of strings: ["Hb: 11.2", "WBC: 9400"]
                    from reportlab.platypus import ListFlowable, ListItem
                    for _item in _ds_inv:
                        if str(_item).strip():
                            story.append(_p(str(_item).strip(), S_BODY))
                    story.append(_sp(3))
                else:
                    # OCR extracted lab_sections format
                    story += _render_lab_reports([{"lab_sections": _ds_inv}])[2:]
        story += _render_lab_reports(json_data.get("lab_reports", []))
        story += _render_prescriptions(json_data.get("prescriptions", []))
        story += _render_doctor_notes(json_data.get("doctor_notes", []))
        story += _render_ventilator_bundle(json_data.get("ventilator_bundles", []))
        story += _render_nurse_progress(json_data.get("nurse_progress_notes", []))
        story += _render_nursing_care_plans(json_data.get("nursing_care_plans", []))
        story += _render_nursing_assessment(json_data.get("nursing_initial_assessments", []))
        story += _render_iv_infusion_charts(json_data.get("iv_infusion_charts", []))
        story += _render_grbs_charts(json_data.get("grbs_charts", []))   # landscape pages
        story += _render_preanesthetic_evaluation(json_data.get("preanesthetic_evaluations", []))
        story += _render_anaesthesia_records(json_data.get("anaesthesia_records", []))
        story += _render_hemodialysis_charts(json_data.get("hemodialysis_charts", []))
        story += _render_rt_feed_charts(json_data.get("rt_feed_charts", []))
        story += _render_intensive_care_charts(json_data.get("intensive_care_charts", []))
        story += _render_iabp_charts(json_data.get("iabp_charts", []))
        story += _render_cardio_pulmonary_rehab(json_data.get("cardio_pulmonary_rehab", []))
        story += _render_family_counselling(json_data.get("family_counselling", []))
        story += _render_blood_transfusion_records(json_data.get("blood_transfusion_records", []))
        story += _render_ecg_reports(json_data.get("ecg_reports", []))
        story += _render_intraoperative_nursing_records(json_data.get("intraoperative_nursing_records", []))
        story += _render_pre_op_checklists(json_data.get("pre_op_checklists", []))
        story += _render_surgical_safety_checklists(json_data.get("surgical_safety_checklists", []))
        story += _render_ward_transfer_records(json_data.get("ward_transfer_records", []))
        story += _render_investigation_result_charts(json_data.get("investigation_result_charts", []))
        story += _render_investigation_records(json_data.get("investigation_records", []))
        story += _render_treatment_charts(json_data.get("treatment_charts", []))
        story += _render_nursing_notes(json_data.get("nursing_notes", []))
        story += _render_regular_prescriptions(json_data.get("regular_prescriptions", []))
        story += _render_drug_prescription_records(json_data.get("drug_prescription_records", []))
        story += _render_document_metadata(_as_dict(ds.get("document_metadata", {})))

        handled = {
            "death_summaries","prescriptions","doctor_notes","ventilator_bundles",
            "nurse_progress_notes","nursing_initial_assessments","nursing_care_plans",
            "nursing_notes","lab_reports","iv_infusion_charts","grbs_charts",
            "preanesthetic_evaluations","cardio_pulmonary_rehab","family_counselling",
            "anaesthesia_records",
            "hemodialysis_charts",
            "rt_feed_charts",
            "intensive_care_charts",
            "iabp_charts",
            "blood_transfusion_records","ecg_reports","surgical_safety_checklists",
            "ward_transfer_records","regular_prescriptions","drug_prescription_records",
            "investigation_result_charts","pre_op_checklists",
            "intraoperative_nursing_records","investigation_records","treatment_charts",
        }
        for key, value in json_data.items():
            if key in handled or value in (None, "", [], {}):
                continue
            story += _render_unknown(key, value)

        doc.build(story)
        print(f"✅ PDF Generated: {output_path}")

    except Exception as e:
        import traceback
        print(f"❌ PDF ERROR: {e}")
        traceback.print_exc()


generate_pdf = generate_case_sheet_pdf