"""
app/mdt/loinc_coder.py

Maps lab analyte names (from your existing _parse_lab_sections_from_ocr /
Qwen LAB REPORT output) to LOINC codes.

Supports TWO CSV formats automatically:

  1. Simple format (what this module originally expected):
     columns: analyte_name, loinc_code, loinc_display

  2. Official LOINC release table format (Regenstrief's "Loinc.csv"):
     columns include: LOINC_NUM, COMPONENT, LONG_COMMON_NAME, SHORTNAME,
     RELATEDNAMES2

Graceful degradation: if the CSV is missing, or its columns don't match
either known format, this logs a warning and returns lab_sections
unchanged (loinc_code left empty) - never raises, never blocks your
pipeline.

--------------------------------------------------------------------
CHANGELOG (fix for TSH / eGFR / Blood Urea / etc. returning unmatched):

Root cause: the original _load_official_loinc_format only indexed
LONG_COMMON_NAME / SHORTNAME / COMPONENT, and code_analyte() required
either an EXACT normalized-string match or a difflib fuzzy match on
the *whole string*. Abbreviations like "TSH" or "eGFR" never appear
verbatim in those columns (official LOINC component for TSH is
"Thyrotropin"), and whole-string fuzzy matching between a short
abbreviation and a long clinical name produces a low ratio even when
conceptually correct - so both matching paths failed silently.

Fix:
  1. Also index RELATEDNAMES2 (semicolon-separated synonym list) -
     this is where LOINC actually stores abbreviations like "TSH",
     "BUN", "eGFR".
  2. Added a curated ABBREVIATION_MAP for common hospital lab
     shorthand as a fast, safe first pass (clinical codes shouldn't
     rely solely on fuzzy string matching).
  3. code_analyte() now tries, in order: exact match -> abbreviation
     map expansion -> fuzzy match on raw name -> fuzzy match on
     abbreviation candidates.
--------------------------------------------------------------------
"""

from __future__ import annotations

import csv
import os
import re
from difflib import get_close_matches
from typing import Optional

# NOTE ON PATH DEPTH: this file lives at app/mdt/loinc_coder.py.
# Project root is 2 levels up from here (mdt -> app -> project root).
# If you move this file again, update the number of ".." accordingly, or
# just set the LOINC_KB_CSV_PATH environment variable directly - that
# always takes priority and ignores this calculation entirely.
LOINC_KB_CSV_PATH = os.getenv(
    "LOINC_KB_CSV_PATH",
    os.path.join(os.path.dirname(__file__), "..", "..",
                 "data", "loinc_kb", "Loinc.csv"),
)

_loinc_index: Optional[dict] = None  # lazy-loaded, cached across calls

# Curated synonym map for common hospital lab abbreviations that don't
# appear verbatim in LONG_COMMON_NAME/SHORTNAME/COMPONENT. Left side must
# be what _normalize_analyte_name() would produce from the raw OCR/Qwen
# parameter name. Right side = search terms tried in priority order.
# Extend this as you discover more misses in your case sheets.
ABBREVIATION_MAP: dict[str, list[str]] = {
    "hb": ["hemoglobin"],
    "hgb": ["hemoglobin"],
    "wbc": ["leukocytes"],
    "rbc": ["erythrocytes"],
    "plt": ["platelets"],
    "pt": ["prothrombin time"],
    "inr": ["inr"],
    "aptt": ["aptt"],
    "ptt": ["aptt"],
    "hco3": ["bicarbonate"],
    "ca": ["calcium"],
    "mg": ["magnesium"],
    "phos": ["phosphate"],
    "ggt": ["gamma glutamyl transferase"],
    "hba1c": ["hemoglobin a1c"],
    "crp": ["c reactive protein"],
    "esr": ["erythrocyte sedimentation rate"],
    "ft4": ["thyroxine free"],
    "ft3": ["triiodothyronine free"],
    "fbs": ["glucose fasting"],
    "ppbs": ["glucose postprandial"],
}


