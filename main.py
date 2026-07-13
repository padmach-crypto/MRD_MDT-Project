"""
main.py -- MRD Case Sheet Pipeline (Clean Final Production Version)
"""

from __future__ import annotations

import os
import re
import traceback
import json
import threading

from typing import Dict, List
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import get_close_matches

from app.models.paddle_ocr_model import PaddleOCRModel
from app.models.qwen_model import QwenModel, classify_document_visually

from app.services import validation_service, storage_service
from app.services.pdf_generator import generate_case_sheet_pdf

from app.services.document_classifier import classify_document
from app.utils.ocr_cleaner import clean_ocr_text
from app.utils.checkbox_utils import normalize_checkbox, normalize_checkbox_list_with_all


# =============================================================================
# MODEL SINGLETONS
# =============================================================================

ocr_model = PaddleOCRModel()
llm_model = QwenModel()

VALID_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp")

MAX_WORKERS = 2    # Reduced to 2: prevents timeout overload when DS+NIA run together
OCR_WORKERS = 8    # Parallel workers for image loading + classification
                   # OCR itself is serialized (PaddleOCR is NOT thread-safe)

MULTI_PAGE_TYPES = {
    "NURSING INITIAL ASSESSMENT",
    "GRBS CHART",
    "NURSE PROGRESS NOTES",
    "NURSING CARE PLAN",
    "IV INFUSION CHART",
    "INVESTIGATION RESULT CHART",
    "OTHER INVESTIGATION RESULT",
    "DOCTOR NOTES",
    "INVESTIGATION RECORD",   # KIMS/C.S/F-8 front+back are one logical form
    "TREATMENT CHART",        # KIMS/C.S/F-24 front+back are one logical form
}

OCR_VETO_TYPES = {
    "LAB REPORT",
    "ECG REPORT",
    "GRBS CHART",
    "IV INFUSION CHART",
    "SURGICAL SAFETY CHECKLIST",
    "BLOOD TRANSFUSION RECORD",
    "DEATH SUMMARY",
    "PRESCRIPTION",
    "REGULAR PRESCRIPTION",
    "DRUG PRESCRIPTION RECORD",
    "NURSING INITIAL ASSESSMENT",
    "INVESTIGATION RESULT CHART",
    "OTHER INVESTIGATION RESULT",
    "PRE OPERATIVE CHECKLIST",
    "INTRAOPERATIVE NURSING RECORD",
    "TREATMENT CHART",
    # ANAESTHESIA RECORD must be in OCR_VETO_TYPES so that AR page 3,
    # which follows other document types (including IRC), is correctly
    # classified as AR rather than inheriting the previous page's type.
    "ANAESTHESIA RECORD",
    "HEMODIALYSIS CHART",
    "RT FEED CHART",
    "INTENSIVE CARE CHART",
    "IABP CHART",
    # it is a 2-page form (front+back) but NOT a continuation type.
    # Including it here caused Image_195 (WTR) to be locked as IR when
    # it followed Image_147/148 in the page sequence. The pixel detector
    # and WTR OCR signals are sufficient for per-page classification.
    # NOTE: NCP/NPN intentionally NOT in OCR_VETO_TYPES --
    # they are in MULTI_PAGE_TYPES and need grouping to work correctly.
    # Their classification is enforced by the NCP/NPN guards instead.
}

# =============================================================================
# MEDICAL TERMS
# =============================================================================

MEDICAL_TERMS = [
    "VSD", "ASD", "PDA", "TOF",
    "PICU", "PCTICU", "NICU", "ICU",
    "BP", "SpO2",
    "FENTANYL", "Morphine", "Midazolam",
    "sternotomy", "Debanding", "Cardiothoracic",
    "Adrenaline", "Phenobarbitone",
    "Acinetobacter", "ventilation", "sepsis", "ARDS",
]

# =============================================================================
# OCR NORMALIZATION
# =============================================================================

def normalize_medical_text(text: str) -> str:

    if not text:
        return text

    hard_fixes = {
        "RP": "BP", "SP02": "SpO2", "SPO2": "SpO2",
        "PCTILU": "PCTICU", "PICLU": "PICU",
        "FENTANYI": "FENTANYL", "FemanyI": "FENTANYL",
        "FentanyI": "FENTANYL", "MR0R": "MRD",
        "n0omcgy": "100mcg", "1CU": "ICU",
        "PAl": "PA", "S/PPA": "S/P PA",
    }

    for wrong, correct in hard_fixes.items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", correct, text, flags=re.IGNORECASE)

    words = text.split()
    corrected_words = []

    for word in words:
        clean_word = re.sub(r'[^A-Za-z0-9]', '', word)
        if len(clean_word) < 2:
            corrected_words.append(word)
            continue
        match = get_close_matches(clean_word, MEDICAL_TERMS, n=1, cutoff=0.80)
        if match:
            corrected = match[0]
            word = re.sub(clean_word, corrected, word, flags=re.IGNORECASE)
        corrected_words.append(word)

    return " ".join(corrected_words)


# =============================================================================
# COLLECT IMAGES
# =============================================================================

def collect_images(folder_path: str) -> List[str]:
    files = sorted(
        f for f in os.listdir(folder_path)
        if f.lower().endswith(VALID_EXT)
    )
    all_paths = [os.path.join(folder_path, f) for f in files]

    # ── Deduplicate images ────────────────────────────────────────────────────
    # Skips images whose file content is byte-for-byte identical to a
    # previously seen image (exact duplicate upload).
    # Does NOT skip near-duplicates (same form, different handwritten values)
    # because those contain different patient data and must both be processed.
    import hashlib
    seen_md5: dict = {}   # md5_hex -> first path that had this hash
    unique_paths: list = []
    skipped: list = []

    for path in all_paths:
        fname = os.path.basename(path)
        try:
            with open(path, 'rb') as _f:
                md5 = hashlib.md5(_f.read()).hexdigest()
            if md5 in seen_md5:
                prev_fname = os.path.basename(seen_md5[md5])
                print(f"  [DEDUP] Skipping '{fname}' -- exact duplicate of '{prev_fname}'")
                skipped.append(fname)
            else:
                seen_md5[md5] = path
                unique_paths.append(path)
        except Exception:
            # Read error -- keep the image (fail safe)
            unique_paths.append(path)

    if skipped:
        print(f"  [DEDUP] Removed {len(skipped)} exact duplicate(s), "
              f"kept {len(unique_paths)} unique image(s).")
    return unique_paths


# =============================================================================
# DATE EXTRACTION
# =============================================================================

def extract_correct_date(ocr_text):
    patterns = [
        r'\b(\d{1,2}/\d{1,2}/\d{2,4})\b',
        r'\b(\d{1,2}-\d{1,2}-\d{2,4})\b',
    ]
    all_dates = []
    for pattern in patterns:
        matches = re.findall(pattern, ocr_text)
        all_dates.extend(matches)
    if not all_dates:
        return ""
    return all_dates[0]


# =============================================================================
# STRIP EMPTY VALUES
# =============================================================================

def _as_str(v) -> str:
    if v is None: return ""
    if isinstance(v, str): return v.strip()
    return str(v).strip()


def strip_empty(obj):
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            v = strip_empty(v)
            if v is None: continue
            if v == "": continue
            if v == []: continue
            if v == {}: continue
            cleaned[k] = v
        return cleaned
    elif isinstance(obj, list):
        cleaned = [strip_empty(item) for item in obj]
        cleaned = [item for item in cleaned if item not in (None, "", [], {})]
        return cleaned
    else:
        return obj


# =============================================================================
# VALID PRESCRIPTION
# =============================================================================

def is_valid_prescription(item):
    if not isinstance(item, dict):
        return False
    meaningful_fields = [
        item.get("prescription_number"),
        item.get("drug_name"),
        item.get("prescribed_dosage"),
        item.get("dosage"),
        item.get("issued_dosage"),
        item.get("date"),
    ]
    return any(x and str(x).strip() for x in meaningful_fields)


# =============================================================================
# DEDUPLICATE PRESCRIPTIONS
# =============================================================================

def deduplicate_prescriptions(items):
    seen = set()
    final = []
    empty_count = 0
    for item in items:
        prescription_number = str(item.get("prescription_number", "")).strip()
        date      = str(item.get("date", "")).strip()
        drug_name = str(item.get("drug_name", "")).strip()
        dosage    = str(item.get("prescribed_dosage") or item.get("dosage", "")).strip()

        if not any([prescription_number, date, drug_name, dosage]):
            continue

        if prescription_number:
            key = ("rx", prescription_number)
        elif drug_name and date:
            key = ("drug", drug_name[:30], date)
        else:
            empty_count += 1
            key = ("empty", empty_count)

        if key in seen:
            continue
        seen.add(key)
        final.append(item)
    return final


# =============================================================================
# CLEAN PRESCRIPTION
# =============================================================================

def clean_prescription_fields(data, ocr_text):
    remove_fields = [
        "issued_by", "received_by", "received_date",
        "authorised_doctor", "authorized_doctor",
        "reg_number", "reg_no"
    ]
    for field in remove_fields:
        data.pop(field, None)
    correct_date = extract_correct_date(ocr_text)
    if correct_date:
        data["date"] = correct_date
    return data


# =============================================================================
# STRIP DOCUMENT TYPE FIELDS
# =============================================================================

def strip_document_type_fields(result, keep_patient_details=False):
    if isinstance(result, dict):
        result.pop("document_type", None)
        result.pop("_document_type", None)
        # Remove the nested patient_details dict from non-DS documents.
        # NOTE: only remove the NESTED "patient_details" object.
        # Do NOT remove top-level "ip_no", "patient_name", "umr_no" etc. —
        # those are clinical identifiers on forms like ICC, HD Chart, AR, RT Feed.
        if not keep_patient_details:
            result.pop("patient_details", None)
    return result


# =============================================================================
# SCORE DEATH SUMMARY COMPLETENESS
# =============================================================================

def score_death_summary(ds: dict) -> int:
    score = 0
    pd = ds.get("patient_details", {})
    if not isinstance(pd, dict):
        pd = {}
    for field in [
        "patient_name", "age_gender", "ip_no", "umr_no",
        "doctor_name", "primary_consultant", "specialization",
        "ward_room_bed", "address", "mobile_no",
        "admission_date", "death_date_time",
    ]:
        if str(pd.get(field, "")).strip():
            score += 1
    ci = ds.get("clinical_information", {})
    if not isinstance(ci, dict):
        ci = {}
    for field in ["chief_complaints", "present_history", "past_history", "birth_history"]:
        if str(ci.get(field, "")).strip():
            score += 1
    op = ds.get("operative_details", {})
    if isinstance(op, dict) and str(op.get("surgery", "")).strip():
        score += 1
    return score


# =============================================================================
# MERGE DEATH SUMMARIES
# =============================================================================

def _apply_cross_page_continuation(ds_list: list, ocr_texts: list) -> list:
    """
    After each DS page is processed independently by Qwen, this function:
    1. Detects text at the TOP of page N+1 (before its first heading) and
       appends it to the matching field in page N's ds_result.
    2. Uses the RAW OCR text (not cleaned) for reliable heading detection.
    """
    if not ds_list or len(ds_list) < 2:
        return ds_list

    # Matches section headings -- no ^ anchor so works without newline
    # Includes merged PaddleOCR variants (no spaces between words)
    HEADING_RE = re.compile(
        r'(?:PAST\s*HISTORY|BIRTH\s*HISTORY|ON\s*EXAMINATION'
        r'|COURSE\s*IN\s*THE\s*HOSPITAL|CourseintheHospital|COURSEINTHEHOSPITAL'
        r'|CAUSE\s*OF\s*DEATH|CauseofDeath|CAUSEOFDEATH'
        r'|CHIEF\s*COMPLAINTS|PRESENT\s*HISTORY|PRIMARY\s*CONSULTANT'
        r'|DIAGNOSIS|PATIENT\s*DETAILS|OPERATIVE\s*DETAILS)',
        re.IGNORECASE)

    HEADING_TO_FIELD = {
        'present history':        ('clinical_information', 'present_history'),
        'past history':           ('clinical_information', 'past_history'),
        'birth history':          ('clinical_information', 'birth_history'),
        'chief complaints':       ('clinical_information', 'chief_complaints'),
        'course in the hospital': ('course_in_hospital',   None),
    }

    NOISE_RE = re.compile(
        r'(?:https?://|kimshospitals|tab=All|discharge-summar'
        r'|Patient\s*Name|MRSE|IPSE|\bEHR\b|\brams\b'
        r'|\d+,\d+.*(?:AM|PM)'
        r'|^\d{1,2}[/:,]\d{1,2}'
        r'|erro\s+ma|Patnaese)',
        re.IGNORECASE)

    def _last_heading(raw_ocr: str) -> str:
        """Return the LAST heading found in this page's OCR text."""
        all_m = list(HEADING_RE.finditer(raw_ocr))
        if not all_m:
            return ""
        heading = re.sub(r'\s+', ' ', all_m[-1].group().strip()).lower()
        # Normalize merged variants back to canonical form
        if 'course' in heading and ('hospital' in heading or 'hosp' in heading):
            return 'course in the hospital'
        if 'cause' in heading and 'death' in heading:
            return 'cause of death'
        return heading

    def _top_continuation(raw_ocr: str) -> str:
        """Clean text at the top of a page before the FIRST heading."""
        m = HEADING_RE.search(raw_ocr)
        if not m or m.start() == 0:
            return ""
        top = raw_ocr[:m.start()].strip()
        if not top:
            return ""
        good = []
        for ln in top.splitlines():
            ln = ln.strip()
            if not ln or len(ln) < 8:
                continue
            if NOISE_RE.search(ln):
                continue
            # Must be mostly alphabetic
            if sum(c.isalpha() for c in ln) / len(ln) < 0.45:
                continue
            good.append(ln)
        result = ' '.join(good).strip()
        return result if len(result) > 15 else ""

    def _append_to_field(ds: dict, top_key: str, sub_key, text: str):
        """Append text to the right field without duplication."""
        if top_key == 'course_in_hospital':
            existing = str(ds.get('course_in_hospital') or '').strip()
            if text and text not in existing:
                ds['course_in_hospital'] = (existing + ' ' + text).strip()
        else:
            ci = ds.get(top_key) or {}
            if not isinstance(ci, dict):
                ci = {}
            existing = str(ci.get(sub_key) or '').strip()
            if text and text not in existing:
                ci[sub_key] = (existing + ' ' + text).strip()
            ds[top_key] = ci

    for i in range(1, len(ds_list)):
        if i >= len(ocr_texts):
            break
        cont = _top_continuation(ocr_texts[i])
        prev_heading = _last_heading(ocr_texts[i - 1])
        print(f"    Cross-page i={i}: cont={len(cont)} chars, prev_heading={repr(prev_heading)}")
        if not cont:
            continue
        if not prev_heading:
            continue

        matched = False
        for hk, field in HEADING_TO_FIELD.items():
            if hk in prev_heading:
                _append_to_field(ds_list[i - 1], field[0], field[1], cont)
                print(f"    Cross-page: appended {len(cont)} chars "
                      f"to {field[0]}{('.' + field[1]) if field[1] else ''}")
                matched = True
                break

        # Fallback: if prev_heading is unknown but the CURRENT page is a
        # continuation page (has CoD signal, no DS header, no course heading),
        # and the previous page has course_in_hospital -- append to it.
        if not matched:
            _curr_raw = ocr_texts[i]
            _has_cod = bool(re.search(
                r'Cause\s*of\s*Death|CauseofDeath|Despite\s+all\s+resuscitative',
                _curr_raw, re.IGNORECASE))
            _has_course = bool(re.search(r'Course\s*in\s*the\s*Hospital',
                                          _curr_raw, re.IGNORECASE))
            _has_ds_hdr = bool(re.search(r'PATIENT\s+DETAILS|DEATH\s+SUMMARY',
                                          _curr_raw, re.IGNORECASE))
            _prev_has_course = bool(str(ds_list[i-1].get('course_in_hospital','') or '').strip())
            if _has_cod and not _has_course and not _has_ds_hdr and _prev_has_course:
                _append_to_field(ds_list[i - 1], 'course_in_hospital', None, cont)
                print(f"    Cross-page fallback: appended {len(cont)} chars to course_in_hospital")

    return ds_list


def merge_death_summaries(summaries: list) -> list:
    if not summaries:
        return []

    def _has_data(obj) -> bool:
        if isinstance(obj, dict):
            return any(_has_data(v) for v in obj.values())
        elif isinstance(obj, list):
            return bool(obj) and any(_has_data(v) for v in obj)
        return bool(obj and str(obj).strip())

    # Text fields where we prefer the LONGER value across pages.
    # e.g. Image_005 has past_history="HTN", Image_006 has the full paragraph.
    # The merge should keep the longer one, not stop at the first non-empty value.
    PREFER_LONGER_FIELDS = {
        "past_history", "present_history", "birth_history", "chief_complaints",
        "immediate", "antecedent", "underlying",  # cause_of_death sub-fields
    }

    def _deep_merge_ds(base: dict, overlay: dict) -> dict:
        if not isinstance(base, dict) or not isinstance(overlay, dict):
            return base if _has_data(base) else overlay
        result = dict(base)
        for k, v in overlay.items():
            existing = result.get(k)
            if k == "course_in_hospital":
                base_str = str(existing).strip() if existing else ""
                over_str = _clean_course_text(str(v).strip()) if v else ""
                if not over_str:
                    continue
                if not base_str:
                    result[k] = over_str
                else:
                    # Append continuation if it brings genuinely new content:
                    # - tail fingerprint (last 80 chars) not already in base, OR
                    # - over_str is not fully contained in base (not a duplicate)
                    tail_fp = over_str[-80:].strip()
                    head_fp = over_str[:80].strip()
                    already_in_base = (tail_fp and tail_fp in base_str) or (over_str in base_str)
                    if not already_in_base:
                        result[k] = base_str + " " + over_str
                continue
            # For specific text fields: keep the longer value
            if k in PREFER_LONGER_FIELDS:
                v_str = str(v).strip() if v else ""
                e_str = str(existing).strip() if existing else ""
                if len(v_str) > len(e_str):
                    result[k] = v
                continue
            if not _has_data(existing):
                result[k] = v
            elif isinstance(existing, dict) and isinstance(v, dict):
                result[k] = _deep_merge_ds(existing, v)
            elif isinstance(existing, list) and isinstance(v, list):
                seen = {str(x) for x in existing}
                result[k] = existing + [x for x in v if str(x) not in seen]
        return result

    has_data_pages = [ds for ds in summaries if _has_data(ds)]
    if not has_data_pages:
        return []
    if len(has_data_pages) == 1:
        return has_data_pages

    best = max(has_data_pages, key=score_death_summary)

    for ds in has_data_pages:
        if ds is best:
            continue
        best = _deep_merge_ds(best, ds)

    # Post-merge cleanup: remove from course_in_hospital any content that
    # already appears in clinical_information sub-fields (past_history,
    # birth_history, present_history). Qwen sometimes includes history text
    # inside course_in_hospital when both sections appear on the same DS page.
    course = str(best.get("course_in_hospital", "") or "").strip()
    if course:
        ci = best.get("clinical_information", {}) or {}
        _hist_fields = ["past_history", "birth_history", "present_history",
                        "chief_complaints"]
        for _hf in _hist_fields:
            _hist_text = str(ci.get(_hf, "") or "").strip()
            if not _hist_text or len(_hist_text) < 40:
                continue
            # Remove the history text from course if it appears there verbatim
            # or as a near-duplicate (check 60-char fingerprint)
            _fp = _hist_text[:60].strip()
            if _fp and _fp in course:
                # Find and remove this block from course
                _idx = course.find(_fp)
                if _idx >= 0:
                    # Find end of this history block (next meaningful sentence gap)
                    _end_idx = _idx + len(_hist_text)
                    if _end_idx > len(course):
                        _end_idx = len(course)
                    course = (course[:_idx] + course[_end_idx:]).strip()
        # Remove exact duplicate sentences/paragraphs within course_in_hospital itself
        # (caused by cross-page appends merging the same content twice).
        # Split on sentence-ending punctuation but NOT on medical abbreviations
        # (Inj., Dr., s/o, i/v/o etc.) to avoid over-splitting short fragments.
        _sentences = re.split(r'(?<=[^A-Za-z/]{1})(?<=[.!?])\s+(?=[A-Z])', course)
        _seen_sents = []
        _deduped = []
        for _sent in _sentences:
            _sent = _sent.strip()
            if not _sent:
                continue
            # Use first 100 chars as dedup key (longer key = less false positives)
            _key = re.sub(r'\s+', ' ', _sent.lower())[:100]
            if _key and _key not in _seen_sents:
                _seen_sents.append(_key)
                _deduped.append(_sent)
        course = " ".join(_deduped).strip()
        best["course_in_hospital"] = course

    return [best]


def _fix_garbled_npn_entry(note: dict) -> None:
    """
    Fix a nurse progress note entry where Qwen dumped everything into
    the notes field as a garbled string instead of structured fields.
    """
    if not isinstance(note, dict):
        return

    # Already has structured fields -- nothing to fix
    if note.get("documented_by") or note.get("documented_on"):
        return

    notes_raw = note.get("notes", "")
    if not notes_raw:
        return

    # Convert list to string if needed
    if isinstance(notes_raw, list):
        notes_str = " | ".join(str(n) for n in notes_raw)
    else:
        notes_str = str(notes_raw)

    date_m = re.search(r'(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})', notes_str)
    time_m = re.search(r'(\d{1,2}:\d{2})', notes_str)
    nurse_m = re.search(
        r'(?:By|Man|men)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)',
        notes_str, re.IGNORECASE)

    if date_m:
        note["documented_on"] = date_m.group(1)
    if time_m:
        note["time"] = time_m.group(1)
    if nurse_m:
        note["documented_by"] = nurse_m.group(1).strip()

    segments = [s.strip() for s in notes_str.split("|") if s.strip()]
    clean_notes = []
    SKIP_PATTERNS = [
        r"^Date$", r"^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}",
        r"^\d{1,2}:\d{2}$",
        r"^Progr\w*",
        r"^[A-Z][a-z]+\d{2,}",
        r"^[\d\s\.,:]+$",
        r"^[A-Z]+\d{4,}",
    ]
    for seg in segments:
        seg_up = seg.upper()
        is_skip = any(re.match(p, seg, re.IGNORECASE) for p in SKIP_PATTERNS)
        if is_skip:
            continue
        seg_clean = re.sub(r"([A-Z])FOR\s", r"\1 FOR ", seg)
        seg_clean = re.sub(r"WO\.FEV", "NO FEV", seg_clean)
        clean_notes.append(seg_clean)

    if clean_notes:
        note["notes"] = clean_notes
    elif notes_str:
        lines = [l.strip() for l in notes_str.replace("|", "\n").split("\n")
                 if l.strip() and len(l.strip()) > 2]
        if lines:
            note["notes"] = lines


def _normalize_nurse_progress(result: dict) -> dict:
    if not isinstance(result, dict): return result
    if "progress_notes" in result and isinstance(result.get("patient_details"), dict):
        pn = result.get("progress_notes", [])
        if isinstance(pn, list):
            for note in pn:
                if not isinstance(note, dict): continue
                _fix_garbled_npn_entry(note)
        return result
    fixed = {}
    PMAP = {
        "patient_name": "patient_name", "umr_number": "umr_no", "umr_no": "umr_no",
        "ip_number": "ip_no", "ip_no": "ip_no", "age_gender": "age_gender",
        "doctor_name": "doctor_name", "department": "department",
        "doa": "admission_date", "admission_date": "admission_date",
        "ward_room_bed": "ward_room_bed", "ns_room": "ward_room_bed",
    }
    flat = {PMAP[k]: v for k, v in result.items() if k in PMAP and v}
    if flat and not isinstance(result.get("patient_details"), dict):
        fixed["patient_details"] = flat
    elif isinstance(result.get("patient_details"), dict):
        fixed["patient_details"] = result["patient_details"]
    fixed["summary_period"] = result.get("summary_period", "")
    pn = result.get("progress_notes", [])
    if not pn:
        for alt in ["24hr_summary", "notes", "progress_note", "nurse_notes"]:
            val = result.get(alt)
            if isinstance(val, list) and val: pn = val; break
            elif isinstance(val, dict):
                inner = val.get("notes") or val.get("progress_notes") or []
                if inner: pn = inner; break
    fixed["progress_notes"] = pn if isinstance(pn, list) else []
    skip = set(PMAP) | {"patient_details","summary_period","progress_notes","24hr_summary","_document_type","document_type"}
    for k, v in result.items():
        if k not in skip: fixed[k] = v
    return fixed


def _normalize_nursing_care_plan(result: dict) -> dict:
    if not isinstance(result, dict): return result
    if "care_plans" in result and isinstance(result.get("patient_details"), dict):
        return result
    fixed = {}
    PMAP = {
        "patient_name": "patient_name", "umr_number": "umr_no", "umr_no": "umr_no",
        "ip_number": "ip_no", "ip_no": "ip_no", "age_gender": "age_gender",
        "doctor_name": "doctor_name", "department": "department",
        "doa": "admission_date", "admission_date": "admission_date",
        "ward_room_bed": "ward_room_bed", "ns_room": "ward_room_bed",
    }
    flat = {PMAP[k]: v for k, v in result.items() if k in PMAP and v}
    if flat and not isinstance(result.get("patient_details"), dict):
        fixed["patient_details"] = flat
    elif isinstance(result.get("patient_details"), dict):
        fixed["patient_details"] = result["patient_details"]
    fixed["summary_period"] = result.get("summary_period", "")
    cp = result.get("care_plans", [])
    if not cp:
        for alt in ["care_plan", "plans", "nursing_plans", "entries"]:
            val = result.get(alt)
            if isinstance(val, list) and val: cp = val; break
    fixed["care_plans"] = cp if isinstance(cp, list) else []
    skip = set(PMAP) | {"patient_details","summary_period","care_plans","_document_type","document_type"}
    for k, v in result.items():
        if k not in skip: fixed[k] = v
    return fixed


def _normalize_nursing_initial_assessment(result: dict) -> dict:
    if not isinstance(result, dict):
        return result
    if (isinstance(result.get("patient_details"), dict) and
            isinstance(result.get("assessment"), dict) and
            isinstance(result.get("vitals"), dict)):
        asmt = result.get("assessment", {})
        promoted = dict(result)
        PROMOTE = [
            "orientation_to_patient","speech","impairment_disability",
            "ability_to_eat","ability_to_bath","allergies_adverse_reactions",
            "medication_reconciliation","source_of_previous_medication",
            "sleeping_pattern","respiration_breathing_pattern",
            "gastrointestinal_condition","bowel","bladder","skin",
            "pressure_sore","fluid_status","fluid_intake_process",
            "appetite","diet","intake_mode","coping_mechanism",
            "family_needs","spiritual_needs","language_spoken",
            "pain_assessment","completed_by","task_completed_time",
        ]
        for field in PROMOTE:
            if asmt.get(field) and not promoted.get(field):
                promoted[field] = asmt[field]
        return promoted
    fixed = {}
    PATIENT_MAP = {
        "patient_name": "patient_name",
        "umr_number": "umr_no", "umr_no": "umr_no",
        "ip_number": "ip_no", "ip_no": "ip_no",
        "age_gender": "age_gender",
        "doctor_name": "doctor_name",
        "department": "department",
        "doa": "admission_date", "admission_date": "admission_date",
        "ward_room": "ward_room_bed", "ns_room": "ward_room_bed",
        "ward_room_bed": "ward_room_bed",
    }
    if isinstance(result.get("patient_details"), dict):
        fixed["patient_details"] = result["patient_details"]
    else:
        flat_pd = {PATIENT_MAP[k]: v for k, v in result.items()
                   if k in PATIENT_MAP and v}
        if flat_pd:
            fixed["patient_details"] = flat_pd
    if isinstance(result.get("receiving_details"), dict):
        fixed["receiving_details"] = result["receiving_details"]
    else:
        rd = {}
        for src, dst in [("received_via","received_via"), ("receiving_via","received_via"),
                         ("mode","received_via"), ("doc","received_via"),
                         ("receiving_date_time","receiving_date_time"),
                         ("receiving_time","receiving_date_time"),
                         ("duty_doctor","duty_doctor"), ("ward_details","ward_details")]:
            v = result.get(src, "")
            if v and dst not in rd:
                rd[dst] = v
        if rd:
            fixed["receiving_details"] = rd
    fixed["handing_of_valuables"] = result.get("handing_of_valuables", "")
    if isinstance(result.get("vitals"), dict):
        vt = dict(result["vitals"])
        bmi_d = result.get("bmi", {})
        if isinstance(bmi_d, dict):
            for k in ("weight","weight_unit","height","height_unit","bmi","bmi_category","bmi_value"):
                if k in bmi_d and not vt.get(k):
                    vt[k] = bmi_d[k]
        for k in ("weight","height","bmi","bmi_category"):
            if result.get(k) and not vt.get(k):
                vt[k] = result[k]
        fixed["vitals"] = vt
    else:
        VITALS_MAP = {
            "bp": "blood_pressure", "blood_pressure": "blood_pressure",
            "spo2": "spo2", "spo_2": "spo2",
            "level_of_consciousness": "level_of_consciousness",
            "hr": "heart_rate", "heart_rate": "heart_rate",
            "temp": "temperature", "temperature": "temperature",
            "rr": "respiratory_rate", "respiratory_rate": "respiratory_rate",
            "weight": "weight", "height": "height",
            "bmi": "bmi_category", "bmi_category": "bmi_category",
        }
        vt = {}
        for src, dst in VITALS_MAP.items():
            v = result.get(src, "")
            if v and not vt.get(dst):
                vt[dst] = v
        bmi_d = result.get("bmi", {})
        if isinstance(bmi_d, dict):
            for k in ("weight","height","bmi_value","bmi_category"):
                if bmi_d.get(k):
                    vt[k] = bmi_d[k]
        fixed["vitals"] = vt
    ASSESS_FIELDS = [
        "orientation_to_patient", "speech", "impairment_disability",
        "ability_to_eat", "ability_to_bath", "allergies_adverse_reactions",
        "medication_reconciliation", "medication_reconciliation_list",
        "source_of_previous_medication", "source_of_previous_medication_list",
        "sleeping_pattern", "respiration_breathing_pattern", "gastrointestinal_condition",
        "bowel", "bladder", "skin", "pressure_sore", "fluid_status",
        "fluid_intake_process", "appetite", "diet", "intake_mode",
        "coping_mechanism", "family_needs", "spiritual_needs",
        "language_spoken", "pain_assessment",
    ]
    if isinstance(result.get("assessment"), dict):
        fixed["assessment"] = result["assessment"]
    else:
        asmt = {}
        for field in ASSESS_FIELDS:
            v = result.get(field, "")
            if v:
                asmt[field] = v
        op = result.get("orientation_to_patient", "")
        if isinstance(op, dict):
            key_map = {"room":"Room","ac":"A/C","tv":"TV",
                       "nurse_call_bell":"Nurse call bell","fb_service":"F&B Service"}
            asmt["orientation_to_patient"] = ", ".join(
                key_map.get(k, k.replace("_"," ").title())
                for k, v in op.items()
                if str(v).lower() not in ("no","false","0","")
            )
        fixed["assessment"] = asmt
    fixed["completed_by"] = result.get("completed_by", "")
    fixed["task_completed_time"] = result.get("task_completed_time", "")
    return fixed


# =============================================================================
# MERGE DEATH SUMMARIES (deep merge multi-page extractions)
# =============================================================================

def _merge_death_summaries(summaries: list) -> list:
    if not summaries:
        return []
    if len(summaries) == 1:
        return summaries

    def _has_data(obj) -> bool:
        if isinstance(obj, dict):
            return any(_has_data(v) for v in obj.values())
        elif isinstance(obj, list):
            return bool(obj) and any(_has_data(v) for v in obj)
        return bool(obj and str(obj).strip())

    _PREFER_LONGER = {
        "past_history", "present_history", "birth_history", "chief_complaints",
        "immediate", "antecedent", "underlying",
    }

    def _deep_merge(base: dict, overlay: dict) -> dict:
        if not isinstance(base, dict) or not isinstance(overlay, dict):
            return base if _has_data(base) else overlay
        result = dict(base)
        for k, v in overlay.items():
            existing = result.get(k)
            if k == "course_in_hospital":
                base_str = str(existing).strip() if existing else ""
                over_str = _clean_course_text(str(v).strip()) if v else ""
                if not over_str:
                    continue
                if not base_str:
                    result[k] = over_str
                else:
                    tail_fp = over_str[-80:].strip()
                    already_in_base = (tail_fp and tail_fp in base_str) or (over_str in base_str)
                    if not already_in_base:
                        result[k] = base_str + " " + over_str
                continue
            if k in _PREFER_LONGER:
                v_str = str(v).strip() if v else ""
                e_str = str(existing).strip() if existing else ""
                if len(v_str) > len(e_str):
                    result[k] = v
                continue
            if not _has_data(existing):
                result[k] = v
            elif isinstance(existing, dict) and isinstance(v, dict):
                result[k] = _deep_merge(existing, v)
            elif isinstance(existing, list) and isinstance(v, list):
                seen = {str(x) for x in existing}
                result[k] = existing + [x for x in v if str(x) not in seen]
        return result

    merged = summaries[0]
    for s in summaries[1:]:
        merged = _deep_merge(merged, s)
    return [merged]


# =============================================================================
# MERGE NURSING INITIAL ASSESSMENTS
# =============================================================================

def _merge_nursing_assessments(assessments: list) -> list:
    if not assessments or len(assessments) <= 1:
        return assessments

    def _get_id(rec):
        pd = rec.get("patient_details", {})
        if isinstance(pd, dict):
            return (pd.get("ip_no","") or pd.get("ip_number","") or
                    pd.get("umr_no","") or pd.get("umr_number","")).strip()
        return ""

    _NA_VALUES = {"na", "n/a", "nil", "none", "-", "--", ""}

    def _deep_merge_nia(base: dict, overlay: dict) -> dict:
        if not isinstance(base, dict) or not isinstance(overlay, dict):
            return base
        result = dict(base)
        for k, v in overlay.items():
            existing = result.get(k)
            existing_is_empty = (
                existing in (None, "", [], {}) or
                (isinstance(existing, str) and existing.strip().lower() in _NA_VALUES)
            )
            if k not in result or existing_is_empty:
                result[k] = v
            elif isinstance(result[k], dict) and isinstance(v, dict):
                result[k] = _deep_merge_nia(result[k], v)
            elif isinstance(result[k], list) and isinstance(v, list) and not result[k]:
                result[k] = v
        return result

    groups: dict = {}
    no_id: list  = []

    for rec in assessments:
        pid = _get_id(rec)
        if pid:
            groups.setdefault(pid, []).append(rec)
        else:
            no_id.append(rec)

    merged = []
    for pid, recs in groups.items():
        if len(recs) == 1:
            merged.append(recs[0])
        else:
            combined = recs[0]
            for page in recs[1:]:
                combined = _deep_merge_nia(combined, page)
            merged.append(combined)

    if no_id:
        if len(merged) == 1:
            for page in no_id:
                merged[0] = _deep_merge_nia(merged[0], page)
        elif len(merged) == 0:
            combined_no_id = no_id[0]
            for page in no_id[1:]:
                combined_no_id = _deep_merge_nia(combined_no_id, page)
            merged.append(combined_no_id)
        else:
            combined_no_id = no_id[0]
            for page in no_id[1:]:
                combined_no_id = _deep_merge_nia(combined_no_id, page)
            merged.append(combined_no_id)
    return merged


# =============================================================================
# MERGE GRBS CHARTS
# =============================================================================

def _parse_grbs_readings_from_ocr(ocr_text: str) -> list:
    """
    Parse GRBS chart rows from OCR text.
    """
    _NURSE_NAMES = {
        'vijayalakshmi', 'vanaja', 'vanaaja', 'indhija', 'aarthi',
        'tanaya', 'shima', 'vijaya', 'lakshmi', 'kavitha', 'rekha',
    }
    _SKIP_HEADER = re.compile(
        r'^(Date\b|Time\b|GRBS\b|Meal\b|Informed\b|Remarks\b|Submitted\b|'
        r'Total\s+read|Patient\s*:|Page\s+\d+|BLOOD\s+SUGAR|Nutritional|'
        r'Reassessment|S\.?No\.?|Source|Urine|Ketones|Instruction|Diet\s+Type)',
        re.IGNORECASE)

    date_rows = [l.strip() for l in ocr_text.split('\n')
                 if re.match(r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}', l.strip())]
    _is_row_format = len(date_rows) >= 2

    if _is_row_format:
        lines = []
        for line in ocr_text.split('\n'):
            line = line.strip()
            if not line or _SKIP_HEADER.match(line):
                continue
            if (lines
                    and not re.match(r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}', line)
                    and len(line.split()) <= 2
                    and re.match(r'[A-Za-z]+$', line)):
                lines[-1] = lines[-1] + ' ' + line
            else:
                lines.append(line)

        readings = []
        for line in lines:
            m = re.match(r'(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\s+(\d{1,2}:\d{2})\s+(\d{1,3})\s*(.*)', line)
            if not m:
                continue
            date, time_val, grbs, rest = m.groups()
            rest = rest.strip()

            dr_m = re.search(
                r'(Dr\.?\s+(?:[A-Za-z]+\s+){1,3}[A-Za-z]+)(?=\s+(?:NIL|NILL|$|\d|10D))',
                rest, re.IGNORECASE)
            if not dr_m:
                dr_m = re.search(r'(Dr\.?\s+[A-Za-z]+(?:\s+[A-Za-z]+){0,3})', rest)

            if dr_m:
                informed_to = dr_m.group(1).strip()
                meal_status = rest[:dr_m.start()].strip()
                after_dr    = rest[dr_m.end():].strip()
            else:
                informed_to = ''
                meal_status = ''
                after_dr    = rest

            after_dr = re.sub(r'\s+\bDiet\b\s*$', '', after_dr, flags=re.IGNORECASE).strip()
            words = after_dr.split()
            submitted_by = ''
            remarks      = ''
            if words:
                last = words[-1].rstrip('.,')
                if (last.lower() in _NURSE_NAMES or
                        (last[0].isupper() and len(last) >= 3 and last.isalpha()
                         and last.lower() not in {'nil', 'nill', 'grbs', 'diet', 'nbm', 'given'})):
                    submitted_by = last
                    remarks = ' '.join(words[:-1]).strip().rstrip('.,')
                else:
                    remarks = after_dr.strip()

            if not informed_to:
                words2 = rest.split()
                if words2 and words2[-1].lower() in _NURSE_NAMES:
                    submitted_by = words2[-1]
                    meal_status  = ' '.join(words2[:-1])
                else:
                    meal_status  = rest

            remarks = re.sub(r'\bNIL\.\b', 'NIL', remarks).strip()

            readings.append({
                'sno':           '',
                'date':          date,
                'time':          time_val,
                'grbs_value':    grbs,
                'diet':          '',
                'meal_status':   meal_status.strip(),
                'informed_to':   informed_to.strip(),
                'urine_sugar':   '',
                'ketones':       '',
                'remarks':       remarks,
                'medication_advice': '',
                'instruction':   '',
                'administered_by':'',
                'submitted_by':  submitted_by,
                'source':        '',
            })
        return readings

    dates    = re.findall(r'\b(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b', ocr_text)
    times    = re.findall(r'\b(\d{1,2}:\d{2})\b', ocr_text)
    _nc      = re.sub(r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}:\d{2}', '', ocr_text)
    grbs_vals= re.findall(r'(?m)^\s*(\d{1,3})\s*$', _nc)
    meal_vals= re.findall(
        r'\b(NA|Clear\s+Liquid|Clear|Liquid|Fasting|Random|NPO|NG\s*Feed|RT\s*Feed|NJ\s*Feed)\b',
        ocr_text, re.IGNORECASE)
    remarks_v= re.findall(
        r'\b(\d+D?\s*STOPED?|IVF\s*DNS\s*CHANGED?|[\d/]+DNS\s*\d+%?\s*FLUID?'
        r'|10\s*PERCENT\s*DEXTROSE|DEXTROSE\s*BOLUS?|DNS\s*CHANGED?|NIL|Nil|nill?|GRBS)\b',
        ocr_text, re.IGNORECASE)
    _SKIP2   = {
        'clear','fasting','random','blood','sugar','monitoring','chart',
        'stoped','changed','fluid','percent','dextrose','data','feed',
        'form','grbs','bolus','liquid','diet','meal','status','informed',
        'submitted','remarks','source','date','time','value','urine',
        'ketones','instruction',
    }
    nurse_names=[w for w in re.findall(r'\b([A-Z][a-z]{3,})\b', ocr_text)
                 if w.lower() not in _SKIP2]
    n = len(dates)
    if n == 0:
        return []
    gi = mi = ni = ri = 0
    readings = []
    for i in range(n):
        rd = {
            'sno':           '',
            'date':          dates[i],
            'time':          times[i] if i < len(times) else '',
            'grbs_value':    grbs_vals[gi] if gi < len(grbs_vals) else '',
            'diet':          '',
            'meal_status':   meal_vals[mi] if mi < len(meal_vals) else '',
            'informed_to':   '',
            'urine_sugar':   '',
            'ketones':       '',
            'remarks':       remarks_v[ri] if ri < len(remarks_v) else '',
            'medication_advice':'',
            'instruction':   '',
            'administered_by':'',
            'submitted_by':  nurse_names[ni] if ni < len(nurse_names) else '',
            'source':        '',
        }
        if rd['grbs_value']: gi += 1
        if rd['meal_status']: mi += 1
        if rd['remarks']: ri += 1
        if rd['submitted_by']: ni += 1
        readings.append(rd)
    return readings


def _merge_grbs_charts(charts: list) -> list:
    if not charts:
        return []

    all_readings = []
    patient_details = {}

    for chart in charts:
        if not isinstance(chart, dict):
            continue
        if not patient_details and chart.get("patient_details"):
            patient_details = chart.get("patient_details", {})
        readings = chart.get("grbs_readings", [])
        if not readings:
            ocr_raw = chart.get("_ocr_text", "")
            if ocr_raw:
                readings = _parse_grbs_readings_from_ocr(ocr_raw)
                if readings:
                    print(f"    GRBS OCR reconstruction: {len(readings)} row(s)")
        _GRBS_FIELDS = [
            'sno', 'date', 'time', 'grbs_value', 'diet', 'meal_status',
            'informed_to', 'urine_sugar', 'ketones', 'remarks',
            'medication_advice', 'instruction', 'administered_by',
            'submitted_by', 'source',
        ]
        for reading in readings:
            if isinstance(reading, dict):
                full = {f: str(reading.get(f, '') or '').strip() for f in _GRBS_FIELDS}
                all_readings.append(full)

    if not all_readings:
        return []

    def _sort_key(r):
        d = str(r.get("date", ""))
        t = str(r.get("time", ""))
        m = re.match(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})", d)
        if m:
            day, mon, yr = m.groups()
            yr = ("20" + yr) if len(yr) == 2 else yr
            d = f"{yr}-{mon.zfill(2)}-{day.zfill(2)}"
        return (d, t)

    all_readings.sort(key=_sort_key)

    return [{"patient_details": patient_details,
             "grbs_readings": all_readings,
             "total_readings": len(all_readings)}]


# =============================================================================
# ON EXAMINATION PARSER
# =============================================================================

def _parse_on_examination_from_ocr(ocr_text: str) -> dict:
    result = {}

    def _find(patterns):
        for pat in patterns:
            m = re.search(pat, ocr_text, re.IGNORECASE)
            if m:
                val = m.group(1).strip().rstrip(',').strip()
                return val
        return ""

    result["weight"] = _find([
        r"Weight\s*[:\-]\s*([\d.]+\s*kg)",
        r"Weight\s*[:\-]\s*([\d.]+)",
    ])
    result["pulse_rate"] = _find([
        r"\bPR\s*[:\-]\s*(\d+\s*/\s*min)",
        r"\bPR\s*[:\-]\s*(\d+[/\w]*)",
        r"Pulse\s*[:\-]\s*(\d+[/\w]*)",
        r"Heart\s*Rate\s*[:\-]\s*(\d+[/\w]*)",
    ])
    result["respiratory_rate"] = _find([
        r"\bRR\s*[:\-]\s*(\d+\s*/\s*min)",
        r"\bRR\s*[:\-]\s*(\d+[/\w]*)",
        r"Respiratory\s*Rate\s*[:\-]\s*(\d+[/\w]*)",
    ])
    result["blood_pressure"] = _find([
        r"\bBP\s*[:\-]\s*([\d/]+\s*mm\s*[Hh]g)",
        r"\bBP\s*[:\-]\s*([\d/]+\s*mmHg)",
        r"\bBP\s*[:\-]\s*([\d/]+)",
    ])
    result["spo2"] = _find([
        r"\bSPO2\s*[:\-]\s*([\d]+\s*%\s*[^\n,]*)",
        r"\bSpO2\s*[:\-]\s*([\d]+\s*%\s*[^\n,]*)",
        r"\bSAO2\s*[:\-]\s*([\d]+\s*%\s*[^\n,]*)",
    ])
    if result["spo2"]:
        result["spo2"] = result["spo2"].strip().rstrip(',').strip()
    result["temperature"] = _find([
        r"\bTemp\w*\s*[:\-]\s*([\d.]+\s*°?\s*[FCfc])",
        r"\bTemp\w*\s*[:\-]\s*([\d.]+\s*degree[s]?\s*[FCfc]?)",
        r"\bTemp\w*\s*[:\-]\s*([\d.]+)",
    ])
    result["cvs"] = _find([r"\bCVS\s*[:\-]\s*([^\n]+)"])
    result["respiratory_system"] = _find([
        r"\bRS\s*[:\-]\s*([^\n]+)",
        r"Respiratory\s+System\s*[:\-]\s*([^\n]+)",
    ])
    result["per_abdomen"] = _find([
        r"\bP/A\s*[:\-]\s*([^\n]+)",
        r"Per\s+Abdomen\s*[:\-]\s*([^\n]+)",
        r"\bAbdomen\s*[:\-]\s*([^\n]+)",
    ])
    result["cns"] = _find([r"\bCNS\s*[:\-]\s*([^\n]+)"])
    result["pallor"]   = _find([r"\bPallor\s*[:\-]\s*([^\n,]+)"])
    result["icterus"]  = _find([r"\bIcterus\s*[:\-]\s*([^\n,]+)"])
    result["oedema"]   = _find([r"\bOedema\s*[:\-]\s*([^\n,]+)",
                                 r"\bEdema\s*[:\-]\s*([^\n,]+)"])
    result["cyanosis"] = _find([r"\bCyanosis\s*[:\-]\s*([^\n,]+)"])

    cleaned = {}
    for k, v in result.items():
        v = v.strip().rstrip('.,').strip() if v else ""
        if v:
            cleaned[k] = v
    return cleaned


def _parse_findings_and_procedure_from_ocr(ocr_text: str) -> dict:
    result = {}

    def _extract(pattern, text=ocr_text, flags=re.IGNORECASE | re.DOTALL):
        m = re.search(pattern, text, flags)
        return m.group(1).strip().replace("\n", " ").strip() if m else ""

    # Operative fields (surgery, findings, procedure) are ONLY extracted when
    # a surgical/operative heading is explicitly present in the OCR text.
    # Without this guard, words like "Findings:" and "Procedure:" in the
    # course_in_hospital narrative of non-surgical DS pages would be scraped
    # and produce phantom operative_details for patients who had no surgery.
    _has_op_heading = bool(re.search(
        r'Operation\s+Notes|Operative\s+Details|OPERATIVE\s+DETAILS|'
        r'Operative\s+Notes|OPERATION\s+NOTES',
        ocr_text, re.IGNORECASE))

    if _has_op_heading:
        result["operation_diagnosis"] = _extract(
            r"Diagnosis\s*[:\-]\s*\n(.*?)(?=\nSurgery\s*[:\-]|\nFindings\s*[:\-]|\n[A-Z]{3,}\s*[:\-]|$)"
        )
        result["surgery"] = _extract(
            r"Surgery\s*[:\-]\s*\n(.*?)(?=\nFindings\s*[:\-]|\nProcedure\s*[:\-]|\n[A-Z]{3,}\s*[:\-]|$)"
        )
        result["findings"] = _extract(
            r"Findings\s*[:\-]\s*(.*?)"
            r"(?=\nProcedure\s*[:\-]|\nRe-?exploration|\nCourse\s+in\s+the\s+Hospital|$)"
        )
        proc = _extract(
            r"Procedure\s*[:\-]\s*(.*?)"
            r"(?=\nRe-?exploration|\nCourse\s+in\s+the\s+Hospital|$)"
        )
        m_re = re.search(r"Re-?exploration\s+done[^\n]*", ocr_text, re.IGNORECASE)
        if m_re:
            re_text = m_re.group(0).strip()
            result["re_exploration"] = re_text
            if proc:
                proc = proc + " " + re_text
        result["procedure_notes"] = proc

    for course_pattern in [
        r"Course\s+in\s+the\s+Hospital\s*[:\-]\s*(.*?)$",
        r"Course\s+in\s+the\s*Hospital\s*[:\-]\s*(.*?)$",
        r"Course\s*in\s*the\s*Hospital\s*[:\-]\s*(.*?)$",
    ]:
        all_matches = list(re.finditer(
            course_pattern, ocr_text, re.IGNORECASE | re.DOTALL))
        if all_matches:
            m = all_matches[-1]
            course_val = m.group(1).strip().replace("\n", " ")
            if course_val and len(course_val) > 50:
                course_val = _clean_course_text(course_val)
                if course_val and len(course_val) > 50:
                    result["course_in_hospital"] = course_val
                break

    return {k: v for k, v in result.items() if v and v.strip()}


def _normalize_regular_prescription(result: dict) -> dict:
    if not isinstance(result, dict):
        return result

    meds = []
    for key in ("medications", "drugs", "drug_list", "prescriptions", "items"):
        if isinstance(result.get(key), list):
            meds = result[key]
            break

    if not meds:
        numbered = {k: v for k, v in result.items()
                    if k.isdigit() and isinstance(v, dict)}
        if numbered:
            meds = [dict(v, sno=k) for k, v in sorted(numbered.items())]

    normalized_meds = []
    for i, m in enumerate(meds, 1):
        if not isinstance(m, dict):
            continue
        entry = {
            "sno":                    _as_str(m.get("sno", str(i))),
            "drug_name":              _as_str(m.get("drug_name") or m.get("drug") or m.get("name", "")),
            "dose":                   _as_str(m.get("dose") or m.get("dosage", "")),
            "route":                  _as_str(m.get("route", "")),
            "start_date":             _as_str(m.get("start_date") or m.get("date", "")),
            "frequency":              _as_str(m.get("frequency") or m.get("freq", "")),
            "duration":               _as_str(m.get("duration", "")),
            "additional_instructions":_as_str(m.get("additional_instructions") or
                                               m.get("instructions") or m.get("notes", "")),
            "doctor_name":            _as_str(m.get("doctor_name") or m.get("doctor") or
                                               m.get("prescribed_by", "")),
        }
        if entry["drug_name"]:
            has_prescription_data = (
                entry["dose"] or entry["route"] or
                entry["frequency"] or entry["start_date"] or
                entry["additional_instructions"]
            )
            if has_prescription_data:
                normalized_meds.append(entry)

    return {
        "patient_details": result.get("patient_details", {}),
        "page_no":         _as_str(result.get("page_no", "")),
        "medications":     normalized_meds,
    }


def _normalize_drug_prescription_record(result: dict) -> dict:
    if not isinstance(result, dict):
        return result

    def _norm_orders(orders, key_map):
        if not isinstance(orders, list):
            return []
        normalized = []
        for o in orders:
            if not isinstance(o, dict):
                continue
            entry = {}
            for dst, srcs in key_map.items():
                for src in srcs:
                    v = _as_str(o.get(src, ""))
                    if v:
                        entry[dst] = v
                        break
                if dst not in entry:
                    entry[dst] = ""
            if any(entry.get(k) for k in ("drug_name", "dose")):
                normalized.append(entry)
        return normalized

    stat_map = {
        "date_time":         ["date_time","date","time","date/time"],
        "drug_name":         ["drug_name","drug","drug name","medication"],
        "dose":              ["dose","dosage","amount"],
        "route":             ["route"],
        "doctor_signature":  ["doctor_signature","doctor","doctor_sign","dr_sign"],
        "administered_by":   ["administered_by","administered","nurse","given_by"],
    }
    verbal_map = {
        "date_time":          ["date_time","date","time"],
        "drug_name":          ["drug_name","drug"],
        "dose":               ["dose","dosage"],
        "advised_by_doctor":  ["advised_by_doctor","advised_by","doctor","physician"],
        "order_received_by":  ["order_received_by","received_by","order_received"],
        "time":               ["time","order_time"],
        "read_back_done_by":  ["read_back_done_by","read_back"],
        "admin_time":         ["admin_time","administration_time"],
        "nurse_sign":         ["nurse_sign","nurse"],
        "doctor_sign_24hrs":  ["doctor_sign_24hrs","dr_sign"],
    }

    stat = result.get("stat_orders") or result.get("orders") or result.get("medications") or []
    verbal = result.get("verbal_telephone_orders") or result.get("verbal_orders") or []

    norm_stat   = _norm_orders(stat, stat_map)
    norm_verbal = _norm_orders(verbal, verbal_map)

    # Deduplicate verbal entries that mirror stat entries (same drug+dose).
    # Qwen sometimes copies stat_orders data into verbal_telephone_orders when
    # processing a back-page that doesn't actually have verbal orders.
    if norm_stat and norm_verbal:
        stat_keys = {
            (s.get("drug_name","").upper().strip(), s.get("dose","").strip())
            for s in norm_stat
            if s.get("drug_name")
        }
        norm_verbal = [
            v for v in norm_verbal
            if (v.get("drug_name","").upper().strip(), v.get("dose","").strip())
            not in stat_keys
        ]

    return {
        "patient_details":          result.get("patient_details", {}),
        "stat_orders":              norm_stat,
        "verbal_telephone_orders":  norm_verbal,
    }


def _parse_cause_of_death_from_ocr(ocr_text: str) -> dict:
    result = {}

    def _find(pattern):
        m = re.search(pattern, ocr_text, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    result["immediate"]  = _find(r"Immediate\s+cause\s+of\s+(?:Death|death)\s*[:\-]\s*([^\n]+)")
    result["antecedent"] = _find(r"Antecedent\s+cause\s+of\s+(?:Death|death)\s*[:\-]\s*([^\n]+)")
    result["underlying"] = _find(r"Underlying\s+cause\s+of\s+(?:Death|death)\s*[:\-]\s*([^\n]+)")

    if any(result.values()):
        return {k: v for k, v in result.items() if v}

    immediate = re.search(
        r'(?:Immediate|Jmmod\w*)\s*\.?\s*cause\s*of\s*Death\s*[:\-]?\s*([^\n]+)',
        ocr_text, re.IGNORECASE)
    if immediate:
        result["immediate"] = immediate.group(1).strip().rstrip('.,').strip()

    antecedent = re.search(
        r'Antecedent\s*\.?\s*cause\s*of\s*Death\s*[:\-]?\s*([^\n]+)',
        ocr_text, re.IGNORECASE)
    if antecedent:
        result["antecedent"] = antecedent.group(1).strip().rstrip('.,').strip()

    underlying = re.search(
        r'Underlying\s*\.?\s*cause\s*of\s*Death\s*[:\-]?\s*([^\n]+)',
        ocr_text, re.IGNORECASE)
    if underlying:
        result["underlying"] = underlying.group(1).strip().rstrip('.,').strip()

    if any(result.values()):
        return {k: v for k, v in result.items() if v}

    m = re.search(
        r"CAUSE\s*OF\s*DEATH\s*[:\-]?\s*\n(.*?)(?=\nINVESTIGATIONS|\nARTERIAL|\n[A-Z]{4,}\s*\n|\Z)",
        ocr_text, re.IGNORECASE | re.DOTALL)
    if m:
        block = m.group(1).strip()
        lines = [l.strip() for l in block.split('\n') if l.strip() and len(l.strip()) > 2]
        # Guard: only accept if the caught lines look like actual cause-of-death text
        # (minimum 10 chars per line, not just a heading or label that was left blank)
        meaningful = [l for l in lines
                      if len(l) >= 10 and not re.match(
                          r'^(?:STARTED\s+BY|APPROVED\s+BY|PRINTED|ICD|SIGNATURE'
                          r'|DOCTOR|NURSE|DATE|TIME|NAME|DESIGNATION'
                          r'|IMMEDIATE|ANTECEDENT|UNDERLYING)\b', l, re.IGNORECASE)]
        if meaningful:
            return {"causes": meaningful}

    return {}


def _is_bleedthrough_line(line: str) -> bool:
    line = line.strip()
    if not line: return True
    if len(line) < 5: return True
    words = line.split()
    if not words: return True

    if sum(1 for w in words
           if re.search(r'[a-zA-Z]\d|\d[a-zA-Z]', w) and len(w) > 4) >= 2:
        return True

    if any(w.count(':') >= 2 for w in words):
        return True

    if any(len(w) > 14 and re.search(r'[a-z][A-Z]|[A-Z][a-z][A-Z]', w)
           for w in words):
        return True

    if any(len(w) > 20 and w.islower() for w in words):
        return True

    if any(len(w) > 14 and w.isupper() and w.isalpha() for w in words):
        return True

    if sum(1 for w in words
           if re.match(r'^[A-Z]{1,4}\d+[a-z%/]*$', w) or
              re.match(r'^[A-Z]{2,5}[a-z]{1,3}\d+', w)) >= 2:
        return True

    HEADER_SIGNALS = [
        'PATIENTDETAIES', 'CONSUJLANT', 'CONSUETANT', 'DLAGNOSISS',
        'DOATHDATE', 'SPECIALZATION', 'ADARESS',
        'RASTHISTORY', 'COURSEIN', 'THEHOSPITAL', 'CHIEFCOMPLAINTS',
        'PRESENTHISTORY', 'PASTHISTORY', 'BIRTHHISTORY', 'ONEXAMINATION',
        'ONSNAD', 'RSBAECEAR',
        'DOCTORNAME', 'DEATHSUMMARY', 'MOBILENO', 'DOATHDATE',
        'WARDROOM', 'WARD/ROOM', 'PRIMARYCONSULTANT', 'PRIMARYCONSUETANT',
        'DEPARTMENTOF', 'DEPARTMENTOP',
    ]
    line_nospace = line.upper().replace(' ', '')
    if any(sig in line_nospace for sig in HEADER_SIGNALS):
        return True

    if sum(len(w) for w in words) / len(words) > 18:
        return True

    SAFE_WORDS = {'strength', 'through', 'straight', 'brought', 'district',
                  'construct', 'instruct', 'lymph', 'rhythm', 'transcript'}
    if sum(1 for w in words
           if len(w) > 7
           and re.search(r'[bcdfghjklmnpqrstvwxyz]{4,}', w.lower())
           and w.lower() not in SAFE_WORDS) >= 2:
        return True

    if re.match(r'^(Birn|Brith|Bith|Birt)\s+(History|Histoy)', line, re.IGNORECASE):
        return True

    if (len(words) == 1 and len(words[0]) > 4 and words[0].endswith('.')
            and not re.match(r'^(support|done|given|sent|noted|stable|clear|'
                             r'normal|continued|completed)\.$', words[0].lower())):
        return True

    if 'DEATH SUMMARY' in line.upper() or 'DEATH SUMM' in line.upper():
        return True

    HEADER_FIELD_LABELS = [
        'AGE/GENDER', 'ADMN DATE', 'DOCTORNAME', 'MOBILENO',
        'UMR NO', 'UMRNO', 'IP NO', 'WARD/ROOM',
    ]
    line_upper = line.upper()
    if any(f in line_upper for f in HEADER_FIELD_LABELS):
        return True

    return False


def _clean_course_text(text: str) -> str:
    if not text or not text.strip():
        return text

    _CLINICAL_START = [
        r'A\s+\d+[\s\-]+year',
        r'Patient\s+(?:was\s+)?(?:admitted|came|presented|brought)',
        r'Baby\s+(?:was\s+)?(?:admitted|brought|born)',
        r'Child\s+(?:was\s+)?(?:admitted|brought)',
        r'\d+[\s\-]+year[s]?[\s\-]+old',
        r'Male\s+patient', r'Female\s+patient',
        r'K/C/O', r'C/O',
        r'Patient\s+was\s+a',
    ]
    _first = len(text)
    for _pat in _CLINICAL_START:
        _m = re.search(_pat, text, re.IGNORECASE)
        if _m and _m.start() < _first:
            _first = _m.start()
    if _first > 0 and _first < len(text):
        _line_start = text.rfind('\n', 0, _first)
        if _line_start >= 0:
            _text_before = text[_line_start + 1:_first]
            if _text_before.strip():
                _alpha = sum(c.isalpha() for c in _text_before) / max(len(_text_before), 1)
                _words_before = _text_before.split()
                _has_merged_word = any(len(w) > 12 for w in _words_before)
                _is_garbage = len(_text_before.strip()) > 5 and (_alpha < 0.70 or _has_merged_word)
                if _is_garbage:
                    pass
                else:
                    _first = _line_start + 1
        text = text[_first:]

    GARBLED_TOKENS = [
        r'Weght\d+g\b',
        r'PRe\d+/min',
        r'\bRR\d+/m\b',
        r'BP\d+/\d+mmHg',
        r'S[Pp][Oo2]\d+%',
        r'\bVSS\d+\b',
        r'\bONSNAD\b',
        r'RSBAEcear',
        r'PATIENTDETAIES',
        r'DLAGNOSISS\b',
        r'RASTHISTORY\b',
        r'COURSEIN\s*THEHOSPITAL',
        r'CHIEFCOMPLAINTS\b',
        r'PRESENTHISTORY\b',
        r'BIRTHHISTORY\b',
        r'ONEXAMINATION\b',
    ]

    GARBLED_PREFIX = [
        r'^Patient\s+Name\s+[A-Z]',
        r'DEPARTMENT\s+OF\s+[A-Z].*\d{6,}',
    ]

    def _first_garbled_pos(seg):
        earliest = len(seg)
        for pattern in GARBLED_TOKENS + GARBLED_PREFIX:
            m = re.search(pattern, seg, re.IGNORECASE)
            if m and m.start() < earliest:
                earliest = m.start()
        return earliest if earliest < len(seg) else -1

    if '\n' in text:
        lines = text.split('\n')
        clean_lines = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            gpos = _first_garbled_pos(line)
            if gpos == 0:
                continue
            elif gpos > 0:
                part = line[:gpos].strip()
                part = re.sub(r'\s+\S{1,3}$', '', part).strip()
                if part and len(part) > 10:
                    clean_lines.append(part)
            elif not _is_bleedthrough_line(line):
                clean_lines.append(line)
        result = ' '.join(clean_lines).strip()
        return re.sub(r'  +', ' ', result)

    result = text
    for _gp in GARBLED_TOKENS:
        result = re.sub(_gp, ' ', result, flags=re.IGNORECASE)
    result = result.strip()
    result = re.sub(r'  +', ' ', result)

    result = re.sub(r'([a-z])\.([a-z])',  r'\1. \2', result)
    result = re.sub(r'([a-z]):([a-z])',    r'\1: \2', result)
    result = re.sub(r'([a-z]{3,})([A-Z][a-z])', r'\1 \2', result)
    result = re.sub(r'(\d)(?!(st|nd|rd|th|ml|mg|kg|mcg|mmhg|l\b))([a-zA-Z])', r'\1 \3', result, flags=re.IGNORECASE)
    result = re.sub(r'([a-zA-Z]{4,})(\d)', r'\1 \2', result)
    # Fix dot-separated merged words from PaddleOCR: "paediaic.surgeon.opinion"
    result = re.sub(r'([a-z]{3,})\.([a-z]{3,})', r'\1 \2', result)
    # Fix common merged word boundaries in clinical text
    _WORD_SPLITS = [
        (r'\b(and)(was|were|had|is|the|a|an|to|for|with|not|done|given|sent)\b',  r'\1 \2'),
        (r'\b(was|were|had|is)(and|the|a|an|to|for|with|not|done|given|sent)\b',  r'\1 \2'),
        (r'\b(not)(and|was|were|had|the|done|given|passing|responding)\b',          r'\1 \2'),
        (r'\b(the)(and|was|were|had|patient|baby|child|blood|urine)\b',             r'\1 \2'),
        (r'\b(baby|patient|child)(had|was|were|with|admitted|taken)\b',             r'\1 \2'),
        (r'\b(done|given|sent|taken)(and|to|for|with|by|the)\b',                   r'\1 \2'),
    ]
    for _old, _new in _WORD_SPLITS:
        result = re.sub(_old, _new, result, flags=re.IGNORECASE)
    result = re.sub(r'  +', ' ', result)
    return result.strip()


def _parse_course_continuation_from_ocr(ocr_text: str) -> str:
    STOP_PATTERNS = [
        r'\nCause\s*of\s*Death',
        r'\nCAUSE\s*OF\s*DEATH',
        r'\nImmediate\s*cause\s*of',
        r'\nJmmod',
        r'\nAntecedent\s*cause',
        r'\nUnderlying\s*cause',
        r'\nINVESTIGATIONS\s*DONE',
        r'\nINVESTIGATIONSDONE',
        r'\nARTERIAL\s*BLOOD',
        r'\nARTERIALBLOOD',
        r'wasdeclared',
        r'was\s+declared\s+dead',
        r'Despite\s+all\s+resuscitative',
        r'could\s+not\s+be\s+revived',
        r'(?<![\w])Cause\s+of\s+Death\s*:',
        r'(?<![\w])CAUSE\s+OF\s+DEATH\s*:',
        r'(?<![\w])Immediate\s+cause\s+of\s+(?:Death|death)\s*:',
        r'(?<![\w])Antecedent\s+cause\s+of\s+(?:Death|death)\s*:',
        r'(?<![\w])Underlying\s+cause\s+of\s+(?:Death|death)\s*:',
        r'(?<![\w])INVESTIGATIONS\s+DONE\s+DURING',
        r'(?<![\w])ARTERIAL\s+BLOOD\s+GASES',
        r'CauseofDeath',
        r'CAUSEOFDEATH',
        r'Causeof\s*Death',
        r'ImmediateCause',
        r'IMMEDIATECAUSE',
        r'AntecedentCause',
        r'ANTECEDENTCAUSE',
        r'INVESTIGATIONSDONE',
        r'InvestigationsDone',
    ]

    text = ocr_text.strip()
    split_pos = len(text)

    for pattern in STOP_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m and m.start() < split_pos:
            split_pos = m.start()

    raw = text[:split_pos].strip()
    if not raw:
        return ""

    clean_lines = []
    for line in raw.split('\n'):
        if not _is_bleedthrough_line(line):
            stripped = line.strip()
            if stripped:
                clean_lines.append(stripped)

    result = " ".join(clean_lines).strip()
    if len(result) > 50:
        return result
    return ""


def _extract_abg_from_mixed_page(ocr_text: str) -> str:
    for pattern in [
        r"(INVESTIGATIONS\s+DONE\s+DURING[^\n]*\n.*?)$",
        r"(IP\s+Investigations[^\n]*\n.*?)$",
    ]:
        m = re.search(pattern, ocr_text, re.IGNORECASE | re.DOTALL)
        if m:
            text = m.group(1).strip()
            if len(text) > 30:
                return text

    for pattern in [
        r"(ARTERIAL\s+BLOOD\s+GASES[^\n]*\n.*?)$",
        r"(ARTERIALBLOODGASES.*?)$",
        r"(INVESTIGATIONSDONE.*?)$",
    ]:
        m = re.search(pattern, ocr_text, re.IGNORECASE | re.DOTALL)
        if m:
            text = m.group(1).strip()
            if len(text) > 80:
                return text

    m = re.search(
        r"((?:ARTERIAL|ABG).*?\d{1,2}[-/.:]\d{1,2}[-/.:]\d{2,4}.*?\n(?:.*?\n){2,30})",
        ocr_text, re.IGNORECASE | re.DOTALL)
    if m:
        text = m.group(1).strip()
        return text

    m = re.search(
        r"(\bPH\s+[\d.]+.*?(?:\n.*?){3,25}?(?:CHCO3|BE\(B\)|THBC|BE.B.).*?\n)",
        ocr_text, re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()

    return ""


def _parse_past_history_from_ocr(ocr_text: str) -> str:
    m = re.search(
        r"PAST\s+HISTORY\s*[:\-]?\s*\n?(.*?)"
        r"(?=\nBirth\s+History|\(?ON\s+EXAMINATION|\nON\s+EXAMINATION"
        r"|\nCHIEF\s+COMPLAINTS|\nPRESENT\s+HISTORY|\nCOURSE"
        r"|\n[A-Z]{4,}\s*\n|\Z)",
        ocr_text, re.IGNORECASE | re.DOTALL)
    if m:
        return re.sub(r'\s+', ' ', m.group(1).strip()).strip()
    return ""


def _parse_birth_history_from_ocr(ocr_text: str) -> str:
    m = re.search(
        r"Birth\s+History\s*[:\-]?\s*\n?(.*?)(?=\nON\s+EXAMINATION|\nCHIEF\s+COMPLAINTS"
        r"|\nCOURSE|\nDIAGNOSIS|\n[A-Z]{4,}\s*\n|\Z)",
        ocr_text, re.IGNORECASE | re.DOTALL)
    if m:
        return re.sub(r'\s+', ' ', m.group(1).strip()).strip()
    return ""


def _parse_document_metadata_from_ocr(ocr_text: str) -> dict:
    result = {}

    def _find(pattern):
        m = re.search(pattern, ocr_text, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    result["started_by"]   = _find(r"Started\s+By\s*[:\-]\s*([^\n]+?)(?:\s{2,}|$)")
    result["approved_by"]  = _find(r"Approved\s+By\s*[:\-]\s*([^\n]+?)(?:\s{2,}|$)")
    result["printed_by"]   = _find(r"Printed\s+By\s*[:\-]\s*([^\n]+?)(?:\s{2,}|$)")
    result["started_on"]   = _find(r"Started\s+On\s*[:\-]\s*([^\n]+)")
    result["approved_on"]  = _find(r"Approved\s+On\s*[:\-]\s*([^\n]+)")
    result["printed_on"]   = _find(r"Printed\s+On\s*[:\-]\s*([^\n]+)")
    result["icd_coding_note"] = _find(
        r"(ICD\s+Coding\s+is\s+based\s+on[^\n]+)")

    return {k: v for k, v in result.items() if v}


def _parse_lab_sections_from_ocr(ocr_text: str) -> list:
    sections = []

    SECTION_PATTERN = re.compile(
        r"^([A-Z][A-Z0-9\s\(\)\[\]/\-\.]{3,80}?)"
        r"(?:\s*[-\u2013\u2014]\s*|\s+[-\u2013\u2014]\s+)"
        r"((?:\d{1,2}[-/.:]{1}\d{1,2}[-/.:]{1}\d{2,4})"
        r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?"
        r"(?:\s*(?:AM|PM))?)?)",
        re.MULTILINE
    )

    SKIP_PATTERN = re.compile(
        r"^(IP\s+INVESTIGATIONS|INVESTIGATIONS\s+DONE(?:\s+DURING\s+THE\s+COURSE\s+OF\s+STAY)?)",
        re.IGNORECASE | re.MULTILINE
    )

    matches = list(SECTION_PATTERN.finditer(ocr_text))

    if matches:
        first_match_start = matches[0].start()
        orphan_block = ocr_text[:first_match_start].strip()
    else:
        orphan_block = ocr_text.strip()

    if orphan_block:
        orphan_params = []
        for line in orphan_block.split('\n'):
            line = line.strip()
            if not line:
                continue
            if re.match(r'^(parameter|result|normal\s+range|s\.?no\.?|sr\.?\s*no\.?|'
                        r'IP\s+INVESTIGATIONS|INVESTIGATIONS\s+DONE)', line, re.IGNORECASE):
                continue
            if re.match(r'^parameter\s+result', line, re.IGNORECASE):
                continue
            parts = re.split(r'\t|\s{2,}', line)
            parts = [p.strip() for p in parts if p.strip()]
            if len(parts) < 2:
                tokens = line.split()
                if (len(tokens) >= 2 and
                        re.match(r'^[A-Z][A-Z0-9\+\(\)\.\-]{1,20}$', tokens[0]) and
                        re.search(r'^\d|^[-+]\d', tokens[1])):
                    parts = [tokens[0], tokens[1],
                             ' '.join(tokens[2:]) if len(tokens) > 2 else ""]
            if len(parts) < 2:
                continue
            name   = parts[0]
            result = parts[1]
            normal = parts[2] if len(parts) > 2 else ""
            skip_results = {'null', 'result', '.-.', '- -', '--', 'n/a', '', '-',
                            '.-', '-.', 'na'}
            if result.lower() in skip_results:
                continue
            if re.match(r'^[A-Z\s/\(\)]{10,}$', name) and not any(c.isdigit() for c in name):
                continue
            status = ""
            try:
                result_num = float(re.search(r'[-+]?[\d.]+', result).group())
                nr_nums    = re.findall(r'[-+]?[\d.]+', normal)
                if len(nr_nums) >= 2:
                    lo, hi = float(nr_nums[0]), float(nr_nums[-1])
                    status = "low" if result_num < lo else ("high" if result_num > hi else "normal")
            except Exception:
                pass
            orphan_params.append({
                "name": name, "result": result,
                "unit": "", "normal_range": normal, "status": status,
            })
        if orphan_params:
            sections.append({
                "section_type": "ARTERIAL BLOOD GASES (ABG)",
                "date_time":    "",
                "parameters":   orphan_params,
                "impression":   "",
                "_continuation": True,
            })

    if not matches:
        return sections

    for i, m in enumerate(matches):
        raw_type  = re.sub(r'\s+', ' ', m.group(1).strip()).upper()
        date_time = (m.group(2) or "").strip()

        if SKIP_PATTERN.match(raw_type):
            continue

        if re.search(r'ARTERIAL\s+BLOOD\s+GAS|ABG', raw_type):
            section_type = "ARTERIAL BLOOD GASES (ABG)"
        elif re.search(r'COMPLETE\s+BLOOD\s+(COUNT|PICTURE)|CBC', raw_type):
            section_type = "COMPLETE BLOOD COUNT"
        elif re.search(r'X-?RAY|CHEST\s+AP|AP\s+VIEW', raw_type):
            section_type = "X-RAY AP VIEW (BEDSIDE)"
        elif re.search(r'PROTHROMBIN\s+TIME|PT\]', raw_type):
            section_type = "PROTHROMBIN TIME (PT)"
        elif re.search(r'ACTIVATED\s+PARTIAL|APTT|THROMBOPLASTIN', raw_type):
            section_type = "ACTIVATED PARTIAL THROMBOPLASTIN TIME (APTT)"
        elif re.search(r'SERUM\s+BILIRUBIN|BILIRUBIN', raw_type):
            section_type = "SERUM BILIRUBIN"
        elif re.search(r'BLOOD\s+CULTURE', raw_type):
            section_type = "BLOOD CULTURE"
        elif re.search(r'URINE\s+CULTURE', raw_type):
            section_type = "URINE CULTURE"
        else:
            section_type = raw_type

        block_start = m.end()
        block_end   = matches[i + 1].start() if i + 1 < len(matches) else len(ocr_text)
        block       = ocr_text[block_start:block_end].strip()

        if not block:
            continue

        if any(kw in section_type for kw in ("X-RAY", "XRAY", "CHEST AP", "AP VIEW")):
            findings = re.sub(r'\s+', ' ', block).strip()
            findings = re.sub(r'\s+null\s*$', '', findings, flags=re.IGNORECASE).strip()
            if findings:
                sections.append({
                    "section_type": section_type,
                    "date_time":    date_time,
                    "parameters":   [],
                    "impression":   findings,
                })
            continue

        params     = []
        impression = ""

        for line in block.split('\n'):
            line = line.strip()
            if not line:
                continue

            if re.match(r'^(impression|comment|result\s+summary)\s*[:\-]?', line, re.IGNORECASE):
                impression = re.sub(r'^(?:impression|comment)[:\-\s]*', '', line,
                                    flags=re.IGNORECASE).strip()
                continue

            if re.match(r'^(parameter|result|normal\s+range|s\.?no\.?|sr\.?\s*no\.?)$',
                        line, re.IGNORECASE):
                continue
            if re.match(r'^parameter\s+result', line, re.IGNORECASE):
                continue

            parts = re.split(r'\t|\s{2,}', line)
            parts = [p.strip() for p in parts if p.strip()]

            if len(parts) < 2:
                tokens = line.split()
                if (len(tokens) >= 2 and
                        re.match(r'^[A-Z][A-Z0-9\+\(\)\.\-]{1,20}$', tokens[0]) and
                        re.search(r'^\d|^[-+]\d', tokens[1])):
                    parts = [tokens[0], tokens[1],
                             ' '.join(tokens[2:]) if len(tokens) > 2 else ""]

            name   = parts[0]
            result = parts[1] if len(parts) > 1 else ""
            normal = parts[2] if len(parts) > 2 else ""

            skip_results = {'null', 'result', '.-.', '- -', '--',
                            'n/a', '', '-', '.-', '-.', '.-.', 'na'}
            if result.lower() in skip_results:
                continue

            if re.match(r'^[A-Z\s/\(\)]{10,}$', name) and not any(c.isdigit() for c in name):
                continue

            status = ""
            try:
                result_num = float(re.search(r'[-+]?[\d.]+', result).group())
                nr_nums    = re.findall(r'[-+]?[\d.]+', normal)
                if len(nr_nums) >= 2:
                    lo, hi = float(nr_nums[0]), float(nr_nums[-1])
                    if result_num < lo:
                        status = "low"
                    elif result_num > hi:
                        status = "high"
                    else:
                        status = "normal"
            except Exception:
                pass

            params.append({
                "name":         name,
                "result":       result,
                "unit":         "",
                "normal_range": normal,
                "status":       status,
            })

        if params or impression:
            sections.append({
                "section_type": section_type,
                "date_time":    date_time,
                "parameters":   params,
                "impression":   impression,
            })

    return sections


def _parse_ssc_from_ocr(ocr_text: str) -> dict:
    """
    Extract SSC checkbox states directly from PaddleOCR text.

    PaddleOCR reads the ■/□ checkbox symbols inline with label text, e.g.:
      "■Identity"      -> identity_confirmed: Yes
      "■No  □Yes"      -> known_allergy: No  (■ is next to "No")
      "□No  ■Yes"      -> known_allergy: Yes (■ is next to "Yes")
    This is more reliable than Qwen for checkbox detection because Qwen
    struggles with the dense multi-column SSC layout and returns empty strings.
    """
    import re as _re

    _CB_YES = ('■', '▪', '✓', '✔', '☑', '√')
    _CB_NO  = ('□', '☐', '✗', '✘')

    def _has_yes(s): return any(c in s for c in _CB_YES)
    def _has_no(s):  return any(c in s for c in _CB_NO)

    def _read_checkbox(line: str) -> str:
        """
        Determine the checkbox state from a single OCR line.
        Handles patterns like:
          "■ No  □ Yes"  -> "No"   (■ precedes "No")
          "■ Yes □ No"   -> "Yes"  (■ precedes "Yes")
          "■Identity"    -> "Yes"  (■ before the label = checked)
          "□ No"         -> "No"
          "■"            -> "Yes"
        """
        # Pattern: ■/□ immediately followed (optionally with space) by Yes or No
        m_yes  = list(_re.finditer(r'[■▪✓✔☑√]\s*(Yes|YES|yes)', line))
        m_no   = list(_re.finditer(r'[■▪✓✔☑√]\s*(No|NO|no)\b', line))
        m_uyes = list(_re.finditer(r'[□☐✗✘]\s*(Yes|YES|yes)', line))
        m_uno  = list(_re.finditer(r'[□☐✗✘]\s*(No|NO|no)\b', line))

        # Rules:
        # ■Yes → Yes (the Yes box is ticked)
        # ■No  → No  (the No box is ticked)
        # □Yes + ■No present on same line → No (No is ticked, Yes is empty)
        # ■Yes + □No present on same line → Yes (Yes is ticked, No is empty)
        # □Yes alone or □No alone → unknown (just an unchecked option, can't determine)
        if m_yes and m_no:
            # Both ■Yes and ■No on same line — take the first/leftmost
            return "Yes" if m_yes[0].start() < m_no[0].start() else "No"
        if m_yes and m_uno:
            return "Yes"   # ■Yes + □No → Yes is ticked
        if m_no and m_uyes:
            return "No"    # ■No + □Yes → No is ticked
        if m_yes:
            return "Yes"   # ■Yes alone
        if m_no:
            return "No"    # ■No alone
        # Only unchecked boxes without a ticked counterpart → ambiguous
        # Fall through to raw symbol check below

        # Only raw ■ or □ with no Yes/No label
        if _has_yes(line): return "Yes"
        if _has_no(line):  return "No"
        return ""

    def _clean_key(text: str) -> str:
        """Strip checkbox symbols and normalise to snake_case key."""
        s = _re.sub(r'[■▪✓✔☑√□☐✗✘]', '', text)
        s = _re.sub(r'\b(Yes|No|YES|NO|yes|no)\b', '', s)
        s = _re.sub(r'\s+', ' ', s).strip()
        s = _re.sub(r'[^a-z0-9_]', '', s.lower().replace(' ', '_'))
        return s[:45]

    sign_in  = {}
    time_out = {}
    sign_out = {}
    current  = None

    for raw_line in ocr_text.split('\n'):
        line = raw_line.strip()
        if not line:
            continue
        lu = line.upper()

        # Section boundary detection — PaddleOCR may garble the section headers
        # so check multiple patterns including common OCR garbles
        if (_re.search(r'\bSIGN\s+IN\b', lu)
                or 'BEFORE INDUCTION' in lu
                or 'BEFORE ANAES' in lu
                or 'PRE\s*-?\s*INDUCTION' in lu):
            current = 'sign_in'; continue
        if (_re.search(r'\bTIME\s*OUT\b', lu)
                or 'BEFORE SKIN INCISION' in lu
                or 'BEFORE\s+SKIN' in lu
                or 'SKIN\s+INCISION' in lu
                or 'TIMEOUT' in lu.replace(' ', '')):
            current = 'time_out'; continue
        if (_re.search(r'\bSIGN\s*OUT\b', lu)
                or 'BEFORE PATIENT LEAVES' in lu
                or 'BEFORE\s+PATIENT' in lu):
            current = 'sign_out'; continue

        # If section boundary never detected, infer from content keywords
        if current is None:
            if any(k in lu for k in ['INDUCTION', 'AIRWAY RISK', 'ALLERGY',
                                      'PULSE OX', 'ANAESTH', 'BLOOD LOSS',
                                      'HAIR REMOVAL', 'WARMERS', 'IV ACCESS']):
                current = 'sign_in'
            elif any(k in lu for k in ['ANTIBIOTIC', 'TEAM INTRO', 'STERILITY',
                                        'ESSENTIAL IMAGING', 'CRITICAL STEPS',
                                        'DVT', 'GLYCEMIC', 'DIABETES']):
                current = 'time_out'
            elif any(k in lu for k in ['INSTRUMENT', 'SPONGE', 'SPECIMEN',
                                        'NEEDLE COUNT', 'SURGEON REVIEW']):
                current = 'sign_out'

        if current is None:
            continue
        if not (_has_yes(line) or _has_no(line)):
            continue  # no checkbox symbol on this line

        val = _read_checkbox(line)
        if not val:
            continue

        key = _clean_key(line)
        if not key or len(key) < 2:
            continue

        # Skip pure header lines with no real label
        _SKIP = {'time', 'date', 'patient_name', 'ip_no', 'age', 'sex', 'sign_in',
                 'time_out', 'sign_out', 'before_induction', 'before_skin',
                 'before_patient', 'name', 'no', 'yes'}
        if key in _SKIP:
            continue

        if   current == 'sign_in':  sign_in[key]  = val
        elif current == 'time_out': time_out[key] = val
        elif current == 'sign_out': sign_out[key] = val

    return {'sign_in': sign_in, 'time_out': time_out, 'sign_out': sign_out}


def _parse_ecg_from_ocr(ocr_text: str) -> dict:
    import re as _re

    text_up = ocr_text.upper()
    # Join all lines so "Rate\n70" becomes "Rate 70" for measurement regexes.
    # PaddleOCR reads ECG machine labels and values on separate lines.
    text_joined   = ' '.join(ocr_text.split())
    text_up_joined = text_joined.upper()
    result = {
        "date_time":            "",
        "hospital":             "KIMS HOSPITAL SEC-BAD",
        "patient_details":      {},
        "measurements": {"rate":"","pr":"","qrsd":"","qt":"","qtc":""},
        "axis":         {"p":"","qrs":"","t":""},
        "lead_placement":       "",
        "diagnosis":            "",
        "interpretation_notes": [],
        "filter_settings":      {"speed_mm_per_sec":"","limb_mm_per_mv":"","chest_mm_per_mv":"","filter_hz":""},
    }

    def _find(pattern, src=text_up_joined, grp=1, flags=0):
        m = _re.search(pattern, src, flags)
        return m.group(grp).strip() if m else ""

    result["date_time"] = (
        _find(r"(\d{1,2}[.\-/]\d{1,2}[.\-/]\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)",
              src=text_joined, flags=_re.IGNORECASE)
    )

    def _meas(labels, src=text_up_joined):
        for label in labels:
            m = _re.search(rf"\b{label}\b[:\s/]+(\d+(?:\s*/\s*\d+)?(?:\s+\d+)*)", src)
            if m:
                return m.group(1).strip().split()[0]
        return ""

    result["measurements"]["rate"]  = _meas(["RATE"])
    result["measurements"]["pr"]    = _meas(["PR"])
    m = _re.search(r"\bQRSD\b[:\s/]+(\d+)", text_up_joined)
    if not m: m = _re.search(r"\bQRS\b(?!D)[:\s/]+(\d+)", text_up_joined)
    if m: result["measurements"]["qrsd"] = m.group(1)
    m = _re.search(r"\bQT\b(?!C)[:\s/]+(\d+)", text_up_joined)
    if m: result["measurements"]["qt"] = m.group(1)
    m = _re.search(r"\bQTCB?\b[:\s/]+(\d+)", text_up_joined)
    if not m: m = _re.search(r"\bQTc\b[:\s/]+(\d+)", text_joined)
    if m: result["measurements"]["qtc"] = m.group(1)

    axis_block = _re.search(r"P\s*/\s*QRS\s*/\s*T[:\s]+(-?\d+)\s*/\s*(-?\d+)\s*/\s*(-?\d+)", text_up_joined)
    if axis_block:
        result["axis"]["p"]   = axis_block.group(1)
        result["axis"]["qrs"] = axis_block.group(2)
        result["axis"]["t"]   = axis_block.group(3)
    else:
        result["axis"]["p"]   = _find(r"\bP\s+(-?\d+)\b")
        result["axis"]["qrs"] = _find(r"\bQRS\s+(-?\d+)\b")
        result["axis"]["t"]   = _find(r"\bT\s+(-?\d+)\b")

    for diag_pattern in [
        r"SINUS\s+RHYTHM[^,.\n]*",
        r"NORMAL\s+ECG[^,.\n]*",
        r"UNCONFIRMED\s+DIAGNOSIS[^,.\n]*",
    ]:
        m = _re.search(diag_pattern, text_up)
        if m:
            result["diagnosis"] = m.group(0).strip().title()
            break

    if "OTHERWISE NORMAL ECG" in text_up:
        result["interpretation_notes"].append("Otherwise normal ECG")
    if "DEFECTIVE ECG" in text_up:
        result["interpretation_notes"].append("DEFECTIVE ECG")
    m = _re.search(r"MISSING\s+LEAD[S\(\):\s]+([V\d,\s]+)", text_up)
    if m:
        result["interpretation_notes"].append(f"Missing lead(s): {m.group(1).strip()}")

    if "12 LEAD" in text_up or "V1" in text_up:
        result["lead_placement"] = "12 Lead; Standard Placement"

    m = _re.search(r"(IPSE[\w/]+)", text_up)
    if m: result["patient_details"]["ip_no"] = m.group(1)
    m = _re.search(r"(MRSE[\w]+)", text_up)
    if m: result["patient_details"]["umr_no"] = m.group(1)
    m = _re.search(r"([A-Z][A-Z\s\.]{3,}[A-Z]{2,})", text_up)
    if m: result["patient_details"]["patient_name"] = m.group(1).strip().title()

    m = _re.search(r"(\d+\.?\d*)\s*MM/S(?:EC)?", text_up)
    if m: result["filter_settings"]["speed_mm_per_sec"] = m.group(1) + " mm/sec"
    m = _re.search(r"(?:LIMB|LMB)[:\s]+(\d+\.?\d*)\s*MM/MV", text_up)
    if m: result["filter_settings"]["limb_mm_per_mv"] = m.group(1) + " mm/mV"
    m = _re.search(r"CHEST[:\s]+(\d+\.?\d*)\s*MM/MV", text_up)
    if m: result["filter_settings"]["chest_mm_per_mv"] = m.group(1) + " mm/mV"
    m = _re.search(r"(\d+\.?\d*)\s*[-\u2013]\s*(\d+\.?\d*)\s*HZ", text_up)
    if m: result["filter_settings"]["filter_hz"] = f"{m.group(1)}-{m.group(2)} Hz"

    return result


def _is_grbs_chart_ocr(ocr_text: str) -> bool:
    """
    Detect GRBS charts even when the 'GRBS' heading is garbled by PaddleOCR.
    """
    upper = ocr_text.upper()

    if re.search(r'\bGRBS\b', upper):
        return True

    no_data_count = len(re.findall(r'NO\s*D[AO][AT]', upper))
    diet_count = len(re.findall(
        r'\b(?:RANDOM|FASTING|LIQUID|NG\s*FEED|CLEAR\s*LIQUID|RT\s*FEED|NJ\s*FEED)\b',
        upper))
    grbs_col = len(re.findall(r'\b(?:GRBS|ORES|ONES|GRES|GRS)\b', upper))
    has_nutritional = bool(re.search(r'NUTRITIONAL|REASSESSMENT', upper))
    has_dextrose = bool(re.search(r'DEXTROSE|10\s*PERCENT|BOLUS', upper))
    grbs_source_count = len(re.findall(r'(?:GRBS|ORES|ONES|GRES|GRS|CORS|ORBS)', upper))
    has_doctor = bool(re.search(r'DR[.\s]+ANIL|DR[.\s]+KUMAR|DR[.\s]+DHARMAPURAM', upper))
    date_count = len(re.findall(r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}', ocr_text))

    if no_data_count >= 3 and diet_count >= 4:
        return True
    if grbs_col >= 3 and (diet_count >= 3 or no_data_count >= 2):
        return True
    if has_nutritional and (diet_count >= 3 or no_data_count >= 2):
        return True
    if has_dextrose and diet_count >= 3:
        return True
    if grbs_source_count >= 5 and has_doctor and diet_count >= 2:
        return True
    if no_data_count >= 5 and diet_count >= 3 and date_count >= 3:
        return True
    if has_doctor and diet_count >= 4 and date_count >= 3:
        return True
    return False


def _is_doctor_notes_ocr(ocr_text: str) -> bool:
    """
    Detect Doctor Notes pages from OCR text.
    Fires before classify_document() so garbled pages that miss the heading
    can still be caught if any printed Doctor Notes form signal is present.
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()
    DN_SIGNALS = [
        "DOCTOR'S NOTES",
        "DOCTOR NOTES",
        "DOCTORS NOTES",
        "DOCTORS' NOTES",
    ]
    return any(s in upper for s in DN_SIGNALS)


def _is_nursing_care_plan_ocr(ocr_text: str) -> bool:
    """
    Detect Nursing Care Plan pages robustly -- fires before classify_document().
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    if re.search(r'CARE\s*PLAN\s*DOC', upper):
        return True
    if re.search(r'CAREPLAN\s*DOC', upper):
        return True

    if "CARE PLAN" in upper and any(
        f in upper for f in ["ASSESSMENT", "INTERVENTION", "RATIONALE", "EVALUATION"]
    ):
        return True

    fields = ["ASSESSMENT", "INTERVENTION", "RATIONALE", "EVALUATION"]
    if sum(1 for f in fields if f in upper) >= 3:
        return True

    return False


def _is_nurse_progress_notes_ocr(ocr_text: str) -> bool:
    """
    Detect Nurse Progress Notes pages robustly -- fires before classify_document().
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    if re.search(r'PROGRESS\s*NOTES?\s*DOC', upper):
        return True
    if re.search(r'NOTES?\s*DOCUMENTED\s*BY', upper):
        return True

    if re.search(r'PROG\w{0,4}NOT\w{0,4}DOC', upper):
        return True
    if re.search(r'PROGN\w+DCM', upper):
        return True

    if "PROGRESS NOTES" in upper and any(f in upper for f in [
        "POST OPERATIVE", "MONITORED VITALS", "HAND OVER",
        "POSITION CHANGED", "DIAPER CHANGED", "DOCUMENTED BY",
    ]):
        return True

    npn_activities = [
        "HAND OVER TAKEN", "HAND OVER GIVEN", "HAND OVER NOTES",
        "VITALS MONITORED", "BED SIDE ROUND", "GRBS CHECKED",
        "NEBULIZATION GIVEN", "POSITION CHANGED", "DIAPER CHANGED",
        "POST OPERATIVE CARDIO", "POSTOPERATIVECARDIO",
        "MONITORED VITALS", "MONITOREDVITALS",
    ]
    return sum(1 for f in npn_activities if f in upper) >= 2


# =============================================================================
# NEW: WARD TRANSFER RECORD OCR DETECTOR
# =============================================================================

def _is_ward_transfer_ocr(ocr_text: str) -> bool:
    """
    Detect WARD TRANSFER RECORD pages (KIMS/C.S/F-28) robustly.
    This form has two sections:
      TOP:    Ward Transfers -- columns: S.No / FROM / TO / DATE / TIME / SIGN
      BOTTOM: Consultant Visits Record -- columns: S.No / DATE/TIME / ROOM/BED No /
              NAME OF CONSULTANT / SIGNATURE

    PaddleOCR frequently garbles the heading because the patient sticker
    covers "WARD TRANSFERS RECORD", leaving only partial text like
    "RD TRANSFERS RECORD" or just the IP number + garbled words.

    Detection strategy: fire on ANY strong signal, OR on combinations
    of column signals + date/time patterns unique to transfer records.
    Must NOT fire on: NPN/NCP (no column signals), IRC (no ward names),
    GRBS (no consultant/room columns), DS (no FROM/TO/ROOM columns).
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    # Guard: Regular Prescriptions back pages have a similar 2-table layout
    # (numbered drug entries at top + nursing/procedure section at bottom) that
    # can accidentally match some WTR column/date patterns. Exclude explicitly.
    _REG_RX_EXCL = [
        "REGULAR PRESCRIPTIONS", "ADDITIONAL INSTRUCTIONS",
        "DRUG PRESCRIPTION RECORD", "STAT ORDERS",
    ]
    if any(s in upper for s in _REG_RX_EXCL):
        return False

    # Strong: any one of these alone = Ward Transfer Record
    WTR_STRONG = [
        "WARD TRANSFERS RECORD",
        "WARD TRANSFER RECORD",
        "CONSULTANT VISITS RECORD",
        "NAME OF THE CONSULTANT",
        "NAME OF CONSULTANT",       # OCR variant dropping "THE"
        "KIMS/C.S/F-28",
        "KIMS-C.S-F-28",
        "CS/F-28",
        # Partial title signals: sticker covers "WA" leaving "RD TRANSFERS RECORD"
        "RD TRANSFERS RECORD",
        "D TRANSFERS RECORD",
        # NOTE: "PCTICU" intentionally removed from WTR_STRONG.
        # It appears frequently in Death Summary clinical text
        # ("patient shifted to PCTICU", "PCTICU stay") and caused
        # DS pages to be wrongly classified as WTR.
        # "7TH OT" kept -- rare enough in DS text to be safe.
        # "PCTILU" kept -- OCR garble unique to WTR transfer rows.
        "7TH OT",
        "PCTILU",
    ]
    if any(s in upper for s in WTR_STRONG):
        return True

    # Medium: partial title + at least one column/ward signal
    _has_partial_title = any(s in upper for s in [
        "FERS RECORD",       # "WARD TRANSFERS RECORD" with "WARD TRANS" covered
        "TRANSFERS RECORD",
        "CONSULTANT VISITS",
        "CONSULTANT VISIT",  # singular OCR variant
    ])
    # Column headers and ward names unique to Ward Transfer Record
    _COLUMN_SIGNALS = [
        "ROOM / BED",
        "ROOM/BED",
        "BED NO.",
        "ROOM / BED No.",
        "ROOM/BED No.",
        # Ward names in FROM/TO columns -- only PCTILU kept (unique OCR garble)
        # PCTICU removed: appears in DS clinical text ("shifted to PCTICU")
        "7TH OT",
        "7th OT".upper(),
        "PCTILU",   # PaddleOCR garble unique to WTR transfer rows
    ]
    _has_column = any(s in upper for s in _COLUMN_SIGNALS)

    if _has_partial_title and _has_column:
        return True

    # Form code pattern: KIMS/C.S/F-28 with any spacing/punctuation variant
    if re.search(r'KIMS[\s/\-]*C\.?S[\s/\-]*F[\s/\-]*28', upper):
        return True

    # Combo: column signal + 2+ dates + AM/PM times = transfer row pattern
    # (unique: ward transfers always include time-of-transfer with AM/PM)
    _has_dates = len(re.findall(r'\d{1,2}/\d{1,2}/\d{2,4}', ocr_text)) >= 2
    _has_ampm_times = len(re.findall(r'\d{1,2}:\d{2}\s*(?:AM|PM|am|pm)', ocr_text)) >= 1
    if _has_column and _has_dates and _has_ampm_times:
        return True

    return False


# =============================================================================
# INVESTIGATION RECORD (KIMS/C.S/F-8) OCR DETECTOR
# =============================================================================

def _is_investigation_record_ocr(ocr_text: str) -> bool:
    """
    Detect INVESTIGATION RECORD pages (KIMS/C.S/F-8) robustly.

    This form has the following sections:
      FRONT: INVESTIGATIONS RECORD header
             LABORATORY SERVICES table
             (columns: Sl.No, Room/Bed No, Name of Investigation,
              Investigation Advised Date/Time, Sample Sent By Name Date/Time,
              Sample Received By Name Date/Time, Reports Received By Name Date/Time,
              Remarks & Signature)
      BACK:  RADIOLOGY SERVICES table (same columns)
             COMPUTERISED E.C.G. & 2D ECHO & TMT table
             OTHER SERVICES table

    Sticker on front page may cover part of the form code (KIMS/C.S/F-8)
    or part of the title -- detection uses column headers and section names
    that are printed in green and always survive even when sticker is present.

    Must NOT fire on:
      - INVESTIGATION RESULT CHART (has "IP INVESTIGATIONS", "NORMAL RANGE", ABG params)
      - LAB REPORT (has "ARTERIAL BLOOD GASES", parameter/result/normal-range table)
      - GENERAL / blank forms
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    # Strong: any one of these alone = Investigation Record
    # These are printed section headings unique to KIMS/C.S/F-8
    IR_STRONG = [
        "INVESTIGATIONS RECORD",        # main title (front page)
        "LABORATORY SERVICES",          # front page section heading
        "RADIOLOGY SERVICES",           # back page section heading
        "COMPUTERISED E.C.G.",          # back page section heading
        "2D ECHO & TMT",                # back page section heading
        "2D ECHO",                      # partial match
        "OTHER SERVICES",               # back page section heading (alone too generic,
                                        # but combined with below it's fine)
        "KIMS/C.S/F-8",                 # form code (may be covered by sticker)
        "KIMS-C.S-F-8",
        "CS/F-8",
        # Sticker covers part of title: "INVESTIGATIONS RECORD" -> "GATIONS RECORD"
        "GATIONS RECORD",
        "TIONS RECORD",
        # OCR garble of "INVESTIGATIONS RECORD"
        "NVESTIGATIONS RECORD",
        "VESTIGATIONS RECORD",
    ]
    if any(s in upper for s in IR_STRONG):
        return True

    # Back page: "OTHER SERVICES" alone is too generic, but combined with
    # "RADIOLOGY" or "ECG" context is unambiguous
    _has_other_services = "OTHER SERVICES" in upper
    _has_radiology      = "RADIOLOGY" in upper
    _has_ecg_section    = bool(re.search(r'E\.?C\.?G\.?\s*&\s*2D|2D\s*ECHO|TMT', upper))
    if _has_other_services and (_has_radiology or _has_ecg_section):
        return True

    # Column header combo: "NAME OF THE INVESTIGATION" + any service section word
    # This column header is unique to this form (not in IRC/Lab Report/WTR)
    _has_inv_col = bool(re.search(
        r'NAME\s+OF\s+THE\s+INVESTIGATION|INVESTIGATION\s+ADVISED', upper))
    _has_service = bool(re.search(
        r'\b(?:LABORATORY|RADIOLOGY|SERVICES)\b', upper))
    if _has_inv_col and _has_service:
        return True

    # Medium: "SAMPLE SENT BY" + "REPORTS RECEIVED" = Lab Services table columns
    _has_sample  = "SAMPLE SENT BY" in upper or "SAMPLE RECEIVED" in upper
    _has_reports = "REPORTS RECEIVED" in upper
    if _has_sample and _has_reports:
        return True

    # Form code family regex: KIMS/C.S/F-8 with any spacing
    if re.search(r'KIMS[\s/\-]*C\.?S[\s/\-]*F[\s/\-]*8\b', upper):
        return True

    return False

def _is_ssc_by_pixel(image_bytes: bytes) -> bool:
    """
    Detect SURGICAL SAFETY CHECKLIST by pixel analysis.
    The SSC form has a dense grid of checkboxes arranged in columns,
    producing many horizontal dark lines (h_lines > 150) and moderate-to-high
    horizontal frequency (hfh > 12).

    EXCLUSIONS:
    - ECG strips: also have very high hfh (>12) from waveform grid, BUT have
      hfv > hfh (vertical waveform transitions exceed horizontal ones at 400x600 resize).
    - Anaesthesia Record vitals chart (graph page): hfh > 18 AND hfv > 18 --
      much higher than SSC. Excluded by requiring hfh < 16 for non-ECG grids.
    """
    try:
        import io
        import numpy as np
        from PIL import Image as _PIL
        img = _PIL.open(io.BytesIO(image_bytes)).convert('L').resize((400, 600))
        arr = np.array(img, dtype=int)
        diff_h = np.abs(np.diff(arr, axis=1))
        diff_v = np.abs(np.diff(arr, axis=0))
        hfh     = (diff_h > 30).sum() / diff_h.size * 100
        hfv     = (diff_v > 30).sum() / diff_v.size * 100
        h_lines = ((arr < 180).mean(axis=1) > 0.15).sum()
        # SSC: hfh 12-16, h_lines > 150
        # Exclude:
        #   ECG/AR chart: hfv >= hfh (waveform-dominant) OR hfh > 16 (extreme grid)
        #   Also exclude when hfh > 16 (AR chart page has hfh=18+)
        if hfv >= hfh or hfh > 16:
            return False
        return hfh > 12.0 and h_lines > 150
    except Exception:
        return False


def _is_investigation_record_by_pixel(image_bytes: bytes) -> bool:
    """
    Detect INVESTIGATION RECORD (KIMS/C.S/F-8) by pixel analysis.

    DISABLED BY DESIGN: Investigation Record forms share a green-grid layout
    with many other KIMS forms (IV Infusion Chart, Investigation Result Chart,
    Ward Transfer Record, etc.), so colour/pixel heuristics produce false
    positives across unrelated document types. Detection relies entirely on
    _is_investigation_record_ocr() (text-based) instead.
    """
    try:
        # Pixel-based detection disabled by design -- see docstring above.
        return False
    except Exception:
        return False


def _is_blood_transfusion_record_by_pixel(image_bytes: bytes, ocr_text: str = "") -> bool:
    """
    Detect BLOOD TRANSFUSION RECORD by pixel analysis (last-resort fallback
    when OCR fails to read "Blood Transfusion Record" / "Blood Product" /
    "Bag Number" etc. at high confidence).

    This form is a single dense grid table (~30 rows x 8 columns: Blood
    Product, Quantity, Bag Number, Expiry Date, Start Time, Stop Time,
    Transfusion Reaction, Dr Sign, Nur Sign) with a plain-text title (no
    dark logo/header band) and most rows left blank.

    Measured signature (Image_212):
      h_lines    = 167   (many horizontal grid lines from ~30 mostly-empty rows)
      top_dark   = 2.88  (no dark header band -- title is plain centered text)
      v_lines    = 5     (few strong vertical column separators -- 8 wide columns)
      hfh        = 7.54  (below the ECG waveform threshold of 8.0)
      hfv        = 10.43

    Thresholds kept tight to avoid collision with:
      - ECG (hfh > 8.0)            -- BTR requires hfh < 8.0
      - NIA (top_dark > 6.0)        -- BTR requires top_dark < 5.0
      - WTR (mid-page bright gap)   -- BTR has no such gap, checked via h_lines range
      - SSC (hfh > 12.0)            -- BTR's hfh ceiling rules this out
    """
    try:
        # Guard: Anaesthesia Record page 3 has a similar multi-table layout.
        # If OCR contains any AR-specific signals, this is NOT a BTR page.
        if ocr_text:
            _btr_upper = ocr_text.upper()
            _AR_EXCL = [
                "ANAESTHESIA RECORD", "ANAESTHETIC TECHNIQUE",
                "INTRA OP COMPLICATIONS", "POST OPERATIVE INSTRUCTIONS",
                "SIGNATURE OF ANAESTHESIOLOGIST", "POST ANAESTHESIA",
                "TRANSFERRED TO", "URINE OUTPUT", "BLOOD LOSS",
                "RECOVERY ROOM", "SICU", "MICU", "CTICU",
            ]
            if any(s in _btr_upper for s in _AR_EXCL):
                return False

        import io
        import numpy as np
        from PIL import Image as _PIL
        img = _PIL.open(io.BytesIO(image_bytes)).convert('L').resize((400, 600))
        arr = np.array(img, dtype=int)

        row_dark_frac = (arr < 180).mean(axis=1)
        h_lines = (row_dark_frac > 0.08).sum()

        col_dark_frac = (arr < 180).mean(axis=0)
        v_lines = (col_dark_frac > 0.15).sum()

        diff_h = np.abs(np.diff(arr, axis=1))
        diff_v = np.abs(np.diff(arr, axis=0))
        hfh = (diff_h > 30).sum() / diff_h.size * 100
        hfv = (diff_v > 30).sum() / diff_v.size * 100

        top_strip = arr[:60, :]
        top_dark = (top_strip < 150).sum() / top_strip.size * 100

        return (
            h_lines > 120 and          # dense grid from many mostly-empty rows
            top_dark < 5.0 and         # no dark logo/header banner (unlike NIA)
            3 <= v_lines <= 10 and     # few wide columns (unlike NIA/IR dense grids)
            hfh < 8.0 and              # below ECG waveform threshold
            hfv > 5.0                  # some vertical structure (grid lines), not blank
        )
    except Exception:
        return False


def _is_wtr_by_pixel(image_bytes: bytes) -> bool:
    """
    Detect WARD TRANSFER RECORD (KIMS/C.S/F-28) by pixel analysis.

    This form has two distinct table sections separated by a printed label
    ("CONSULTANT VISITS RECORD"), creating a bright mid-page gap between them.
    The top half and bottom half both have moderate grid density, but there is
    a visibly bright horizontal band in the middle where no table exists.

    Thresholds are deliberately tight to avoid false positives on:
      - Regular prescriptions (continuous table, no mid-page gap)
      - ECG strips (very high hfh due to waveform grid)
      - NPN/NCP forms (no bright mid-page gap)
    """
    try:
        import io
        import numpy as np
        from PIL import Image as _PIL
        img = _PIL.open(io.BytesIO(image_bytes)).convert('L').resize((400, 600))
        arr = np.array(img, dtype=int)

        row_dark_frac = (arr < 180).mean(axis=1)
        h_lines   = (row_dark_frac > 0.08).sum()
        grid_rows = ((row_dark_frac > 0.02) & (row_dark_frac < 0.25)).sum()

        diff_h = np.abs(np.diff(arr, axis=1))
        hfh = (diff_h > 30).sum() / diff_h.size * 100

        # Bright band in the middle of the page = gap between the two WTR tables
        # Must be VERY bright (near-white) -- prescriptions don't have this gap
        mid_brightness = arr[220:280, :].mean()

        # Top half and bottom half must BOTH have table structure
        top_grid  = ((arr[:200, :] < 180).mean(axis=1) > 0.02).sum()
        bot_grid  = ((arr[350:, :] < 180).mean(axis=1) > 0.02).sum()

        return (
            h_lines > 80 and
            grid_rows > 350 and
            3.0 < hfh < 8.0 and        # tightened upper bound: ECG/prescription hfh > 8
            mid_brightness > 235 and    # tightened: requires a very bright mid-gap
            top_grid > 30 and           # top half must have table rows
            bot_grid > 30               # bottom half must have table rows
        )
    except Exception:
        return False


def _is_nia_by_pixel(image_bytes: bytes) -> bool:
    """
    Detect NURSING INITIAL ASSESSMENT forms by pixel analysis.
    """
    try:
        import io
        import numpy as np
        from PIL import Image as _PIL
        img = _PIL.open(io.BytesIO(image_bytes)).convert('L')
        img = img.resize((400, 600))
        arr = np.array(img, dtype=int)

        top_strip = arr[:90, :]
        top_dark = (top_strip < 150).sum() / top_strip.size * 100

        row_dark_frac = (arr < 180).mean(axis=1)
        h_lines = (row_dark_frac > 0.15).sum()

        if top_dark > 8.0 and h_lines > 35:
            return True

        return False
    except Exception:
        return False


def _is_ecg_by_pixel(image_bytes: bytes, ocr_text: str = "") -> bool:
    """
    Detect ECG images by pixel-level analysis.

    IMPORTANT: pixel alone cannot distinguish a dense A4 text page (Death Summary)
    from an ECG grid -- both have hfh > 8% and hfv > 8%.
    Therefore this function also checks for ECG-specific OCR signals that are
    NEVER printed on Death Summary, Doctor Notes, or other clinical text pages.
    If no ECG-specific OCR signal is present, the pixel match is NOT sufficient.

    ECG-machine-specific signals (printed by the ECG machine itself):
      STANDARD PLACEMENT, UNCONFIRMED, DEFECTIVE ECG, MM/MV, MM/SEC,
      QRSD, QTC, 12 LEAD, VENTRICULAR RATE, SINUS RHYTHM, AXIS
    """
    try:
        import io
        import numpy as np
        from PIL import Image as _PIL

        # --- Pixel check ---
        img = _PIL.open(io.BytesIO(image_bytes)).convert('L')
        # Use aspect-preserving resize: fix width at 400px, scale height
        # proportionally. A 400x400 square resize squashes portrait images,
        # compressing the vertical waveform grid and dropping hfv below the
        # 8.0 threshold on real ECG strips (e.g. Image_051: native hfv=18.7
        # drops to 4.1 at 400x400, causing a missed ECG detection).
        w, h = img.size
        new_h = max(400, int(h * 400 / w)) if w > 0 else 400
        img = img.resize((400, new_h))
        arr = np.array(img, dtype=int)
        diff_h = np.abs(np.diff(arr, axis=1))
        diff_v = np.abs(np.diff(arr, axis=0))
        hfh = (diff_h > 30).sum() / diff_h.size * 100
        hfv = (diff_v > 30).sum() / diff_v.size * 100
        pixel_match = hfh > 8.0 and hfv > 8.0

        if not pixel_match:
            return False

        # Column density check: ECG strips have a waveform grid with moderate
        # column variation (v_loose < 180). Dense-column table forms like
        # Regular Prescriptions and Drug Prescription Records have many more
        # vertical separators (v_loose > 180) and must not be mistaken for ECG.
        # Measured values: ECG=72-165, Regular Prescriptions=239, Doctor Notes=70.
        col_dark = (arr < 180).mean(axis=0)
        v_loose = int((col_dark > 0.08).sum())
        if v_loose > 180:
            return False

        if not pixel_match:
            return False

        # --- OCR confirmation required ---
        # Pixel matched, but a dense DS/NPN/NCP text page also matches.
        # Require at least one ECG-machine-specific signal in the OCR text
        # that cannot appear on clinical narrative pages.
        if not ocr_text:
            # No OCR available -- cannot confirm, do not fire
            return False

        upper = ocr_text.upper()

        # Hard exclusion: DS page signals
        _DS_SIGNALS = [
            "CAUSE OF DEATH", "COURSE IN THE HOSPITAL", "PAST HISTORY",
            "ON EXAMINATION", "DECLARED DEAD", "DEATH SUMMARY",
        ]
        if any(s in upper for s in _DS_SIGNALS):
            return False

        # Hard exclusion: other form types whose dense table grids also produce
        # hfh>8 and hfv>8 but are clearly NOT ECG. These heading/column-header
        # signals are reliably printed and readable on their respective forms.
        _NON_ECG_FORM_SIGNALS = [
            # Regular Prescriptions
            "REGULAR PRESCRIPTIONS", "ADDITIONAL INSTRUCTIONS",
            # Drug Prescription Record
            "DRUG PRESCRIPTION RECORD", "STAT ORDERS",
            "VERBAL / TELEPHONE DRUG", "DRUG ALLERGIES",
            # Narcotic Drug Prescription
            "NARCOTIC", "CONTROL DRUG", "PRESCRIPTION FORM",
            # IV Infusion Chart
            "INFUSION CHART", "INTRAVENOUS FLUIDS",
            "IV MEDICATION", "ML/HR", "DROPS PER MIN",
            # Doctor Notes (including ventilator settings in doctor notes)
            "DOCTOR'S NOTES", "DOCTOR NOTES",
            "FIO2", "FIO₂", "PEEP", "SPO2", "SPO₂",
            "TIDAL VOLUME", "VENTILATOR",
            # Ward Transfer Record
            "WARD TRANSFER", "CONSULTANT VISITS",
        ]
        if any(s in upper for s in _NON_ECG_FORM_SIGNALS):
            return False

        # Sparse OCR rule: if fewer than 5 readable words AND no DS signals,
        # this is a landscape/rotated ECG strip where PaddleOCR only produced
        # garbage tokens. Clinical text pages always produce more readable OCR.
        _real_words = [w for w in ocr_text.split()
                       if len(w) >= 3 and re.search(r'[a-zA-Z]', w)]
        if len(_real_words) < 5:
            return True

        # All-garbage OCR rule: PaddleOCR sometimes returns >= 5 "words" from
        # a rotated/landscape ECG but ALL tokens are garbled artifacts like
        # '2D725', '-ONaE.', 'ETE-EEITE' with no legible English or medical
        # morpheme. Clinical text pages always contain at least one legible word.
        # If every word is garbage AND no DS signals are present → treat as ECG.
        _LEGIBLE = {
            'the','and','for','was','not','with','has','are','had','from',
            'patient','admitted','ward','room','bed','date','time','name',
            'history','hospital','course','death','cause','summary','male',
            'female','year','old','doctor','nurse','care','plan','notes',
            'blood','drug','dose','freq','route','sign','over','into',
            'rate','lead','axis','sinus','rhythm','normal','standard',
            'placement','unconfirmed','diagnosis','defective','chest',
            'limb','speed','device','philips','kims','exam','pulse',
            'past','present','temp','resp','age','sex','dept','ward',
        }
        _alpha_seqs = re.findall(r'[a-zA-Z]{3,}', ocr_text)
        _has_legible = any(
            any(word in seq.lower() for word in _LEGIBLE if len(word) >= 3)
            for seq in _alpha_seqs
        )
        if not _has_legible:
            # All words are OCR garbage → effectively sparse
            return True

        # ECG machine output signals -- printed by the device, never in DS text
        _ECG_CONFIRM = [
            "STANDARD PLACEMENT",   # "12 Leads; Standard Placement"
            "UNCONFIRMED",          # "Unconfirmed Diagnosis"
            "DEFECTIVE ECG",
            "MM/MV",                # "10mm/mV" gain setting
            "MM/SEC",               # "25mm/sec" paper speed
            "MM/S",
            "QRSD",                 # ECG measurement label
            "QTC",                  # ECG measurement label
            "12 LEAD",
            "VENTRICULAR RATE",
            "SINUS RHYTHM",
            "SINUS ARRHYTHMIA",
            "NORMAL ECG",
            "AXIS",                 # P/QRS/T axis block
            "AVR",                  # ECG lead
            "AVL",
            "AVF",
            "MAC2000",
            "12SL",
            # Partial/garbled variants that survive low-confidence OCR
            # (printed by ECG machine -- never appear on DS/DOCTOR NOTES pages)
            "STANDARD",             # partial of "Standard Placement"
            "PLACEMENT",            # partial of "Standard Placement"
            "UNCONFIRM",            # partial of "Unconfirmed Diagnosis"
            "LIMB",                 # "Limb: 10mm/mV" printed on ECG strip margin
            "CHEST",                # "Chest: 10mm/mV" printed on ECG strip margin
            "SPEED",                # "Speed: 25mm/sec" printed on ECG strip margin
            "DEVICE",               # "Device:" label on ECG machine printout
            "PHILIPS",              # ECG machine brand (Philips PageWriter etc.)
            "ANALYSIS ERROR",       # ECG machine diagnostic message
        ]
        if any(s in upper for s in _ECG_CONFIRM):
            return True

        # Pixel matched but no ECG-specific OCR signal found -- not an ECG
        return False

    except Exception:
        return False


def _is_ecg_image_ocr(ocr_text: str) -> bool:
    """
    Detect ECG report images from PaddleOCR text.
    ECG strips are often rotated/sideways so standard classification fails.
    Uses numeric measurement block patterns that survive partial/rotated OCR.

    IMPORTANT: PaddleOCR reads ECG measurement labels and values on SEPARATE
    LINES (e.g. "Rate" on line 1, "70" on line 2). Regex patterns like
    r'\bRATE\s*\d+' only match when they are on the SAME line. To handle
    this, we join consecutive lines before applying measurement regexes.
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    # Hard exclusion: ventilator/respiratory parameters that NEVER appear on an
    # ECG machine printout. Doctor notes pages with ventilator settings
    # (FiO2, PEEP, SpO2) must not be mistaken for ECG strips even if they
    # also contain "RATE" (ventilator rate) and adjacent numbers.
    _VENT_EXCL = ["FIO2", "FIO₂", "PEEP", "SPO2", "SPO₂", "VENTILATOR",
                  "TIDAL VOLUME", "TV/KG", "DOCTOR'S NOTES", "DOCTOR NOTES"]
    if any(s in upper for s in _VENT_EXCL):
        return False

    # Single-line signals — these always appear on one line, check first
    has_defect = 'DEFECTIVE ECG' in upper
    has_unconf = 'UNCONFIRMED' in upper
    has_interp = bool(re.search(r'\bINTERPRETATION\b', upper))
    has_stnd   = 'STANDARD PLACEMENT' in upper
    has_abnorm = 'ABNORMAL ECG' in upper
    has_paced  = 'PACED RHYTHM' in upper
    has_error  = 'ANALYSIS ERROR' in upper   # machine failed to compute measurements

    if has_defect or has_unconf or has_stnd or has_interp or has_abnorm or has_paced or has_error:
        return True

    # Join lines so "Rate\n70" becomes "Rate 70" for measurement regexes
    joined = ' '.join(ocr_text.split())
    jupper = joined.upper()

    has_rate   = bool(re.search(r'\bRATE\s*\d+', jupper))
    has_pr     = bool(re.search(r'\bPR\s*\d+', jupper))
    has_qrsd   = bool(re.search(r'\bQRS[CD]?\s*\d+', jupper))
    has_qt     = bool(re.search(r'\bQTC?\s*\d+', jupper))
    has_axis   = bool(re.search(r'\bAXIS\b', jupper))
    has_speed  = bool(re.search(r'\b(?:MM/SEC|MM\s*/\s*SEC|25\s*MM)', jupper))
    has_gain   = bool(re.search(r'\b(?:MM/MV|10\s*MM/MV|LIMB\s*:\s*10)', jupper))
    has_12lead = bool(re.search(r'12\s*LEAD', jupper))
    has_ecg_kw = bool(re.search(r'\bECG\b', jupper))
    has_philips= 'PHILIPS' in jupper
    has_device = bool(re.search(r'\bDEVICE\b', jupper))

    # Numeric measurement block: Rate + (PR or QRS) = ECG
    if has_rate and (has_pr or has_qrsd):
        return True

    # QTC + Axis = ECG
    if has_qt and has_axis:
        return True

    # 12 Lead + speed/gain = ECG
    if has_12lead and (has_speed or has_gain):
        return True

    # ECG keyword + any measurement = ECG
    if has_ecg_kw and (has_rate or has_qrsd or has_qt or has_axis):
        return True

    # Machine brand/device label + any measurement = ECG
    if (has_philips or has_device) and (has_rate or has_qrsd or has_qt):
        return True

    return False


def _is_nursing_initial_assessment_ocr(ocr_text: str) -> bool:
    """
    Detect Nursing Initial Assessment forms from OCR text.
    """
    if not ocr_text:
        return False
    upper = ocr_text.upper()

    # Guard: if this page contains the unambiguous Blood Transfusion Record
    # heading or its core hard signals, it is NEVER NIA -- even if a stray
    # fuzzy NIA keyword (e.g. from a garbled bag/unit number fragment) also
    # appears to match below. The explicit BTR heading takes priority.
    _BTR_GUARD = [
        "BLOOD TRANSFUSION RECORD",
        "BLOOD TRANSFUSION",
        "BLOOD PRODUCT",
        "BAG NUMBER",
        "TRANSFUSION REACTION",
        "PACKED RED BLOOD",
        "FRESH FROZEN",
    ]
    if any(s in upper for s in _BTR_GUARD):
        return False

    # Guard: Ward Transfer Record pages have garbled OCR with random tokens
    # that can accidentally match short NIA signals (e.g. "SLEEPING PATTERN",
    # "LEVEL OF CONSCIOUSNESS" appearing as garbled table cell content).
    # WTR signals are always present on genuine WTR pages.
    _WTR_GUARD = [
        "WARD TRANSFER RECORD", "WARD TRANSFER",
        "CONSULTANT VISITS RECORD", "CONSULTANT VISITS",
        "TRANSFERS RECORD", "WARD TRANSFERS",
        "7TH OT", "PCTILU", "PCTICU",
    ]
    if any(s in upper for s in _WTR_GUARD):
        return False

    NIA_STRONG = [
        "NURSING INITIAL ASSESSMENT",
        "NURSING INITIAL ASSESSM",
        "KIMS-/CS/EE/10", "KIMS/CS/EE/10",
        # NOTE: "CS/EE/10" and "EE/10" intentionally removed -- both are too
        # short/generic and match as accidental substrings inside unrelated
        # alphanumeric tokens (e.g. a blood-bag/unit number like "FFEE/10"
        # inside a BLOOD TRANSFUSION RECORD), causing false NIA classification.
        "HANDING OF VALUABLES",
        "ORIENTATION TO PATIENT",
        "MINI NUTRITION ASSESSMENT",
    ]
    if any(s in upper for s in NIA_STRONG):
        return True

    NIA_FIELDS_FULL = [
        "SLEEPING PATTERN",
        "PAIN ASSESSMENT",
        "RESPIRATION BREATHING PATTERN",
        "GASTROINTESTINAL CONDITION",
        "MEDICATION RECONCILIATION",
        "COPING MECHANISM",
        "SPIRITUAL NEEDS",
        "LANGUAGE SPOKEN",
        "PRESSURE SORE",
        "IMPAIRMENT",
        "ABILITY TO EAT",
        "ABILITY TO BATH",
        "RECEIVING THE PATIENT",
        "PATIENT EDUCATION CHECKLIST",
        "TOTAL SCREENING SCORE",
    ]
    hits_full = sum(1 for f in NIA_FIELDS_FULL if f in upper)
    if hits_full >= 2:
        return True

    NIA_KEYWORDS = [
        "HANDING", "VALUABLES", "SLEEPING", "COPING", "SPIRITUAL",
        "BOWEL", "BLADDER", "APPETITE", "IMPAIRMENT",
        "RECEIVING",
    ]
    hits_kw = sum(1 for k in NIA_KEYWORDS if k in upper)
    if hits_kw >= 4:
        return True

    return False


def _parse_ocr_text_to_result(ocr_text: str, document_type: str) -> dict:
    if not ocr_text or not ocr_text.strip():
        return {}

    if document_type == "NURSE PROGRESS NOTES":
        notes = []
        nurse_name = ""
        date_str   = ""
        time_str   = ""
        header_end = 0

        m = re.search(
            r"Progress\s+Notes\s+Documented\s+By\s+(.+?)\s+on\s+"
            r"(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\s+(\d{1,2}:\d{2})",
            ocr_text, re.IGNORECASE)
        if m:
            nurse_name = m.group(1).strip()
            date_str   = m.group(2).strip()
            time_str   = m.group(3).strip()
            header_end = m.end()

        if not date_str:
            first_line = ocr_text.split('\n')[0] if ocr_text.strip() else ""
            md = re.search(r'(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})', first_line)
            mt = re.search(r'(\d{1,2}:\d{2})', first_line)
            if md and mt:
                date_str = md.group(1).strip()
                time_str = mt.group(1).strip()
                mn = re.search(
                    r'\bBy\s+([A-Za-z][A-Za-z\s\.]{1,30}?)\s+' + re.escape(date_str),
                    first_line, re.IGNORECASE)
                nurse_name = mn.group(1).strip() if mn else ""
                header_end = len(first_line)

        if not date_str:
            md = re.search(r'(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})', ocr_text)
            mt = re.search(r'(\d{1,2}:\d{2})', ocr_text)
            if md:
                date_str = md.group(1).strip()
                if mt:
                    time_str = mt.group(1).strip()
                header_end = max(md.end(), mt.end() if mt else 0)

        if not date_str:
            md2 = re.search(r'(\d{1,2}[-/]\d{1,2}[-/]\d{4})', ocr_text)
            mt2 = re.search(r'(\d{1,2}:\d{2})', ocr_text)
            if md2:
                date_str = md2.group(1).strip()
                if mt2: time_str = mt2.group(1).strip()
            if not nurse_name:
                gm = re.search(r'(?:Progr\w+By\s*|By\s+|Men\s+|Man\s+)([A-Za-z]+(?:\s+[A-Za-z]+)?)', ocr_text, re.IGNORECASE)
                if gm:
                    nurse_name = gm.group(1).strip()

        after_header = ocr_text[header_end:].strip() if header_end else ocr_text.strip()

        if header_end == 0 and after_header:
            all_lines = [l.strip() for l in after_header.split('\n') if l.strip()]
            NOTE_KEYWORDS = [
                "HAND OVER", "VITALS", "MEDICATION", "FEVER", "COMPLAINT",
                "BED SIDE", "ROUND", "GRBS", "NEBULIZATION", "CHILD",
                "BABY", "PATIENT", "DOCTOR", "TREATMENT", "WAITING",
                "WAITNG", "SLEEPING", "CONSCIOUS",
            ]
            if all_lines:
                first = all_lines[0].upper()
                has_note_kw = any(kw in first for kw in NOTE_KEYWORDS)
                words = first.split()
                looks_garbled = (not has_note_kw and
                                 len(words) <= 3 and
                                 any(len(w) > 12 for w in words))
                if looks_garbled:
                    after_header = '\n'.join(all_lines[1:])

            if after_header and '|' in after_header and '\n' not in after_header.strip():
                segments = [s.strip() for s in after_header.split('|') if s.strip()]
                clean_segs = []
                for seg in segments:
                    seg_up = seg.upper()
                    is_metadata = (
                        seg_up.startswith("DATE") or
                        (len(seg.split()) <= 1 and len(seg) > 10) or
                        bool(re.search(r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}', seg)) or
                        bool(re.search(r'^\d{1,2}:\d{2}$', seg.strip()))
                    )
                    has_kw = any(kw in seg_up for kw in NOTE_KEYWORDS)
                    if has_kw or (not is_metadata and len(seg) > 2):
                        clean_segs.append(seg)
                if clean_segs:
                    after_header = '\n'.join(clean_segs)

        note_lines = [l.strip() for l in after_header.split('\n')
                      if l.strip() and len(l.strip()) > 1]
        note_text = " | ".join(note_lines) if note_lines else ""

        if date_str or note_text:
            entry = {}
            if date_str:   entry["date"]       = date_str
            if time_str:   entry["time"]        = time_str
            if nurse_name: entry["nurse_name"]  = nurse_name
            if note_text:  entry["notes"]       = note_text
            notes.append(entry)

        if notes:
            return {"progress_notes": notes}
        return {}

    if document_type == "NURSING CARE PLAN":
        lines = [l.strip() for l in ocr_text.split('\n')
                 if l.strip() and len(l.strip()) > 2]
        if lines:
            return {"care_plans": [{"raw_text": " | ".join(lines)}]}
        return {}

    if document_type == "DEATH SUMMARY":
        _ds_ocr = ocr_text
        _result = {}

        def _ocr_section(pat, text):
            _stops = (r"\nPAST\s+HISTORY|\nBIRTH\s+HISTORY|\nON\s+EXAMINATION"
                      r"|\(?ON\s+EXAMINATION|\nCHIEF\s+COMPLAINTS|\nPRESENT\s+HISTORY"
                      r"|\nCOURSE\s+IN\s+THE\s+HOSPITAL|\nCAUSE\s+OF\s+DEATH"
                      r"|\nDIAGNOSIS|\nPATIENT\s+DETAILS|\Z")
            _m = re.search(pat + r"\s*[:\-]?\s*\n?(.*?)(?=" + _stops + r")",
                           text, re.IGNORECASE | re.DOTALL)
            return re.sub(r"\s+", " ", _m.group(1).strip()).strip() if _m else ""

        _ph  = _ocr_section(r"PAST\s+HISTORY",    _ds_ocr)
        _psh = _ocr_section(r"PRESENT\s+HISTORY", _ds_ocr)
        _bh  = _ocr_section(r"BIRTH\s+HISTORY",   _ds_ocr)
        _cc  = _ocr_section(r"CHIEF\s+COMPLAINTS", _ds_ocr)

        _ci = {}
        if _ph:  _ci["past_history"]     = _ph
        if _psh: _ci["present_history"]  = _psh
        if _bh:  _ci["birth_history"]    = _bh
        if _cc:  _ci["chief_complaints"] = _cc
        if _ci:  _result["clinical_information"] = _ci

        _cs = r"\nCAUSE\s+OF\s+DEATH|\nCause\s+of\s+Death|CauseofDeath|CAUSEOFDEATH"
        _mc = re.search(
            r"COURSE\s+IN\s+THE\s+HOSPITAL\s*[:\-]?\s*\n?(.*?)(?=" + _cs + r"|\Z)",
            _ds_ocr, re.IGNORECASE | re.DOTALL)
        if _mc:
            _cv = re.sub(r"\s+", " ", _mc.group(1).strip()).strip()
            if len(_cv) > 50:
                _result["course_in_hospital"] = _cv

        _mcod = re.search(r"CAUSE\s+OF\s+DEATH\s*\n(.*?)(?=\n[A-Z]{4,}\s*\n|\Z)",
                          _ds_ocr, re.IGNORECASE | re.DOTALL)
        if _mcod:
            _cod_lines = [l.strip().lstrip("'*-")
                          for l in _mcod.group(1).splitlines()
                          if l.strip() and len(l.strip()) > 3]
            if _cod_lines:
                _result["cause_of_death"] = {"causes": _cod_lines}

        if _result:
            return _result
        _all = [l.strip() for l in _ds_ocr.splitlines() if l.strip() and len(l.strip()) > 2]
        return {"course_in_hospital": " ".join(_all)} if _all else {}

    lines = [l.strip() for l in ocr_text.split('\n')
             if l.strip() and len(l.strip()) > 2]
    if lines:
        return {"raw_ocr_lines": lines}
    return {}


def _recover_truncated_json(text: str) -> str:
    """
    When Qwen hits the num_predict token limit the JSON response is cut off.
    Also fixes trailing commas inside objects/arrays that cause parse errors
    (e.g. SSC response: {"item_no": "1", "description": "...",  <- trailing comma)
    Also fixes missing commas between JSON properties
    (e.g. {"key": "val" "key2": "val2"} <- missing comma)
    """
    import re as _re
    text = text.strip()
    if not text:
        return text

    # 1. Fix missing commas between JSON string values and the next key
    #    Pattern: "value"\s+"nextkey" -> "value", "nextkey"
    #    This catches: {"key": "val" "key2": "val2"} (Qwen omits comma)
    text = _re.sub(r'"(\s+)"([a-zA-Z_])', r'", "\2', text)

    # 2. Strip trailing comma at end of whole text
    text = _re.sub(r',\s*$', '', text)

    # 3. Fix trailing commas INSIDE objects/arrays before any closing bracket.
    #    This catches: {"key": "val",  }  or  ["item",  ]
    text = _re.sub(r',(\s*[}\]])', r'\1', text)

    # 4. Close any unclosed string (truncated mid-value)
    in_str = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == '\\' and in_str:
            i += 2
            continue
        if c == '"':
            in_str = not in_str
        i += 1
    if in_str:
        text = text + '"'

    # 5. Strip trailing comma again (after string close might expose one)
    text = _re.sub(r',\s*$', '', text.strip())
    text = _re.sub(r',(\s*[}\]])', r'\1', text)

    # 6. Close any unclosed brackets/braces
    stack = []
    in_str = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == '\\' and in_str:
            i += 2
            continue
        if c == '"':
            in_str = not in_str
        elif not in_str:
            if c in '{[':
                stack.append('}' if c == '{' else ']')
            elif c in '}]':
                if stack and stack[-1] == c:
                    stack.pop()
        i += 1
    return text + ''.join(reversed(stack))


def _parse_doctor_notes_from_ocr(ocr_text: str, ocr_raw: str = None) -> dict:
    """
    Parse DOCTOR NOTES form from OCR text without using Qwen.
    """
    text = ocr_raw if ocr_raw else ocr_text
    lines = [l.strip() for l in text.split("\n") if l.strip()]

    SKIP_PATTERNS = [
        r"^KIMS$", r"^HOSPITALS", r"^Name\s*:", r"^Age\s*:", r"^Ward\s*:",
        r"^Date\s*&\s*Time", r"^Date\s*&$", r"^Time$", r"^Dept\.?$",
        r"^Doctor.s\s*Notes?\.?$", r"^Sign$", r"^S\.?No\.?$",
        r"^KRISHNA\s+INSTITUTE", r"^KIMS/C\.S/F",
        r"\bIPSE\w+\b", r"\bPSE\w+\b",
        r"^\d{2,}Y\(", r"^\d+Y\(s\)",
        r"^(Male|Female)$", r"^Dr\.",
        r"^[\-_=]{3,}$",
    ]
    import re as _re
    def _is_skip(line):
        for pat in SKIP_PATTERNS:
            if _re.search(pat, line, _re.IGNORECASE):
                return True
        return False

    date_time = ""
    date_line_idx = -1
    for i, line in enumerate(lines):
        m = _re.search(r"(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}(?:\s+\d{1,2}:\d{2}(?:\s*[AP]M)?)?)", line)
        if m:
            date_time = m.group(1).strip()
            date_line_idx = i
            break
        m2 = _re.search(r"(\d{1,2}:\d{2}\s*(?:AM|PM|am|pm))", line)
        if m2 and not date_time:
            date_time = m2.group(1).strip()
            date_line_idx = i

    dept = ""
    if date_line_idx >= 0:
        date_line = lines[date_line_idx]
        d_m = _re.search(r"([A-Za-z]{3,12})\s+\d{1,2}[/\-]", date_line)
        if d_m:
            dept = d_m.group(1).strip()

    note_lines = []
    for i, line in enumerate(lines):
        if _is_skip(line):
            continue
        if i == date_line_idx:
            continue
        if len(line) < 2:
            continue
        note_lines.append(line)

    raw_note = "\n".join(note_lines).strip()

    return {
        "doctor_notes": [{
            "date_time": date_time,
            "dept":      dept,
            "raw_note":  raw_note,
            "sign":      ""
        }]
    }


def process_llm_only(idx, total, file_path, ocr_text, document_type, ocr_text_raw=None):

    file_name = os.path.basename(file_path)

    try:
        if document_type == "PRE OPERATIVE CHECKLIST":
            try:
                from PIL import Image as _PILPOC
                import io as _ioPOC
                _poc_img = _PILPOC.open(_ioPOC.BytesIO(image_bytes))
                _pw, _ph = _poc_img.size
                _left  = _poc_img.crop((0, int(_ph*0.08), int(_pw*0.13), int(_ph*0.92)))
                _right = _poc_img.crop((int(_pw*0.70), int(_ph*0.08), _pw, int(_ph*0.92)))
                _comb_w = _left.width + _right.width + 8
                _comb_h = max(_left.height, _right.height)
                _comb = _PILPOC.new('RGB', (_comb_w, _comb_h), 'white')
                _comb.paste(_left, (0, 0))
                _comb.paste(_right, (_left.width + 8, 0))
                _buf = _ioPOC.BytesIO()
                _comb.save(_buf, format='JPEG', quality=95)
                image_bytes = _buf.getvalue()
                print(f"  [{file_name}] POC: cropped to checkbox area ({_comb_w}x{_comb_h})")
            except Exception as _crop_err:
                print(f"  [{file_name}] POC crop failed: {_crop_err} -- using full image")

        if document_type == "DOCTOR NOTES":
            raw_text = ocr_text_raw if ocr_text_raw else ocr_text
            print(f"  [LLM] {file_name} | type=DOCTOR NOTES (quick-mode)")
            try:
                with open(file_path, "rb") as _f:
                    _dn_result = llm_model.extract_json(
                        _f, ocr_text, document_type)
                if isinstance(_dn_result, dict) and not _dn_result.get("error") \
                        and not _dn_result.get("skip"):
                    print(f"  [{file_name}] DOCTOR NOTES via Qwen")
                    return {
                        "result": _dn_result,
                        "ocr_text": raw_text,
                        "document_type": "DOCTOR NOTES",
                    }
                print(f"  [{file_name}] Qwen failed -- using OCR fallback")
            except Exception as _dne:
                print(f"  [{file_name}] Qwen error ({_dne}) -- using OCR fallback")
            _dn_ocr = _parse_doctor_notes_from_ocr(raw_text)
            _note = _dn_ocr.get("doctor_notes", [{}])[0].get("raw_note", "").strip()
            if _note:
                print(f"  [{file_name}] DOCTOR NOTES via OCR fallback ({len(_note.splitlines())} lines)")
                return {
                    "result": _dn_ocr,
                    "ocr_text": raw_text,
                    "document_type": "DOCTOR NOTES",
                }
            print(f"  [{file_name}] DOCTOR NOTES blank -- skipping")
            return None

        if document_type == "LAB REPORT":
            raw_text = ocr_text_raw if ocr_text_raw else ocr_text
            _urt = raw_text.upper()
            # IRC guard: only fire when an explicit IRC heading is present.
            # The old heuristic (_has_kims and _n_params >= 3) was too broad --
            # Death Summary pages always have "KIMS HOSPITALS" in the header
            # and clinical text containing HB/SODIUM/CREATININE etc., so they
            # were wrongly converted to IRC even with no IRC heading present.
            _IRC_GUARD = ["INVESTIGATION RESULT CHART", "INVESTIGATION RESULT", "KIMS-DOC/IPSE"]
            _REAL_LAB = ["ARTERIAL BLOOD GASES (ABG)", "COMPLETE BLOOD COUNT",
                         "IP INVESTIGATIONS", "INVESTIGATIONS DONE DURING",
                         "NORMAL RANGE", "REFERENCE RANGE"]
            _has_irc      = any(s in _urt for s in _IRC_GUARD)
            _has_real_lab = any(h in _urt for h in _REAL_LAB)
            if _has_irc and not _has_real_lab:
                print(f"  [{file_name}] IRC guard: LAB REPORT -> INVESTIGATION RESULT CHART")
                document_type = "INVESTIGATION RESULT CHART"
            _LAB_PAGE_SIGNALS = [
                "ARTERIAL BLOOD GASES (ABG)",
                "ARTERIAL BLOOD GASES(ABG)",
                "COMPLETE BLOOD COUNT", "IP INVESTIGATIONS",
                "INVESTIGATIONS DONE DURING", "NORMAL RANGE",
                "REFERENCE RANGE", "BLOOD CULTURE REPORT",
                "URINE CULTURE REPORT", "PARAMETER    RESULT",
            ]
            _NCP_PAGE_SIGNALS = [
                "CARE PLAN", "INTERVENTION", "RATIONALE",
                "EVALUATION", "ASSESSMENT",
            ]
            _upper_raw = raw_text.upper()
            _has_lab_heading = any(s in _upper_raw for s in _LAB_PAGE_SIGNALS)
            _has_ncp_signals = sum(1 for s in _NCP_PAGE_SIGNALS if s in _upper_raw) >= 3
            if _has_ncp_signals and not _has_lab_heading:
                print(f"  [{file_name}] LAB REPORT blocked -- NCP signals present, "
                      f"no lab heading. Sending to Qwen as NURSING CARE PLAN.")
                document_type = "NURSING CARE PLAN"
            elif _has_lab_heading:
                lab_sections = _parse_lab_sections_from_ocr(raw_text)
                if lab_sections:
                    print(f"  [{file_name}] LAB REPORT via OCR parser "
                          f"({len(lab_sections)} section(s), no LLM needed)")
                    return {
                        "result": {"lab_sections": lab_sections},
                        "ocr_text": raw_text,
                        "document_type": "LAB REPORT",
                    }
            print(f"  [{file_name}] Lab OCR parser empty -- trying Qwen")

        print(f"  [LLM] {file_name} | type={document_type}")

        # For SURGICAL SAFETY CHECKLIST: auto-rotate image to upright orientation
        # before sending to Qwen. The SSC form is often scanned sideways (content
        # rotated 90/180/270 degrees), causing Qwen to return empty checkbox fields.
        # Detection: run tesseract on each rotation and find which orientation
        # produces SSC keywords ("SURGICAL", "SAFETY", "SIGN IN" etc.) near the top.
        _llm_file_path = file_path
        _rotated_tmp   = None
        if document_type == "SURGICAL SAFETY CHECKLIST":
            try:
                import io as _io, subprocess as _sub
                from PIL import Image as _PIL_SSC

                with open(file_path, 'rb') as _sf:
                    _ssc_bytes = _sf.read()
                _ssc_img = _PIL_SSC.open(_io.BytesIO(_ssc_bytes))

                _SSC_KW = [
                    "SURGICAL", "SAFETY", "CHECKLIST",
                    "SIGN IN", "TIME OUT", "SIGN OUT",
                    "BEFORE INDUCTION", "BEFORE SKIN INCISION",
                    "BEFORE PATIENT LEAVES",
                    "PATIENT HAS CONFIRMED", "KNOWN ALLERGY",
                    "DIFFICULT AIRWAY",
                ]
                _best_angle, _best_score = 0, -1
                for _angle in [0, 90, 180, 270]:
                    _r = _ssc_img.rotate(_angle, expand=True)
                    _tmp_f = f"/tmp/_ssc_{_angle}.jpg"
                    _r.save(_tmp_f, "JPEG", quality=80)
                    try:
                        _tr = _sub.run(
                            ["tesseract", _tmp_f, "stdout",
                             "--oem", "3", "--psm", "6",
                             "-c", "tessedit_char_whitelist="
                                   "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz "],
                            capture_output=True, text=True, timeout=15)
                        _t = _tr.stdout.upper()[:600]
                        _sc = sum(1 for kw in _SSC_KW if kw in _t)
                        if _sc > _best_score:
                            _best_score, _best_angle = _sc, _angle
                    except Exception:
                        pass
                    try: os.remove(_tmp_f)
                    except Exception: pass

                if _best_angle != 0 and _best_score > 0:
                    _rotated_img = _ssc_img.rotate(_best_angle, expand=True)
                else:
                    _rotated_img = _ssc_img.rotate(0, expand=True)

                # Enhance contrast and sharpen so Qwen can read faint checkmarks.
                # KIMS SSC forms have small tick/slash marks inside checkbox squares
                # that are hard to see at normal contrast. Boosting contrast 2.5x
                # and sharpening makes them clearly visible to Qwen.
                try:
                    from PIL import ImageEnhance as _IE, ImageFilter as _IF
                    _rotated_img = _IE.Contrast(_rotated_img).enhance(2.5)
                    _rotated_img = _rotated_img.filter(_IF.SHARPEN)
                    _rotated_img = _rotated_img.filter(_IF.SHARPEN)
                except Exception:
                    pass  # enhancement failed -- use unenhanced image

                _rotated_tmp = file_path + "._ssc_rot.jpg"
                _rotated_img.save(_rotated_tmp, "JPEG", quality=95)
                _llm_file_path = _rotated_tmp
                if _best_angle != 0 and _best_score > 0:
                    print(f"  [{file_name}] SSC rotated {_best_angle}° + enhanced for Qwen")
                else:
                    print(f"  [{file_name}] SSC enhanced (no rotation needed) for Qwen")
            except Exception as _re:
                print(f"  [{file_name}] SSC rotation detection failed: {_re}")

        with open(_llm_file_path, "rb") as f:
            raw_result = llm_model.extract_json(f, ocr_text, document_type)

        # Clean up temp rotated file if created
        if _rotated_tmp and os.path.exists(_rotated_tmp):
            try: os.remove(_rotated_tmp)
            except Exception: pass

        if isinstance(raw_result, dict):
            if raw_result.get("skip"):
                skip_reason = raw_result.get("skip", "")
                ocr_for_check = (ocr_text_raw or ocr_text or "").strip()
                ocr_words = [w for w in ocr_for_check.split() if len(w) >= 2]
                if skip_reason == "blank_image" and len(ocr_words) >= 3:
                    print(f"  [{file_name}] blank_image overridden -- "
                          f"OCR found {len(ocr_words)} words: "
                          f"'{' '.join(ocr_words[:8])}'")
                    if document_type in ("NURSE PROGRESS NOTES", "DOCTOR NOTES"):
                        print(f"  [{file_name}] {document_type} blank override -> sending to Qwen")
                        with open(file_path, 'rb') as _bf:
                            raw_result = llm_model.extract_json(
                                _bf, ocr_for_check, document_type)
                        if isinstance(raw_result, dict) and (raw_result.get('skip') or raw_result.get('error')):
                            raw_result = None
                    else:
                        raw_result = _parse_ocr_text_to_result(
                            ocr_for_check, document_type)
                    if not raw_result and document_type == "NURSE PROGRESS NOTES":
                        _raw_words = ocr_for_check
                        _d_m = re.search(r'(\d{1,2}[-/]\d{1,2}[-/]\d{4})', _raw_words)
                        _t_m = re.search(r'(\d{1,2}:\d{2})', _raw_words)
                        _n_m = None
                        if _d_m:
                            _before_date = _raw_words[:_d_m.start()]
                            _n_m = re.search(
                                r'([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*$',
                                _before_date.strip())
                            if not _n_m:
                                _n_m = re.search(
                                    r'(?:Man|By|men)\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)',
                                    _before_date, re.IGNORECASE)
                        _header_end = max(
                            _d_m.end() if _d_m else 0,
                            _t_m.end() if _t_m else 0)
                        _after = _raw_words[_header_end:].strip() if _header_end else _raw_words
                        _note_lines = []
                        _SKIP = re.compile(
                            r'^(Date[:\s]|Progr\w+|[\d\.,:;\|\s]+$|[A-Z]+\d{4,}|i[,l]+$)',
                            re.IGNORECASE)
                        for _tok in re.split(r'[\n\|]+', _after):
                            _tok = _tok.strip()
                            if len(_tok) < 3 or _SKIP.match(_tok):
                                continue
                            _tok = re.sub(r'(\w)FOR\b', r'\1 FOR', _tok)
                            _tok = re.sub(r'\bWO\.FEV', 'NO FEV', _tok)
                            _tok = re.sub(r'SPIKES\b.*', 'SPIKES', _tok)
                            _tok = re.sub(r'WELL\w*', 'WELL', _tok)
                            _note_lines.append(_tok)
                        if not _note_lines:
                            _note_lines = [l.strip() for l in _raw_words.split('\n')
                                           if l.strip() and len(l.strip()) > 3
                                           and not re.match(r'^Date[:\s]', l.strip(), re.IGNORECASE)]
                        if _note_lines or _d_m:
                            raw_result = {
                                "summary_period": "",
                                "progress_notes": [{
                                    "documented_by": _n_m.group(1).strip() if _n_m else "",
                                    "documented_on": _d_m.group(1) if _d_m else "",
                                    "time": _t_m.group(1) if _t_m else "",
                                    "notes": _note_lines
                                }]
                            }
                            print(f"  [{file_name}] NPN OCR fallback: "
                                  f"date={_d_m.group(1) if _d_m else '?'} "
                                  f"nurse={_n_m.group(1) if _n_m else '?'} "
                                  f"notes={len(_note_lines)}")
                    if not raw_result:
                        print(f"  [{file_name}] OCR fallback produced no structured data -- skipping")
                        return None
                    print(f"  [{file_name}] OCR fallback keys: {list(raw_result.keys())}")
                else:
                    print(f"  [{file_name}] LLM->SKIP: {skip_reason}")
                    return None
            if raw_result.get("error"):
                err_msg = raw_result.get("error", "")
                raw_response = raw_result.get("raw_response", "")
                if raw_response and ("Expecting property" in err_msg
                                     or "JSON parse" in err_msg
                                     or "Unterminated" in err_msg
                                     or "Expecting ',' delimiter" in err_msg
                                     or "Expecting delimiter" in err_msg
                                     or "Expecting value" in err_msg):
                    print(f"  [{file_name}] JSON truncated -- attempting recovery")
                    try:
                        import json as _json
                        recovered = _recover_truncated_json(raw_response)
                        raw_result = _json.loads(recovered)
                        print(f"  [{file_name}] Recovery succeeded -- "
                              f"keys: {list(raw_result.keys())[:5]}")
                    except Exception as _re:
                        print(f"  [{file_name}] Recovery failed: {_re}")
                        if document_type == "DEATH SUMMARY":
                            ocr_for_check = (ocr_text_raw or ocr_text or "").strip()
                            raw_result = _parse_ocr_text_to_result(ocr_for_check, document_type)
                            if raw_result:
                                print(f"  [{file_name}] OCR fallback for truncated DS")
                            else:
                                return None
                        else:
                            return None
                else:
                    print(f"  [{file_name}] LLM->ERROR: {err_msg}")
                    if document_type == "DEATH SUMMARY":
                        ocr_for_check = (ocr_text_raw or ocr_text or "").strip()
                        raw_result = _parse_ocr_text_to_result(ocr_for_check, document_type)
                        if raw_result:
                            print(f"  [{file_name}] OCR fallback for DS error")
                        else:
                            return None
                    else:
                        return None
            key_sections = {k: type(v).__name__ for k, v in raw_result.items()
                           if k not in ("document_type", "_document_type")}
            print(f"  [{file_name}] LLM->OK keys: {key_sections}")

            if document_type in ("NURSING INITIAL ASSESSMENT", "GRBS CHART", "ECG REPORT",
                                     "CARDIO PULMONARY REHABILITATION", "SURGICAL SAFETY CHECKLIST"):
                import json as _json
                print(f"  [{file_name}] RAW JSON ({document_type}):")
                print(_json.dumps(raw_result, indent=2)[:1500])
        else:
            print(f"  [{file_name}] LLM->non-dict: {type(raw_result).__name__}: "
                  f"{repr(str(raw_result)[:150])}")
            return None

        NEW_DOC_TYPES = {
            "REGULAR PRESCRIPTION", "DRUG PRESCRIPTION RECORD",
            "PREANESTHETIC EVALUATION", "CARDIO PULMONARY REHABILITATION",
            "FAMILY COUNSELLING", "BLOOD TRANSFUSION RECORD",
            "ECG REPORT", "SURGICAL SAFETY CHECKLIST", "WARD TRANSFER RECORD",
            "NURSING INITIAL ASSESSMENT",
            "PRE OPERATIVE CHECKLIST",
            "INTRAOPERATIVE NURSING RECORD",
            "INVESTIGATION RECORD",
            "TREATMENT CHART",
            "ANAESTHESIA RECORD",
            "HEMODIALYSIS CHART",
            "RT FEED CHART",
            "INTENSIVE CARE CHART",
            "IABP CHART",
        }
        if document_type in NEW_DOC_TYPES:
            validated = raw_result
        else:
            validated = validation_service.validate(raw_result)

        if isinstance(validated, dict):
            if validated.get("skip"):
                print(f"  [{file_name}] validate->SKIP")
                return None
            if validated.get("error"):
                print(f"  [{file_name}] validate->ERROR: {validated.get('error')}")
                return None

        return {
            "result": validated,
            "ocr_text": ocr_text_raw if ocr_text_raw else ocr_text,
            "document_type": document_type
        }

    except Exception as e:
        print(f"  [{file_name}] EXCEPTION: {e}")
        traceback.print_exc()
        return None


# =============================================================================
# MAIN PIPELINE
# =============================================================================

def _normalize_cpr_dates(result: dict, ocr_text: str) -> dict:
    if not isinstance(result, dict):
        return result

    import re as _re

    date_matches = list(_re.finditer(
        r'\b(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})\b', ocr_text))
    pod_matches  = list(_re.finditer(
        r'\b(\d+(?:st|nd|rd|th)\s+POD)\b', ocr_text, _re.IGNORECASE))

    ocr_session_headers = []
    used_pod_pos = set()
    for dm in date_matches:
        date_val = dm.group(1)
        date_pos = dm.start()
        for pm in pod_matches:
            pod_pos = pm.start()
            if pod_pos in used_pod_pos:
                continue
            if pod_pos > date_pos and pod_pos - date_pos < 200:
                used_pod_pos.add(pod_pos)
                ocr_session_headers.append((date_val, pm.group(1).upper()))
                break

    if not ocr_session_headers:
        flat_dates = [m.group(1) for m in date_matches]
        flat_pods  = [m.group(1).upper() for m in pod_matches]
        ocr_session_headers = list(zip(flat_dates,
                                       flat_pods + [''] * len(flat_dates)))

    if not ocr_session_headers:
        return result

    ocr_unique = list(dict.fromkeys(d for d, _ in ocr_session_headers))

    SESSION_INDICATORS = {
        'date', 'bp_pre', 'bp_post', 'hr_pre', 'hr_post',
        'spo2_pre', 'spo2_post', 'post_op_day', 'treatment',
        'bp', 'hr', 'spo2', 'time', 'session', 'session_no',
    }

    def _collect_sessions(obj):
        found = []
        if isinstance(obj, dict):
            if len(obj.keys() & SESSION_INDICATORS) >= 2:
                found.append(obj)
            else:
                for v in obj.values():
                    found.extend(_collect_sessions(v))
        elif isinstance(obj, list):
            for item in obj:
                found.extend(_collect_sessions(item))
        return found

    sessions = _collect_sessions(result)

    if not sessions:
        return result

    for i, session in enumerate(sessions):
        if not isinstance(session, dict):
            continue
        if i >= len(ocr_session_headers):
            ocr_date = ocr_session_headers[-1][0]
            ocr_pod  = ocr_session_headers[-1][1]
        else:
            ocr_date = ocr_session_headers[i][0]
            ocr_pod  = ocr_session_headers[i][1]

        old_date = str(session.get("date", "")).strip()
        if old_date != ocr_date:
            print(f"    CPR session {i+1}: date {repr(old_date)} -> {repr(ocr_date)}")
        session["date"] = ocr_date

        if ocr_pod:
            old_pod = str(session.get("post_op_day", "")).strip()
            if old_pod != ocr_pod:
                print(f"    CPR session {i+1}: POD  {repr(old_pod)} -> {repr(ocr_pod)}")
            session["post_op_day"] = ocr_pod

    return result


def _merge_doctor_notes(pages: list) -> list:
    """
    Merge multiple Doctor Notes page extractions into one record.
    """
    if not pages:
        return []
    all_entries = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        entries = page.get("doctor_notes", [])
        if isinstance(entries, list):
            all_entries.extend(entries)
        elif isinstance(entries, dict):
            all_entries.append(entries)
    if not all_entries:
        return []
    return [{"doctor_notes": all_entries}]


def process_folder(folder_path: str) -> Dict:

    print(f"\n{'='*60}")
    print(f"Processing folder: {folder_path}")
    print(f"{'='*60}\n")

    image_paths = collect_images(folder_path)
    print(f"Found {len(image_paths)} image(s)")
    print("Images to process:")
    for p in image_paths:
        print(f"   {os.path.basename(p)}")
    print()

    # =========================================================================
    # All lists reset fresh -- no bleed between patients
    # =========================================================================
    prescriptions               = []
    death_summaries             = []
    _ds_ocr_texts               = []
    doctor_notes                = []
    nurse_progress_notes        = []
    nursing_care_plans          = []
    ventilator_bundles          = []
    nursing_initial_assessments = []
    nursing_notes               = []
    lab_reports                 = []
    iv_infusion_charts          = []
    grbs_charts                 = []
    preanesthetic_evaluations   = []
    anaesthesia_records         = []   # KIMS Anaesthesia Record (3-page form)
    hemodialysis_charts         = []   # KIMS Hemodialysis Chart (KIMS/C.S/F-89)
    rt_feed_charts              = []   # KIMS RT Feed Chart / NG Feed Chart (KIMS/CND/F/12)
    intensive_care_charts       = []   # KIMS Intensive Care Chart (ICU hourly monitoring)
    iabp_charts                 = []   # KIMS IABP Chart (Intra Aortic Balloon Pump Monitoring)
    iabp_charts                 = []   # IABP Chart (Intra Aortic Balloon Pump Monitoring)
    cardio_pulmonary_rehab      = []
    family_counselling          = []
    blood_transfusion_records   = []
    regular_prescriptions       = []
    drug_prescription_records   = []
    ecg_reports                 = []
    surgical_safety_checklists  = []
    ward_transfer_records           = []
    pre_op_checklists               = []
    intraoperative_nursing_records  = []
    investigation_result_charts     = []
    investigation_records           = []   # KIMS/C.S/F-8
    treatment_charts                = []   # KIMS/C.S/F-24

    current_section = "GENERAL"
    ocr_results = []

    _ocr_lock = threading.Lock()

    def _ocr_and_classify(idx_path):
        nonlocal current_section
        idx, path = idx_path
        file_name = os.path.basename(path)
        print(f"-- [{idx}/{len(image_paths)}] {file_name}")
        try:
            with open(path, "rb") as f:
                image_bytes = f.read()

            print(f"  [OCR] {file_name}")
            ocr_text_raw = None
            try:
                with _ocr_lock:
                    ocr_text_raw = ocr_model.extract_text(image_bytes)
            except Exception as _ocr_err:
                print(f"  [{file_name}] OCR error: {_ocr_err} -- trying resized image")
                try:
                    from PIL import Image as _PILImg
                    import io as _io
                    _img = _PILImg.open(_io.BytesIO(image_bytes))
                    _w, _h = _img.size
                    _max_dim = max(_w, _h)
                    if _max_dim > 2048:
                        _scale = 2048 / _max_dim
                        _img = _img.resize((int(_w*_scale), int(_h*_scale)), _PILImg.LANCZOS)
                    else:
                        _img = _img.resize((min(_w, 1600), min(_h, 1600)), _PILImg.LANCZOS)
                    _buf = _io.BytesIO()
                    _img.convert('RGB').save(_buf, format='JPEG', quality=85)
                    _resized_bytes = _buf.getvalue()
                    with _ocr_lock:
                        ocr_text_raw = ocr_model.extract_text(_resized_bytes)
                    if ocr_text_raw:
                        print(f"  [{file_name}] OCR succeeded after resize")
                    image_bytes = _resized_bytes
                except Exception as _ocr_err2:
                    print(f"  [{file_name}] OCR failed after resize: {_ocr_err2}")
                    ocr_text_raw = ""

            if not ocr_text_raw or not ocr_text_raw.strip():
                print(f"  [{file_name}] No OCR text -- trying pixel classification")
                try:
                    # Note: ECG pixel classification is NOT done here because a real
                    # ECG machine printout always has OCR-readable text (Rate, PR, QRSD,
                    # Unconfirmed, Standard Placement etc.). If OCR returned nothing,
                    # it's more likely a blank/black page than an ECG strip.
                    if _is_nia_by_pixel(image_bytes):
                        print(f"  Classified: [NURSING INITIAL ASSESSMENT] (pixel -- no OCR)")
                        return (idx, path, "", "NURSING INITIAL ASSESSMENT", "")
                    if _is_ssc_by_pixel(image_bytes):
                        print(f"  Classified: [SURGICAL SAFETY CHECKLIST] (pixel -- no OCR)")
                        return (idx, path, "", "SURGICAL SAFETY CHECKLIST", "")
                    if _is_wtr_by_pixel(image_bytes):
                        print(f"  Classified: [WARD TRANSFER RECORD] (pixel -- no OCR)")
                        return (idx, path, "", "WARD TRANSFER RECORD", "")
                except Exception:
                    pass
                _prev = _last_classified[0]
                if _prev in ("NURSING INITIAL ASSESSMENT", "NURSING CARE PLAN",
                             "NURSE PROGRESS NOTES", "IV INFUSION CHART",
                             "GRBS CHART", "INVESTIGATION RESULT CHART",
                             "DOCTOR NOTES"):
                    print(f"  [{file_name}] No OCR -- inheriting [{_prev}] from previous")
                    return (idx, path, "", _prev, "")
                print(f"  Skipping blank/unreadable page: {file_name}")
                return None

            _real_words = [w for w in ocr_text_raw.split()
                           if len(w) >= 3 and re.search(r'[a-zA-Z]', w)]
            if len(_real_words) < 5:
                print(f"  [{file_name}] Sparse OCR ({len(_real_words)} words) -> pixel analysis")
                # OCR-based detectors run FIRST (fast, no network call).
                # WTR check here catches sticker-covered pages whose sparse OCR
                # still contains PCTICU / 7TH OT / form code -- avoids the
                # 15-second visual-classifier timeout entirely for this case.
                if _is_ward_transfer_ocr(ocr_text_raw):
                    current_section = "WARD TRANSFER RECORD"
                    print(f"  Classified: [WARD TRANSFER RECORD] (wtr-signals-sparse)")
                    ocr_text = clean_ocr_text(ocr_text_raw)
                    ocr_text = normalize_medical_text(ocr_text)
                    return (idx, path, ocr_text, current_section, ocr_text_raw)
                if _is_investigation_record_ocr(ocr_text_raw):
                    current_section = "INVESTIGATION RECORD"
                    print(f"  Classified: [INVESTIGATION RECORD] (ir-signals-sparse)")
                    ocr_text = clean_ocr_text(ocr_text_raw)
                    ocr_text = normalize_medical_text(ocr_text)
                    return (idx, path, ocr_text, current_section, ocr_text_raw)

                # DS check in sparse path -- must catch garbled/merged OCR.
                # PaddleOCR merges entire paragraphs into single tokens like
                # "udrnbypanwpcmsnsslntd" which contains no readable headings.
                # Use three strategies:
                # 1. Full heading match (exact DS signals)
                # 2. EHR form code on DS header (KIMS-/CS/EF/03 or CS/EF/03)
                # 3. Previous page was DS + no strong non-DS signal present
                _sparse_upper = ocr_text_raw.upper()
                _DS_SPARSE_FULL = [
                    "CAUSE OF DEATH", "COURSE IN THE HOSPITAL",
                    "PAST HISTORY", "ON EXAMINATION", "DECLARED DEAD",
                    "DEATH SUMMARY", "IMMEDIATE CAUSE OF DEATH",
                    "ANTECEDENT CAUSE", "UNDERLYING CAUSE",
                    # No-space OCR garble variants
                    "CAUSEOFDEETH", "CAUSEOFDEATH", "COURSEINTHEHOSPITAL",
                    "DECLAREDDEAD", "DEATHSUMMARY",
                ]
                # EHR form code present on every DS EHR printout header
                _DS_EHR_CODES = ["KIMS-/CS/EF/03", "CS/EF/03", "KIMS/CS/EF/03",
                                  "EF/03", "KIMS-CS-EF-03"]
                _sparse_is_ds = (
                    any(s in _sparse_upper for s in _DS_SPARSE_FULL) or
                    any(s in _sparse_upper for s in _DS_EHR_CODES)
                )
                if _sparse_is_ds:
                    current_section = "DEATH SUMMARY"
                    print(f"  Classified: [DEATH SUMMARY] (ds-signals-sparse)")
                    ocr_text = clean_ocr_text(ocr_text_raw)
                    ocr_text = normalize_medical_text(ocr_text)
                    return (idx, path, ocr_text, current_section, ocr_text_raw)

                # ECG pixel check runs BEFORE DS continuation.
                # An ECG strip following a DS page has garbled OCR with no
                # non-DS signals, so DS continuation would fire and wrongly
                # classify it as DEATH SUMMARY. Pixel check takes priority:
                # hfh>8% AND hfv>8% = ECG waveform grid, not clinical text.
                try:
                    with open(path, 'rb') as _sf:
                        _img_bytes = _sf.read()
                    if _is_ecg_by_pixel(_img_bytes, ocr_text_raw):
                        current_section = "ECG REPORT"
                        print(f"  Classified: [ECG REPORT] (pixel-grid-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                except Exception:
                    pass

                # WTR pixel check ALSO runs BEFORE DS continuation, for the same
                # reason as ECG above: Ward Transfer Record pages very commonly
                # follow Death Summary pages in the page sequence, and a
                # sticker-covered WTR heading produces sparse garbled OCR with
                # no _NON_DS_STRONG match -- which would otherwise let DS
                # continuation wrongly swallow it before this pixel check is
                # ever reached.
                try:
                    with open(path, 'rb') as _wtr_sf:
                        _wtr_img_bytes = _wtr_sf.read()
                    if _is_wtr_by_pixel(_wtr_img_bytes):
                        current_section = "WARD TRANSFER RECORD"
                        print(f"  Classified: [WARD TRANSFER RECORD] (pixel-detection-before-ds-continuation)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                except Exception:
                    pass

                # DS continuation from previous page:
                # If the previous page was DEATH SUMMARY and this page has no
                # strong non-DS signal (ECG/WTR/NPN/Lab etc.), inherit DS.
                # This handles DS continuation pages where OCR is too garbled to
                # detect any heading but the page is clearly more DS clinical text.
                _prev_for_ds = _last_classified[0]
                if _prev_for_ds == "DEATH SUMMARY":
                    _NON_DS_STRONG = [
                        "BLOOD TRANSFUSION", "GRBS", "IV FLUID", "INFUSION CHART",
                        "INVESTIGATION RESULT CHART", "INVESTIGATION RESULT",
                        "WARD TRANSFER", "CONSULTANT VISITS",
                        "SURGICAL SAFETY CHECKLIST", "SIGN IN", "TIME OUT",
                        "NURSING CARE PLAN", "PROGRESS NOTES", "VENTILATOR BUNDLE",
                        "ECG REPORT", "12 LEAD", "STANDARD PLACEMENT",
                        "PRE OPERATIVE CHECKLIST", "INTRAOPERATIVE NURSING",
                    ]
                    _has_non_ds = any(s in _sparse_upper for s in _NON_DS_STRONG)
                    if not _has_non_ds:
                        current_section = "DEATH SUMMARY"
                        print(f"  Classified: [DEATH SUMMARY] (ds-continuation-sparse)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)

                try:
                    with open(path, 'rb') as _sf:
                        _img_bytes = _sf.read()
                    if _is_nia_by_pixel(_img_bytes):
                        current_section = "NURSING INITIAL ASSESSMENT"
                        print(f"  Classified: [NURSING INITIAL ASSESSMENT] (pixel-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    if _is_ssc_by_pixel(_img_bytes):
                        current_section = "SURGICAL SAFETY CHECKLIST"
                        print(f"  Classified: [SURGICAL SAFETY CHECKLIST] (pixel-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    if _is_investigation_record_by_pixel(_img_bytes):
                        current_section = "INVESTIGATION RECORD"
                        print(f"  Classified: [INVESTIGATION RECORD] (ir-pixel-sparse)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    with open(path, 'rb') as _sf:
                        _img_bytes = _sf.read()
                    if _is_ecg_by_pixel(_img_bytes, ocr_text_raw):
                        current_section = "ECG REPORT"
                        print(f"  Classified: [ECG REPORT] (pixel-grid-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    if _is_nia_by_pixel(_img_bytes):
                        current_section = "NURSING INITIAL ASSESSMENT"
                        print(f"  Classified: [NURSING INITIAL ASSESSMENT] (pixel-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    if _is_ssc_by_pixel(_img_bytes):
                        current_section = "SURGICAL SAFETY CHECKLIST"
                        print(f"  Classified: [SURGICAL SAFETY CHECKLIST] (pixel-detection)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    if _is_wtr_by_pixel(_img_bytes):
                        current_section = "WARD TRANSFER RECORD"
                        print(f"  Classified: [WARD TRANSFER RECORD] (pixel-detection-sparse)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                    _sp_vis = classify_document_visually(_img_bytes, current_section)
                    _sp_type = _sp_vis.get('document_type', 'OTHER')
                    # Visual classifier must never independently assign
                    # INVESTIGATION RECORD -- only _is_investigation_record_ocr()
                    # (text-based) is trusted for this type, since it shares a
                    # visual layout with several other green-grid KIMS forms.
                    if _sp_type == "INVESTIGATION RECORD":
                        _sp_type = "OTHER"
                    if _sp_type not in ('OTHER', 'GENERAL', ''):
                        current_section = _sp_type
                        print(f"  Classified: [{current_section}] "
                              f"(visual-sparse, conf={_sp_vis.get('confidence','?')})")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                except Exception as _sve:
                    print(f"  [{file_name}] Sparse detection error: {_sve}")

                # ECG pixel check OUTSIDE the sparse try/except -- guaranteed to run
                # even if an exception was swallowed above.
                # Image_111: hfh=10.9, hfv=11.0, OCR has 1 real word -> ECG.
                try:
                    with open(path, 'rb') as _ecg_sf:
                        _ecg_b = _ecg_sf.read()
                    if _is_ecg_by_pixel(_ecg_b, ocr_text_raw):
                        current_section = "ECG REPORT"
                        print(f"  Classified: [ECG REPORT] (ecg-pixel-sparse-fallback)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                except Exception:
                    pass

            upper_raw = ocr_text_raw.upper()

            # ── LAB REPORT early exit (ALL paths) ─────────────────────────────
            # Pathology / Biochemistry / Haematology / Microbiology reports must
            # be caught here — BEFORE any IRC veto, IRC continuation, or other
            # classification path runs.
            # GUARD: "INVESTIGATIONS DONE DURING COURSE OF STAY" and
            # "ARTERIAL BLOOD GASES" appear on DEATH SUMMARY pages as a section
            # within the DS — they must NOT trigger LAB REPORT classification when
            # a DS heading is also present on the same page.
            _LAB_EARLY_SIGNALS = [
                # Department headings
                "DEPARTMENT OF PATHOLOGY", "DEPT OF PATHOLOGY",
                "DEPARTMENT OF BIOCHEMISTRY", "DEPT OF BIOCHEMISTRY",
                "DEPARTMENT OF HAEMATOLOGY", "DEPT OF HAEMATOLOGY",
                "DEPARTMENT OF MICROBIOLOGY", "DEPT OF MICROBIOLOGY",
                # Section headings unique to printed lab reports
                "COMPLETE BLOOD COUNT", "DIFFERENTIAL COUNT",
                "DIFFERENTIAL LEUCOCYTE", "RENAL FUNCTION TEST",
                "LIVER FUNCTION TEST", "THYROID FUNCTION TEST",
                "LIPID PROFILE", "URINE ROUTINE", "URINE CULTURE",
                "BLOOD CULTURE", "CBC REPORT", "BIOCHEMISTRY REPORT",
                "PATHOLOGY REPORT", "HAEMATOLOGY REPORT",
                # Column headers from printed lab report format
                "BIOLOGICAL REFERENCE", "REFERENCE RANGE",
                # Field labels unique to lab report header
                "BILL DATE", "REPORT DATE", "REFERRED BY",
                # Section headings — ABG only when NOT on a DS page
                "ARTERIAL BLOOD GASES",
            ]
            # DS exclusion: if the page has DS headings, the investigations
            # section on it belongs to the DS — do NOT classify as LAB REPORT
            _DS_ON_PAGE = any(s in upper_raw for s in [
                "DEATH SUMMARY", "CAUSE OF DEATH", "COURSE IN THE HOSPITAL",
                "DECLARED DEAD", "PATIENT DETAILS", "INVESTIGATIONS DONE DURING",
                "IP INVESTIGATIONS",
            ])
            if any(s in upper_raw for s in _LAB_EARLY_SIGNALS) and not _DS_ON_PAGE:
                current_section = "LAB REPORT"
                print(f"  Classified: [LAB REPORT] (lab-signals-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)

            # ── IABP CHART early exit (ALL paths) ─────────────────────────────
            _IABP_SIGNALS = [
                "INTRA AORTIC BALLOON PUMP MONITORING",
                "INTRA AORTIC BALLOON PUMP",
                "BALLOON PUMP MONITORING",
                "IABP CHART", "IABP",
                "AUGMENTED BLOOD PRESSURE",
                "ACT READINGS",
                "BALLOON MISPLACEMENT",
                "GAS OR CLOT EMBOLUS",
                "LIMB ISCHAEMIA",
                "BEWARE COMPLICATIONS OF IABP",
            ]
            if any(s in upper_raw for s in _IABP_SIGNALS):
                current_section = "IABP CHART"
                print(f"  Classified: [IABP CHART] (iabp-signals-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)

            # ── IABP CHART early exit (ALL paths) ─────────────────────────────
            _IABP_SIGNALS = [
                "INTRA AORTIC BALLOON PUMP MONITORING",
                "INTRA AORTIC BALLOON PUMP",
                "AORTIC BALLOON PUMP",
                "BALLOON PUMP MONITORING",
                "AUGMENTED BLOOD PRESSURE",
                "ACT READINGS",
                "BEWARE COMPLICATIONS OF IABP",
                "GAS OR CLOT EMBOLUS",
                "LIMB ISCHAEMIA",
                "BALLOON MISPLACEMENT",
            ]
            if any(s in upper_raw for s in _IABP_SIGNALS):
                current_section = "IABP CHART"
                print(f"  Classified: [IABP CHART] (iabp-signals-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)

            # ── RT FEED CHART early exit (ALL paths) ──────────────────────────
            # RT Feed / NG Feed chart has unique signals that must be caught
            # before IRC/BTR/LAB veto blocks run.
            _RT_SIGNALS = [
                "TYPE OF FEED", "KIMS/CND/F/12", "CND/F/12", "KIMS/CND/F",
                "FEED VOLUME/DURATION", "FEED VOLUME", "TOTAL FLUID INTAKE",
                "TOTAL CALORIES", "FEEDING GUIDELINES", "NG FEEDS", "RT FEEDS",
                "DIETKARE", "DIET KARE", "NBM BREAKS", "BED ELEVATION",
            ]
            if any(s in upper_raw for s in _RT_SIGNALS):
                current_section = "RT FEED CHART"
                print(f"  Classified: [RT FEED CHART] (rt-signals-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)

            # This check runs BEFORE every other classification path including
            # the LAB REPORT veto, IRC continuation, DS check, and tc-signals.
            # AR page 3 has printed labels that overlap with IRC/BTR/LAB signals,
            # causing it to be wrongly classified by those downstream paths.
            # The signals below appear ONLY on Anaesthesia Record page 3 and are
            # readable by PaddleOCR at high confidence.
            _AR_PAGE3_COMBO = [
                # Any of these alone is sufficient -- each is unique to AR page 3
                "SIGNATURE OF ANAESTHESIOLOGIST",
                "INTRA OP COMPLICATIONS",
                "POST OPERATIVE INSTRUCTIONS",
                "POST ANAESTHESIA",
                "ANAESTHESIA RECORD",
                "ANAESTHETIC TECHNIQUE",
                "CORMACK LEHANE",
                "REGIONAL ANALGESIA",
            ]
            # Two-signal combo for shorter signals (each is somewhat specific,
            # but two together are unambiguous for AR page 3)
            _AR_PAGE3_PAIR = [
                "URINE OUTPUT", "BLOOD LOSS", "VITALS STABLE",
                "RECOVERY ROOM", "TRANSFERRED TO",
                "SICU/MICU/CTICU", "PREOXYGENATION",
            ]
            _ar_early_single = any(s in upper_raw for s in _AR_PAGE3_COMBO)
            _ar_early_pairs  = sum(1 for s in _AR_PAGE3_PAIR if s in upper_raw)
            if _ar_early_single or _ar_early_pairs >= 2:
                current_section = "ANAESTHESIA RECORD"
                print(f"  Classified: [ANAESTHESIA RECORD] (ar-absolute-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)



            DS_EXCLUSIVE_SIGNALS = [
                "DEATH SUMMARY", "CAUSE OF DEATH", "DATE OF DEATH",
                "TIME OF DEATH", "DEATH DECLARED", "WAS DECLARED DEAD",
                "DECLARED DEAD", "IMMEDIATE CAUSE OF DEATH",
                "ANTECEDENT CAUSE OF DEATH", "UNDERLYING CAUSE OF DEATH",
                "COURSE IN THE HOSPITAL", "PATIENT-DISCHARGE-SUMMARY",
                "DISCHARGE-SUMMARY",
                "DEPARTMENT OF PAEDIATRIC CARDIOTHORACIC SURGERY",
                "DEPARTMENT OF CARDIOTHORACIC SURGERY",
                "DEPARTMENT OF INTERNAL MEDICINE",
                "DEPARTMENT OF INTERNAL MEDICINE/GENERAL MEDICINE",
                "DEPARTMENT OF GENERAL MEDICINE",
                "DEPARTMENT OF NEUROSURGERY", "DEPARTMENT OF NEUROLOGY",
                "DEPARTMENT OF PAEDIATRICS", "DEPARTMENT OF PAEDIATRIC NEUROLOGY",
                "DEPARTMENT OF ONCOLOGY", "DEPARTMENT OF MEDICAL ONCOLOGY",
                "DEPARTMENT OF SURGICAL ONCOLOGY", "DEPARTMENT OF NEPHROLOGY",
                "DEPARTMENT OF CARDIOLOGY", "DEPARTMENT OF PULMONOLOGY",
                "DEPARTMENT OF GASTROENTEROLOGY", "DEPARTMENT OF ORTHOPAEDICS",
                "DEPARTMENT OF UROLOGY", "DEPARTMENT OF OBSTETRICS",
                "DEPARTMENT OF GYNAECOLOGY", "DEPARTMENT OF NEONATOLOGY",
                "DEPARTMENT OF HAEMATOLOGY", "DEPARTMENT OF ENDOCRINOLOGY",
                "DEPARTMENT OF RHEUMATOLOGY", "DEPARTMENT OF INFECTIOUS DISEASES",
                "DEPARTMENT OF CRITICAL CARE",
                "DEATHSUMMARY", "CAUSEOFDEATH", "CAUSEOFDEETH",
                "DATEOFDEATH", "DATEOFDEETH", "DEATHDATE", "DEATHDATETIME",
                "DEATHDECLARED", "DECLAREDDEAD", "DECLAREDDEAED",
                "COURSEINTHEHOSPITAL", "DEPARTMENTOFINTERNALMEDICINE",
                "DEPARTMENTOFGENERALMEDICINE", "DEPARTMENTOFCARDIOLOGY",
                "DEPARTMENTOFNEPHROLOGY", "DEPARTMENTOFONCOLOGY",
                "DEPARTMENTOFPAEDIATRICS", "DEPARTMENTOFNEUROSURGERY",
                "DEPARTMENTOFPAEDIATRICCARDIOTHORACICSURGERY",
                "DEPARTMENTOFCARDIOTHORACICSURGERY",
                "INTERNALMEDICINEGENERAL", "INTERNALMEDICINE/GENERALMEDICINE",
                "OFINTERNALMEDICINE", "OFGENERALMEDICINE",
                "INTERNALMEOICINE", "MEOICINEIGENERAL",
                "OFINTERNALMEOICINE", "DERARTMENTOFINTERNALMEOICINE",
                "INTERNALMEOICINEIGENERALMEDICINE",
                "REDO STERNOTOMY", "RE-EXPLORATION WAS DONE",
                "DEBANDING WAS DONE", "INTRACARDIAC REPAIR",
                "INTUBATED AND VENTILATED", "INOTROPIC SUPPORT",
                "INOTROPES SUPPORT", "MULTI ORGAN DYSFUNCTION",
                "MULTIORGAN DYSFUNCTION", "DECLARED DEAD AT",
                "DNI/DNR", "DNR/DNI", "SEPTIC SHOCK",
                "ACUTE RESPIRATORY DISTRESS SYNDROME",
                "VENTILATOR ASSOCIATED PNEUMONIA",
                # EHR form codes printed on every DS EHR page header
                "KIMS-/CS/EF/03", "CS/EF/03", "KIMS/CS/EF/03",
                # DS section headings that survive even partial OCR
                "PAST HISTORY", "ON EXAMINATION", "CAUSE OF DEATH",
                "COURSE IN THE HOSPITAL",
            ]

            is_death_summary = any(sig in upper_raw for sig in DS_EXCLUSIVE_SIGNALS)

            if not is_death_summary:
                DS_REGEX_PATTERNS = [
                    r'DEATH\s*SUMMARY', r'CAUSE\s*OF\s*DEATH',
                    r'DATE\s*OF\s*DEATH', r'DEATH\s*DATE',
                    r'TIME\s*OF\s*DEATH', r'DECLARED\s*DEAD',
                    r'DEATH\s*DECLARED', r'COURSE\s*IN\s*THE\s*HOSPITAL',
                    r'IMMEDIATE\s*CAUSE\s*OF\s*DEATH',
                    r'ANTECEDENT\s*CAUSE\s*OF\s*DEATH',
                    r'UNDERLYING\s*CAUSE\s*OF\s*DEATH',
                    r'DEPARTMENT\s*OF\s*INTERNAL\s*MEDICINE',
                    r'DEPARTMENT\s*OF\s*GENERAL\s*MEDICINE',
                    r'DEPARTMENT\s*OF\s*CARDIOLOGY',
                    r'DEPARTMENT\s*OF\s*NEPHROLOGY',
                    r'DEPARTMENT\s*OF\s*ONCOLOGY',
                    r'DEPARTMENT\s*OF\s*PAEDIATRICS',
                    r'DEPARTMENT\s*OF\s*NEUROSURGERY',
                    r'DEPARTMENT\s*OF\s*CARDIOTHORACIC',
                    r'DEPARTMENT\s*OF\s*PULMONOLOGY',
                    r'DEPARTMENT\s*OF\s*GASTROENTEROLOGY',
                    r'DEPARTMENT\s*OF\s*CRITICAL\s*CARE',
                    r'INTERNAL\s*MEDICINE\s*/?\s*GENERAL\s*MEDICINE',
                    r'INTERNAL\s*ME[OD]ICINE',
                    r'PATIENT\s*-?\s*DISCHARGE\s*-?\s*SUMMARY',
                ]
                for pattern in DS_REGEX_PATTERNS:
                    if re.search(pattern, upper_raw):
                        is_death_summary = True
                        print(f"  DS detected via regex: '{pattern}'")
                        break

            if is_death_summary:
                current_section = "DEATH SUMMARY"
                print(f"  Classified: [DEATH SUMMARY]")

            elif any(s in upper_raw for s in [
                    # ── INTENSIVE CARE CHART ──────────────────────────────────
                    # Placed AFTER DS check so DS pages with clinical terms like
                    # HEMODYNAMIC/APACHE/FLUIDS IN in their course narrative
                    # are not grabbed here. Also guarded against NIA.
                    "INTENSIVE CARE CHART", "HEMODYNAMIC",
                    "HOURLY FLUID BALANCE", "FLUIDS IN",
                    "GLASGOW COMA SCORE", "SEDATION SCORE",
                    "APACHE",
                    ]) and not any(g in upper_raw for g in [
                    # DS exclusion: if any DS signal → not ICC
                    "DEATH SUMMARY", "CAUSE OF DEATH", "COURSE IN THE HOSPITAL",
                    "DECLARED DEAD", "PATIENT DETAILS",
                    # NIA exclusion: NIA has sections with same clinical terms
                    "NURSING INITIAL ASSESSMENT", "HANDING OF VALUABLES",
                    "ORIENTATION TO PATIENT", "SLEEPING PATTERN",
                    "RECEIVING THE PATIENT", "KIMS/CS/EE/10",
                    ]):
                current_section = "INTENSIVE CARE CHART"
                print(f"  Classified: [INTENSIVE CARE CHART] (icc-signals-early)")
                ocr_text = clean_ocr_text(ocr_text_raw)
                ocr_text = normalize_medical_text(ocr_text)
                return (idx, path, ocr_text, current_section, ocr_text_raw)

            elif any(s in upper_raw for s in [
                    # Anaesthesia Record signals checked BEFORE tc-signals-early.
                    # The AR form can produce OCR that accidentally matches TC/BTR
                    # signals (garbled row labels, sticker-covered heading) so
                    # AR must be explicitly checked first.
                    # Page 1 signals:
                    "ANAESTHESIA RECORD", "ANESTHESIA RECORD",
                    "ANAESTHETIC TECHNIQUE", "CORMACK LEHANE",
                    "PRE ANAESTESIA STATE", "PRE INDUCTION ASSESSMENT",
                    "PREOXYGENATION", "ANAESTHESTISTS",
                    # Page 2 signals:
                    "REGIONAL ANALGESIA", "ETCO2",
                    # Page 3 signals (extensive -- BTR signals overlap with AR page 3
                    # printed checkboxes, so AR needs many page-3-specific signals):
                    "INTRA OP COMPLICATIONS", "POST OPERATIVE INSTRUCTIONS",
                    "SIGNATURE OF ANAESTHESIOLOGIST", "POST ANAESTHESIA",
                    "URINE OUTPUT", "BLOOD LOSS",
                    "RECOVERY ROOM", "SICU/MICU/CTICU",
                    "VITALS STABLE",
                    ]):
                current_section = "ANAESTHESIA RECORD"
                print(f"  Classified: [ANAESTHESIA RECORD] (ar-signals-early)")

            elif any(s in upper_raw for s in [
                    "TREATMENT CHART", "REATMENT CHART", "KIMS/C.S/F-24",
                    "NAME OF DRUG",
                    "WARD / BEDSIDE / NURSING PROCEDURES",
                    "WARD/BEDSIDE/NURSING PROCEDURES",
                    "BEDSIDE / NURSING PROCEDURES",
                    "BEDSIDE/NURSING PROCEDURES"]):
                # TREATMENT CHART check runs before GRBS check.
                # The back page of TC (KIMS/C.S/F-24) contains GRBS entries in the
                # WARD/BEDSIDE/NURSING PROCEDURES section, which causes _is_grbs_chart_ocr
                # to fire incorrectly. TC-specific signals take priority.
                current_section = "TREATMENT CHART"
                print(f"  Classified: [TREATMENT CHART] (tc-signals-early)")

            elif _is_grbs_chart_ocr(ocr_text_raw):
                current_section = "GRBS CHART"
                print(f"  Classified: [GRBS CHART] (grbs-signals)")

            elif _is_ecg_image_ocr(ocr_text_raw):
                current_section = "ECG REPORT"
                print(f"  Classified: [ECG REPORT] (ecg-signals)")

            elif _is_doctor_notes_ocr(ocr_text_raw):
                current_section = "DOCTOR NOTES"
                print(f"  Classified: [DOCTOR NOTES] (dn-signals)")

            elif _is_nursing_initial_assessment_ocr(ocr_text_raw):
                current_section = "NURSING INITIAL ASSESSMENT"
                print(f"  Classified: [NURSING INITIAL ASSESSMENT] (nia-signals)")

            elif _is_nursing_care_plan_ocr(ocr_text_raw):
                current_section = "NURSING CARE PLAN"
                print(f"  Classified: [NURSING CARE PLAN] (ncp-signals)")

            elif _is_nurse_progress_notes_ocr(ocr_text_raw):
                current_section = "NURSE PROGRESS NOTES"
                print(f"  Classified: [NURSE PROGRESS NOTES] (npn-signals)")

            # ── NEW: Ward Transfer Record early-exit detector ─────────────────
            # Fires BEFORE IRC continuation so sticker-covered WTR pages are
            # never mis-inherited as INTRAOPERATIVE NURSING RECORD or any other
            # prior type. Must come AFTER NPN (NPN check is faster/cheaper) and
            # BEFORE the IRC continuation block.
            elif _is_ward_transfer_ocr(ocr_text_raw):
                current_section = "WARD TRANSFER RECORD"
                print(f"  Classified: [WARD TRANSFER RECORD] (wtr-signals)")

            elif _is_investigation_record_ocr(ocr_text_raw):
                current_section = "INVESTIGATION RECORD"
                print(f"  Classified: [INVESTIGATION RECORD] (ir-signals)")

            elif current_section in ("INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT"):
                # IRC/OIR continuation: previous page was IRC, this page has no heading.
                # BUT: only inherit IRC if classify_document also returns IRC/GENERAL.
                # If classify_document returns a different type (e.g. BLOOD TRANSFUSION
                # RECORD, WARD TRANSFER RECORD), that hard signal takes priority.
                # This prevents BTR/WTR pages that follow IRC pages from being absorbed.
                #
                # FIRST: check for AR signals directly before calling classify_document.
                # classify_document uses previous_section as tiebreaker, so when OCR has
                # no dominant signal, passing prev=IRC makes it return IRC even for
                # Anaesthesia Record page 3. Catch AR explicitly here.
                _AR_EARLY_SIGNALS = [
                    "ANAESTHESIA RECORD", "ANAESTHETIC TECHNIQUE", "CORMACK LEHANE",
                    "PRE ANAESTESIA STATE", "PRE INDUCTION ASSESSMENT", "PREOXYGENATION",
                    "REGIONAL ANALGESIA", "ETCO2",
                    "INTRA OP COMPLICATIONS", "POST OPERATIVE INSTRUCTIONS",
                    "SIGNATURE OF ANAESTHESIOLOGIST", "POST ANAESTHESIA",
                    "URINE OUTPUT", "BLOOD LOSS", "VITALS STABLE",
                    "RECOVERY ROOM", "SICU/MICU/CTICU",
                ]
                if any(s in upper_raw for s in _AR_EARLY_SIGNALS):
                    current_section = "ANAESTHESIA RECORD"
                    print(f"  Classified: [ANAESTHESIA RECORD] (ar-signals-in-irc-continuation)")
                else:
                    _irc_check_raw = classify_document(ocr_text_raw, current_section)
                    _NON_IRC_OVERRIDE = {
                        "BLOOD TRANSFUSION RECORD", "WARD TRANSFER RECORD",
                        "ECG REPORT", "SURGICAL SAFETY CHECKLIST",
                        "PREANESTHETIC EVALUATION", "CARDIO PULMONARY REHABILITATION",
                        "FAMILY COUNSELLING", "PRE OPERATIVE CHECKLIST",
                        "INTRAOPERATIVE NURSING RECORD", "NURSING INITIAL ASSESSMENT",
                        "VENTILATOR BUNDLE", "DRUG PRESCRIPTION RECORD",
                        "REGULAR PRESCRIPTION", "PRESCRIPTION", "DEATH SUMMARY",
                        "GRBS CHART", "IV INFUSION CHART", "ANAESTHESIA RECORD",
                        "RT FEED CHART", "INTENSIVE CARE CHART", "IABP CHART",
                        # LAB REPORT must override IRC: pathology/biochemistry/haematology
                        # pages following an IRC page must not be absorbed as IRC continuation.
                        "LAB REPORT",
                    }
                    if _irc_check_raw in _NON_IRC_OVERRIDE:
                        current_section = _irc_check_raw
                        print(f"  Classified: [{current_section}] (irc-override: hard signal wins)")
                    else:
                        # No strong override -- keep IRC continuation
                        print(f"  Classified: [{current_section}] (irc-continuation)")

            else:
                # IR check BEFORE classify_document() -- "LABORATORY SERVICES",
                # "RADIOLOGY SERVICES", "2D ECHO" etc. are strong signals that
                # classify_document() cannot recognise, so it returns LAB REPORT
                # or GENERAL. Intercepting here prevents the wrong type from ever
                # being set, and avoids the Ollama visual-classifier timeout.
                if _is_investigation_record_ocr(ocr_text_raw):
                    current_section = "INVESTIGATION RECORD"
                    print(f"  Classified: [INVESTIGATION RECORD] (ir-signals-early)")
                    ocr_text = clean_ocr_text(ocr_text_raw)
                    ocr_text = normalize_medical_text(ocr_text)
                    return (idx, path, ocr_text, current_section, ocr_text_raw)

                # TC continuation: if the previous page was a TREATMENT CHART and
                # the current page's OCR is completely garbled (sticker covers heading),
                # inherit TC rather than letting ir-pixel fire incorrectly.
                # Condition: _last_classified is TC AND no strong non-TC signal present.
                # EXCEPTION: first run the ECG pixel check -- an ECG strip following a TC
                # page would wrongly inherit TC because it has garbled OCR and no TC signals.
                # ECG machine printouts always have a distinct waveform grid (hfh>8, hfv>8)
                # that no TC/DR/NPN page produces.
                if _last_classified[0] == "TREATMENT CHART":
                    # ECG pixel check FIRST -- must run before tc-continuation return
                    try:
                        with open(path, 'rb') as _ec_f:
                            _ec_b = _ec_f.read()
                        if _is_ecg_by_pixel(_ec_b, ocr_text_raw):
                            current_section = "ECG REPORT"
                            print(f"  Classified: [ECG REPORT] (ecg-pixel, overrides tc-continuation)")
                            ocr_text = clean_ocr_text(ocr_text_raw)
                            ocr_text = normalize_medical_text(ocr_text)
                            return (idx, path, ocr_text, current_section, ocr_text_raw)
                    except Exception:
                        pass
                    _upper_tc_raw = ocr_text_raw.upper()
                    _NON_TC_STRONG = [
                        # Death / transfer
                        "DEATH SUMMARY", "DECLARED DEAD", "CAUSE OF DEATH",
                        "WARD TRANSFER", "CONSULTANT VISITS",
                        "SURGICAL SAFETY CHECKLIST", "BLOOD TRANSFUSION",
                        # ECG
                        "ECG REPORT", "12 LEAD", "STANDARD PLACEMENT",
                        # Investigation / lab
                        "INVESTIGATION RESULT CHART", "GRBS VALUE",
                        "LABORATORY SERVICES", "RADIOLOGY SERVICES",
                        # Doctor Notes -- printed heading on KIMS form
                        "DOCTOR'S NOTES", "DOCTOR NOTES", "DOCTORS NOTES",
                        # Drug Prescription Record (KIMS/C.S/F-16A)
                        "DRUG PRESCRIPTION RECORD", "KIMS/C.S/F-16A",
                        "STAT ORDERS", "VERBAL / TELEPHONE DRUG",
                        "DRUG ALLERGIES",
                        # Regular Prescriptions
                        "REGULAR PRESCRIPTIONS", "ADDITIONAL INSTRUCTIONS",
                        # Narcotic / Control Drug Prescription
                        "NARCOTIC", "CONTROL DRUG", "PRESCRIPTION FORM",
                        "PRESCRIPTION NO", "NARCOTIC/OPIOID",
                        # IV Infusion Chart
                        "INFUSION CHART", "INTRAVENOUS FLUIDS",
                        "IV FLUID", "IV MEDICATION", "ML/HR", "DROPS PER MIN",
                        # Anaesthesia Record (all 3 pages)
                        "ANAESTHESIA RECORD", "ANESTHESIA RECORD",
                        "PRE-PROCEDURE", "ANAESTHETIC TECHNIQUE",
                        "CORMACK LEHANE", "PREOXYGENATION",
                        "PRE ANAESTESIA STATE", "PRE INDUCTION ASSESSMENT",
                        "ANAESTHESTISTS", "ANAESTHETIST",
                        "REGIONAL ANALGESIA", "ETCO2",
                        "INTRA OP COMPLICATIONS", "POST OPERATIVE INSTRUCTIONS",
                        "SIGNATURE OF ANAESTHESIOLOGIST",
                        "POST ANAESTHESIA", "TRANSFERRED TO",
                        "SURGERY PROPOSED", "BLOOD GROUP",
                    ]
                    if not any(s in _upper_tc_raw for s in _NON_TC_STRONG):
                        current_section = "TREATMENT CHART"
                        print(f"  Classified: [TREATMENT CHART] (tc-continuation)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)

                # Pixel check also runs before classify_document for cases where
                # OCR text is too garbled to contain any recognisable signal
                # (Image_147 actual OCR: "UAt m's mucrd po-wurnowy? Enfoomoed")
                # GUARD: if any Treatment Chart signal is present in the raw OCR,
                # skip the IR pixel check. TC and IR share a green column layout,
                # so ir-pixel fires on TC pages when the KIMS/C.S/F-24 form code
                # is covered by a patient sticker. Even a partial TC OCR read
                # (e.g. "Order", "Admin Time", "Nurse Sign") is sufficient.
                _tc_ocr_upper = ocr_text_raw.upper()
                _TC_OCR_SIGNALS = [
                    "TREATMENT CHART", "REATMENT CHART", "KIMS/C.S/F-24",
                    "CS/F-24", "NAME OF DRUG",
                    "WARD / BEDSIDE / NURSING PROCEDURES",
                    "WARD/BEDSIDE/NURSING PROCEDURES",
                    "BEDSIDE / NURSING PROCEDURES",
                    "BEDSIDE/NURSING PROCEDURES",
                ]
                _tc_in_raw = any(s in _tc_ocr_upper for s in _TC_OCR_SIGNALS)
                try:
                    with open(path, 'rb') as _pf:
                        _pb = _pf.read()
                    if not _tc_in_raw and _is_investigation_record_by_pixel(_pb):
                        current_section = "INVESTIGATION RECORD"
                        print(f"  Classified: [INVESTIGATION RECORD] (ir-pixel-early)")
                        ocr_text = clean_ocr_text(ocr_text_raw)
                        ocr_text = normalize_medical_text(ocr_text)
                        return (idx, path, ocr_text, current_section, ocr_text_raw)
                except Exception:
                    pass

                ocr_classified_raw = classify_document(ocr_text_raw, current_section)

                # ── ECG pixel check ───────────────────────────────────────────
                # Runs BEFORE the visual classifier and OUTSIDE its try/except.
                # An ECG strip with garbled OCR (landscape scan, PaddleOCR fails)
                # has: pixel grid match (hfh>8, hfv>8) + no DS signals + sparse OCR.
                # Must fire here so a visual classifier TIMEOUT cannot block it.
                if ocr_classified_raw == "GENERAL":
                    try:
                        with open(path, 'rb') as _ecg_pre_f:
                            _ecg_pre_b = _ecg_pre_f.read()
                        import io as _ecg_io, numpy as _ecg_np
                        from PIL import Image as _ecg_PIL
                        _ecg_img_raw = _ecg_PIL.open(_ecg_io.BytesIO(_ecg_pre_b)).convert('L')
                        _ecg_w0, _ecg_h0 = _ecg_img_raw.size
                        _ecg_nh0 = max(400, int(_ecg_h0*400/_ecg_w0)) if _ecg_w0 > 0 else 400
                        _ecg_img = _ecg_img_raw.resize((400, _ecg_nh0))
                        _ecg_arr = _ecg_np.array(_ecg_img, dtype=int)
                        _ecg_dh  = _ecg_np.abs(_ecg_np.diff(_ecg_arr, axis=1))
                        _ecg_dv  = _ecg_np.abs(_ecg_np.diff(_ecg_arr, axis=0))
                        _ecg_hfh = (_ecg_dh > 30).sum() / _ecg_dh.size * 100
                        _ecg_hfv = (_ecg_dv > 30).sum() / _ecg_dv.size * 100
                        _ecg_col_dark = (_ecg_arr < 180).mean(axis=0)
                        _ecg_v_loose  = int((_ecg_col_dark > 0.08).sum())
                        if _ecg_hfh > 8.0 and _ecg_hfv > 8.0 and _ecg_v_loose <= 180:
                            _ecg_upper = ocr_text_raw.upper() if ocr_text_raw else ""
                            _DS_EXCL = ["CAUSE OF DEATH","COURSE IN THE HOSPITAL",
                                        "PAST HISTORY","ON EXAMINATION",
                                        "DECLARED DEAD","DEATH SUMMARY"]
                            _ecg_has_ds = any(s in _ecg_upper for s in _DS_EXCL)
                            if not _ecg_has_ds:
                                _ecg_rw = [w for w in (ocr_text_raw or "").split()
                                           if len(w) >= 3 and re.search(r'[a-zA-Z]', w)]
                                if len(_ecg_rw) < 5:
                                    ocr_classified_raw = "ECG REPORT"
                                    print(f"  Classified: [ECG REPORT] (ecg-pixel-sparse)")
                    except Exception as _ecg_ex:
                        print(f"  [{file_name}] ECG pixel check error: {_ecg_ex}")
                    try:
                        with open(path, 'rb') as _vf:
                            _vbytes = _vf.read()
                        if _is_ecg_by_pixel(_vbytes, ocr_text_raw):
                            ocr_classified_raw = "ECG REPORT"
                            print(f"  Classified: [ECG REPORT] (pixel-grid-detection)")
                        elif _is_nia_by_pixel(_vbytes):
                            ocr_classified_raw = "NURSING INITIAL ASSESSMENT"
                            print(f"  Classified: [NURSING INITIAL ASSESSMENT] (pixel-detection)")
                        elif _is_ssc_by_pixel(_vbytes):
                            ocr_classified_raw = "SURGICAL SAFETY CHECKLIST"
                            print(f"  Classified: [SURGICAL SAFETY CHECKLIST] (pixel-detection)")
                        elif _is_ward_transfer_ocr(ocr_text_raw) or _is_wtr_by_pixel(_vbytes):
                            # Catches WTR pages where:
                            # (a) OCR returned GENERAL but sparse tokens contain 7TH OT/PCTILU
                            # (b) OCR is garbled/sticker-covered -- pixel layout matches WTR
                            # Guard: Regular Prescriptions back page has a similar 2-table
                            # layout (drug table top + nursing/fluid section bottom) that can
                            # match the WTR pixel signature. If OCR contains ANY Regular Rx
                            # signal, reject WTR classification.
                            _veto_wtr = any(s in (ocr_text_raw or "").upper() for s in [
                                "REGULAR PRESCRIPTIONS", "ADDITIONAL INSTRUCTIONS",
                                "START DATE", "FREQUENCY", "DURATION",
                                "DRUG PRESCRIPTION RECORD", "STAT ORDERS",
                            ])
                            if not _veto_wtr:
                                ocr_classified_raw = "WARD TRANSFER RECORD"
                                print(f"  Classified: [WARD TRANSFER RECORD] (wtr-pixel/ocr-general)")
                        elif _is_investigation_record_ocr(ocr_text_raw) or _is_investigation_record_by_pixel(_vbytes):
                            # IR check: covers both cases:
                            # (a) OCR text contains LABORATORY SERVICES / RADIOLOGY SERVICES
                            # (b) OCR is too garbled but pixel layout (green bands + grid)
                            #     matches the KIMS/C.S/F-8 form -- e.g. Image_147 where
                            #     PaddleOCR only reads "UAt m's mucrd po-wurnowy? Enfoomoed"
                            # Fires before visual classifier to avoid Ollama timeout.
                            ocr_classified_raw = "INVESTIGATION RECORD"
                            print(f"  Classified: [INVESTIGATION RECORD] (ir-pixel/ocr-general)")
                        elif _is_blood_transfusion_record_by_pixel(_vbytes, ocr_text_raw):
                            # BTR pixel fallback: catches Blood Transfusion Record pages
                            # where PaddleOCR fails to read "Blood Transfusion Record" /
                            # "Blood Product" / "Bag Number" at high confidence.
                            # AR exclusion guard is inside _is_blood_transfusion_record_by_pixel.
                            ocr_classified_raw = "BLOOD TRANSFUSION RECORD"
                            print(f"  Classified: [BLOOD TRANSFUSION RECORD] (btr-pixel/ocr-general)")
                        else:
                            # Final sanity check before last-resort ECG pixel:
                            # try classify_document on the CLEANED OCR. The raw
                            # OCR may have failed (returned GENERAL) due to garbage
                            # tokens, but after cleaning the document type may become
                            # clear. Example: Image_106 (Regular Prescriptions) raw
                            # OCR has garbled tokens but cleaned OCR correctly scores
                            # as REGULAR PRESCRIPTION, preventing false ECG detection.
                            _clean_pre = clean_ocr_text(ocr_text_raw)
                            _clean_pre = normalize_medical_text(_clean_pre)
                            _pre_classified = classify_document(_clean_pre, current_section)
                            if _pre_classified not in ("GENERAL", ""):
                                ocr_classified_raw = _pre_classified
                                print(f"  Classified: [{_pre_classified}] (ocr-clean-pre-ecg)")
                            else:
                                # ECG pixel check BEFORE visual classifier.
                                # This is the LAST-RESORT check before the slow,
                                # timeout-prone visual classifier call. By this point
                                # every other text-based detector (DS, GRBS, NIA, NCP,
                                # NPN, WTR, IR, TC) has already failed to match, so a
                                # strong pixel grid match with no DS text signal present
                                # is treated as ECG directly.
                                _ecg_pixel_fired = False
                                try:
                                    import io as _ecg2_io, numpy as _ecg2_np
                                    from PIL import Image as _ecg2_PIL
                                    _ecg2_img_raw = _ecg2_PIL.open(_ecg2_io.BytesIO(_vbytes)).convert('L')
                                    # Aspect-preserving resize: portrait ECG images get
                                    # hfv squashed to below 8.0 at 400x400 (e.g. Image_051
                                    # native hfv=18.7 drops to 4.1 at square resize).
                                    _ecg2_w, _ecg2_h = _ecg2_img_raw.size
                                    _ecg2_nh = max(400, int(_ecg2_h * 400 / _ecg2_w)) if _ecg2_w > 0 else 400
                                    _ecg2_img = _ecg2_img_raw.resize((400, _ecg2_nh))
                                    _ecg2_arr = _ecg2_np.array(_ecg2_img, dtype=int)
                                    _ecg2_dh  = _ecg2_np.abs(_ecg2_np.diff(_ecg2_arr, axis=1))
                                    _ecg2_dv  = _ecg2_np.abs(_ecg2_np.diff(_ecg2_arr, axis=0))
                                    _ecg2_hfh = (_ecg2_dh > 30).sum() / _ecg2_dh.size * 100
                                    _ecg2_hfv = (_ecg2_dv > 30).sum() / _ecg2_dv.size * 100
                                    _ecg2_pixel_match = _ecg2_hfh > 8.0 and _ecg2_hfv > 8.0
                                    # Column density check: ECG waveform strips have
                                    # moderate column variation (v_loose < 180). Dense
                                    # table forms (Regular Prescriptions, Drug Rx,
                                    # IV Infusion) have many column separators giving
                                    # v_loose > 180 and must not be mistaken for ECG.
                                    _ecg2_col_dark = (_ecg2_arr < 180).mean(axis=0)
                                    _ecg2_v_loose = int((_ecg2_col_dark > 0.08).sum())
                                    if _ecg2_v_loose > 180:
                                        _ecg2_pixel_match = False
                                    _ecg2_upper = (ocr_text_raw or "").upper()
                                    # Exclude page types whose dense table grids also
                                    # produce hfh>8 and hfv>8 but are clearly NOT ECG.
                                    _ecg2_EXCL = [
                                        "CAUSE OF DEATH", "COURSE IN THE HOSPITAL",
                                        "PAST HISTORY", "ON EXAMINATION",
                                        "DECLARED DEAD", "DEATH SUMMARY",
                                        "REGULAR PRESCRIPTIONS", "ADDITIONAL INSTRUCTIONS",
                                        "DRUG PRESCRIPTION RECORD", "STAT ORDERS",
                                        "VERBAL / TELEPHONE DRUG", "DRUG ALLERGIES",
                                        "NARCOTIC", "CONTROL DRUG", "PRESCRIPTION FORM",
                                        "INFUSION CHART", "INTRAVENOUS FLUIDS",
                                        "IV FLUID", "IV MEDICATION", "ML/HR",
                                        "DOCTOR'S NOTES", "DOCTOR NOTES",
                                        # Ventilator/respiratory params -- NEVER on ECG printout
                                        "FIO2", "PEEP", "SPO2", "TIDAL VOLUME", "VENTILATOR",
                                    ]
                                    _ecg2_excluded = any(s in _ecg2_upper for s in _ecg2_EXCL)
                                    if _ecg2_pixel_match and not _ecg2_excluded:
                                        ocr_classified_raw = "ECG REPORT"
                                        print(f"  Classified: [ECG REPORT] (ecg-pixel-last-resort: "
                                              f"hfh={_ecg2_hfh:.1f} hfv={_ecg2_hfv:.1f})")
                                        _ecg_pixel_fired = True
                                except Exception:
                                    pass
                                if not _ecg_pixel_fired:
                                    print(f"  OCR->GENERAL -- trying visual classifier")
                                    _vis = classify_document_visually(_vbytes, current_section)
                                    _vis_type = _vis.get('document_type', 'OTHER')
                                    # Visual classifier must never independently assign
                                    # INVESTIGATION RECORD -- it shares a green-grid layout
                                    # with IV Infusion Chart, Investigation Result Chart,
                                    # Ward Transfer Record, etc. and the LLM has no
                                    # reliable way to distinguish them visually. Only
                                    # _is_investigation_record_ocr() (text-based, already
                                    # has a WTR exclusion guard) is trusted for this type.
                                    if _vis_type == "INVESTIGATION RECORD":
                                        print(f"  Visual classifier suggested INVESTIGATION RECORD "
                                              f"-- rejected (text-only detection required)")
                                        _vis_type = "OTHER"
                                    if _vis_type not in ('OTHER', 'GENERAL', ''):
                                        ocr_classified_raw = _vis_type
                                        print(f"  Classified: [{_vis_type}] "
                                              f"(visual, conf={_vis.get('confidence','?')}): "
                                              f"{_vis.get('evidence','')[:60]}")
                    except Exception as _ve:
                        print(f"  Visual classifier error: {_ve}")

                LAB_HEADING_SIGNALS = [
                    "ARTERIAL BLOOD GASES", "COMPLETE BLOOD COUNT",
                    "BLOOD UREA", "SERUM CREATININE", "SERUM ELECTROLYTES",
                    "ELECTROLYTES", "PROTHROMBIN TIME",
                    "ACTIVATED PARTIAL THROMBOPLASTIN", "SERUM BILIRUBIN",
                    "BLOOD CULTURE", "URINE CULTURE", "X-RAY AP VIEW",
                    "IP INVESTIGATIONS", "INVESTIGATIONS DONE DURING",
                    # NOTE: "INVESTIGATIONS RECORD" intentionally removed --
                    # that is the KIMS/C.S/F-8 form title, not a lab section header.
                    # Including it here caused Image_147 (Investigation Record front
                    # page) to be incorrectly kept as LAB REPORT after the veto check.
                    "LAB REPORT", "NORMAL RANGE",
                ]
                _NCP_STRONG = ["CARE PLAN DOCUMENTED", "CARE PLAN DOCUMEN", "CARE PLAN"]
                _NCP_FIELDS = ["ASSESSMENT", "INTERVENTION", "RATIONALE", "EVALUATION"]
                _NPN_STRONG = ["PROGRESS NOTES DOCUMENTED", "NOTES DOCUMENTED BY",
                               "PROGRESS NOTE", "NURSE'S PROGRESS",
                               "NURSESPROGRESS", "PROGNOTESDOCUMENTED",
                               "PROGNDC", "PROGNDCM"]
                _NPN_FIELDS = ["HAND OVER", "VITALS MONITORED", "GRBS CHECKED",
                               "POSITION CHANGED", "DIAPER CHANGED",
                               "DOCUMENTED BY", "HANDOVER NOTES",
                               "MONITORED VITALS", "MONITOREDVITALS",
                               "POST OPERATIVE CARDIO", "POSTOPERATIVECARDIO"]
                _NIA_FIELDS = ["NURSING INITIAL ASSESSMENT", "RECEIVING THE PATIENT",
                               "HANDING OF VALUABLES", "ORIENTATION TO PATIENT",
                               "NURSING INITIAL ASSESSMENT DONE BY",
                               "SLEEPING PATTERN", "PAIN ASSESSMENT"]
                _is_ncp = (any(s in upper_raw for s in _NCP_STRONG) or
                           sum(1 for f in _NCP_FIELDS if f in upper_raw) >= 3)
                _is_npn = (any(s in upper_raw for s in _NPN_STRONG) or
                           sum(1 for f in _NPN_FIELDS if f in upper_raw) >= 1)
                _is_nia = sum(1 for f in _NIA_FIELDS if f in upper_raw) >= 2

                # These fuzzy NCP/NIA/NPN field-count guards must never override
                # an explicit, unambiguous Blood Transfusion Record heading --
                # a stray fuzzy keyword match should not out-rank a hard signal
                # that classify_document() already used to make its decision.
                if ocr_classified_raw == "BLOOD TRANSFUSION RECORD":
                    _is_ncp = _is_npn = _is_nia = False

                # Same protection for Ward Transfer Record -- WTR garbled OCR
                # can accidentally hit short NIA field names (e.g. "SLEEPING
                # PATTERN", "LEVEL OF CONSCIOUSNESS" from garbled table cells).
                if ocr_classified_raw == "WARD TRANSFER RECORD":
                    _is_ncp = _is_npn = _is_nia = False

                if _is_ncp:
                    print(f"  [{file_name}] NCP guard: [{ocr_classified_raw}] -> NURSING CARE PLAN")
                    ocr_classified_raw = "NURSING CARE PLAN"
                elif _is_nia:
                    print(f"  [{file_name}] NIA guard: [{ocr_classified_raw}] -> NURSING INITIAL ASSESSMENT")
                    ocr_classified_raw = "NURSING INITIAL ASSESSMENT"
                elif _is_npn:
                    print(f"  [{file_name}] NPN guard: [{ocr_classified_raw}] -> NURSE PROGRESS NOTES")
                    ocr_classified_raw = "NURSE PROGRESS NOTES"

                if (ocr_classified_raw == "LAB REPORT" and
                        not any(sig in upper_raw for sig in LAB_HEADING_SIGNALS)):
                    _IRC_TYPES_V = ("INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT")
                    _MULTI_INHERIT_V = (
                        "INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT",
                        "DOCTOR NOTES", "NURSE PROGRESS NOTES", "NURSING CARE PLAN",
                        "NURSING INITIAL ASSESSMENT", "IV INFUSION CHART", "GRBS CHART",
                        "VENTILATOR BUNDLE",
                    )
                    _REAL_LAB_HDRS_V = [
                        # Existing signals (ABG / ward investigation charts)
                        "ARTERIAL BLOOD GASES (ABG)", "COMPLETE BLOOD COUNT",
                        "IP INVESTIGATIONS", "INVESTIGATIONS DONE DURING",
                        "NORMAL RANGE", "REFERENCE RANGE",
                        # Pathology / Biochemistry / Haematology report signals
                        "DEPARTMENT OF PATHOLOGY", "DEPT OF PATHOLOGY",
                        "DEPARTMENT OF BIOCHEMISTRY", "DEPT OF BIOCHEMISTRY",
                        "DEPARTMENT OF HAEMATOLOGY", "DEPT OF HAEMATOLOGY",
                        "DEPARTMENT OF MICROBIOLOGY", "DEPT OF MICROBIOLOGY",
                        "BIOLOGICAL REFERENCE", "REPORT DATE", "BILL DATE",
                        "HAEMOGLOBIN", "HAEMATOCRIT", "PLATELET COUNT",
                        "DIFFERENTIAL COUNT", "DIFFERENTIAL LEUCOCYTE",
                        "BIOCHEMISTRY REPORT", "PATHOLOGY REPORT",
                        "RENAL FUNCTION TEST", "LIVER FUNCTION TEST",
                        "THYROID FUNCTION TEST", "LIPID PROFILE",
                        "URINE ROUTINE", "URINE CULTURE", "BLOOD CULTURE",
                        "CBC REPORT", "RBC COUNT", "WBC COUNT",
                        "SERUM CREATININE", "BLOOD UREA", "SERUM ELECTROLYTES",
                        "REFERRED BY", "PRINTED BY", "SPECIMEN",
                    ]
                    _prev_type    = _last_classified[0]
                    _prev_irc     = _prev_type in _IRC_TYPES_V
                    _prev_multi   = _prev_type in _MULTI_INHERIT_V
                    if not _prev_irc and _prev_type == "OTHER INVESTIGATION RESULT":
                        _prev_irc = True
                    _has_real_v = any(h in upper_raw for h in _REAL_LAB_HDRS_V)

                    # Before applying the LAB REPORT veto, check for AR signals.
                    # AR page 3 has printed labels (Urine Output, Blood Loss,
                    # Transferred to, Vitals Stable) that can trigger a LAB REPORT
                    # classification when prev=IRC. These must override the IRC veto.
                    _AR_V_SIGNALS = [
                        "URINE OUTPUT", "BLOOD LOSS", "VITALS STABLE",
                        "INTRA OP COMPLICATIONS", "POST OPERATIVE INSTRUCTIONS",
                        "SIGNATURE OF ANAESTHESIOLOGIST", "POST ANAESTHESIA",
                        "TRANSFERRED TO", "RECOVERY ROOM", "ANAESTHESIA RECORD",
                        "ANAESTHETIC TECHNIQUE", "CORMACK LEHANE", "ETCO2",
                        "REGIONAL ANALGESIA", "SICU/MICU/CTICU",
                    ]
                    if any(s in upper_raw for s in _AR_V_SIGNALS):
                        ocr_classified_raw = "ANAESTHESIA RECORD"
                        print(f"  [{file_name}] LAB veto bypassed: AR signals -> ANAESTHESIA RECORD")
                    elif _has_real_v:
                        ocr_classified_raw = "LAB REPORT"
                    elif _prev_irc:
                        print(f"  [{file_name}] IRC guard (veto): LAB REPORT -> INVESTIGATION RESULT CHART")
                        ocr_classified_raw = "INVESTIGATION RESULT CHART"
                    elif _prev_multi:
                        print(f"  [{file_name}] Multi-page guard (veto): LAB REPORT -> [{_prev_type}]")
                        ocr_classified_raw = _prev_type
                    else:
                        try:
                            with open(path, 'rb') as _vf:
                                _vbytes = _vf.read()
                            if _is_ecg_by_pixel(_vbytes, ocr_text_raw):
                                print(f"  [{file_name}] LAB veto -> ECG (pixel-grid-detection)")
                                ocr_classified_raw = "ECG REPORT"
                            elif _is_nia_by_pixel(_vbytes):
                                print(f"  [{file_name}] LAB veto -> NIA (pixel-detection)")
                                ocr_classified_raw = "NURSING INITIAL ASSESSMENT"
                            elif _is_ssc_by_pixel(_vbytes):
                                print(f"  [{file_name}] LAB veto -> SSC (pixel-detection)")
                                ocr_classified_raw = "SURGICAL SAFETY CHECKLIST"
                            elif _is_investigation_record_by_pixel(_vbytes):
                                # IR pixel detector catches Image_147 here:
                                # classify_document() returned LAB REPORT (because OCR
                                # is garbled), veto fired, now pixel layout confirms IR.
                                print(f"  [{file_name}] LAB veto -> INVESTIGATION RECORD (ir-pixel)")
                                ocr_classified_raw = "INVESTIGATION RECORD"
                            else:
                                try:
                                    _vis = classify_document_visually(_vbytes, _prev_type)
                                    _vis_type = _vis.get('document_type', 'OTHER')
                                    if _vis_type == "INVESTIGATION RECORD":
                                        _vis_type = "OTHER"
                                    if _vis_type not in ('OTHER', 'GENERAL', ''):
                                        print(f"  [{file_name}] Visual (veto): LAB REPORT -> [{_vis_type}]")
                                        ocr_classified_raw = _vis_type
                                    else:
                                        print(f"  [{file_name}] LAB REPORT veto: no heading, treating as GENERAL")
                                        ocr_classified_raw = "GENERAL"
                                except Exception as _ve2:
                                    print(f"  [{file_name}] LAB REPORT veto: visual timeout ({_ve2}), GENERAL")
                                    ocr_classified_raw = "GENERAL"
                        except Exception as _ve:
                            print(f"  [{file_name}] LAB REPORT veto: pixel failed ({_ve}), GENERAL")
                            ocr_classified_raw = "GENERAL"

                if ocr_classified_raw in OCR_VETO_TYPES:
                    current_section = ocr_classified_raw
                    print(f"  Classified: [{current_section}] (ocr-veto)")
                elif ocr_classified_raw != "GENERAL":
                    current_section = ocr_classified_raw
                    print(f"  Classified: [{current_section}] (ocr-raw)")
                else:
                    ocr_text_clean = clean_ocr_text(ocr_text_raw)
                    ocr_text_clean = normalize_medical_text(ocr_text_clean)
                    ocr_classified_clean = classify_document(
                        ocr_text_clean, current_section)
                    _upper_clean = ocr_text_clean.upper()
                    _is_ncp_clean = (any(s in _upper_clean for s in _NCP_STRONG) or
                                     sum(1 for f in _NCP_FIELDS if f in _upper_clean) >= 3)
                    _is_npn_clean = (any(s in _upper_clean for s in _NPN_STRONG) or
                                     sum(1 for f in _NPN_FIELDS if f in _upper_clean) >= 1)
                    _is_nia_clean = sum(1 for f in _NIA_FIELDS if f in _upper_clean) >= 2
                    _is_ncp = _is_ncp or _is_ncp_clean
                    _is_npn = _is_npn or _is_npn_clean
                    _is_nia = _is_nia or _is_nia_clean
                    if _is_ncp:
                        ocr_classified_clean = "NURSING CARE PLAN"
                        print(f"  [{file_name}] NCP guard (clean): -> NURSING CARE PLAN")
                    elif _is_nia:
                        ocr_classified_clean = "NURSING INITIAL ASSESSMENT"
                        print(f"  [{file_name}] NIA guard (clean): -> NURSING INITIAL ASSESSMENT")
                    elif _is_npn:
                        ocr_classified_clean = "NURSE PROGRESS NOTES"
                        print(f"  [{file_name}] NPN guard (clean): -> NURSE PROGRESS NOTES")
                    _REAL_LAB_HDRS_C = ["ARTERIAL BLOOD GASES (ABG)", "COMPLETE BLOOD COUNT",
                                        "IP INVESTIGATIONS", "INVESTIGATIONS DONE DURING",
                                        "NORMAL RANGE", "REFERENCE RANGE"]
                    _MULTI_INHERIT_C = (
                        "INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT",
                        "DOCTOR NOTES", "NURSE PROGRESS NOTES", "NURSING CARE PLAN",
                        "NURSING INITIAL ASSESSMENT", "IV INFUSION CHART", "GRBS CHART",
                        "VENTILATOR BUNDLE",
                    )
                    _prev_c = _last_classified[0]
                    if _prev_c == "OTHER INVESTIGATION RESULT":
                        _prev_c = "INVESTIGATION RESULT CHART"
                    _has_real_lab_c = any(h in _upper_clean for h in _REAL_LAB_HDRS_C)
                    if ocr_classified_clean == "LAB REPORT" and not _has_real_lab_c \
                            and _prev_c in _MULTI_INHERIT_C:
                        print(f"  [{file_name}] Multi-page guard (clean): LAB REPORT -> [{_prev_c}]")
                        ocr_classified_clean = _prev_c
                    if ocr_classified_clean != "GENERAL":
                        current_section = ocr_classified_clean
                        print(f"  Classified: [{current_section}] (ocr-clean)")
                    else:
                        current_section = "GENERAL"
                        print(f"  Classified: [GENERAL] (all classifiers failed)")

            ocr_text = clean_ocr_text(ocr_text_raw)
            ocr_text = normalize_medical_text(ocr_text)
            return (idx, path, ocr_text, current_section, ocr_text_raw)

        except Exception as e:
            print(f"  OCR/classify error for {file_name}: {e}")
            return None

    # ── OCR + classification runs SEQUENTIALLY ────────────────────────────────
    raw_ocr_results = []
    _last_classified = ["GENERAL"]
    for idx, path in enumerate(image_paths, 1):
        result = _ocr_and_classify((idx, path))
        if result is not None:
            raw_ocr_results.append(result)
            _last_classified[0] = result[3]

    ocr_results = sorted(raw_ocr_results, key=lambda x: x[0])

    # =========================================================================
    # NCP / NPNotes reclassification checks
    # =========================================================================

    NCP_FIELD_NAMES = [
        "ASSESSMENT", "INTERVENTION", "RATIONALE", "EVALUATION",
        "DOCUMENTED BY", "CARE PLAN DOCUMENTED", "DOCUMENTED BY / DATE",
    ]
    NCP_FIELD_MIN = 3
    NCP_STRONG_SIGNALS = ["CARE PLAN DOCUMENTED", "CARE PLAN DOCUMEN", "CARE PLAN"]

    NPN_FIELD_NAMES = [
        "PROGRESS NOTES DOCUMENTED", "NOTES DOCUMENTED BY",
        "HAND OVER TAKEN", "HAND OVER GIVEN", "VITALS STABLE",
        "MEDICATION GIVEN", "NO FRESH COMPLAINTS", "PATIENT CONDITION",
        "VITALS MONITORED", "BED SIDE ROUND", "GRBS CHECKED",
        "NEBULIZATION GIVEN",
        "HAND OVER", "POSITION CHANGED", "DIAPER CHANGED",
        "MONITORED VITALS", "MONITOREDVITALS",
        "POST OPERATIVE CARDIO", "POSTOPERATIVECARDIO",
        "PROGRESS NOTE", "NURSE'S PROGRESS",
        "PROGNOTESDOCUMENTED", "PROGNDC", "PROGNDCM",
    ]
    NPN_FIELD_MIN = 1

    NURSING_FORM_TYPES = {
        "NURSING CARE PLAN",
        "NURSE PROGRESS NOTES",
        "NURSING INITIAL ASSESSMENT",
        "VENTILATOR BUNDLE",
    }

    corrected = []
    for i, (idx, path, ocr_text, section, ocr_raw) in enumerate(ocr_results):
        fname = os.path.basename(path)
        upper_ocr = (ocr_raw or ocr_text).upper()

        if section not in NURSING_FORM_TYPES:
            ncp_hits = sum(1 for f in NCP_FIELD_NAMES if f in upper_ocr)
            ncp_strong = any(s in upper_ocr for s in NCP_STRONG_SIGNALS)
            if ncp_strong or ncp_hits >= NCP_FIELD_MIN:
                print(f"  [{fname}] reclassified [{section}] -> NURSING CARE PLAN "
                      f"(NCP fields: {ncp_hits}, strong={ncp_strong})")
                section = "NURSING CARE PLAN"

        if section in ("LAB REPORT", "GENERAL") and i > 0:
            _prev_sec = corrected[i-1][3] if i > 0 and (i-1) < len(corrected) else ""
            if _prev_sec in ("INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT"):
                # Only promote to IRC if no strong non-IRC signal is present
                # in the raw OCR of this page.
                _irc_promo_raw = classify_document(ocr_raw or ocr_text, _prev_sec)
                _NON_IRC = {
                    "BLOOD TRANSFUSION RECORD", "WARD TRANSFER RECORD",
                    "ECG REPORT", "SURGICAL SAFETY CHECKLIST",
                    "PREANESTHETIC EVALUATION", "CARDIO PULMONARY REHABILITATION",
                    "FAMILY COUNSELLING", "PRE OPERATIVE CHECKLIST",
                    "INTRAOPERATIVE NURSING RECORD", "NURSING INITIAL ASSESSMENT",
                    "VENTILATOR BUNDLE", "DRUG PRESCRIPTION RECORD",
                    "REGULAR PRESCRIPTION", "PRESCRIPTION", "DEATH SUMMARY",
                    "GRBS CHART", "IV INFUSION CHART", "ANAESTHESIA RECORD",
                        "RT FEED CHART", "INTENSIVE CARE CHART", "IABP CHART",
                }
                if _irc_promo_raw in _NON_IRC:
                    print(f"  [{fname}] IRC promo blocked: '{_irc_promo_raw}' hard signal found")
                    section = _irc_promo_raw
                else:
                    print(f"  [{fname}] IRC continuation: [{section}] -> [{_prev_sec}]")
                    section = _prev_sec

        if section in ("LAB REPORT", "IV INFUSION CHART", "GENERAL") and section not in NURSING_FORM_TYPES:
            ncp_hits = sum(1 for f in NCP_FIELD_NAMES if f in upper_ocr)
            ncp_strong = any(s in upper_ocr for s in NCP_STRONG_SIGNALS)
            if ncp_strong or ncp_hits >= 2:
                print(f"  [{fname}] NCP override [{section}] -> NURSING CARE PLAN ")
                section = "NURSING CARE PLAN"

        NIA_FIELD_NAMES = [
            "NURSING INITIAL ASSESSMENT", "RECEIVING THE PATIENT",
            "HANDING OF VALUABLES", "ORIENTATION TO PATIENT",
            "NURSING INITIAL ASSESSMENT DONE BY",
            "SLEEPING PATTERN", "PAIN ASSESSMENT",
            "RESPIRATION BREATHING PATTERN", "GASTROINTESTINAL CONDITION",
            "MEDICATION RECONCILIATION",
        ]
        NIA_FIELD_MIN = 2
        if section not in NURSING_FORM_TYPES:
            nia_hits = sum(1 for f in NIA_FIELD_NAMES if f in upper_ocr)
            if nia_hits >= NIA_FIELD_MIN:
                print(f"  [{fname}] reclassified [{section}] -> NURSING INITIAL ASSESSMENT "
                      f"(NIA fields: {nia_hits}/{len(NIA_FIELD_NAMES)})")
                section = "NURSING INITIAL ASSESSMENT"

        if section not in NURSING_FORM_TYPES:
            npn_hits = sum(1 for f in NPN_FIELD_NAMES if f in upper_ocr)
            if npn_hits >= NPN_FIELD_MIN:
                print(f"  [{fname}] reclassified [{section}] -> NURSE PROGRESS NOTES "
                      f"(NPN fields: {npn_hits}/{len(NPN_FIELD_NAMES)})")
                section = "NURSE PROGRESS NOTES"

        if section in ("LAB REPORT", "IV INFUSION CHART") and section not in NURSING_FORM_TYPES:
            npn_hits = sum(1 for f in NPN_FIELD_NAMES if f in upper_ocr)
            if npn_hits >= NPN_FIELD_MIN:
                print(f"  [{fname}] NPN override [{section}] -> NURSE PROGRESS NOTES ")
                section = "NURSE PROGRESS NOTES"

        corrected.append((idx, path, ocr_text, section, ocr_raw))

    ocr_results = corrected

    # ── Continuation fallback + DS-protection ─────────────────────────────────
    for i, (idx, path, ocr_text, section, ocr_raw) in enumerate(ocr_results):
        fname = os.path.basename(path)

        _SAFE_CONTINUATION_TYPES = {
            "NURSE PROGRESS NOTES", "NURSING CARE PLAN",
            "NURSING INITIAL ASSESSMENT", "IV INFUSION CHART",
            "GRBS CHART", "VENTILATOR BUNDLE",
            "INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT",
            # Doctor Notes: multi-page doctor entries commonly span many pages.
            # When PaddleOCR misses the heading (sticker covers top area, garbled
            # barcode region), a GENERAL result should inherit DOCTOR NOTES from
            # the previous page rather than leaving it uncategorized.
            "DOCTOR NOTES",
        }
        if section in ("GENERAL", "OTHER") and i > 0:
            prev_section = ocr_results[i - 1][3]
            # Never inherit INVESTIGATION RECORD -- it is a self-contained 2-page
            # form (front+back). A page after IR that classifies as GENERAL is a
            # different document (e.g. WTR) whose OCR happened to be too sparse.
            if prev_section == "INVESTIGATION RECORD":
                # Run WTR detector on the raw OCR before giving up
                _raw = ocr_raw or ocr_text or ""
                if _is_ward_transfer_ocr(_raw):
                    ocr_results[i] = (idx, path, ocr_text, "WARD TRANSFER RECORD", ocr_raw)
                    print(f"  [{fname}] WTR rescued from GENERAL (after IR page)")
                else:
                    print(f"  [{fname}] GENERAL -- not promoted (prev=INVESTIGATION RECORD, not inherited)")
            elif prev_section in _SAFE_CONTINUATION_TYPES:
                # Before blindly inheriting, check if this page is an ECG strip.
                # ECG strips with garbled/landscape OCR get GENERAL classification,
                # then wrongly inherit GRBS CHART (or other safe types) from the
                # previous page. Run ECG pixel check first.
                _ecg_rescued = False
                try:
                    with open(path, 'rb') as _ef:
                        _eb = _ef.read()
                    if _is_ecg_by_pixel(_eb, ocr_raw or ocr_text or ""):
                        ocr_results[i] = (idx, path, ocr_text, "ECG REPORT", ocr_raw)
                        print(f"  [{fname}] ECG rescued from GENERAL (before {prev_section} inherit)")
                        _ecg_rescued = True
                except Exception:
                    pass
                if not _ecg_rescued:
                    ocr_results[i] = (idx, path, ocr_text, prev_section, ocr_raw)
                    print(f"  [{fname}] continuation -> [{prev_section}]")
            elif prev_section not in ("GENERAL", "OTHER", "", "DEATH SUMMARY"):
                ocr_results[i] = (idx, path, ocr_text, prev_section, ocr_raw)
                print(f"  [{fname}] continuation -> [{prev_section}]")
            else:
                # prev=DEATH SUMMARY or GENERAL -- cannot blindly inherit.
                # But check if this page could be a TREATMENT CHART (sparse OCR
                # missed the form code/heading, which can happen when a patient
                # sticker covers the KIMS/C.S/F-24 code).
                _raw_g = (ocr_raw or ocr_text or "").upper()
                _TC_RESCUE = [
                    "TREATMENT CHART", "REATMENT CHART", "KIMS/C.S/F-24",
                    "NAME OF DRUG", "WARD / BEDSIDE / NURSING PROCEDURES",
                    "WARD/BEDSIDE/NURSING PROCEDURES",
                ]
                _tc_hit = any(s in _raw_g for s in _TC_RESCUE)
                if _tc_hit:
                    ocr_results[i] = (idx, path, ocr_text, "TREATMENT CHART", ocr_raw)
                    print(f"  [{fname}] TREATMENT CHART rescued from GENERAL (sparse OCR)")
                else:
                    print(f"  [{fname}] GENERAL -- not promoted (prev={prev_section})")

        elif section == "LAB REPORT" and i > 0:
            _upper_for_irc = (ocr_raw or ocr_text).upper()
            _REAL_LAB_HDRS = ["ARTERIAL BLOOD GASES (ABG)", "COMPLETE BLOOD COUNT",
                              "IP INVESTIGATIONS", "INVESTIGATIONS DONE DURING",
                              "NORMAL RANGE", "REFERENCE RANGE"]
            _has_real_lab = any(h in _upper_for_irc for h in _REAL_LAB_HDRS)
            _MULTI_TYPES = {
                "INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT",
                "DOCTOR NOTES", "NURSE PROGRESS NOTES", "NURSING CARE PLAN",
                "NURSING INITIAL ASSESSMENT", "IV INFUSION CHART", "GRBS CHART",
                "VENTILATOR BUNDLE",
            }
            _multi_ancestor = ""
            for _back in range(1, min(4, i + 1)):
                _ps = ocr_results[i - _back][3]
                if _ps in _MULTI_TYPES:
                    _multi_ancestor = _ps
                    if _ps == "OTHER INVESTIGATION RESULT":
                        continue
                    break
                else:
                    break
            if _multi_ancestor == "OTHER INVESTIGATION RESULT":
                _multi_ancestor = "INVESTIGATION RESULT CHART"
            if _multi_ancestor and not _has_real_lab:
                ocr_results[i] = (idx, path, ocr_text, _multi_ancestor, ocr_raw)
                print(f"  [{fname}] Multi-page continuation: [LAB REPORT] -> [{_multi_ancestor}]")

        elif (section in ("DOCTOR NOTES", "PRESCRIPTION", "REGULAR PRESCRIPTION",
                          "DRUG PRESCRIPTION RECORD")
              and i > 0):
            prev_section = ocr_results[i - 1][3]
            if prev_section == "DEATH SUMMARY":
                upper_raw = (ocr_raw or ocr_text).upper()
                not_ds_signals = [
                    "PRESCRIPTION NO", "PRESCRIBED DOSAGE", "ISSUED DOSE",
                    "FORM NO. 3E", "NARCOTIC/CONTROL DRUG",
                    "DOCTOR'S NOTES", "DOCTORS NOTES", "KIMS/C.S/F-114",
                    "DRUG PRESCRIPTION RECORD", "STAT ORDERS",
                ]
                has_hard_signal = any(sig in upper_raw for sig in not_ds_signals)
                if not has_hard_signal:
                    ocr_results[i] = (idx, path, ocr_text, "DEATH SUMMARY", ocr_raw)
                    print(f"  [{fname}] DS-protection: [{section}] -> [DEATH SUMMARY]")

    # =========================================================================
    # Classification summary
    # =========================================================================

    print(f"\n-- Classification Summary --")
    from collections import Counter
    counts = Counter(section for _, _, _, section, _ in ocr_results)
    for section, count in sorted(counts.items()):
        print(f"  {section}: {count} image(s)")
    print()

    # =========================================================================
    # LLM EXTRACTION -- group multi-page forms
    # =========================================================================

    grouped_jobs = []
    i = 0

    # Document types that are irrelevant to clinical analysis and should be
    # skipped entirely — no Qwen call, no collection, no PDF output.
    # These are administrative/non-clinical documents found in MRD casesheets.
    SKIP_TYPES = {
        "GENERAL",          # unclassified pages (no known signals)
        "OTHER",            # explicitly marked as other
    }

    while i < len(ocr_results):
        idx, path, ocr_text, section, ocr_raw = ocr_results[i]
        if section in MULTI_PAGE_TYPES:
            pages = [(idx, path, ocr_text, ocr_raw)]
            j = i + 1
            while j < len(ocr_results):
                next_section = ocr_results[j][3]
                if next_section != section or next_section in OCR_VETO_TYPES:
                    break
                pages.append((ocr_results[j][0], ocr_results[j][1],
                              ocr_results[j][2], ocr_results[j][4]))
                j += 1

            if section in ("NURSE PROGRESS NOTES", "NURSING CARE PLAN",
                           "DOCTOR NOTES", "NURSING INITIAL ASSESSMENT") and len(pages) > 1:
                for page in pages:
                    grouped_jobs.append(([page], section))
            else:
                grouped_jobs.append((pages, section))
            i = j
        else:
            grouped_jobs.append(([(idx, path, ocr_text, ocr_raw)], section))
            i += 1

    def process_grouped(pages, document_type):
        first_idx  = pages[0][0]
        first_path = pages[0][1]
        file_name  = os.path.basename(first_path)
        page_names = [os.path.basename(p[1]) for p in pages]

        # Skip irrelevant document types entirely — no Qwen call, no data.
        if document_type in SKIP_TYPES:
            print(f"  {page_names} | type={document_type} -> SKIPPED (not a clinical document)")
            return None
            combined_raw = " \n ".join(p[3] for p in pages if p[3])
            _upper_combined = combined_raw.upper()
            _LAB_PAGE_SIGNALS = [
                "ARTERIAL BLOOD GASES (ABG)", "ARTERIAL BLOOD GASES(ABG)",
                "COMPLETE BLOOD COUNT", "IP INVESTIGATIONS",
                "INVESTIGATIONS DONE DURING", "NORMAL RANGE",
                "REFERENCE RANGE", "BLOOD CULTURE REPORT",
                "URINE CULTURE REPORT", "PARAMETER    RESULT",
            ]
            _NCP_PAGE_SIGNALS = ["CARE PLAN", "INTERVENTION", "RATIONALE",
                                  "EVALUATION", "ASSESSMENT"]
            _has_lab_heading = any(s in _upper_combined for s in _LAB_PAGE_SIGNALS)
            _has_ncp = sum(1 for s in _NCP_PAGE_SIGNALS if s in _upper_combined) >= 3
            if _has_ncp and not _has_lab_heading:
                print(f"  {page_names} LAB blocked -- NCP signals. "
                      f"Sending as NURSING CARE PLAN.")
                document_type = "NURSING CARE PLAN"
            elif _has_lab_heading:
                lab_sections = _parse_lab_sections_from_ocr(combined_raw)
                if lab_sections:
                    print(f"  {page_names} LAB REPORT via OCR parser "
                          f"({len(lab_sections)} section(s), no LLM needed)")
                    return {
                        "result": {"lab_sections": lab_sections},
                        "ocr_text": combined_raw,
                        "document_type": "LAB REPORT",
                    }
            print(f"  {page_names} Lab OCR parser empty -- trying Qwen")

        if len(pages) == 1:
            return process_llm_only(
                first_idx, len(image_paths), first_path,
                pages[0][2], document_type, ocr_text_raw=pages[0][3])
        else:
            print(f"  [LLM] {page_names} | type={document_type} | MULTI-PAGE ({len(pages)} pages)")
            try:
                file_handles = [open(p[1], "rb") for p in pages]
                ocr_texts    = [p[2] for p in pages]
                ocr_raws     = [p[3] for p in pages]
                raw_result   = llm_model.extract_json_multi(
                    file_handles, ocr_texts, document_type)
                for fh in file_handles:
                    fh.close()
            except Exception as e:
                print(f"  multi-page LLM error: {e}")
                return None

            if not isinstance(raw_result, dict):
                print(f"  [{file_name}] multi-LLM non-dict")
                return None
            if raw_result.get("skip") or raw_result.get("error"):
                print(f"  [{file_name}] multi-LLM issue: {raw_result}")
                return None

            key_sections = {k: type(v).__name__ for k, v in raw_result.items()
                            if k not in ("document_type", "_document_type")}
            print(f"  [{'+'.join(page_names)}] LLM->OK keys: {key_sections}")

            if document_type in ("NURSING INITIAL ASSESSMENT", "GRBS CHART",
                                  "REGULAR PRESCRIPTION", "DRUG PRESCRIPTION RECORD"):
                import json as _json
                print(f"  RAW JSON ({document_type}):")
                print(_json.dumps(raw_result, indent=2)[:2000])

            NEW_DOC_TYPES = {
                "REGULAR PRESCRIPTION", "DRUG PRESCRIPTION RECORD",
                "PREANESTHETIC EVALUATION", "CARDIO PULMONARY REHABILITATION",
                "FAMILY COUNSELLING", "BLOOD TRANSFUSION RECORD",
                "ECG REPORT", "SURGICAL SAFETY CHECKLIST", "WARD TRANSFER RECORD",
                "ANAESTHESIA RECORD",
                "NURSING INITIAL ASSESSMENT",
                "INTRAOPERATIVE NURSING RECORD",
                "INVESTIGATION RECORD",
                "TREATMENT CHART",
            }
            if document_type in NEW_DOC_TYPES:
                validated = raw_result
            else:
                validated = validation_service.validate(raw_result)
            if isinstance(validated, dict):
                if validated.get("skip") or validated.get("error"):
                    return None
            return {
                "result":        validated,
                "ocr_text":      " | ".join(ocr_raws),
                "document_type": document_type,
            }

    # =========================================================================
    # LLM jobs -- parallel execution, results collected in order
    # =========================================================================

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_idx = {}
        for job_idx, (pages, section_name) in enumerate(grouped_jobs):
            future = executor.submit(process_grouped, pages, section_name)
            future_to_idx[future] = (job_idx, section_name)

        all_results = {}
        for future in as_completed(future_to_idx):
            job_idx, section_name = future_to_idx[future]
            output = future.result()
            all_results[job_idx] = output

    # Process results IN ORIGINAL ORDER
    for job_idx in sorted(all_results.keys()):
        output = all_results[job_idx]
        if output is None:
            continue

        result        = output["result"]
        ocr_text      = output["ocr_text"]
        document_type = output["document_type"]

        if document_type == "PRESCRIPTION":
            extracted = []
            if isinstance(result, dict) and "prescriptions" in result:
                raw_list = result["prescriptions"]
                if isinstance(raw_list, list):
                    extracted = raw_list
                elif isinstance(raw_list, dict):
                    extracted = [raw_list]
            elif isinstance(result, dict) and (
                    result.get("drug_name") or result.get("prescription_number")
                    or result.get("date") or result.get("prescribed_dosage")):
                extracted = [result]

            added = 0
            for item in extracted:
                if not isinstance(item, dict):
                    continue
                item = clean_prescription_fields(item, ocr_text)
                if is_valid_prescription(item):
                    prescriptions.append(strip_document_type_fields(item))
                    added += 1

            if added > 0:
                rx_nums = [str(x.get("prescription_number","?")) for x in
                           prescriptions[-added:]]
                print(f"  Added {added} prescription(s): Rx# {rx_nums}")
            else:
                print(f"  PRESCRIPTION: no valid items extracted.")

        elif document_type == "DEATH SUMMARY":
            ds_result = strip_document_type_fields(result, keep_patient_details=True)
            if isinstance(ds_result, dict):

                _ocr_for_guard = output.get("ocr_text", ocr_text) or ocr_text

                def _has_data(obj) -> bool:
                    if isinstance(obj, dict):
                        return any(_has_data(v) for v in obj.values())
                    elif isinstance(obj, list):
                        return any(_has_data(v) for v in obj)
                    return bool(obj and str(obj).strip())

                # ── CAUSE OF DEATH hallucination guard ────────────────────────
                _has_cod_heading = bool(re.search(
                    r'CAUSE\s+OF\s+DEATH', _ocr_for_guard, re.IGNORECASE))
                if not _has_cod_heading and _has_data(ds_result.get("cause_of_death")):
                    print(f"  DS: discarding hallucinated cause_of_death "
                          f"(no COD heading in OCR for this page)")
                    ds_result["cause_of_death"] = {}

                # ── DIAGNOSIS OCR fallback ────────────────────────────────────
                _qwen_diag = ds_result.get("diagnosis", {})
                _qwen_diag_text = ""
                if isinstance(_qwen_diag, dict):
                    _qwen_diag_text = str(_qwen_diag.get("diagnosis", "") or "").strip()
                elif isinstance(_qwen_diag, str):
                    _qwen_diag_text = _qwen_diag.strip()
                if not _qwen_diag_text:
                    _diag_m = re.search(
                        r'DIAGNOSIS\s*\n(.*?)(?='
                        r'\nPRIMARY\s+CONSULTANT'
                        r'|\nCOURSE\s+IN\s+THE\s+HOSPITAL'
                        r'|\nCOURSE\s+IN'
                        r'|\nON\s+EXAMINATION'
                        r'|\nCHIEF\s+COMPLAINTS'
                        r'|\nPRESENT\s+HISTORY'
                        r'|\nPAST\s+HISTORY'
                        r'|\nCAUSE\s+OF\s+DEATH'
                        r'|\nINVESTIGATIONS'
                        r'|\nPATIENT\s+DETAILS'
                        r'|\nCLINICAL\s+INFORMATION'
                        r'|\nOPERATIVE\s+DETAILS'
                        r'|\nKrishna\s+Institute'
                        r'|\nMinister\s+Road'
                        r'|\nhttps?://'
                        r'|\Z)',
                        _ocr_for_guard, re.IGNORECASE | re.DOTALL)
                    if _diag_m:
                        # Inline heading detection: PaddleOCR sometimes merges
                        # a section heading onto the same line as diagnosis text:
                        # "...PA Banding CHIEFCOMPLAINTS" or "closureCHIEFCOMPLAINTS"
                        # Truncate the captured block at the first inline heading.
                        _INLINE_STOPS = re.compile(
                            r'(?:CHIEFCOMPLAINTS|PRESENTHISTORY|PASTHISTORY'
                            r'|BIRTHHISTORY|COURSEINTHE|CAUSEOFDEATH'
                            r'|ONEXAMINATION|OPERATIVEDETAILS'
                            r'|CHIEF\s+COMPLAINTS|PRESENT\s+HISTORY'
                            r'|PAST\s+HISTORY|BIRTH\s+HISTORY'
                            r'|COURSE\s+IN\s+THE\s+HOSPITAL'
                            r'|RASTHISTORY)',  # common OCR garble of PAST HISTORY
                            re.IGNORECASE)
                        _raw_diag_block = _diag_m.group(1)
                        _inline_stop = _INLINE_STOPS.search(_raw_diag_block)
                        if _inline_stop:
                            _raw_diag_block = _raw_diag_block[:_inline_stop.start()]
                        _diag_lines = []
                        for _dl in _raw_diag_block.splitlines():
                            _dl = _dl.strip()
                            if not _dl or len(_dl) < 2:
                                continue
                            # Skip footer/institution/URL/phone lines
                            if re.search(
                                r'(?:krishna\s+institute|minister\s+road|secunderabad'
                                r'|kimshospitals\.com|htos:|https?://|www\.'
                                r'|\+91\s*\d{2}|\d{4}\s*\d{4}'
                                r'|timshoep|kenahospts|kimshstnm'
                                r'|nsttuteofmedical|mshstnm|oodiryb)',
                                _dl, re.IGNORECASE):
                                continue
                            # Skip lines that are purely OCR noise (digits/symbols only)
                            if re.match(r'^[\+\d\s\-©@\.\/\\=]{5,}$', _dl):
                                continue
                            # Skip garbled URL-like fragments (lowercase.lowercase pattern
                            # with no medical context) and dot-prefixed noise
                            if (re.match(r'^[\.=,;:]{1,3}[a-zA-Z0-9]{3,}', _dl)
                                    or (re.search(r'[a-z]{2,}\.[a-z]{2,}', _dl)
                                        and not re.search(
                                            r'(?:dr\.|s/p|a\.m\.|p\.m\.|no\.)',
                                            _dl, re.IGNORECASE))):
                                continue
                            # Skip section headings that leaked in
                            if re.match(
                                r'^(?:PRIMARY\s+CONSULTANT|COURSE\s+IN'
                                r'|ON\s+EXAMINATION|DR\.\s+[A-Z]'
                                r'|MD\s*\(|MBBS|MS\s*\(|Consultant\s+[A-Z])',
                                _dl, re.IGNORECASE):
                                continue
                            # Skip lines that are mostly garbled
                            # (fewer than 40% recognisable letters = noise)
                            _letter_count = sum(1 for c in _dl if c.isalpha())
                            if len(_dl) > 4 and _letter_count / len(_dl) < 0.35:
                                continue
                            # Clean leading OCR artifacts (\\, @, ©, >, |, *)
                            _dl = re.sub(r'^[\\@©>\|*~`]+\s*', '', _dl)
                            # Clean trailing backslash and trailing comma/dot
                            _dl = re.sub(r'[\\]+\s*$', '', _dl).rstrip('.,').strip()
                            if len(_dl) < 2:
                                continue
                            _diag_lines.append(_dl)
                        if _diag_lines:
                            # Clean individual lines: normalize slash/space merging
                            _cleaned_lines = []
                            for _dl in _diag_lines:
                                # Add spaces around / when merging words like "VSD/ASD"
                                # but preserve clinical fractions like "S/P", "500ml/hr"
                                _dl = re.sub(r'([A-Za-z]{3,})/([A-Za-z]{3,})',
                                             r'\1 / \2', _dl)
                                _cleaned_lines.append(_dl)
                            _diag_text = ", ".join(_cleaned_lines)
                            if isinstance(_qwen_diag, dict):
                                _qwen_diag["diagnosis"] = _diag_text
                                ds_result["diagnosis"] = _qwen_diag
                            else:
                                ds_result["diagnosis"] = {"diagnosis": _diag_text, "surgery": ""}
                            print(f"  DS: OCR diagnosis fallback extracted "
                                  f"({len(_diag_lines)} lines)")

                qwen_course = ds_result.get("course_in_hospital", "")
                if isinstance(qwen_course, dict):
                    qwen_course = str(qwen_course.get("summary", "") or
                                     qwen_course.get("clinical_course", ""))
                qwen_course = str(qwen_course).strip() if qwen_course else ""

                if qwen_course:
                    qwen_course = _clean_course_text(qwen_course)

                # Guard: discard qwen_course if it starts with hospital letterhead/logo
                # garbage (KIMS logo, hospital name etc.) — this happens when Qwen's JSON
                # fails and the fallback path returns header content as course text.
                # IMPORTANT: use MULTIPLE signals together to avoid discarding real course
                # text that legitimately mentions "KIMS" or "hospital" in clinical context.
                _LETTERHEAD_SIGNALS = [
                    'KRISHNA INSTITUTE', 'NITACC', 'HOSPITALS"',
                    'ISO 9001', 'NABH', 'NABL', 'CERTIFICATE NO',
                    'MINISTER ROAD', 'KIMSHOSPITALS',
                ]
                if qwen_course:
                    _qc_upper = qwen_course[:120].upper().replace(' ', '')
                    # Require at least 2 letterhead signals OR one very specific one
                    _lh_hits = sum(1 for sig in _LETTERHEAD_SIGNALS
                                   if sig.replace(' ', '') in _qc_upper)
                    if _lh_hits >= 2 or 'KRISHNAINSTITUTEOFMEDICAL' in _qc_upper:
                        print(f"  DS: discarding garbage qwen_course "
                              f"(letterhead content): '{qwen_course[:60]}'")
                        qwen_course = ""

                _ocr_raw_for_course = output.get("ocr_text", ocr_text)
                _ocr_parsed = _parse_findings_and_procedure_from_ocr(_ocr_raw_for_course)
                _ocr_course = _ocr_parsed.pop("course_in_hospital", "") if _ocr_parsed else ""
                if not _ocr_course:
                    _ocr_parsed2 = _parse_findings_and_procedure_from_ocr(ocr_text)
                    _ocr_course = _ocr_parsed2.pop("course_in_hospital", "") if _ocr_parsed2 else ""

                _ocr_is_clean = False
                if _ocr_course and len(_ocr_course) > 50:
                    _first80 = _ocr_course[:80].upper().replace(' ', '')
                    _is_surgical_garbage = any(sig in _first80 for sig in [
                        'OPERATIONNOTES', 'OPERATIONDIAGNOSIS', 'DIAGNOSISS',
                        'SURGERYS', 'FINDINGSS', 'PROCEDUR'])
                    _ocr_is_clean = not _is_surgical_garbage

                if _ocr_is_clean:
                    if qwen_course and len(qwen_course) > 100:
                        ds_result["course_in_hospital"] = qwen_course
                        print(f"    course_in_hospital from Qwen (preferred over OCR) "
                              f"({len(qwen_course)} chars): '{qwen_course[:80]}'")
                    else:
                        ds_result["course_in_hospital"] = _ocr_course
                        print(f"    course_in_hospital from OCR (Qwen empty/short) "
                              f"({len(_ocr_course)} chars): '{_ocr_course[:80]}'")
                elif qwen_course:
                    ds_result["course_in_hospital"] = qwen_course
                    print(f"    course_in_hospital from Qwen "
                          f"({len(qwen_course)} chars): '{qwen_course[:80]}'")
                else:
                    # Last resort: if the OCR text contains "Course in the Hospital"
                    # heading, extract everything after it as the course text.
                    # This catches cases where Qwen returned empty but the heading
                    # and text are clearly present in the OCR.
                    _raw_for_lresort = output.get("ocr_text", ocr_text) or ""
                    _course_m = re.search(
                        r'Course\s+in\s+the\s+Hospital\s*[:\-]?\s*(.*?)$',
                        _raw_for_lresort, re.IGNORECASE | re.DOTALL)
                    if not _course_m:
                        _course_m = re.search(
                            r'COURSE\s*IN\s*THE\s*HOSPITAL\s*[:\-]?\s*(.*?)$',
                            _raw_for_lresort, re.IGNORECASE | re.DOTALL)
                    if _course_m:
                        _lr_text = _course_m.group(1).strip()
                        # Remove everything from Cause of Death onwards
                        _cod_stop = re.search(
                            r'Cause\s*of\s*Death|CAUSE\s*OF\s*DEATH|'
                            r'Immediate\s*cause|INVESTIGATIONS\s*DONE',
                            _lr_text, re.IGNORECASE)
                        if _cod_stop:
                            _lr_text = _lr_text[:_cod_stop.start()].strip()
                        _lr_text = _clean_course_text(_lr_text)
                        if _lr_text and len(_lr_text) > 30:
                            ds_result["course_in_hospital"] = _lr_text
                            print(f"    course_in_hospital from last-resort OCR heading scan "
                                  f"({len(_lr_text)} chars): '{_lr_text[:80]}'")
                        else:
                            ds_result["course_in_hospital"] = ""
                            print(f"    course_in_hospital: all methods returned empty")
                    else:
                        ds_result["course_in_hospital"] = ""
                        print(f"    course_in_hospital: both Qwen and OCR returned empty")

                parsed_exam = _parse_on_examination_from_ocr(ocr_text)
                if parsed_exam:
                    on_exam = ds_result.get("on_examination", {})
                    if not isinstance(on_exam, dict):
                        on_exam = {}
                    filled = [f for f, v in parsed_exam.items()
                              if not _has_data(on_exam.get(f))]
                    for f in filled:
                        on_exam[f] = parsed_exam[f]
                    ds_result["on_examination"] = on_exam
                    if filled:
                        print(f"    on_examination OCR filled: {filled}")

                op = ds_result.get("operative_details", {})
                if not isinstance(op, dict):
                    op = {}
                parsed_op = _parse_findings_and_procedure_from_ocr(ocr_text)
                if parsed_op:
                    course_text = parsed_op.pop("course_in_hospital", "")

                    # _parse_findings_and_procedure_from_ocr already requires
                    # an operative heading before returning op fields, so
                    # _is_surgical_page here is just an additional safety check.
                    _has_op_heading = bool(re.search(
                        r'Operation\s+Notes|Operative\s+Details|OPERATIVE\s+DETAILS|'
                        r'Operative\s+Notes|OPERATION\s+NOTES',
                        ocr_text, re.IGNORECASE))
                    _qwen_has_surgery = bool(_has_data(op.get("surgery")))
                    _is_surgical_page = _has_op_heading or _qwen_has_surgery

                    filled_op = []
                    for k, v in parsed_op.items():
                        _is_op_field = k in ("surgery", "operation_diagnosis",
                                              "findings", "procedure_notes",
                                              "re_exploration")
                        if _is_op_field and not _is_surgical_page:
                            continue
                        if not _has_data(op.get(k)):
                            op[k] = v
                            filled_op.append(k)
                    # Only write operative_details back if it has actual data
                    if op and any(_has_data(v) for v in op.values()):
                        ds_result["operative_details"] = op
                    elif not _is_surgical_page:
                        # No surgical heading, no Qwen surgery data -- clear it
                        ds_result.pop("operative_details", None)
                    if filled_op:
                        print(f"    operative_details OCR filled: {filled_op}")

                    if course_text and not _has_data(ds_result.get("course_in_hospital")):
                        ds_result["course_in_hospital"] = _clean_course_text(course_text)

                if _has_data(ds_result.get("course_in_hospital")):
                    print(f"    course_in_hospital "
                          f"({len(str(ds_result['course_in_hospital']))} chars)")

                _raw_ocr_for_check = output.get("ocr_text", ocr_text)
                _has_course_heading = bool(re.search(
                    r'Course\s+in\s+the\s+Hospital', _raw_ocr_for_check, re.IGNORECASE))
                _has_cod_or_inv = bool(re.search(
                    r'Cause\s*of\s*Death'
                    r'|CauseofDeath|CAUSEOFDEATH'
                    r'|Immediate\s*cause\s*of'
                    r'|ImmediateCause|IMMEDIATECAUSE'
                    r'|INVESTIGATIONS\s*DONE\s*DURING'
                    r'|INVESTIGATIONSDONE',
                    _raw_ocr_for_check, re.IGNORECASE))
                _has_ds_header_in_ocr = bool(re.search(
                    r'PATIENT\s+DETAILS|DEATH\s+SUMMARY',
                    _raw_ocr_for_check, re.IGNORECASE))
                _is_continuation_page = (
                    not _has_course_heading and
                    _has_cod_or_inv and
                    not _has_ds_header_in_ocr
                )

                print(f"    continuation check: has_course={_has_course_heading}, "
                      f"has_cod={_has_cod_or_inv}, has_ds_hdr={_has_ds_header_in_ocr}, "
                      f"is_continuation={_is_continuation_page}")
                if _is_continuation_page:
                    continuation_text = ""

                    if qwen_course and len(qwen_course) > 30:
                        continuation_text = qwen_course
                        print(f"    continuation from Qwen ({len(continuation_text)} chars)")

                    if not continuation_text:
                        _raw_for_continuation = output.get("ocr_text", ocr_text)
                        _ocr_cont = _parse_course_continuation_from_ocr(_raw_for_continuation)
                        if not _ocr_cont:
                            _ocr_cont = _parse_course_continuation_from_ocr(ocr_text)
                        if _ocr_cont:
                            _ow = _ocr_cont.split()
                            _oavg = sum(len(w) for w in _ow) / max(len(_ow), 1)
                            _omerged = sum(1 for w in _ow if len(w) > 14) / max(len(_ow), 1)
                            if _oavg > 12 or _omerged > 0.3:
                                print(f"    OCR continuation is garbled (avg={_oavg:.1f}) -- skipping")
                            else:
                                continuation_text = _ocr_cont
                                print(f"    continuation from OCR parser ({len(continuation_text)} chars)")

                    if not continuation_text:
                        _raw_cont = output.get("ocr_text", ocr_text).strip()
                        _stop_m = re.search(
                            r'Cause\s*of\s*Death|CauseofDeath|CAUSEOFDEATH'
                            r'|Despite\s+all\s+resuscitative|was\s+declared\s+dead',
                            _raw_cont, re.IGNORECASE)
                        if _stop_m and _stop_m.start() > 30:
                            _lines = [l.strip() for l in _raw_cont[:_stop_m.start()].split('\n')
                                      if l.strip() and len(l.strip()) > 5]
                            _candidate = " ".join(_lines).strip()
                            if len(_candidate) > 30:
                                _cand_words = _candidate.split()
                                _avg_wlen = (sum(len(w) for w in _cand_words)
                                             / max(len(_cand_words), 1))
                                _merged = sum(1 for w in _cand_words if len(w) > 14)
                                _garbled = _merged / max(len(_cand_words), 1)
                                if _garbled > 0.3 or _avg_wlen > 12:
                                    print(f"    stop-pattern result is garbled "
                                          f"(avg={_avg_wlen:.1f}, merged_ratio={_garbled:.2f})"
                                          f" -- skipping OCR continuation")
                                else:
                                    continuation_text = _candidate
                                    print(f"    continuation via stop-pattern ({len(continuation_text)} chars)")

                    if continuation_text:
                        continuation_text = _clean_course_text(continuation_text)
                    if continuation_text and len(continuation_text) > 30:
                        _prev_has_course = any(
                            str(d.get("course_in_hospital", "") or "").strip()
                            for d in death_summaries
                        )
                        if _prev_has_course:
                            ds_result["course_in_hospital"] = continuation_text
                            print(f"    continuation_text set ({len(continuation_text)} chars): "
                                  f"'{continuation_text[:60]}'")
                        else:
                            _existing = str(ds_result.get("course_in_hospital", "") or "").strip()
                            if _existing and continuation_text not in _existing:
                                ds_result["course_in_hospital"] = _existing + " " + continuation_text
                                print(f"    course + continuation ({len(ds_result['course_in_hospital'])} chars)")
                            else:
                                ds_result["course_in_hospital"] = continuation_text
                                print(f"    continuation only ({len(continuation_text)} chars)")

                ci = ds_result.get("clinical_information", {})
                if not isinstance(ci, dict):
                    ci = {}
                changed_ci = False

                ph_ocr = _parse_past_history_from_ocr(ocr_text)
                if ph_ocr:
                    ph_existing = str(ci.get("past_history", "") or "").strip()
                    if len(ph_ocr) > len(ph_existing):
                        ci["past_history"] = ph_ocr
                        changed_ci = True
                elif not _has_data(ci.get("past_history")):
                    pass

                ph2_ocr = ""
                ph2_pat = re.search(
                    r"PRESENT\s+HISTORY\s*[:\-]?\s*\n?(.*?)"
                    r"(?=\nPAST\s+HISTORY|\(?ON\s+EXAMINATION|\nON\s+EXAMINATION"
                    r"|\nCOURSE|\nCHIEF\s+COMPLAINTS|\n[A-Z]{4,}\s*\n|\Z)",
                    ocr_text, re.IGNORECASE | re.DOTALL)
                if ph2_pat:
                    _ph2_raw = ph2_pat.group(1).strip()
                    _ph2_lines = []
                    for _ln in _ph2_raw.split('\n'):
                        _ln = _ln.strip()
                        if not _ln or len(_ln) < 5: continue
                        if sum(1 for c in _ln if c.isalpha()) / max(len(_ln), 1) < 0.50:
                            continue
                        if re.search(r'https?://|kimshospitals|tab=|discharge', _ln, re.IGNORECASE):
                            continue
                        if not _is_bleedthrough_line(_ln):
                            _ph2_lines.append(_ln)
                    ph2_ocr = re.sub(r'\s+', ' ', ' '.join(_ph2_lines)).strip()
                if ph2_ocr and len(ph2_ocr) > 20:
                    ph2_existing = str(ci.get("present_history", "") or "").strip()
                    if len(ph2_ocr) > len(ph2_existing) * 1.2 or not ph2_existing:
                        ci["present_history"] = ph2_ocr
                        changed_ci = True

                if not _has_data(ci.get("birth_history")):
                    bh = _parse_birth_history_from_ocr(ocr_text)
                    if bh:
                        ci["birth_history"] = bh
                        changed_ci = True
                if changed_ci:
                    ds_result["clinical_information"] = ci

                _raw_for_cod = output.get("ocr_text", ocr_text)
                parsed_cod = _parse_cause_of_death_from_ocr(_raw_for_cod)
                if not parsed_cod:
                    parsed_cod = _parse_cause_of_death_from_ocr(ocr_text)
                if parsed_cod:
                    existing_cod = ds_result.get("cause_of_death") or {}
                    if not isinstance(existing_cod, dict):
                        existing_cod = {}
                    if not _has_data(existing_cod):
                        ds_result["cause_of_death"] = parsed_cod
                    else:
                        for k, v in parsed_cod.items():
                            if not _has_data(existing_cod.get(k)):
                                existing_cod[k] = v
                        ocr_causes = parsed_cod.get("causes", [])
                        if ocr_causes and not any(
                                _has_data(existing_cod.get(k))
                                for k in ("immediate", "antecedent", "underlying", "causes")):
                            existing_cod["causes"] = ocr_causes
                        ds_result["cause_of_death"] = existing_cod

                ds_inner = ds_result.get("death_summary", {})
                if isinstance(ds_inner, dict) and _has_data(ds_inner.get("cause_of_death")):
                    if not _has_data(ds_result.get("cause_of_death")):
                        ds_result["cause_of_death"] = ds_inner["cause_of_death"]

                meta = _parse_document_metadata_from_ocr(ocr_text)
                if meta:
                    existing_meta = ds_result.get("document_metadata", {})
                    if not isinstance(existing_meta, dict):
                        existing_meta = {}
                    for k, v in meta.items():
                        if not _has_data(existing_meta.get(k)):
                            existing_meta[k] = v
                    ds_result["document_metadata"] = existing_meta

                _inv_trigger = re.search(
                    r'INVESTIGATIONS\s+DONE\s+DURING'
                    r'|IP\s+Investigations'
                    r'|ARTERIAL\s+BLOOD\s+GASES',
                    ocr_text, re.IGNORECASE)
                if _inv_trigger:
                    _raw_for_abg = output.get("ocr_text", ocr_text)
                    abg_text = _extract_abg_from_mixed_page(_raw_for_abg)
                    if not abg_text:
                        abg_text = _extract_abg_from_mixed_page(ocr_text)
                    if abg_text:
                        try:
                            lab_sections = _parse_lab_sections_from_ocr(abg_text)
                            if lab_sections:
                                lab_reports.append({"lab_sections": lab_sections})
                                print(f"    ABG dual-extracted ({len(lab_sections)} section(s))")
                                # Also store in DS result so PDF shows it under DS
                                ds_result["investigations_during_stay"] = lab_sections
                        except Exception as _e:
                            print(f"    ABG dual-extraction error: {_e}")
                # Also use Qwen's extracted investigations if available
                _qwen_inv = ds_result.get("investigations_during_stay")
                if isinstance(_qwen_inv, list) and _qwen_inv:
                    # Qwen returned a list of strings like ["Hb: 11.2", "WBC: 9400"]
                    # Store directly — PDF renderer handles both list-of-str and lab_sections
                    print(f"    Qwen investigations_during_stay: {len(_qwen_inv)} item(s)")

                _final_course = str(ds_result.get("course_in_hospital","") or "").strip()
                print(f"    FINAL course for this page: {len(_final_course)} chars | "
                      f"starts: {repr(_final_course[:60])}")
                death_summaries.append(ds_result)
                _ds_ocr_texts.append(output.get("ocr_text", ocr_text))

        elif document_type == "DOCTOR NOTES":
            _dn_raw = strip_document_type_fields(result)
            if isinstance(_dn_raw, dict):
                doctor_notes.append(_dn_raw)
            else:
                doctor_notes.append({"doctor_notes": []})

        elif document_type == "NURSE PROGRESS NOTES":
            result.pop("_document_type", None)
            result.pop("document_type", None)
            result = _normalize_nurse_progress(result)
            nurse_progress_notes.append(strip_document_type_fields(result))

        elif document_type == "NURSING CARE PLAN":
            result.pop("_document_type", None)
            result.pop("document_type", None)
            result = _normalize_nursing_care_plan(result)
            nursing_care_plans.append(strip_document_type_fields(result))

        elif document_type == "VENTILATOR BUNDLE":
            ventilator_bundles.append(strip_document_type_fields(result))

        elif document_type == "NURSING INITIAL ASSESSMENT":
            result = _normalize_nursing_initial_assessment(result)
            nursing_initial_assessments.append(strip_document_type_fields(result))

        elif document_type == "NURSING NOTES":
            nursing_notes.append(strip_document_type_fields(result))

        elif document_type == "LAB REPORT":
            lab_result = strip_document_type_fields(result)

            if isinstance(lab_result, dict):
                if "lab_sections" not in lab_result and "lab_report" in lab_result:
                    old = lab_result["lab_report"]
                    if isinstance(old, dict):
                        lab_result = {
                            "lab_sections": [{
                                "section_type": old.get("test_name", "LAB REPORT"),
                                "date_time":    old.get("test_date", "") + " " + old.get("test_time", ""),
                                "parameters":   old.get("parameters", []),
                                "impression":   old.get("impression", ""),
                            }]
                        }

            meta = _parse_document_metadata_from_ocr(ocr_text)
            if meta and death_summaries:
                last_ds = death_summaries[-1]
                if isinstance(last_ds, dict):
                    existing_meta = last_ds.get("document_metadata", {})
                    if not isinstance(existing_meta, dict):
                        existing_meta = {}
                    for k, v in meta.items():
                        if not existing_meta.get(k):
                            existing_meta[k] = v
                    last_ds["document_metadata"] = existing_meta

            lab_reports.append(lab_result)

        elif document_type == "IV INFUSION CHART":
            iv_infusion_charts.append(strip_document_type_fields(result))

        elif document_type == "GRBS CHART":
            _grbs = strip_document_type_fields(result)

            _GRBS_FIELDS = [
                'sno', 'date', 'time', 'grbs_value', 'diet', 'meal_status',
                'informed_to', 'urine_sugar', 'ketones', 'remarks',
                'medication_advice', 'instruction', 'administered_by',
                'submitted_by', 'source',
            ]
            _GRBS_ALIASES = {
                'grbs':          'grbs_value',
                'blood_sugar':   'grbs_value',
                'value':         'grbs_value',
                'meal':          'meal_status',
                'informed_to_doctor': 'informed_to',
                'doctor':        'informed_to',
                'informed':      'informed_to',
                'urine':         'urine_sugar',
                'medication':    'medication_advice',
                'med_advice':    'medication_advice',
                'instructions':  'instruction',
                'administered':  'administered_by',
                'admin_by':      'administered_by',
                'submitted':     'submitted_by',
                'submitted_by_nurse': 'submitted_by',
                'nurse':         'submitted_by',
            }
            if isinstance(_grbs, dict):
                readings = _grbs.get("grbs_readings", [])
                normalized_readings = []
                for _r in readings:
                    if not isinstance(_r, dict):
                        continue
                    _norm = {}
                    for k, v in _r.items():
                        canonical = _GRBS_ALIASES.get(k.lower().strip(), k.lower().strip())
                        _norm[canonical] = v
                    final = {f: _norm.get(f, '') for f in _GRBS_FIELDS}
                    for f in _GRBS_FIELDS:
                        v = str(final[f] or '').strip().rstrip('.,')
                        if v.upper() in ('NULL', 'NONE', 'N/A', '--', '-'):
                            v = ''
                        final[f] = v
                    normalized_readings.append(final)
                _grbs["grbs_readings"] = normalized_readings

                if not normalized_readings:
                    _grbs["_ocr_text"] = ocr_text

            grbs_charts.append(_grbs)

        elif document_type == "PREANESTHETIC EVALUATION":
            preanesthetic_evaluations.append(strip_document_type_fields(result))

        elif document_type == "ANAESTHESIA RECORD":
            # Anaesthesia Record (3-page form):
            # Page 1: main heading + pre-procedure + anaesthetic technique
            # Page 2: regional analgesia + vitals chart (graph)
            # Page 3: post-op section (fluids, blood products, instructions)
            # All 3 pages belong to ONE logical record per surgical episode.
            # Merge pages 2 and 3 into page 1's entry.
            # A new record starts when page 1 is detected (has patient details
            # / surgery name / anaesthesiologist name fields).

            if not isinstance(result, dict):
                continue

            # Skip completely empty results
            def _ar_has_data(r):
                if not isinstance(r, dict): return False
                for v in r.values():
                    if isinstance(v, str) and v.strip(): return True
                    if isinstance(v, dict) and any(str(x).strip() for x in v.values() if x): return True
                    if isinstance(v, list) and any(x for x in v): return True
                return False

            if not _ar_has_data(result):
                print(f"  ANAESTHESIA RECORD: empty page -- skipped")
                continue

            # Detect page 1 (has patient/surgery/anaesthesiologist fields)
            _ar_name      = str(result.get("patient_name", "") or "").strip()
            _ar_surgery   = str(result.get("surgery_proposed", "") or "").strip()
            _ar_anaes     = str(result.get("anaesthesiologist", "") or "").strip()
            _ar_date      = str(result.get("date", "") or "").strip()
            _ar_is_page1  = bool(_ar_name or _ar_surgery or _ar_anaes or _ar_date)

            incoming = strip_document_type_fields(result)

            if anaesthesia_records and not _ar_is_page1:
                # Continuation page (2 or 3) -- merge into last record
                last = anaesthesia_records[-1]
                if isinstance(last, dict):
                    # Page 2 fields: drugs_given, regional_analgesia, monitoring
                    for k in ("drugs_given", "regional_analgesia", "monitoring_notes",
                              "anaesthetic_agents"):
                        if result.get(k) and not last.get(k):
                            last[k] = result[k]
                    # Page 3 fields: fluids, blood_products, post_op
                    for k in ("fluids", "blood_products", "urine_output", "blood_loss",
                              "intra_op_complications", "post_operative",
                              "post_op_instructions", "transferred_to",
                              "vitals_at_handover", "anaesthesiologist_signature"):
                        if result.get(k) and not last.get(k):
                            last[k] = result[k]
                    # Merge any other non-empty fields not yet captured
                    for k, v in result.items():
                        if k not in last or not last[k]:
                            if v:
                                last[k] = v
                    anaesthesia_records[-1] = last
                    print(f"  ANAESTHESIA RECORD: continuation page merged")
                else:
                    anaesthesia_records.append(incoming)
            else:
                # Page 1 (or first ever) -- new record
                anaesthesia_records.append(incoming)

        elif document_type == "HEMODIALYSIS CHART":
            if isinstance(result, dict) and any(
                str(v).strip() for k, v in result.items()
                if k not in ("document_type",) and str(v).strip()
            ):
                # Post-process vitals: detect and clear hallucinated repeated BP values.
                # Qwen sometimes copies the first BP reading (e.g. 100/60) to all 16 rows.
                # If more than 50% of rows have the SAME bp value, it's a hallucination --
                # clear the duplicated rows leaving only the distinct first occurrence.
                vitals = result.get("vitals", [])
                if isinstance(vitals, list) and len(vitals) > 2:
                    bp_values = [str(v.get("bp","")).strip() for v in vitals
                                 if isinstance(v, dict) and v.get("bp","").strip()]
                    if bp_values:
                        from collections import Counter
                        bp_counts = Counter(bp_values)
                        most_common_bp, most_common_count = bp_counts.most_common(1)[0]
                        # If one BP value appears in >50% of rows -> hallucination
                        if most_common_count > len(vitals) * 0.5 and most_common_count > 3:
                            print(f"  HEMODIALYSIS CHART: detected hallucinated BP '{most_common_bp}'"
                                  f" in {most_common_count}/{len(vitals)} rows -- clearing duplicates")
                            seen_bp = set()
                            cleaned = []
                            for v in vitals:
                                if not isinstance(v, dict):
                                    continue
                                bp = str(v.get("bp","")).strip()
                                if bp == most_common_bp and bp in seen_bp:
                                    # Clear the hallucinated BP from this row
                                    v = dict(v)
                                    v["bp"] = ""
                                    # Keep other columns if they have unique values
                                cleaned.append(v)
                                if bp:
                                    seen_bp.add(bp)
                            result["vitals"] = cleaned
                hemodialysis_charts.append(strip_document_type_fields(result))
            else:
                print(f"  HEMODIALYSIS CHART: empty result -- skipped")

        elif document_type == "RT FEED CHART":
            if isinstance(result, dict) and any(
                str(v).strip() for k, v in result.items()
                if k not in ("document_type",) and str(v).strip()
            ):
                # Override Qwen's day_administered values with pixel-based detection.
                # Qwen cannot reliably distinguish which individual cells in the
                # Day-1/Day-2/Day-3 columns have nurse signatures vs blank cells.
                # Pixel analysis of actual ink (darkness < 150) per cell is accurate.
                # Threshold=8%: printed grid lines contribute 3-7%, real signatures >8%.
                try:
                    import io as _rt_io, numpy as _rt_np
                    from PIL import Image as _rt_PIL
                    _rt_img = _rt_PIL.open(path).convert('L')
                    _rt_w, _rt_h = _rt_img.size
                    _rt_arr = _rt_np.array(_rt_img, dtype=int)
                    _INSET = 6
                    _INK_THRESH = 150
                    _INK_PCT_THRESH = 8.0
                    # Day column x-ranges (fixed proportions of this form)
                    _day_cols = [
                        (int(_rt_w*0.70)+_INSET, int(_rt_w*0.80)-_INSET),
                        (int(_rt_w*0.80)+_INSET, int(_rt_w*0.90)-_INSET),
                        (int(_rt_w*0.90)+_INSET, int(_rt_w*1.00)-_INSET),
                    ]
                    _header_y = int(_rt_h * 0.355)
                    _row_h    = int(_rt_h * 0.055)
                    _schedule = result.get("feed_schedule", [])
                    if isinstance(_schedule, list) and len(_schedule) > 0:
                        for _i, _row in enumerate(_schedule):
                            if not isinstance(_row, dict):
                                continue
                            _y1 = _header_y + _i * _row_h + _INSET
                            _y2 = _y1 + _row_h - 2 * _INSET
                            for _j, _key in enumerate(
                                    ["day1_administered","day2_administered","day3_administered"]):
                                if _j >= len(_day_cols): break
                                _x1, _x2 = _day_cols[_j]
                                _cell = _rt_arr[_y1:_y2, _x1:_x2]
                                if _cell.size == 0:
                                    continue
                                _ink_pct = (_cell < _INK_THRESH).mean() * 100
                                _row[_key] = bool(_ink_pct > _INK_PCT_THRESH)
                        print(f"  RT FEED CHART: pixel day-column detection applied")
                except Exception as _e:
                    print(f"  RT FEED CHART: pixel detection failed: {_e} -- keeping Qwen values")
                rt_feed_charts.append(strip_document_type_fields(result))
            else:
                print(f"  RT FEED CHART: empty result -- skipped")

        elif document_type == "INTENSIVE CARE CHART":
            if isinstance(result, dict) and any(
                str(v).strip() for k, v in result.items()
                if k not in ("document_type",) and str(v).strip()
            ):
                # The ICC form is landscape. The right ~28% contains static fields
                # (investigations, ABG, nutrition, APACHE, catheter notes) that are
                # too small for Qwen to read from the full landscape image.
                # Crop the right panel and do a second targeted extraction pass.
                _icc_missing = (
                    not result.get("apache_score") and
                    not any(str(v).strip() for v in
                            (result.get("investigations") or {}).values() if v) and
                    not any(str(v).strip() for v in
                            (result.get("abg") or {}).values() if v)
                )
                if _icc_missing:
                    try:
                        import io as _icc_io, tempfile as _tmpf, os as _icc_os
                        from PIL import Image as _icc_PIL
                        _icc_img = _icc_PIL.open(path)
                        _icc_w, _icc_h = _icc_img.size
                        _icc_x = int(_icc_w * 0.72)  # right 28%
                        _icc_crop = _icc_img.crop((_icc_x, 0, _icc_w, _icc_h))
                        _icc_buf = _icc_io.BytesIO()
                        _icc_crop.save(_icc_buf, format="JPEG", quality=95)
                        with _tmpf.NamedTemporaryFile(suffix='.jpg', delete=False) as _tmp:
                            _tmp.write(_icc_buf.getvalue())
                            _tmp_path = _tmp.name
                        try:
                            _icc_right = llm_model.extract_json(
                                _tmp_path, "", "ICC RIGHT PANEL")
                            if isinstance(_icc_right, dict):
                                for _k in ("investigations","abg","nutrition",
                                           "apache_score","catheter_notes",
                                           "infection_site_notes"):
                                    if _icc_right.get(_k) and not result.get(_k):
                                        result[_k] = _icc_right[_k]
                                print(f"  ICC right panel extraction: "
                                      f"supplemented {[k for k in _icc_right if _icc_right[k]]}")
                        finally:
                            try: _icc_os.unlink(_tmp_path)
                            except: pass
                    except Exception as _e:
                        print(f"  ICC right panel crop failed: {_e}")
                intensive_care_charts.append(strip_document_type_fields(result))
            else:
                print(f"  INTENSIVE CARE CHART: empty result -- skipped")

        elif document_type == "IABP CHART":
            if isinstance(result, dict) and any(
                str(v).strip() for k, v in result.items()
                if k not in ("document_type",) and str(v).strip()
            ):
                iabp_charts.append(strip_document_type_fields(result))
            else:
                print(f"  IABP CHART: empty result -- skipped")

        elif document_type == "IABP CHART":
            if isinstance(result, dict) and any(
                str(v).strip() for k, v in result.items()
                if k not in ("document_type",) and str(v).strip()
            ):
                iabp_charts.append(strip_document_type_fields(result))
            else:
                print(f"  IABP CHART: empty result -- skipped")

        elif document_type == "CARDIO PULMONARY REHABILITATION":
            result = _normalize_cpr_dates(result, ocr_text)
            cardio_pulmonary_rehab.append(strip_document_type_fields(result))

        elif document_type == "FAMILY COUNSELLING":
            family_counselling.append(strip_document_type_fields(result))

        elif document_type == "BLOOD TRANSFUSION RECORD":
            blood_transfusion_records.append(strip_document_type_fields(result))

        elif document_type == "REGULAR PRESCRIPTION":
            result = _normalize_regular_prescription(result)
            regular_prescriptions.append(strip_document_type_fields(result))

        elif document_type == "DRUG PRESCRIPTION RECORD":
            result = _normalize_drug_prescription_record(result)
            incoming = strip_document_type_fields(result)
            # Merge consecutive Drug Prescription Record pages (front+back of the
            # same KIMS/C.S/F-16A form) rather than appending as separate records.
            # The back page contains additional STAT ORDERS and VERBAL rows that
            # belong to the same logical record. Without merging, the PDF renders
            # two "DRUG PRESCRIPTION RECORD" blocks with duplicate STAT ORDERS
            # sections.
            if drug_prescription_records and isinstance(incoming, dict):
                last_dpr = drug_prescription_records[-1]
                if isinstance(last_dpr, dict):
                    # Merge stat_orders
                    new_stat = incoming.get("stat_orders", [])
                    if new_stat:
                        last_dpr["stat_orders"] = (
                            last_dpr.get("stat_orders", []) + new_stat)
                    # Merge verbal_telephone_orders
                    new_verbal = incoming.get("verbal_telephone_orders", [])
                    if new_verbal:
                        last_dpr["verbal_telephone_orders"] = (
                            last_dpr.get("verbal_telephone_orders", []) + new_verbal)
                    # Merge patient_details if missing
                    if not last_dpr.get("patient_details") and incoming.get("patient_details"):
                        last_dpr["patient_details"] = incoming["patient_details"]
                    drug_prescription_records[-1] = last_dpr
                else:
                    drug_prescription_records.append(incoming)
            else:
                drug_prescription_records.append(incoming)

        elif document_type == "ECG REPORT":
            # Always parse measurements from OCR first — OCR is more reliable
            # than Qwen for ECG measurement labels (Rate, PR, QRSD etc.)
            ocr_parsed = _parse_ecg_from_ocr(ocr_text)
            ocr_has_data = any(
                v for v in ocr_parsed.get("measurements", {}).values() if v)

            _raw_upper = (ocr_text or "").upper()

            # DEFECTIVE ECG check: the label "DEFECTIVE ECG" means some leads
            # couldn't be read by the machine, but numeric measurements (Rate,
            # PR, QRSD etc.) are still printed and readable.
            # Only use defective path when OCR measurements are truly empty.
            _is_defective = (
                "DEFECTIVE ECG" in _raw_upper or
                "MEASUREMENTS INCOMPLETE" in _raw_upper or
                "COULD NOT BE MEASURED" in _raw_upper or
                "NOT ENOUGH LEADS" in _raw_upper or
                # ANALYSIS ERROR means the ECG machine itself failed to compute
                # measurements — the value boxes are blank dashes, not real numbers.
                "ANALYSIS ERROR" in _raw_upper
            )

            if _is_defective and not ocr_has_data:
                # Truly defective: no measurements readable at all.
                defective_result = result if isinstance(result, dict) else {}
                if not defective_result.get("diagnosis"):
                    defective_result["diagnosis"] = "Defective ECG"
                _notes = defective_result.get("interpretation_notes", [])
                if not isinstance(_notes, list):
                    _notes = []
                if not any("DEFECTIVE" in str(n).upper() for n in _notes):
                    _notes.append("DEFECTIVE ECG - measurements could not be measured")
                defective_result["interpretation_notes"] = _notes
                _ZERO_LIKE = {"0", "0.0", "", None}
                qwen_meas = defective_result.get("measurements", {}) if isinstance(defective_result, dict) else {}
                if not any(str(v).strip() not in _ZERO_LIKE for v in qwen_meas.values() if v is not None):
                    defective_result["measurements"] = {}
                ecg_reports.append(strip_document_type_fields(defective_result))
                continue

            if ocr_has_data:
                # OCR found real measurements -- prefer OCR values, but fill
                # any MISSING individual fields from Qwen (e.g. OCR reads Rate
                # but misses PR because it's on a garbled line).
                if isinstance(result, dict):
                    # Fill missing measurement fields from Qwen
                    _ZERO_LIKE_M = {"0", "0.0", "", None}
                    qwen_m = result.get("measurements", {})
                    ocr_m  = ocr_parsed.get("measurements", {})
                    for _mf in ("rate","pr","qrsd","qt","qtc"):
                        if (not ocr_m.get(_mf) or str(ocr_m[_mf]).strip() in _ZERO_LIKE_M):
                            qv = str(qwen_m.get(_mf, "") or "").strip()
                            if qv and qv not in _ZERO_LIKE_M:
                                ocr_m[_mf] = qv
                    ocr_parsed["measurements"] = ocr_m
                    # Fill missing axis fields from Qwen
                    qwen_ax = result.get("axis", {})
                    ocr_ax  = ocr_parsed.get("axis", {})
                    for _af in ("p","qrs","t"):
                        if not ocr_ax.get(_af):
                            qv = str(qwen_ax.get(_af, "") or "").strip()
                            if qv:
                                ocr_ax[_af] = qv
                    ocr_parsed["axis"] = ocr_ax
                    # Supplement non-measurement fields from Qwen
                    for k in ("diagnosis", "lead_placement",
                              "interpretation_notes", "filter_settings",
                              "date_time", "patient_details"):
                        qval = result.get(k)
                        if qval and not ocr_parsed.get(k):
                            ocr_parsed[k] = qval
                # Add defective note if label present but measurements still readable
                if _is_defective:
                    _notes = ocr_parsed.get("interpretation_notes", [])
                    if not isinstance(_notes, list):
                        _notes = []
                    if not any("DEFECTIVE" in str(n).upper() for n in _notes):
                        _notes.append("DEFECTIVE ECG")
                    ocr_parsed["interpretation_notes"] = _notes
                result = ocr_parsed
            else:
                # OCR found no measurements -- validate Qwen's result carefully.
                # Qwen sometimes hallucinates measurement values when the ECG
                # strip has label boxes (Rate:, PR, QRSD...) but NO numeric
                # values printed next to them (blank/defective strip like Image_051
                # where all measurement boxes are empty).
                # Reject Qwen result if:
                #   - any value is suspiciously round/small (e.g. Rate=100, PR=8, QT=68)
                #     with no corresponding OCR token to confirm it
                #   - OR all measurements together look hallucinated
                _ZERO_LIKE = {"0", "0.0", "", None}
                qwen_meas = {}
                if isinstance(result, dict):
                    qwen_meas = result.get("measurements", {})
                qwen_has_real = any(
                    str(v).strip() not in _ZERO_LIKE
                    for v in qwen_meas.values()
                    if v is not None
                )
                if not qwen_has_real:
                    print(f"  ECG REPORT: no real measurements in OCR or Qwen -- skipping blank strip")
                    continue   # skip this ECG, don't append empty/hallucinated result
                # Qwen has non-zero measurements -- trust it
            ecg_reports.append(strip_document_type_fields(result))

        elif document_type == "SURGICAL SAFETY CHECKLIST":
            if isinstance(result, dict):
                # coordinator_nurse_name -> nurse_coordinator_name
                if "coordinator_nurse_name" in result and "nurse_coordinator_name" not in result:
                    result["nurse_coordinator_name"] = result.pop("coordinator_nurse_name")

                # POC fallback: checklist[] -> sign_in/time_out/sign_out
                if "checklist" in result and "sign_in" not in result:
                    _ssc_items = result.pop("checklist", [])
                    _CB_YES = ('■','▪','✓','✔','☑','√')
                    _CB_NO  = ('□','☐','✗','✘')
                    _sign_in = {}; _time_out = {}; _sign_out = {}
                    for _item in (_ssc_items if isinstance(_ssc_items, list) else []):
                        if not isinstance(_item, dict): continue
                        _desc = str(_item.get("description", "")).strip()
                        _stat = str(_item.get("status", "")).strip()
                        if not _desc: continue
                        if not _stat:
                            if any(s in _desc for s in _CB_YES): _stat = "Yes"
                            elif any(s in _desc for s in _CB_NO): _stat = "No"
                            else: _stat = "Yes"
                        _du = _desc.upper()
                        _key = re.sub(r'[^a-z0-9_]', '',
                               re.sub(r'[\u25a0\u25aa\u2713\u2714\u2611\u221a\u25a1\u2610\u2717\u2718]','',
                                      _desc).lower().replace(' ','_'))[:40]
                        if not _key: continue
                        if any(k in _du for k in ["INDUCTION","ALLERGY","AIRWAY","PULSE",
                                "BLOOD LOSS","SITE MARK","IDENTITY","CONSENT","ANAESTHES",
                                "WARMERS","HAIR REMOVAL","IMAGING","IV ACCESS","DIATHERMY",
                                "SURGICAL PROFILE","VIROLOGY"]):
                            _sign_in[_key] = _stat
                        elif any(k in _du for k in ["TEAM INTRO","ANTIBIOTIC","DVT","VERBALLY",
                                "PROCEDURE CONFIRM","SITE CONFIRM","CRITICAL","NURSING TEAM",
                                "TIME OUT","BEFORE SKIN","STERILITY","GLYCEMIC","DIABETES",
                                "ESSENTIAL IMAGING"]):
                            _time_out[_key] = _stat
                        elif any(k in _du for k in ["INSTRUMENT","SPONGE","SPECIMEN","EQUIPMENT",
                                "SURGEON REVIEW","PROCEDURE RECORD","NEEDLE","COUNT",
                                "SIGN OUT","BEFORE PATIENT"]):
                            _sign_out[_key] = _stat
                        else:
                            _sign_in[_key] = _stat
                    if _sign_in:  result["sign_in"]  = _sign_in
                    if _time_out: result["time_out"] = _time_out
                    if _sign_out: result["sign_out"] = _sign_out

                result.pop("vitals", None)
                result.pop("time_final", None)

                # Step 1: Get OCR-based checkbox detection from PaddleOCR text.
                # _parse_ssc_from_ocr reads ■/□ symbols directly from OCR output
                # and is more reliable than Qwen for dense SSC checkbox grids.
                # Use it to supplement/correct Qwen's values.
                _ssc_ocr_text = output.get("ocr_text", ocr_text) or ocr_text
                _ocr_ssc = _parse_ssc_from_ocr(_ssc_ocr_text)

                # Step 2: Merge OCR detections INTO Qwen result.
                # Priority: OCR "Yes" or "No" overrides Qwen's empty/unknown.
                # Qwen's explicit "Yes"/"No" kept when OCR has no signal.
                for _phase in ("sign_in", "time_out", "sign_out"):
                    _ocr_phase = _ocr_ssc.get(_phase, {})
                    _qwen_phase = result.get(_phase, {})
                    if not isinstance(_qwen_phase, dict):
                        _qwen_phase = {}
                    _merged = dict(_qwen_phase)
                    for _fk, _ocr_val in _ocr_phase.items():
                        if _ocr_val in ("Yes", "No"):
                            # OCR found a clear checkbox signal — trust it
                            _merged[_fk] = _ocr_val
                    result[_phase] = _merged

                # Step 3: Normalise all values to "Yes"/"No"/"" 
                # Do NOT convert empty to "No" — empty means Qwen AND OCR
                # both couldn't determine the state (genuinely unknown).
                for _phase in ("sign_in", "time_out", "sign_out"):
                    _pd = result.get(_phase)
                    if isinstance(_pd, dict) and _pd:
                        for _fk, _fv in list(_pd.items()):
                            _pd[_fk] = normalize_checkbox(
                                _fv,
                                truthy_str="Yes",
                                falsy_str="No",
                                empty_str="",  # unknown stays blank, not forced to "No"
                            )
                        result[_phase] = _pd
                    elif not isinstance(_pd, dict) or not _pd:
                        # Phase missing entirely: add minimal defaults
                        if result.get("date") or result.get("patient_name"):
                            result[_phase] = {
                                "sign_in":  {"not_recorded": ""},
                                "time_out": {"not_recorded": ""},
                                "sign_out": {"not_recorded": ""},
                            }.get(_phase, {"not_recorded": ""})

                surgical_safety_checklists.append(strip_document_type_fields(result))
        elif document_type == "WARD TRANSFER RECORD":
            incoming = strip_document_type_fields(result)

            # Guard: skip completely empty WTR records (no transfers AND no consultant visits).
            # When Qwen processes a blank/garbled WTR page or a misclassified Regular Rx,
            # it may return empty arrays or hallucinate template-level data with no real values.
            def _wtr_has_real_data(r):
                if not isinstance(r, dict): return False
                transfers   = r.get("ward_transfers", r.get("transfers", []))
                consultants = r.get("consultant_visits", [])
                def _row_has_data(row):
                    if not isinstance(row, dict): return False
                    return any(str(v).strip() for k, v in row.items()
                               if k not in ("sno", "s_no", "sl_no") and v)
                return (any(_row_has_data(t) for t in (transfers or []))
                        or any(_row_has_data(c) for c in (consultants or [])))

            if not _wtr_has_real_data(incoming):
                print(f"  WTR: no real transfer/consultant data -- skipped (blank or misclassified page)")
                continue

            # Deduplicate: skip if this entry's core fields are identical to
            # the most recent WTR entry. Image_196 (empty back page of WTR)
            # causes Qwen to repeat Image_195's data verbatim.
            def _wtr_key(r):
                if not isinstance(r, dict): return ""
                transfers = r.get("ward_transfers", r.get("transfers",
                             r.get("consultant_visits", [])))
                if isinstance(transfers, list) and transfers:
                    first = transfers[0] if isinstance(transfers[0], dict) else {}
                    return (first.get("date","") + "|" + first.get("from_ward","") +
                            "|" + first.get("to_ward","") + "|" + first.get("patient_name",""))
                return str(sorted(r.items()))[:80]
            if ward_transfer_records and _wtr_key(incoming) == _wtr_key(ward_transfer_records[-1]):
                print(f"  WTR: duplicate entry (back-page repeat) -- skipped")
            else:
                ward_transfer_records.append(incoming)

        elif document_type == "PRE OPERATIVE CHECKLIST":
            pre_op_checklists.append(strip_document_type_fields(result))

        elif document_type == "INTRAOPERATIVE NURSING RECORD":
            intraoperative_nursing_records.append(strip_document_type_fields(result))

        elif document_type == "INVESTIGATION RECORD":
            investigation_records.append(strip_document_type_fields(result))

        elif document_type == "TREATMENT CHART":
            # Treatment Chart (KIMS/C.S/F-24):
            # - FRONT page: has "TREATMENT CHART" heading + date + drugs from sl_no 1
            # - BACK page: drugs continue from higher sl_no + Ward/Bedside section
            # - Multiple TC forms can appear (one per date/day)
            # - Empty pages (no drugs AND no nursing_procedures) are skipped
            #
            # MERGE RULES:
            #   Back page of current TC  -> merge into treatment_charts[-1]
            #   New TC front page        -> append as new entry
            #
            # A page is a FRONT PAGE if:
            #   (a) it has a date/ward header, OR
            #   (b) its first drug sl_no is "1" or "01"
            # A page is a BACK PAGE if:
            #   (a) no date AND no ward, AND
            #   (b) first drug sl_no > 1 (continuation numbering), OR drugs list is empty
            #       but nursing_procedures / fluid_balance are present

            if not isinstance(result, dict):
                continue

            # Skip completely empty pages
            _tc_drugs    = result.get("drugs", [])
            _tc_nursing  = result.get("nursing_procedures", [])
            _tc_fluid    = result.get("fluid_balance", {}) or {}
            _tc_notes    = str(result.get("notes", "") or "").strip()
            _has_drugs     = isinstance(_tc_drugs, list) and any(
                isinstance(d, dict) and d.get("drug_name", "").strip()
                for d in _tc_drugs)
            _has_nursing   = isinstance(_tc_nursing, list) and any(
                isinstance(n, dict) and n.get("name", "").strip()
                for n in _tc_nursing)
            _has_fluid     = isinstance(_tc_fluid, dict) and any(
                str(v).strip() for v in _tc_fluid.values() if v)
            _has_notes     = bool(_tc_notes)

            if not (_has_drugs or _has_nursing or _has_fluid or _has_notes):
                print(f"  TREATMENT CHART: empty page (no drugs/procedures/fluid/notes) -- skipped")
                continue

            # Determine if this is a FRONT PAGE or BACK PAGE
            _tc_date  = str(result.get("date",  "") or "").strip()
            _tc_ward  = str(result.get("ward",  "") or "").strip()
            _has_header = bool(_tc_date or _tc_ward)

            # Check first drug sl_no
            _first_sl = ""
            if isinstance(_tc_drugs, list):
                for _d in _tc_drugs:
                    if isinstance(_d, dict) and _d.get("drug_name", "").strip():
                        _first_sl = str(_d.get("sl_no", "") or "").strip()
                        break
            _starts_from_1 = _first_sl in ("1", "01", "1.", "01.")
            _is_continuation_sl = (bool(_first_sl) and
                                   not _starts_from_1 and
                                   _first_sl.isdigit() and
                                   int(_first_sl) > 1)

            _is_front_page = _has_header or _starts_from_1
            _is_back_page  = (not _has_header and
                              (_is_continuation_sl or not _has_drugs))

            incoming = strip_document_type_fields(result)

            if treatment_charts and _is_back_page:
                # Merge back page into the most recent front page entry
                last = treatment_charts[-1]
                if isinstance(last, dict):
                    if _has_drugs:
                        last["drugs"] = list(last.get("drugs", []) or []) + list(_tc_drugs)
                    if _has_nursing:
                        last["nursing_procedures"] = (
                            list(last.get("nursing_procedures", []) or []) +
                            list(_tc_nursing))
                    if _has_fluid:
                        last["fluid_balance"] = _tc_fluid
                    if _has_notes and not last.get("notes"):
                        last["notes"] = _tc_notes
                    treatment_charts[-1] = last
                    print(f"  TREATMENT CHART: back-page merged into previous entry")
                else:
                    treatment_charts.append(incoming)
            elif treatment_charts and not _is_front_page:
                # Ambiguous (no header, sl_no not clearly front or back) --
                # check date: same date or empty -> merge, different date -> new
                last = treatment_charts[-1]
                if isinstance(last, dict):
                    last_date = last.get("date", "")
                    if not _tc_date or _tc_date == last_date:
                        # Merge as continuation
                        if _has_drugs:
                            last["drugs"] = list(last.get("drugs", []) or []) + list(_tc_drugs)
                        if _has_nursing:
                            last["nursing_procedures"] = (
                                list(last.get("nursing_procedures", []) or []) +
                                list(_tc_nursing))
                        if _has_fluid:
                            last["fluid_balance"] = _tc_fluid
                        if _has_notes and not last.get("notes"):
                            last["notes"] = _tc_notes
                        treatment_charts[-1] = last
                    else:
                        treatment_charts.append(incoming)
                else:
                    treatment_charts.append(incoming)
            else:
                # Front page (or first TC ever) -> new entry
                treatment_charts.append(incoming)

        elif document_type in ("INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT"):
            investigation_result_charts.append(strip_document_type_fields(result))

        elif document_type == "GENERAL":
            result_keys = set(result.keys()) if isinstance(result, dict) else set()

            nia_signals = {"blood_pressure","spo2","heart_rate","orientation_to_patient",
                           "sleeping_pattern","bowel","bladder","ability_to_eat","speech"}
            if result_keys & nia_signals or (
                isinstance(result.get("vitals"), dict) and
                result.get("vitals",{}).get("blood_pressure")
            ):
                normalized = _normalize_nursing_initial_assessment(result)
                nursing_initial_assessments.append(
                    strip_document_type_fields(normalized))

            elif "grbs_readings" in result_keys or "grbs_value" in str(result)[:200]:
                grbs_charts.append(strip_document_type_fields(result))

            elif "care_plans" in result_keys:
                result = _normalize_nursing_care_plan(result)
                nursing_care_plans.append(strip_document_type_fields(result))

            elif "progress_notes" in result_keys:
                result = _normalize_nurse_progress(result)
                nurse_progress_notes.append(strip_document_type_fields(result))

            else:
                print(f"    GENERAL with keys {list(result_keys)[:5]} -- dropped")

    # =========================================================================
    # MERGE + DEDUP + STRIP
    # =========================================================================

    print(f"\n    PRE-MERGE: {len(death_summaries)} DS pages:")
    for _i, _d in enumerate(death_summaries):
        _c = str(_d.get("course_in_hospital","") or "").strip()
        print(f"      DS[{_i}]: course={len(_c)} chars | '{_c[:60]}'")

    if len(death_summaries) > 1:
        death_summaries = _apply_cross_page_continuation(
            death_summaries, _ds_ocr_texts)

    print(f"\n    POST-CROSSPAGE:")
    for _i, _d in enumerate(death_summaries):
        _c = str(_d.get("course_in_hospital","") or "").strip()
        print(f"      DS[{_i}]: course={len(_c)} chars | '{_c[:60]}'")

    death_summaries             = merge_death_summaries(death_summaries)
    if death_summaries:
        _mc = str(death_summaries[0].get("course_in_hospital","") or "").strip()
        print(f"    After merge_death_summaries: course = {len(_mc)} chars")
    prescriptions               = deduplicate_prescriptions(prescriptions)

    death_summaries             = [strip_empty(x) for x in death_summaries]
    death_summaries             = _merge_death_summaries(death_summaries)

    for _ds in death_summaries:
        if not isinstance(_ds, dict): continue
        _op = _ds.get("operative_details")
        if not isinstance(_op, dict) or not _op: continue

        _surgery = str(_op.get("surgery", "") or "").strip()
        _surg_date = str(_op.get("surgery_date", "") or
                         _op.get("surgery_date_time", "") or
                         _op.get("date_of_surgery", "") or "").strip()
        _findings = str(_op.get("findings", "") or "").strip()
        _procedure = str(_op.get("procedure_notes", "") or "").strip()
        _op_diag = str(_op.get("operation_diagnosis", "") or "").strip()

        if _surgery and not _surg_date and not _findings and not _procedure and not _op_diag:
            _op.pop("surgery", None)
            _op.pop("surgery_date", None)
            _op.pop("surgery_date_time", None)
            _op.pop("date_of_surgery", None)

        for _date_key in ("surgery_date", "surgery_date_time", "date_of_surgery"):
            if _date_key in _op and not str(_op.get(_date_key, "") or "").strip():
                _op.pop(_date_key, None)

        _op_clean = {k: v for k, v in _op.items() if v and str(v).strip()}
        if _op_clean:
            _ds["operative_details"] = _op_clean
        else:
            _ds.pop("operative_details", None)

    import re as _re_cons
    for _ds in death_summaries:
        if not isinstance(_ds, dict): continue
        _cons = _ds.get("consultants") or []
        if not isinstance(_cons, list): continue
        _seen_cons = set()
        _deduped = []
        for _c in _cons:
            if not isinstance(_c, dict): continue
            _name = str(_c.get("name", "") or "").strip()
            if not _name: continue
            _has_title = bool(_re_cons.match(
                r'(?:Dr\.?|DR\.?|Prof\.?|PROF\.?|Mr\.?|MR\.?)\s+\w', _name))
            _all_caps_name = bool(_re_cons.match(r'[A-Z][A-Z\s\.]+$', _name))
            if not _has_title and not _all_caps_name:
                continue
            _norm = _re_cons.sub(r'(?i)^(?:Dr\.?|DR\.?|Prof\.?)\s*', '', _name)
            _norm = _re_cons.sub(r'[^\w]', '', _norm).upper()
            if _norm and _norm not in _seen_cons:
                _seen_cons.add(_norm)
                _deduped.append(_c)
        _ds["consultants"] = _deduped

    prescriptions               = [strip_empty(x) for x in prescriptions]
    doctor_notes                = [strip_empty(x) for x in doctor_notes]
    nurse_progress_notes        = [strip_empty(x) for x in nurse_progress_notes]
    nursing_care_plans          = [strip_empty(x) for x in nursing_care_plans]
    ventilator_bundles          = [strip_empty(x) for x in ventilator_bundles]
    nursing_initial_assessments = [strip_empty(x) for x in nursing_initial_assessments]
    nursing_initial_assessments = _merge_nursing_assessments(nursing_initial_assessments)

    if death_summaries and nursing_initial_assessments:
        ds_pd = next((d.get("patient_details",{}) for d in death_summaries
                      if isinstance(d, dict)), {})
        ds_ip  = _as_str(ds_pd.get("ip_no","") or ds_pd.get("ip_number",""))
        ds_umr = _as_str(ds_pd.get("umr_no","") or ds_pd.get("umr_number",""))
        if ds_ip or ds_umr:
            def _same_patient(nia_rec):
                pd = nia_rec.get("patient_details",{}) if isinstance(nia_rec, dict) else {}
                if not isinstance(pd, dict): return True
                nia_ip  = _as_str(pd.get("ip_no","") or pd.get("ip_number",""))
                nia_umr = _as_str(pd.get("umr_no","") or pd.get("umr_number",""))
                if ds_ip  and nia_ip  and ds_ip  != nia_ip:  return False
                if ds_umr and nia_umr and ds_umr != nia_umr: return False
                return True
            before = len(nursing_initial_assessments)
            nursing_initial_assessments = [r for r in nursing_initial_assessments
                                           if _same_patient(r)]
            if len(nursing_initial_assessments) < before:
                print(f"  Removed {before - len(nursing_initial_assessments)} "
                      f"NIA record(s) from different patient")

    nursing_notes               = [strip_empty(x) for x in nursing_notes]
    lab_reports                 = [strip_empty(x) for x in lab_reports]

    def _merge_lab_continuations(reports: list) -> list:
        if not reports:
            return reports
        all_sections = []
        for report in reports:
            if isinstance(report, dict):
                for sec in report.get("lab_sections", []):
                    if isinstance(sec, dict):
                        all_sections.append(sec)
        if not all_sections:
            return reports
        merged = []
        for sec in all_sections:
            is_cont = sec.pop("_continuation", False)
            if is_cont and merged:
                target = None
                for prev in reversed(merged):
                    if prev.get("section_type") == sec.get("section_type"):
                        target = prev
                        break
                if target is None and merged:
                    target = merged[-1]
                if target is not None:
                    target["parameters"] = (
                        target.get("parameters", []) + sec.get("parameters", []))
                    continue
            merged.append(sec)
        if not merged:
            return reports
        return [{"lab_sections": merged}]

    lab_reports                   = _merge_lab_continuations(lab_reports)
    iv_infusion_charts            = [strip_empty(x) for x in iv_infusion_charts]

    def _resolve_iv_dates(charts: list, anchor_year: int) -> list:
        def _fix_year(date_str: str) -> str:
            if not date_str:
                return date_str
            m = re.match(r'^(\d{1,2})([-/])(\d{1,2})([-/])(\d{2})$', date_str.strip())
            if not m:
                return date_str
            day, sep1, mon, sep2, yy = m.groups()
            best_year = anchor_year
            best_diff = abs(int("20" + yy) - anchor_year)
            for candidate in [anchor_year, anchor_year + 1]:
                diff = abs(int("20" + yy) - candidate)
                if diff < best_diff:
                    best_diff = diff
                    best_year = candidate
            new_date = f"{day}{sep1}{mon}{sep2}{best_year}"
            if new_date != date_str:
                print(f"    IV date resolved: {repr(date_str)} -> {repr(new_date)}")
            return new_date

        def _fix_obj(obj):
            if isinstance(obj, dict):
                return {k: _fix_obj(v) for k, v in obj.items()}
            elif isinstance(obj, list):
                return [_fix_obj(i) for i in obj]
            elif isinstance(obj, str):
                return _fix_year(obj)
            return obj

        return [_fix_obj(chart) for chart in charts]

    if iv_infusion_charts and death_summaries:
        _anchor_ds = death_summaries[0] if death_summaries else {}
        _anchor_pd = _anchor_ds.get("patient_details", {}) if isinstance(_anchor_ds, dict) else {}
        _anchor_date = str(_anchor_pd.get("admission_date", "") or
                           _anchor_pd.get("death_date_time", "")).strip()
        _anchor_m = re.search(r'(\d{4})', _anchor_date)
        _anchor_year = int(_anchor_m.group(1)) if _anchor_m else int(__import__("datetime").datetime.now().year)
        iv_infusion_charts = _resolve_iv_dates(iv_infusion_charts, _anchor_year)

    grbs_charts                   = [strip_empty(x) for x in grbs_charts]
    preanesthetic_evaluations     = [strip_empty(x) for x in preanesthetic_evaluations]
    anaesthesia_records           = [strip_empty(x) for x in anaesthesia_records]
    hemodialysis_charts           = [strip_empty(x) for x in hemodialysis_charts]
    rt_feed_charts                = [strip_empty(x) for x in rt_feed_charts]
    intensive_care_charts         = [strip_empty(x) for x in intensive_care_charts]
    iabp_charts                   = [strip_empty(x) for x in iabp_charts]
    cardio_pulmonary_rehab        = [strip_empty(x) for x in cardio_pulmonary_rehab]
    family_counselling            = [strip_empty(x) for x in family_counselling]
    blood_transfusion_records     = [strip_empty(x) for x in blood_transfusion_records]
    regular_prescriptions         = [strip_empty(x) for x in regular_prescriptions]
    drug_prescription_records     = [strip_empty(x) for x in drug_prescription_records]
    ecg_reports                   = [strip_empty(x) for x in ecg_reports]
    surgical_safety_checklists    = [strip_empty(x) for x in surgical_safety_checklists]
    ward_transfer_records             = [strip_empty(x) for x in ward_transfer_records]
    pre_op_checklists                 = [strip_empty(x) for x in pre_op_checklists]
    intraoperative_nursing_records    = [strip_empty(x) for x in intraoperative_nursing_records]
    investigation_records             = [strip_empty(x) for x in investigation_records]
    treatment_charts                  = [strip_empty(x) for x in treatment_charts]

    doctor_notes = _merge_doctor_notes([strip_empty(x) for x in doctor_notes])
    investigation_result_charts       = [strip_empty(x) for x in investigation_result_charts]

    grbs_charts = _merge_grbs_charts(grbs_charts)

    # =========================================================================
    # FINAL JSON
    # =========================================================================

    final_json = {
        "death_summaries":              death_summaries,
        "prescriptions":                prescriptions,
        "doctor_notes":                 doctor_notes,
        "nurse_progress_notes":         nurse_progress_notes,
        "nursing_care_plans":           nursing_care_plans,
        "ventilator_bundles":           ventilator_bundles,
        "nursing_initial_assessments":  nursing_initial_assessments,
        "nursing_notes":                nursing_notes,
        "lab_reports":                  lab_reports,
        "iv_infusion_charts":           iv_infusion_charts,
        "grbs_charts":                  grbs_charts,
        "preanesthetic_evaluations":    preanesthetic_evaluations,
        "anaesthesia_records":          anaesthesia_records,
        "hemodialysis_charts":          hemodialysis_charts,
        "rt_feed_charts":               rt_feed_charts,
        "intensive_care_charts":        intensive_care_charts,
        "iabp_charts":                  iabp_charts,
        "cardio_pulmonary_rehab":       cardio_pulmonary_rehab,
        "family_counselling":           family_counselling,
        "blood_transfusion_records":    blood_transfusion_records,
        "regular_prescriptions":        regular_prescriptions,
        "drug_prescription_records":    drug_prescription_records,
        "ecg_reports":                  ecg_reports,
        "surgical_safety_checklists":   surgical_safety_checklists,
        "ward_transfer_records":        ward_transfer_records,
        "pre_op_checklists":            pre_op_checklists,
        "intraoperative_nursing_records": intraoperative_nursing_records,
        "investigation_result_charts":  investigation_result_charts,
        "investigation_records":        investigation_records,
        "treatment_charts":             treatment_charts,
    }

    print("\n-- Extraction Summary --")
    for key, val in final_json.items():
        count = len(val) if isinstance(val, list) else (1 if val else 0)
        if count > 0:
            if key == "prescriptions":
                rx_nums = [str(x.get("prescription_number","?")) for x in val if isinstance(x, dict)]
                print(f"  {key}: {count} item(s) -- Rx# {rx_nums}")
            else:
                print(f"  {key}: {count}")
    print(f"-- End of summary --\n")

    print("\n Saving JSON...")
    json_path = storage_service.save_json(final_json)
    print(f"-> {json_path}")

    from datetime import datetime as _dt
    import os as _os

    _ds_list = final_json.get("death_summaries", [])
    _ds      = _ds_list[0] if _ds_list else {}
    _pd      = _ds.get("patient_details", {}) if isinstance(_ds, dict) else {}
    _ip      = str(_pd.get("ip_no", "") or _pd.get("ip_number", "")).strip()
    _name    = str(_pd.get("patient_name", "")).strip()

    _safe_name = re.sub(r'[^\w\s-]', '', _name).replace(' ', '_')[:30]
    _ts        = _dt.now().strftime("%Y%m%d_%H%M%S")
    if _ip:
        _pdf_filename = f"{_ip}_{_safe_name}_{_ts}.pdf" if _safe_name else f"{_ip}_{_ts}.pdf"
    else:
        _pdf_filename = f"case_sheet_{_safe_name}_{_ts}.pdf" if _safe_name else f"case_sheet_{_ts}.pdf"

    _pdf_dir  = _os.path.join(_os.path.dirname(json_path), "..", "pdf") \
                    if json_path else "output/pdf"
    _pdf_dir  = _os.path.abspath(_pdf_dir)
    _os.makedirs(_pdf_dir, exist_ok=True)
    pdf_path  = _os.path.join(_pdf_dir, _pdf_filename)

    try:
        generate_case_sheet_pdf(final_json, pdf_path)
    except Exception as e:
        print(f"PDF ERROR: {e}")
        traceback.print_exc()

    print(f"\n{'='*60}")
    print("Pipeline complete!")
    print(f"{'='*60}\n")
    return final_json


# =============================================================================
# ENTRY
# =============================================================================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--input_folder", default=r"D:\MDT-MRD Project\input_images")
    args = parser.parse_args()
    process_folder(args.input_folder)
