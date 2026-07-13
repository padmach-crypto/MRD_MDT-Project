# =============================================================================
# CHECKBOX UTILITIES
# checkbox_utils.py
#
# Standalone utility for consistent checkbox detection and normalisation
# across ALL document types in the MRD pipeline.
#
# Usage:
#   from checkbox_utils import (
#       normalize_checkbox,
#       normalize_checkbox_dict,
#       normalize_checkbox_list,
#       CHECKBOX_PROMPT_INSTRUCTION,
#       YESNO_PROMPT_INSTRUCTION,
#   )
#
# Does NOT modify any existing logic — pure add-on layer.
# =============================================================================

# ---------------------------------------------------------------------------
# STANDARD PROMPT INSTRUCTIONS
# Add these to any document prompt that has checkboxes.
# ---------------------------------------------------------------------------

# Use this block when the form has INDEPENDENT checkboxes (each has its own label)
# e.g. ☑ Hypertension  ☐ Diabetes  ☑ Asthma
CHECKBOX_PROMPT_INSTRUCTION = """
CHECKBOX EXTRACTION RULES:
A checkbox can appear as: ☑ ☐ □ ✓ ✗ [X] [✓] [/] or a handwritten tick/cross/mark.
- TICKED (checked, selected) = ☑ ✓ ✗ [X] [✓] or any handwritten mark INSIDE or NEXT TO the box.
- UNTICKED (unchecked, empty) = ☐ □ [ ] or a clearly empty box with no mark inside.

For EACH checkbox item:
  - If TICKED  → return "Yes"
  - If UNTICKED → return "No"
  - If not visible / not applicable → return ""

Return ONLY the values for items actually present on this form.
DO NOT invent checkbox items that are not printed on the form.
"""

# Use this block when the form has a single Yes/No checkbox pair
# e.g.  ☑ Yes   ☐ No
YESNO_PROMPT_INSTRUCTION = """
YES/NO CHECKBOX RULE:
The field may have two options: Yes and No (or Present/Absent, Normal/Abnormal etc.)
- If the YES box is ticked → return "Yes"
- If the NO box is ticked → return "No"
- If neither or both are ticked → return ""
"""

# ---------------------------------------------------------------------------
# NORMALISATION FUNCTIONS
# ---------------------------------------------------------------------------

# All values that mean "ticked / checked / yes"
_TRUTHY = {
    "yes", "true", "1", "ticked", "checked", "present", "positive",
    "✓", "✗", "x", "[x]", "[✓]", "tick", "marked", "selected",
    "administered", "done", "given", "normal",
}

# All values that mean "unticked / unchecked / no"
_FALSY = {
    "no", "false", "0", "unticked", "unchecked", "absent", "negative",
    "☐", "□", "[ ]", "not done", "not given", "not applicable", "n/a",
    "nil", "none",
}


def normalize_checkbox(value, truthy_str="Yes", falsy_str="No", empty_str="") -> str:
    """
    Normalise ANY checkbox value returned by Qwen to a consistent string.

    Handles all formats Qwen might use:
      - Python booleans: True → "Yes",  False → "No"
      - Strings: "true", "Yes", "ticked", "1", "✓" → "Yes"
                 "false", "No", "unticked", "0", "☐" → "No"
                 "" or None → empty_str (default "")

    Parameters
    ----------
    value      : the raw value from the Qwen JSON result
    truthy_str : what to return for a ticked checkbox (default "Yes")
    falsy_str  : what to return for an unticked checkbox (default "No")
    empty_str  : what to return when value is empty/unknown (default "")

    Returns
    -------
    str : truthy_str, falsy_str, or empty_str

    Examples
    --------
    >>> normalize_checkbox(True)          # "Yes"
    >>> normalize_checkbox("ticked")      # "Yes"
    >>> normalize_checkbox("✓")           # "Yes"
    >>> normalize_checkbox(False)         # "No"
    >>> normalize_checkbox("absent")      # "No"
    >>> normalize_checkbox("")            # ""
    >>> normalize_checkbox(None)          # ""
    """
    if value is None:
        return empty_str
    if isinstance(value, bool):
        return truthy_str if value else falsy_str
    s = str(value).strip().lower()
    # Empty string → unknown/not visible
    if not s:
        return empty_str
    if s in _TRUTHY:
        return truthy_str
    if s in _FALSY:
        return falsy_str
    # Non-empty string that isn't a known truthy/falsy → return as-is
    # (e.g. a selected option label "Oral", "ECG") 
    return str(value).strip()