# --------------------------------------------------------------------
# VERIFIED OVERRIDES for common hospital chemistry/hematology panel
# tests. Checked BEFORE the generic scored search below.
#
# Why this exists: the official LOINC release has ~300,000 rows (every
# specimen type x method for every analyte). Generic synonym/scoring
# search over that volume can still land on a coincidental string
# collision with an unrelated test - e.g. a kidney-stone infrared-
# spectroscopy panel is literally named "Bilirubin/Total", which
# normalizes to the same string as "Total Bilirubin" and out-scored the
# real liver-panel test on a technicality. For a clinical pipeline, a
# small hand-verified table for the common, well-known panel is safer
# and fully auditable (cross-check any code here at https://loinc.org)
# than trusting string search alone. Extend this table first whenever
# you find a wrong or missing code for a common parameter; only fall
# back to tuning the generic search for rare/unusual document types.
#
# Each value verified against LOINC.org / the official release:
# Component, System=Ser/Plas (unless noted), Status=ACTIVE.
VERIFIED_LOINC_OVERRIDES: dict[str, dict] = {
    "creatinine": {"loinc_code": "2160-0", "loinc_display": "Creatinine [Mass/volume] in Serum or Plasma"},
    "egfr": {"loinc_code": "62238-1", "loinc_display": "Glomerular filtration rate [Volume Rate/Area] in Serum, Plasma or Blood by Creatinine-based formula (CKD-EPI)/1.73 sq M"},
    "gfr": {"loinc_code": "62238-1", "loinc_display": "Glomerular filtration rate [Volume Rate/Area] in Serum, Plasma or Blood by Creatinine-based formula (CKD-EPI)/1.73 sq M"},
    "tsh": {"loinc_code": "3016-3", "loinc_display": "Thyrotropin [Units/volume] in Serum or Plasma"},
    "blood urea": {"loinc_code": "3094-0", "loinc_display": "Urea nitrogen [Mass/volume] in Serum or Plasma"},
    "bun": {"loinc_code": "3094-0", "loinc_display": "Urea nitrogen [Mass/volume] in Serum or Plasma"},
    "urea": {"loinc_code": "3094-0", "loinc_display": "Urea nitrogen [Mass/volume] in Serum or Plasma"},
    "sodium": {"loinc_code": "2951-2", "loinc_display": "Sodium [Moles/volume] in Serum or Plasma"},
    "na": {"loinc_code": "2951-2", "loinc_display": "Sodium [Moles/volume] in Serum or Plasma"},
    "potassium": {"loinc_code": "2823-3", "loinc_display": "Potassium [Moles/volume] in Serum or Plasma"},
    "k": {"loinc_code": "2823-3", "loinc_display": "Potassium [Moles/volume] in Serum or Plasma"},
    "chloride": {"loinc_code": "2075-0", "loinc_display": "Chloride [Moles/volume] in Serum or Plasma"},
    "cl": {"loinc_code": "2075-0", "loinc_display": "Chloride [Moles/volume] in Serum or Plasma"},
    "random plasma glucose": {"loinc_code": "2345-7", "loinc_display": "Glucose [Mass/volume] in Serum or Plasma"},
    "rbs": {"loinc_code": "2345-7", "loinc_display": "Glucose [Mass/volume] in Serum or Plasma"},
    "glucose": {"loinc_code": "2345-7", "loinc_display": "Glucose [Mass/volume] in Serum or Plasma"},
    "total bilirubin": {"loinc_code": "1975-2", "loinc_display": "Bilirubin.total [Mass/volume] in Serum or Plasma"},
    "t bil": {"loinc_code": "1975-2", "loinc_display": "Bilirubin.total [Mass/volume] in Serum or Plasma"},
    "direct bilirubin": {"loinc_code": "1968-7", "loinc_display": "Bilirubin.direct [Mass/volume] in Serum or Plasma"},
    "d bil": {"loinc_code": "1968-7", "loinc_display": "Bilirubin.direct [Mass/volume] in Serum or Plasma"},
    "indirect bilirubin": {"loinc_code": "1971-1", "loinc_display": "Bilirubin.indirect [Mass/volume] in Serum or Plasma"},
    "i bil": {"loinc_code": "1971-1", "loinc_display": "Bilirubin.indirect [Mass/volume] in Serum or Plasma"},
    "alkaline phosphatase": {"loinc_code": "6768-6", "loinc_display": "Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma"},
    "alp": {"loinc_code": "6768-6", "loinc_display": "Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma"},
    "alk phos": {"loinc_code": "6768-6", "loinc_display": "Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma"},
    "alt": {"loinc_code": "1742-6", "loinc_display": "Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma"},
    "sgpt": {"loinc_code": "1742-6", "loinc_display": "Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma"},
    "ast": {"loinc_code": "1920-8", "loinc_display": "Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma"},
    "sgot": {"loinc_code": "1920-8", "loinc_display": "Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma"},
    "total protein": {"loinc_code": "2885-2", "loinc_display": "Protein [Mass/volume] in Serum or Plasma"},
    "t protein": {"loinc_code": "2885-2", "loinc_display": "Protein [Mass/volume] in Serum or Plasma"},
    "protein": {"loinc_code": "2885-2", "loinc_display": "Protein [Mass/volume] in Serum or Plasma"},
    "albumin": {"loinc_code": "1751-7", "loinc_display": "Albumin [Mass/volume] in Serum or Plasma"},
    "globulin": {"loinc_code": "10834-0", "loinc_display": "Globulin [Mass/volume] in Serum by calculation"},
    "a g ratio": {"loinc_code": "1759-0", "loinc_display": "Albumin/Globulin [Mass Ratio] in Serum or Plasma"},
    "ag ratio": {"loinc_code": "1759-0", "loinc_display": "Albumin/Globulin [Mass Ratio] in Serum or Plasma"},
}


