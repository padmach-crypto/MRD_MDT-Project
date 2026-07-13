"""
merge_utils.py — Deep merge for multi-image MRD extraction (Improved)
──────────────────────────────────────────────────────────────────────
Key improvements:
  • Deduplication for list fields (investigations, medications, etc.)
  • Deep dict merge (doesn't overwrite sibling keys)
  • Skips error/skip sentinel dicts
  • patient_details: keeps longest non-null value per field
"""

from __future__ import annotations


# ── Deduplication helpers ────────────────────────────────────────────────────

def _dict_fingerprint(d: dict) -> str:
    """Stable string key for a dict — used for deduplication."""
    try:
        return str(sorted((k, str(v)) for k, v in d.items() if v))
    except Exception:
        return str(d)


def _deduplicate_list(items: list) -> list:
    """Remove exact-duplicate dicts from a list (order-preserving)."""
    seen = set()
    out  = []
    for item in items:
        if isinstance(item, dict):
            fp = _dict_fingerprint(item)
            if fp not in seen:
                seen.add(fp)
                out.append(item)
        else:
            if item not in seen:
                seen.add(str(item))
                out.append(item)
    return out


# ── Core merge logic ─────────────────────────────────────────────────────────

def _is_sentinel(data: dict) -> bool:
    """True if this result is a skip/error sentinel, not real data."""
    return bool(data.get("skip") or data.get("error"))


def _merge_patient_details(existing: dict, incoming: dict) -> dict:
    """
    For patient_details: keep the longest non-null value per field.
    This handles cases where one image has a partial header and another
    has the full header.
    """
    merged = dict(existing)
    for k, v in incoming.items():
        if v is None:
            continue
        v_str = str(v).strip()
        if not v_str:
            continue
        existing_val = str(merged.get(k, "") or "").strip()
        # Keep whichever is longer (more complete)
        if len(v_str) > len(existing_val):
            merged[k] = v
    return merged


def _deep_merge(base: dict, incoming: dict) -> dict:
    """
    Recursively merge `incoming` into `base`.
      - dicts  → recurse
      - lists  → extend then deduplicate
      - scalars → incoming wins (more recent data)
    """
    result = dict(base)

    for key, value in incoming.items():
        if value is None:
            # Don't overwrite real data with null
            if key not in result:
                result[key] = value
            continue

        existing = result.get(key)

        if existing is None:
            result[key] = value

        elif isinstance(existing, dict) and isinstance(value, dict):
            result[key] = _deep_merge(existing, value)

        elif isinstance(existing, list) and isinstance(value, list):
            combined = existing + value
            result[key] = _deduplicate_list(combined)

        elif isinstance(existing, list) and not isinstance(value, list):
            # incoming is scalar but existing is list — append if not already present
            if value not in existing:
                result[key] = existing + [value]

        elif not isinstance(existing, list) and isinstance(value, list):
            # existing is scalar, incoming is list — merge into list
            combined = ([existing] if existing else []) + value
            result[key] = _deduplicate_list(combined)

        elif isinstance(existing, str) and isinstance(value, str):
            # For long narrative strings: keep the longer one
            # (avoids losing detail from a more complete extraction)
            result[key] = value if len(value) > len(existing) else existing

        else:
            # Scalar: incoming overwrites
            result[key] = value

    return result


# ── Public API ───────────────────────────────────────────────────────────────

def merge_json(results: list) -> dict:
    """
    Merge a list of {"data": {...}} extraction results into one final dict.

    Args:
        results: List of dicts, each with a "data" key containing the
                 validated extraction from one image.

    Returns:
        Single merged dict representing the complete case sheet.
    """
    final: dict = {}

    for item in results:
        # Unwrap {"data": {...}} envelope
        data = item.get("data", item) if isinstance(item, dict) else item

        if not isinstance(data, dict):
            continue

        if _is_sentinel(data):
            continue

        for key, value in data.items():

            # ── patient_details: field-level longest-value merge ──────────
            if key == "patient_details" and isinstance(value, dict):
                final.setdefault(key, {})
                final[key] = _merge_patient_details(final[key], value)

            # ── All other keys: deep merge ────────────────────────────────
            else:
                if key not in final:
                    final[key] = value
                else:
                    existing = final[key]

                    if isinstance(existing, dict) and isinstance(value, dict):
                        final[key] = _deep_merge(existing, value)

                    elif isinstance(existing, list) and isinstance(value, list):
                        final[key] = _deduplicate_list(existing + value)

                    elif isinstance(existing, list):
                        if value not in existing:
                            final[key] = existing + [value]

                    elif isinstance(value, list):
                        combined = ([existing] if existing else []) + value
                        final[key] = _deduplicate_list(combined)

                    elif isinstance(existing, str) and isinstance(value, str):
                        final[key] = value if len(value) > len(existing) else existing

                    else:
                        final[key] = value  # scalar overwrite

    return final