def normalize_checkbox_dict(
    data: dict,
    fields: list,
    truthy_str="Yes",
    falsy_str="No",
    empty_str=""
) -> dict:
    """
    Normalise a dict of checkbox fields.

    For forms like:
      {"hypertension": True, "diabetes": False, "asthma": "ticked"}
    returns:
      {"hypertension": "Yes", "diabetes": "No", "asthma": "Yes"}

    Parameters
    ----------
    data       : dict returned by Qwen (may be nested)
    fields     : list of field names to normalise
    truthy_str : string for ticked (default "Yes")
    falsy_str  : string for unticked (default "No")
    empty_str  : string for unknown (default "")

    Returns
    -------
    dict with normalised values for each field in fields.
    Fields not present in data are returned with empty_str.

    Example
    -------
    >>> result = {"site_confirmed": True, "consent_signed": "ticked",
    ...           "allergies_checked": False, "blood_group": ""}
    >>> normalize_checkbox_dict(result, ["site_confirmed","consent_signed","allergies_checked"])
    {"site_confirmed": "Yes", "consent_signed": "Yes", "allergies_checked": "No"}
    """
    if not isinstance(data, dict):
        return {f: empty_str for f in fields}
    return {
        f: normalize_checkbox(data.get(f, empty_str), truthy_str, falsy_str, empty_str)
        for f in fields
    }


def normalize_checkbox_list(
    items: list,
    truthy_str="Yes",
    falsy_str="No"
) -> dict:
    """
    Convert a LIST of ticked item names → dict of {item: "Yes"/"No"}.

    Use when Qwen returns ONLY the ticked items as a list, e.g.:
      ["ID Band", "Consent Signed", "IV Line"]
    and you want:
      {"ID Band": "Yes", "Consent Signed": "Yes", "IV Line": "Yes"}

    If you also have a complete field list, pass it to get "No" for unticked:
      normalize_checkbox_list_with_all(ticked, all_fields)

    Parameters
    ----------
    items      : list of item names that are TICKED (from Qwen output)
    truthy_str : string for ticked items (default "Yes")
    falsy_str  : not used here (ticked-only list has no unticked items)

    Returns
    -------
    dict where every item in the list maps to truthy_str
    """
    if not isinstance(items, list):
        return {}
    return {str(item).strip(): truthy_str for item in items if str(item).strip()}


def normalize_checkbox_list_with_all(
    ticked_items: list,
    all_fields: list,
    truthy_str="Yes",
    falsy_str="No",
    empty_str=""
) -> dict:
    """
    Given a list of TICKED items and a complete list of ALL possible fields,
    return a dict with "Yes" for ticked and "No" for unticked.

    Use for Case 2 (multiple options):
      all_fields = ["Diabetes", "Hypertension", "Asthma"]
      ticked_items = ["Hypertension"]
    Returns:
      {"Diabetes": "No", "Hypertension": "Yes", "Asthma": "No"}

    Parameters
    ----------
    ticked_items : list of item names that ARE ticked (from Qwen "only ticked" list)
    all_fields   : complete list of all possible checkbox labels on the form
    truthy_str   : string for ticked (default "Yes")
    falsy_str    : string for unticked (default "No")
    empty_str    : string for fields not in all_fields (default "")

    Returns
    -------
    dict with truthy_str/falsy_str for every field in all_fields

    Example
    -------
    >>> normalize_checkbox_list_with_all(
    ...     ticked_items=["Hypertension"],
    ...     all_fields=["Diabetes", "Hypertension", "Asthma"]
    ... )
    {"Diabetes": "No", "Hypertension": "Yes", "Asthma": "No"}
    """
    ticked_set = {str(t).strip().lower() for t in (ticked_items or [])}
    return {
        f: (truthy_str if f.strip().lower() in ticked_set else falsy_str)
        for f in all_fields
    }