def _apply_overrides(entry: dict) -> dict:
    return {"loinc_code": entry["loinc_code"], "loinc_display": entry["loinc_display"]}


def _normalize_analyte_name(name: str) -> str:
    name = name.strip().lower()
    # Replace punctuation with a space (not delete it) so "Bilirubin.total"
    # normalizes to "bilirubin total", not the fused "bilirubintotal".
    # Fusing words this way was silently breaking every LOINC COMPONENT
    # name that uses "." as a sub-component separator (a very common
    # official LOINC naming convention: Bilirubin.total, Bilirubin.direct,
    # Creatinine.renal clearance, etc.)
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    name = re.sub(r"\s+", " ", name)
    return name.strip()


def _load_loinc_index() -> dict:
    global _loinc_index
    if _loinc_index is not None:
        return _loinc_index

    _loinc_index = {}
    resolved_path = os.path.abspath(LOINC_KB_CSV_PATH)

    if not os.path.exists(resolved_path):
        print(f"  [loinc_coder] WARNING: LOINC KB not found at "
              f"{resolved_path} - LOINC coding will be skipped "
              f"(lab_sections returned unchanged).")
        return _loinc_index

    with open(resolved_path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []

        if "analyte_name" in fieldnames and "loinc_code" in fieldnames:
            _load_simple_format(reader)
        elif "LOINC_NUM" in fieldnames:
            _load_official_loinc_format(reader)
        else:
            print(f"  [loinc_coder] WARNING: {resolved_path} has unrecognized "
                  f"columns ({fieldnames[:6]}...) - expected either "
                  f"'analyte_name,loinc_code,loinc_display' or the official "
                  f"LOINC release columns ('LOINC_NUM', 'COMPONENT', "
                  f"'LONG_COMMON_NAME', ...). LOINC coding will be skipped.")
            return _loinc_index

    print(f"  [loinc_coder] Loaded {len(_loinc_index)} LOINC entries from "
          f"{resolved_path}")
    return _loinc_index


def _load_simple_format(reader: csv.DictReader) -> None:
    for row in reader:
        key = _normalize_analyte_name(row.get("analyte_name", ""))
        if key:
            _loinc_index[key] = {
                "loinc_code": row.get("loinc_code", "").strip(),
                "loinc_display": row.get("loinc_display", "").strip(),
            }


# The official LOINC release has ~300,000 rows - one for essentially every
# specimen type and method for every analyte (Creatinine alone has dozens:
# serum, venous blood, urine, dialysis fluid, 24hr urine, CSF...). Naively
# indexing "first row wins" per name is unsafe: it can pick a dialysis-fluid
# or tissue-immunostain variant over the routine serum/plasma chemistry
# test, or even collide two unrelated tests that happen to share letters
# (e.g. "eGFR" the renal-function test vs "EGFR" the cancer biomarker gene).
#
# LOINC itself provides the disambiguation signal: COMMON_TEST_RANK /
# COMMON_ORDER_RANK are Regenstrief's real-world order-frequency rankings
# (lower number = more commonly ordered; blank/0 = not in the common list).
# We combine that with SYSTEM (prefer serum/plasma/blood over urine/stool/
# tissue/dialysate for a routine hospital lab panel), STATUS (prefer
# ACTIVE), and CLASS (prefer chemistry/hematology/etc. over pathology or
# molecular-genetics classes) to score every candidate row per name, and
# keep only the best-scoring one.
_PREFERRED_SYSTEMS = {
    "ser/plas", "ser", "plas", "bld", "blda", "bldc", "bldv", "bldco",
    "ser/plas/bld", "plas/bld", "bld/ser/plas",
}
_PREFERRED_CLASSES_PREFIXES = (
    "chem", "hem", "coag", "drug/tox", "serol", "ua", "endo", "chal",
)
_DEPRIORITIZED_STATUS = {"DISCOURAGED", "DEPRECATED"}


def _score_row(row: dict) -> float:
    score = 0.0

    rank_raw = (row.get("COMMON_TEST_RANK") or "").strip()
    order_rank_raw = (row.get("COMMON_ORDER_RANK") or "").strip()
    try:
        rank = int(rank_raw) if rank_raw else 0
    except ValueError:
        rank = 0
    try:
        order_rank = int(order_rank_raw) if order_rank_raw else 0
    except ValueError:
        order_rank = 0
    # COMMON_TEST_RANK (observation-level popularity) is the primary
    # signal. COMMON_ORDER_RANK (standalone-order popularity) is only a
    # light tiebreaker - panel components like Sodium/Chloride/Creatinine
    # are usually ordered as part of a panel (e.g. BMP/CMP) rather than
    # individually, so they often have ORDER_RANK=0 despite being
    # extremely common observations. Weighting ORDER_RANK too heavily
    # previously caused less-common, individually-orderable variants
    # (e.g. urine Chloride) to outscore the correct routine serum test.
    if rank > 0:
        score += max(0, 100000 - rank)
    if order_rank > 0:
        score += max(0, 2000 - order_rank) * 0.01

    system = (row.get("SYSTEM") or "").strip().lower()
    if system in _PREFERRED_SYSTEMS:
        score += 500

    status = (row.get("STATUS") or "").strip().upper()
    if status == "ACTIVE":
        score += 200
    elif status in _DEPRIORITIZED_STATUS:
        score -= 2000

    class_val = (row.get("CLASS") or "").strip().lower()
    if class_val.startswith(_PREFERRED_CLASSES_PREFIXES):
        score += 100

    order_obs = (row.get("ORDER_OBS") or "").strip().lower()
    if order_obs in ("order", "both"):
        score += 50

    return score


def _load_official_loinc_format(reader: csv.DictReader) -> None:
    """
    Indexes the official LOINC release table by LONG_COMMON_NAME, SHORTNAME,
    COMPONENT, AND RELATEDNAMES2 (semicolon-separated synonyms - this is
    where abbreviations like "TSH", "BUN", "eGFR" actually live), since lab
    report parameter names vary in which of these they resemble most.

    When multiple rows produce the same normalized name (very common in the
    full release - see module-level comment above), the best-scoring row
    wins via _score_row(), not just whichever row happened to appear first
    in the file. Primary columns (COMPONENT/SHORTNAME/LONG_COMMON_NAME)
    are also preferred over RELATEDNAMES2 synonym hits when scores tie,
    since related-names are looser, broader synonyms shared across rows.
    """
    # key -> (best_score, source_priority, entry)
    best: dict[str, tuple] = {}

    def _consider(key: str, entry: dict, score: float, source_priority: int) -> None:
        if not key:
            return
        current = best.get(key)
        if current is None:
            best[key] = (score, source_priority, entry)
            return
        cur_score, cur_priority, _ = current
        if (source_priority, score) > (cur_priority, cur_score):
            best[key] = (score, source_priority, entry)

    for row in reader:
        code = row.get("LOINC_NUM", "").strip()
        if not code:
            continue
        long_name = row.get("LONG_COMMON_NAME", "").strip()
        short_name = row.get("SHORTNAME", "").strip()
        component = row.get("COMPONENT", "").strip()
        related = row.get("RELATEDNAMES2", "").strip()
        display = long_name or short_name or component

        entry = {"loinc_code": code, "loinc_display": display}
        row_score = _score_row(row)

        # Primary columns: source_priority=1 (wins over RELATEDNAMES2 ties)
        for candidate_name in (long_name, short_name, component):
            _consider(_normalize_analyte_name(candidate_name), entry, row_score, 1)

        # RELATEDNAMES2: semicolon-separated synonym list, includes common
        # abbreviations (e.g. "TSH", "BUN"). source_priority=0 (loses ties
        # against a primary-column match, but still scored against other
        # RELATEDNAMES2 hits from different rows for the same synonym).
        if related:
            for synonym in related.split(";"):
                _consider(_normalize_analyte_name(synonym), entry, row_score, 0)

    for key, (_score, _priority, entry) in best.items():
        _loinc_index[key] = entry


# Clinically-distinguishing modifier words. If the analyte name contains
# one of these, a fuzzy match is only accepted if the matched LOINC entry
# has the SAME modifier (or neither has one). Without this guard, fuzzy
# string similarity happily matches "Indirect Bilirubin" to "Direct
# Bilirubin" (they share nearly every character) even though these are
# clinically distinct tests with different reference ranges. Never trust
# fuzzy matching alone across a direct/indirect, total/free, or
# bound/unbound distinction.
_SAFETY_MODIFIERS = ["direct", "indirect", "total", "free", "bound", "unbound"]


def _modifier_words(key: str) -> frozenset:
    tokens = set(key.split())
    return frozenset(m for m in _SAFETY_MODIFIERS if m in tokens)


def _fuzzy_lookup(index: dict, key: str) -> Optional[dict]:
    query_mods = _modifier_words(key)
    # Pull several candidates, not just the top one, so we can skip past
    # any that fail the modifier-safety check.
    close = get_close_matches(key, index.keys(), n=5, cutoff=0.85)
    for candidate_key in close:
        if _modifier_words(candidate_key) == query_mods:
            return index[candidate_key]
    return None


def _split_slash_candidates(raw_name: str) -> list[str]:
    """
    Handles compound report labels like "SGPT/ALT" or "SGOT/AST" where the
    lab prints two synonymous abbreviations joined by a slash. Splitting
    lets us match on either half. NOT used for things like "A/G Ratio",
    which already resolves via an explicit RELATEDNAMES2/abbreviation
    entry for the whole compound term before this ever runs.
    """
    if "/" not in raw_name:
        return []
    parts = [p.strip() for p in raw_name.split("/") if p.strip()]
    return parts if len(parts) > 1 else []


def code_analyte(analyte_name: str, llm_fallback=None) -> dict:
    """
    Returns {"loinc_code": str, "loinc_display": str, "coding_confidence": str}
    coding_confidence is one of:
      "exact", "abbreviation", "fuzzy", "fuzzy_abbreviation", "llm", "unmatched"
    """
    index = _load_loinc_index()
    if not index:
        return {"loinc_code": "", "loinc_display": "", "coding_confidence": "unmatched"}

    key = _normalize_analyte_name(analyte_name)

    # 0. Verified override table for common panel tests - see comment on
    #    VERIFIED_LOINC_OVERRIDES for why this runs before generic search.
    if key in VERIFIED_LOINC_OVERRIDES:
        return {**_apply_overrides(VERIFIED_LOINC_OVERRIDES[key]), "coding_confidence": "verified"}
    for part in _split_slash_candidates(analyte_name):
        part_key = _normalize_analyte_name(part)
        if part_key in VERIFIED_LOINC_OVERRIDES:
            return {**_apply_overrides(VERIFIED_LOINC_OVERRIDES[part_key]), "coding_confidence": "verified_split"}

    # 1. Direct exact match (covers Creatinine, Sodium, etc.)
    if key in index:
        return {**index[key], "coding_confidence": "exact"}

    # 2. Abbreviation map -> exact match on each candidate
    #    (covers TSH, eGFR, Blood Urea, BUN, Hb, SGPT, ...)
    for candidate in ABBREVIATION_MAP.get(key, []):
        candidate_key = _normalize_analyte_name(candidate)
        if candidate_key in index:
            return {**index[candidate_key], "coding_confidence": "abbreviation"}

    # 3. Slash-split fallback (covers compound labels like "SGPT/ALT" or
    #    "SGOT/AST" where the report joins two synonymous abbreviations -
    #    try exact match, then abbreviation map, on each half).
    #    Direct index lookups are only allowed for parts of 3+ characters:
    #    a bare split part like "A" (from "A/G Ratio") is too short to
    #    safely exact-match against a 297,000-row index - it previously
    #    matched a gene-mutation test purely because "A" appeared as an
    #    allele symbol in that row's synonym list. Short parts (Na, K, A,
    #    G, ...) are only trusted via the curated ABBREVIATION_MAP.
    for part in _split_slash_candidates(analyte_name):
        part_key = _normalize_analyte_name(part)
        if len(part_key) >= 3 and part_key in index:
            return {**index[part_key], "coding_confidence": "exact_split"}
        for candidate in ABBREVIATION_MAP.get(part_key, []):
            candidate_key = _normalize_analyte_name(candidate)
            if candidate_key in index:
                return {**index[candidate_key], "coding_confidence": "abbreviation_split"}

    # 4. Fuzzy match on the raw name (covers OCR typos on full names).
    #    Guarded against direct/indirect/total/free mismatches - see
    #    _fuzzy_lookup for why this guard exists.
    hit = _fuzzy_lookup(index, key)
    if hit:
        return {**hit, "coding_confidence": "fuzzy"}

    # 5. Fuzzy match on abbreviation candidates (covers near-miss synonyms)
    for candidate in ABBREVIATION_MAP.get(key, []):
        hit = _fuzzy_lookup(index, _normalize_analyte_name(candidate))
        if hit:
            return {**hit, "coding_confidence": "fuzzy_abbreviation"}

    # 6. LLM fallback, if provided
    if llm_fallback is not None:
        try:
            result = llm_fallback(analyte_name)
            if result and result.get("loinc_code"):
                return {
                    "loinc_code": result.get("loinc_code", ""),
                    "loinc_display": result.get("loinc_display", ""),
                    "coding_confidence": "llm",
                }
        except Exception as e:
            print(f"  [loinc_coder] LLM fallback failed for "
                  f"'{analyte_name}': {e}")

    return {"loinc_code": "", "loinc_display": "", "coding_confidence": "unmatched"}


def code_lab_sections(lab_sections: list, llm_fallback=None) -> list:
    coded_sections = []
    for section in lab_sections:
        if not isinstance(section, dict):
            coded_sections.append(section)
            continue

        coded_params = []
        for param in section.get("parameters", []):
            if not isinstance(param, dict):
                coded_params.append(param)
                continue
            coding = code_analyte(param.get("name", ""), llm_fallback=llm_fallback)
            coded_params.append({**param, **coding})

        coded_sections.append({**section, "parameters": coded_params})

    return coded_sections