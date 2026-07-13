"""
storage_service.py — JSON persistence (Improved)
──────────────────────────────────────────────────
Key improvements:
  • Also writes a latest.json symlink/copy for easy access
  • Returns the filepath for caller logging
  • Handles serialisation of non-standard types (e.g. sets)
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime

OUTPUT_DIR = "output/results"
os.makedirs(OUTPUT_DIR, exist_ok=True)


class _SafeEncoder(json.JSONEncoder):
    """Handles sets, non-serialisable objects."""

    def default(self, obj):
        if isinstance(obj, set):
            return list(obj)
        try:
            return super().default(obj)
        except TypeError:
            return str(obj)


def save_json(data: dict) -> str:
    """
    Persist extraction result to a timestamped JSON file.
    Also copies it as 'latest.json' for convenience.

    Returns:
        Absolute path of the saved file.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"combined_{timestamp}.json"
    filepath = os.path.join(OUTPUT_DIR, filename)
    latest = os.path.join(OUTPUT_DIR, "latest.json")

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False, cls=_SafeEncoder)

    # Keep a 'latest.json' copy
    shutil.copy2(filepath, latest)

    return os.path.abspath(filepath)


def load_latest() -> dict:
    """Load the most recently saved JSON result."""
    latest = os.path.join(OUTPUT_DIR, "latest.json")
    if not os.path.exists(latest):
        return {}
    with open(latest, encoding="utf-8") as f:
        return json.load(f)


# =============================================================================
# FHIR bundle persistence (MDT integration - additive, separate namespace)
# =============================================================================

FHIR_OUTPUT_DIR = "output/fhir"
os.makedirs(FHIR_OUTPUT_DIR, exist_ok=True)


def save_fhir_bundle(case_identifier: str, fhir_bundle: dict) -> str:
    """
    Persist a FHIR bundle (from app.mdt.mdt_pipeline.run()) to its own
    output namespace - never touches output/results or output/pdf.

    case_identifier: typically the source image filename or IP number.
    Returns: absolute path of the saved file.
    """
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in case_identifier)
    filename = f"{safe_id}_fhir.json"
    filepath = os.path.join(FHIR_OUTPUT_DIR, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(fhir_bundle, f, indent=4, ensure_ascii=False, cls=_SafeEncoder)

    return os.path.abspath(filepath)