def normalize_result_checkboxes(result: dict, schema: dict) -> dict:
    """
    Post-process an entire Qwen result dict, normalising checkbox fields
    defined in a schema map.

    This is the main entry point for normalising a full document result.
    Call it in the collector AFTER Qwen returns the result.

    Parameters
    ----------
    result : the raw dict from Qwen (from process_llm_only)
    schema : a dict describing which fields are checkboxes and their type:
        {
          "field_name": "bool",        # True/False → "Yes"/"No"
          "field_name": "yesno",       # "Yes"/"No"/"yes"/"no" → "Yes"/"No"
          "field_name": "list_ticked", # list of ticked names → kept as list
          "section.field": "bool",     # nested: result["section"]["field"]
        }

    Returns
    -------
    result dict with checkbox fields normalised IN PLACE (also returned)

    Example
    -------
    schema = {
        "consent_signed": "bool",
        "site_marked": "yesno",
        "pre_procedure_checklist": "list_ticked",  # list stays as list
        "post_operative.reversal": "yesno",
    }
    result = normalize_result_checkboxes(qwen_result, schema)
    """
    if not isinstance(result, dict) or not schema:
        return result

    for field_path, field_type in schema.items():
        parts = field_path.split(".", 1)
        if len(parts) == 2:
            # Nested field: result["section"]["field"]
            section, subfield = parts
            if section in result and isinstance(result[section], dict):
                raw = result[section].get(subfield)
                if field_type in ("bool", "yesno", "checkbox"):
                    result[section][subfield] = normalize_checkbox(raw)
        else:
            # Top-level field
            raw = result.get(field_path)
            if field_type in ("bool", "yesno", "checkbox"):
                result[field_path] = normalize_checkbox(raw)
            elif field_type == "list_ticked":
                # Keep as list — already in correct format
                if not isinstance(raw, list):
                    result[field_path] = []
            # "list_with_all" requires all_fields param → use normalize_checkbox_list_with_all

    return result


# ---------------------------------------------------------------------------
# PDF RENDERING HELPERS
# ---------------------------------------------------------------------------

def checkbox_to_symbol(value: str) -> str:
    """
    Convert a normalised checkbox value to a display symbol for PDF output.

    >>> checkbox_to_symbol("Yes")  # "✓"
    >>> checkbox_to_symbol("No")   # "✗"
    >>> checkbox_to_symbol("")     # "—"
    """
    if str(value).strip().lower() in ("yes", "true", "1", "✓"):
        return "✓"
    if str(value).strip().lower() in ("no", "false", "0", "✗"):
        return "✗"
    return "—"


def format_checkbox_pairs(data: dict, fields: list) -> list:
    """
    Format a dict of checkbox fields as (label, symbol) pairs for PDF rendering.

    Returns a list of (label, "✓"/"✗"/"—") tuples for only the fields present.

    Example
    -------
    >>> data = {"Hypertension": "Yes", "Diabetes": "No", "Asthma": "Yes"}
    >>> format_checkbox_pairs(data, ["Hypertension", "Diabetes", "Asthma"])
    [("Hypertension", "✓"), ("Diabetes", "✗"), ("Asthma", "✓")]
    """
    return [(f, checkbox_to_symbol(data.get(f, ""))) for f in fields]


# ---------------------------------------------------------------------------
# SELF-TEST
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=== normalize_checkbox ===")
    tests = [
        (True,       "Yes"),
        (False,      "No"),
        ("yes",      "Yes"),
        ("No",       "No"),
        ("ticked",   "Yes"),
        ("unticked", "No"),
        ("✓",        "Yes"),
        ("☐",        "No"),
        ("1",        "Yes"),
        ("0",        "No"),
        ("absent",   "No"),
        ("present",  "Yes"),
        ("",         ""),
        (None,       ""),
    ]
    all_ok = True
    for val, expected in tests:
        got = normalize_checkbox(val)
        ok = got == expected
        if not ok:
            all_ok = False
        print(f"  {'OK' if ok else 'FAIL'} normalize_checkbox({val!r}) -> {got!r}  (expected {expected!r})")

    print("\n=== normalize_checkbox_dict ===")
    data = {"site_confirmed": True, "consent": "ticked", "allergies": False, "missing": ""}
    result = normalize_checkbox_dict(data, ["site_confirmed", "consent", "allergies", "missing"])
    print(f"  {result}")

    print("\n=== normalize_checkbox_list_with_all (Case 2) ===")
    ticked = ["Hypertension"]
    all_fields = ["Diabetes", "Hypertension", "Asthma"]
    result2 = normalize_checkbox_list_with_all(ticked, all_fields)
    print(f"  {result2}")
    # Expected: {"Diabetes": "No", "Hypertension": "Yes", "Asthma": "No"}

    print("\n=== format_checkbox_pairs (for PDF) ===")
    cb_data = {"Diabetes": "No", "Hypertension": "Yes", "Asthma": "Yes"}
    pairs = format_checkbox_pairs(cb_data, ["Diabetes", "Hypertension", "Asthma"])
    for label, symbol in pairs:
        print(f"  {symbol} {label}")

    print(f"\n{'ALL PASS' if all_ok else 'SOME FAILURES'}")