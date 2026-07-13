"""
validation_service.py — Input validation & cleaning (Improved)
────────────────────────────────────────────────────────────────
Key improvements:
  • Validates and normalises all major sections, not just pulse
  • Cleans numeric strings (removes units before range-checking)
  • Normalises date strings to DD-MM-YYYY format where possible
  • Handles nested structures gracefully
  • Returns enriched errors with field context
"""

from __future__ import annotations
import json
import re
from typing import Optional, Union


# ── JSON cleaning ─────────────────────────────────────────────────────────────

def clean_json_string(raw: str) -> str:
    """Strip markdown fences and whitespace from a raw JSON string."""
    raw = re.sub(r"```json\s*", "", raw)
    raw = re.sub(r"```\s*", "", raw)
    return raw.strip()


# ── Type coercions ────────────────────────────────────────────────────────────

def _extract_number(val) -> Optional[float]:
    """Extract first numeric value from a string like '112/min' or '6.4 kg'."""
    if val is None:
        return None
    match = re.search(r"[-+]?\d+\.?\d*", str(val))
    return float(match.group()) if match else None


def _normalise_date(val: str) -> str:
    """Attempt to normalise common date formats to DD-MM-YYYY."""
    if not val:
        return val
    # Already DD-MM-YYYY
    if re.match(r"\d{2}-\d{2}-\d{4}", val):
        return val
    # YYYY-MM-DD → DD-MM-YYYY
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", val)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return val  # Return as-is if format not recognised


# ── Field-level validators ────────────────────────────────────────────────────

def _validate_patient_details(pd: dict) -> dict:
    """Normalise patient_details fields."""
    if not isinstance(pd, dict):
        return pd

    for date_field in ("admission_date", "death_date_time", "discharge_date"):
        if pd.get(date_field):
            pd[date_field] = _normalise_date(str(pd[date_field]))

    # Strip extra whitespace from name
    if pd.get("patient_name"):
        pd["patient_name"] = str(pd["patient_name"]).strip().title()

    return pd


def _validate_vitals_entry(entry: dict) -> dict:
    """Validate a single vitals reading."""
    if not isinstance(entry, dict):
        return entry

    # Pulse: 20–220 bpm
    pulse = _extract_number(entry.get("pulse"))
    if pulse is not None and not (20 <= pulse <= 220):
        entry["pulse"] = None
        entry["_pulse_flag"] = "out_of_range"

    # SpO2: 50–100 %
    spo2 = _extract_number(entry.get("spo2"))
    if spo2 is not None and not (50 <= spo2 <= 100):
        entry["spo2"] = None
        entry["_spo2_flag"] = "out_of_range"

    # RR: 5–80 breaths/min
    rr = _extract_number(entry.get("rr"))
    if rr is not None and not (5 <= rr <= 80):
        entry["rr"] = None
        entry["_rr_flag"] = "out_of_range"

    return entry


def _validate_vitals(vitals) -> Union[list, dict]:
    """Handle vitals as either list (preferred) or legacy dict."""
    if isinstance(vitals, list):
        return [_validate_vitals_entry(v) for v in vitals if isinstance(v, dict)]
    if isinstance(vitals, dict):
        return _validate_vitals_entry(vitals)
    return vitals


def _validate_on_examination(exam: dict) -> dict:
    """Validate on_examination block (single reading)."""
    if not isinstance(exam, dict):
        return exam

    pulse = _extract_number(exam.get("pulse"))
    if pulse is not None and not (20 <= pulse <= 220):
        exam["pulse"] = None

    spo2 = _extract_number(exam.get("spo2"))
    if spo2 is not None and not (50 <= spo2 <= 100):
        exam["spo2"] = None

    return exam


def _validate_investigations(inv) -> list:
    """Ensure investigations is a list of well-formed dicts."""
    if not isinstance(inv, list):
        return inv

    cleaned = []
    for item in inv:
        if not isinstance(item, dict):
            continue
        # Ensure parameters is a list
        params = item.get("parameters", [])
        if isinstance(params, dict):
            # Convert {"PH": "7.30", ...} → [{"name": "PH", "result": "7.30"}, ...]
            item["parameters"] = [
                {"name": k, "result": v, "normal_range": None}
                for k, v in params.items()
            ]
        cleaned.append(item)
    return cleaned


def _validate_medications(meds) -> list:
    """Basic sanity check on medications list."""
    if not isinstance(meds, list):
        return meds
    return [m for m in meds if isinstance(m, dict) and m.get("drug")]


# ── Main entry point ─────────────────────────────────────────────────────────

def validate(data) -> dict:
    """
    Validate and clean extraction output from one image.

    Args:
        data: Raw output from QwenModel.extract_json() — either a dict
              or a JSON string.

    Returns:
        Cleaned dict. May contain {"skip": ...} or {"error": ...}.
    """
    # ── Parse if string ─────────────────────────────────────────────────────
    if isinstance(data, str):
        try:
            data = json.loads(clean_json_string(data))
        except (json.JSONDecodeError, ValueError) as e:
            return {"error": f"Invalid JSON: {e}", "raw": data[:500]}

    if not isinstance(data, dict):
        return {"error": f"Expected dict, got {type(data).__name__}", "raw": str(data)[:200]}

    # ── Pass-through sentinels ───────────────────────────────────────────────
    if data.get("skip") or data.get("error"):
        return data

    # ── Section-level validation ─────────────────────────────────────────────
    if "patient_details" in data and isinstance(data["patient_details"], dict):
        data["patient_details"] = _validate_patient_details(data["patient_details"])

    if "vitals" in data:
        data["vitals"] = _validate_vitals(data["vitals"])

    if "on_examination" in data and isinstance(data["on_examination"], dict):
        data["on_examination"] = _validate_on_examination(data["on_examination"])

    if "investigations" in data:
        data["investigations"] = _validate_investigations(data["investigations"])

    if "medications" in data:
        data["medications"] = _validate_medications(data["medications"])

    # ── Remove completely empty top-level sections ───────────────────────────
    data = {k: v for k, v in data.items() if v not in (None, {}, [], "")}

    return data