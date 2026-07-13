import re


def clean_ocr_text(text: str) -> str:

    if not text:
        return ""

    # ---------------------------------------------------------
    # REMOVE EXTRA SPACES
    # ---------------------------------------------------------

    text = re.sub(r'\s+', ' ', text)

    # ---------------------------------------------------------
    # FIX COMMON OCR ERRORS
    # ---------------------------------------------------------

    replacements = {

        "VSDASD": "VSD ASD",
        "ASDPDA": "ASD PDA",

        "PCTILU": "PCTICU",
        "PICLU": "PICU",

        "1CU": "ICU",

        "SPO2": "SpO2",
        "SP02": "SpO2",

        "stemotomy": "sternotomy",

        "RedoICR": "Redo ICR",

        "PDABanding": "PDA Banding",
        "PADebanding": "PA Debanding",

        "Twin2": "Twin 2",

        "FemanyI": "FENTANYL",
        "FentanyI": "FENTANYL",

        "MR0R": "MRD",

    }

    for wrong, correct in replacements.items():

        text = re.sub(
            wrong,
            correct,
            text,
            flags=re.IGNORECASE
        )

    # ---------------------------------------------------------
    # FIX MERGED DATES
    # Example:
    # 04-12-202507:24
    # → 04-12-2025 07:24
    # ---------------------------------------------------------

    text = re.sub(
        r'(\d{2}-\d{2}-\d{4})(\d{2}:\d{2})',
        r'\1 \2',
        text
    )

    # ---------------------------------------------------------
    # FIX MERGED WORDS
    # ---------------------------------------------------------

    text = re.sub(
        r'([a-z])([A-Z])',
        r'\1 \2',
        text
    )

    # ---------------------------------------------------------
    # RESTORE SECTION LINE BREAKS
    # ---------------------------------------------------------

    sections = [

        "DIAGNOSIS",
        "SURGERY",
        "PRESENT HISTORY",
        "PAST HISTORY",
        "CHIEF COMPLAINTS",
        "ON EXAMINATION",
        "CAUSE OF DEATH",
        "COURSE IN THE HOSPITAL",
        "CLINICAL FINDINGS"

    ]

    for section in sections:

        text = re.sub(
            rf'\s*({section})\s*',
            rf'\n\n\1\n',
            text,
            flags=re.IGNORECASE
        )

    # ---------------------------------------------------------
    # REMOVE GARBAGE SYMBOLS
    # ---------------------------------------------------------

    text = re.sub(
        r'[|]{2,}',
        ' ',
        text
    )

    text = re.sub(
        r'[_]{2,}',
        ' ',
        text
    )

    # ---------------------------------------------------------
    # CLEAN FINAL
    # ---------------------------------------------------------

    text = text.strip()

    return text