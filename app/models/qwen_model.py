import base64
import io
import json
import re
import time
import threading
import requests

from PIL import Image, ImageStat

from app.prompts.document_prompts import PROMPTS


# =============================================================================
# CONFIG
# =============================================================================

OLLAMA_URL   = "http://10.20.100.32:11434/api/chat"
OLLAMA_MODEL = "qwen2.5vl:7b"

MAX_RETRIES = 3
RETRY_DELAY = 2

BLANK_WHITE_THRESH = 0.97
BLANK_STD_THRESH   = 8

DOC_TYPE_SETTINGS = {
    "VENTILATOR BUNDLE"              : ( 8192, 2000, 1000),
    "NURSING INITIAL ASSESSMENT"     : ( 8192, 2000, 1200),
    "NURSING CARE PLAN"              : ( 8192, 2000, 1000),
    "DEATH SUMMARY"                  : ( 8192, 2000, 1000),  # course via OCR; only needs patient details
    "DOCTOR NOTES"                   : ( 4096,  600, 1200),  # small: transcribe handwriting only
    "NURSE PROGRESS NOTES"           : ( 8192, 2000, 1400),
    "PRESCRIPTION"                   : ( 8192, 2000, 1400),
    "LAB REPORT"                     : ( 8192, 5000, 1400),  # large: many lab sections
    "IV INFUSION CHART"              : ( 8192, 2500, 1400),
    "GRBS CHART"                     : (20480, 8000, 1120),  # raised: dense pages 20+ rows need more ctx+predict; smaller img for speed
    "INTRAOPERATIVE NURSING RECORD"  : ( 8192, 2500, 1400),
    "PRE OPERATIVE CHECKLIST"        : ( 8192, 3000, 1800),  # max image for checkbox visibility
    "PREANESTHETIC EVALUATION"       : ( 8192, 2500, 1400),
    "CARDIO PULMONARY REHABILITATION": ( 8192, 2000, 1400),
    "FAMILY COUNSELLING"             : ( 8192, 1500, 1400),
    "BLOOD TRANSFUSION RECORD"       : ( 8192, 1000, 1400),
    "ECG REPORT"                     : ( 8192,  800, 1400),
    "HEMODIALYSIS CHART"             : ( 8192, 4000, 1400),  # 16 vitals rows + all fields
    "RT FEED CHART"                  : ( 8192, 3000, 1400),  # 10 feed rows × 3 days + header
    "INTENSIVE CARE CHART"           : (16384, 3000, 1400),  # complex multi-section ICU chart
    "ICC RIGHT PANEL"                : ( 8192, 1000, 1400),  # cropped right panel only
    "IABP CHART"                     : ( 8192, 3000, 1400),  # hourly IABP monitoring rows
    "SURGICAL SAFETY CHECKLIST"      : (12288, 2500, 1600),  # larger image for checkbox clarity
    "WARD TRANSFER RECORD"           : ( 8192, 1000, 1400),
    "REGULAR PRESCRIPTION"           : ( 8192, 3000, 1400),
    "DRUG PRESCRIPTION RECORD"       : ( 8192, 3000, 1400),
    "DEFAULT"                        : ( 8192, 2000, 1400),
}


# =============================================================================
# QWEN MODEL
# =============================================================================

class QwenModel:

    _ollama_semaphore = threading.Semaphore(3)

    def encode_image(self, file_or_bytes, img_size=1400):
        if isinstance(file_or_bytes, (bytes, bytearray)):
            buf = io.BytesIO(file_or_bytes)
        else:
            file_or_bytes.seek(0)
            buf = file_or_bytes
        image = Image.open(buf).convert("RGB")
        image.thumbnail((img_size, img_size))
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=85)
        return base64.b64encode(out.getvalue()).decode("utf-8")

    def is_blank_image(self, file_or_bytes):
        try:
            if isinstance(file_or_bytes, (bytes, bytearray)):
                buf = io.BytesIO(file_or_bytes)
            else:
                file_or_bytes.seek(0)
                buf = file_or_bytes
            img = Image.open(buf).convert("L")
            img = img.resize((300, 300))
            pixels = list(img.getdata())
            white_pixels = sum(1 for p in pixels if p > 245)
            white_ratio  = white_pixels / len(pixels)
            stat         = ImageStat.Stat(img)
            stddev       = stat.stddev[0]
            dark_pixels  = sum(1 for p in pixels if p < 40)
            dark_ratio   = dark_pixels / len(pixels)
            if white_ratio > BLANK_WHITE_THRESH: return True
            if stddev < BLANK_STD_THRESH:        return True
            if dark_ratio < 0.002 and stddev < 12: return True
            return False
        except Exception:
            return False

    def clean_response(self, text):
        if not isinstance(text, str):
            return "{}"
        text = text.replace("```json", "").replace("```", "").strip()
        start = text.find("{")
        if start == -1:
            return "{}"
        # Use brace-matching to find the CORRECT closing }
        # IMPORTANT: track escaped quotes (\") correctly — a \" inside a string
        # does NOT toggle in_str. Without this, "value \"quoted\" text" would
        # cause the brace-matcher to find the wrong closing } and truncate the
        # response before _sanitize_json gets the full content.
        depth = 0
        in_str = False
        i = start
        while i < len(text):
            c = text[i]
            if c == '\\' and in_str:
                i += 2    # skip escaped char entirely (handles \" \\ \n etc.)
                continue
            if c == '"':
                in_str = not in_str
            elif not in_str:
                if c == '{':
                    depth += 1
                elif c == '}':
                    depth -= 1
                    if depth == 0:
                        result = text[start:i + 1]
                        return self._sanitize_json(result)
            i += 1
        # No matching } found — JSON is truncated
        return self._sanitize_json(text[start:])

    def _sanitize_json(self, text: str) -> str:
        """Remove control characters and fix common Qwen JSON generation errors."""
        import re as _re
        # Strip Ollama/Qwen special tokens that leak into response:
        # <|im_start|>, <|im_end|>, <|endoftext|> etc. corrupt the JSON completely.
        # Truncate at the FIRST token occurrence (everything after is garbage).
        _token_match = _re.search(r'<\|[^|>]{1,20}\|>', text)
        if _token_match:
            text = text[:_token_match.start()].rstrip().rstrip(',')
            # Let _recover_truncated_json close any open structure later
        # Remove ASCII control characters (0x00-0x1f) except tab/newline/CR
        text = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
        # Fix double-backslash before JSON key names: \\"surgery": "" → "surgery": ""
        # Qwen writes \\\"surgery\" at line start — the \\ makes JSON parser see
        # a literal backslash then an unexpected " causing
        # "Expecting property name enclosed in double quotes"
        # Pattern: newline + optional spaces + one or more backslashes + opening quote
        text = _re.sub(r'(\n\s*)\\+"', r'\1"', text)
        # Fix bare comma on its own line: \n    ,\n -> \n
        # Happens when Qwen writes an orphan comma between fields:
        #   "ward_room_bed": "ICCU",
        #   ,
        #   "address": "..."
        # Causes: "Expecting property name enclosed in double quotes"
        text = _re.sub(r'\n(\s*),(\s*\n)', r'\n\2', text)
        # Fix bare comma after colon: "key": , -> "key": "",
        # Happens when Qwen omits the value entirely
        text = _re.sub(r':\s*,', ': "",', text)
        # Fix missing value before closing brace/bracket: "key": \n} -> "key": ""\n}
        # Happens when Qwen writes the key but then immediately closes the object
        text = _re.sub(r':\s*\n(\s*[}\]])', r': ""\n\1', text)
        # Fix unquoted string values: "key": Ash Kumar, -> "key": "Ash Kumar",
        # Happens when Qwen writes a string value without surrounding quotes.
        # Only match bare words/phrases (not numbers, booleans, null, or dicts/lists).
        def _fix_unquoted_values(s):
            def _replacer(m):
                val = m.group(1).strip()
                suffix = m.group(2)
                if val in ('true', 'false', 'null') or not val:
                    return m.group(0)  # leave valid JSON literals alone
                return ': "' + val + '"' + suffix
            return _re.sub(
                r':\s*([A-Za-z][^",\n\{\}\[\]]*?)(\s*[,\n\}\]])',
                _replacer, s)
        text = _fix_unquoted_values(text)
        # Fix raw newlines/tabs INSIDE JSON string values.
        # A raw \n or \t inside "key": "value\nwith newline" is invalid JSON.
        # Replace them with a space when they appear inside a quoted string.
        def _fix_newlines_in_strings(s):
            result = []
            in_string = False
            i = 0
            while i < len(s):
                ch = s[i]
                if ch == '\\' and in_string:
                    # escaped char — keep as-is (consumes next char too)
                    result.append(ch)
                    i += 1
                    if i < len(s):
                        result.append(s[i])
                    i += 1
                    continue
                if ch == '"':
                    in_string = not in_string
                    result.append(ch)
                elif in_string and ch in ('\n', '\r', '\t'):
                    # Raw control char inside string — replace with space
                    result.append(' ')
                else:
                    result.append(ch)
                i += 1
            return ''.join(result)
        text = _fix_newlines_in_strings(text)
        # Fix unescaped double-quote characters INSIDE JSON string values.
        # Cause: Qwen writes  "course": "Patient had "Emergency" PTCA done."
        # The embedded "Emergency" breaks JSON: parser thinks the value ended
        # at the first unescaped " before Emergency, then can't find the expected ,
        # → "Expecting ',' delimiter" at that character position.
        # Solution: state-machine scan; escape any " that is NOT a structural
        # string-open or string-close (identified by what follows it).
        def _fix_inner_quotes(s):
            out = []
            in_str = False
            esc = False
            i = 0
            while i < len(s):
                ch = s[i]
                if esc:
                    out.append(ch); esc = False; i += 1; continue
                if ch == '\\':
                    out.append(ch); esc = True; i += 1; continue
                if not in_str:
                    out.append(ch)
                    if ch == '"': in_str = True
                else:
                    if ch == '"':
                        # Peek ahead (skip spaces/tabs only, NOT newlines)
                        # to determine if this is a legitimate closing quote
                        j = i + 1
                        while j < len(s) and s[j] in (' ', '\t'): j += 1
                        nxt = s[j] if j < len(s) else ''
                        if nxt in (':', ',', '}', ']', '\n', '\r', ''):
                            # Structural char → legitimate closing quote
                            out.append(ch); in_str = False
                        else:
                            # Non-structural char after " → unescaped inner quote
                            out.append('\\'); out.append('"')
                    else:
                        out.append(ch)
                i += 1
            return ''.join(out)
        text = _fix_inner_quotes(text)
        # Fix missing comma between adjacent fields: "value"\n    "key":
        # Happens when Qwen omits the comma separator between two object fields.
        # Safe: only inserts comma when a closing quote is followed by whitespace
        # then another opening quote that is itself followed by a colon (= a key).
        # This avoids incorrectly inserting commas between value and array elements.
        text = _re.sub(r'(")\s*\n(\s*"(?=[^"]*"\s*:))', r'\1,\n\2', text)
        # Pattern: "key": value, ... "key": → remove the first one
        seen = {}
        def _remove_dup_keys(json_str):
            # Simple pass: remove lines with duplicate keys in same object level
            lines = json_str.split('\n')
            result_lines = []
            obj_stack = []  # track brace depth
            key_seen = [set()]
            depth = 0
            for line in lines:
                stripped = line.strip()
                # Track depth changes
                opens = stripped.count('{') - stripped.count('}')
                if opens > 0:
                    for _ in range(opens):
                        key_seen.append(set())
                        depth += 1
                elif opens < 0:
                    for _ in range(-opens):
                        if len(key_seen) > 1:
                            key_seen.pop()
                        depth = max(0, depth - 1)
                # Check for duplicate key
                m = _re.match(r'\s*"([^"]+)"\s*:', stripped)
                if m:
                    key = m.group(1)
                    if key in key_seen[-1]:
                        continue  # skip duplicate key line
                    key_seen[-1].add(key)
                result_lines.append(line)
            return '\n'.join(result_lines)
        text = _remove_dup_keys(text)
        # Remove trailing commas before } or ] (left by duplicate key removal)
        text = _re.sub(r',(\s*[}\]])', r'\1', text)
        return text

    def _call_ollama(self, base64_image, prompt, doc_type="DEFAULT",
                     num_ctx_override=None, num_predict_override=None):
        num_ctx, num_predict, _ = DOC_TYPE_SETTINGS.get(
            doc_type, DOC_TYPE_SETTINGS["DEFAULT"])
        # Allow caller to override context/predict for dynamic escalation
        if num_ctx_override is not None:
            num_ctx = num_ctx_override
        if num_predict_override is not None:
            num_predict = num_predict_override
        payload = {
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": prompt, "images": [base64_image]}],
            "stream": False,
            "options": {
                "temperature": 0.0,
                "num_ctx":     num_ctx,
                "num_predict": num_predict,
                "num_thread":  80,
            }
        }
        print(f"    → Ollama: doc={doc_type} num_ctx={num_ctx} num_predict={num_predict}")
        with QwenModel._ollama_semaphore:
            try:
                response = requests.post(OLLAMA_URL, json=payload, timeout=(10, 1800))
                if response.status_code == 500:
                    try:    err_body = response.text[:300]
                    except: err_body = "(unreadable)"
                    print(f"    ❌ Ollama HTTP 500: {err_body}")
                    return {"error": f"ollama_http_500: {err_body[:100]}"}
                if response.status_code != 200:
                    return {"error": f"ollama_http_{response.status_code}"}
                content = response.json().get("message", {}).get("content", "")
                print(f"    → Response: {len(content)} chars")
                return content
            except requests.exceptions.Timeout:
                print("    ⚠️  Timeout")
                return {"error": "timeout"}
            except requests.exceptions.ConnectionError:
                print("    ⚠️  Connection failed")
                return {"error": "connection_failed"}
            except Exception as e:
                print(f"    ⚠️  Error: {e}")
                return {"error": str(e)}

    def extract_prescription_from_ocr(self, ocr_text):
        lines = ocr_text.splitlines()
        prescription_data = {"drug_name": None, "dosage": None, "prescription_details": None}
        for line in lines:
            clean = line.strip()
            upper = clean.upper()
            if "VERFEN" in upper or "VERMOR" in upper or "PATCH" in upper or "TRANSDERMAL" in upper:
                continue
            if "FENTANYL" in upper:
                prescription_data["prescription_details"] = clean
                dose_match = re.search(r'(\d+\s*(?:mcg|mg|ml))', clean, re.IGNORECASE)
                if dose_match:
                    prescription_data["dosage"] = dose_match.group(1)
                drug = re.sub(r'\d+\s*(mcg|mg|ml)', '', clean, flags=re.IGNORECASE)
                drug = re.sub(r'[:\-]+', ' ', drug)
                drug = re.sub(r'\s+', ' ', drug).strip()
                prescription_data["drug_name"] = drug
                break
        return prescription_data

    def clean_narcotic_output(self, parsed):
        remove_keys = ["issued_by", "received_by", "authorised_doctor",
                       "authorized_doctor", "reg_number", "reg_no", "stamp", "signature"]
        if "prescriptions" in parsed:
            for item in parsed["prescriptions"]:
                for k in remove_keys: item.pop(k, None)
        else:
            for k in remove_keys: parsed.pop(k, None)
        return parsed

    def fix_prescription_data(self, parsed, ocr_text):
        actual = self.extract_prescription_from_ocr(ocr_text)
        if "prescriptions" in parsed:
            for item in parsed["prescriptions"]:
                if actual["drug_name"]:    item["drug_name"] = actual["drug_name"]
                if actual["dosage"]:       item["dosage"] = actual["dosage"]
                if actual["prescription_details"]: item["prescription_details"] = actual["prescription_details"]
        else:
            if actual["drug_name"]:    parsed["drug_name"] = actual["drug_name"]
            if actual["dosage"]:       parsed["dosage"] = actual["dosage"]
            if actual["prescription_details"]: parsed["prescription_details"] = actual["prescription_details"]
        return parsed

    def extract_json_multi(self, file_list: list, ocr_texts: list, document_type: str) -> dict:
        if not file_list:
            return {"error": "no files provided"}
        if len(file_list) == 1:
            return self.extract_json(file_list[0], ocr_texts[0], document_type)
        try:
            num_ctx, num_predict, img_size = DOC_TYPE_SETTINGS.get(
                document_type, DOC_TYPE_SETTINGS["DEFAULT"])
            b64_images = []
            raw_bytes_list = []   # kept for resize-on-timeout
            for f in file_list:
                f.seek(0)
                img_bytes = f.read()
                if not self.is_blank_image(img_bytes):
                    b64_images.append(self.encode_image(img_bytes, img_size=img_size))
                    raw_bytes_list.append(img_bytes)
            if not b64_images:
                return {"skip": "all pages blank"}
            combined_ocr = "\n--- PAGE BREAK ---\n".join(
                t for t in ocr_texts if t and t.strip())
            base_prompt = PROMPTS.get(document_type, PROMPTS.get("GENERAL", ""))
            if document_type == "SURGICAL SAFETY CHECKLIST":
                base_prompt = """You are reading a KIMS Hospital SURGICAL SAFETY CHECKLIST image.
The form may be rotated sideways or upside-down. Read it regardless of orientation.

For each field below, look at the actual checkbox that is TICKED (has a mark inside it).
Report ONLY what the ticked checkbox says. Do not guess. If unclear, write "".

Important: Some items have both a Yes box AND a No box. Tick = that box is selected.
- If the "Yes" box is ticked → write "Yes"
- If the "No" box is ticked → write "No"  
- If a single checkbox is ticked (confirm-type) → write "Yes"
- If no box is ticked → write ""
- For Time fields → write the actual time shown

Do NOT include patient name, age, sex, or IP number.

Return ONLY this JSON:
{
  "date": "",
  "sign_in": {
    "time": "",
    "patient_confirmed_identity": "",
    "patient_confirmed_site": "",
    "patient_confirmed_procedure": "",
    "patient_confirmed_consent": "",
    "surgeon_confirmed_marking": "",
    "anaesthetist_confirmed_completeness": "",
    "anaesthetist_confirmed_pulse_oximeter": "",
    "anaesthetist_confirmed_following": "",
    "known_allergy": "",
    "difficult_airway_aspiration_risk": "",
    "risk_of_blood_loss": "",
    "diathermy_pad_electrosurgical": "",
    "surgical_profile_virology": "",
    "warmers_present": "",
    "hair_removal_checked": ""
  },
  "time_out": {
    "time": "",
    "team_introductions_confirmed": "",
    "surgeon_anaes_nurse_verbally_confirmed_patient": "",
    "surgeon_anaes_nurse_verbally_confirmed_site": "",
    "surgeon_anaes_nurse_verbally_confirmed_procedure": "",
    "surgeon_reviewed_critical_steps": "",
    "anaesthesia_team_reviewed_concerns": "",
    "nursing_team_confirmed_sterility": "",
    "antibiotic_prophylaxis_given": "",
    "dvt_prophylaxis_given": "",
    "diabetes_glycemic_control": "",
    "essential_imaging_displayed": ""
  },
  "sign_out": {
    "time": "",
    "procedure_name_recorded": "",
    "instrument_sponge_needle_counts_correct": "",
    "specimen_labelling_confirmed": "",
    "equipment_problems_addressed": "",
    "surgeon_anaes_nurse_reviewed_recovery_concerns": ""
  },
  "surgeon_name": "",
  "anaesthetist_name": "",
  "coordinator_nurse_name": "",
  "time_final": ""
}"""

            if document_type == "INTRAOPERATIVE NURSING RECORD":
                base_prompt = """You are extracting data from a KIMS Hospital INTRAOPERATIVE NURSING RECORD form.
This form records surgical procedure details, drain/catheter info, instrument counts, and nursing staff.
The form may have a patient sticker covering part of the heading — ignore the sticker and extract all visible data.

Return ONLY this JSON (no explanation):
{
  "procedure_start_time": "",
  "end_time": "",
  "specimen": "",
  "pathology_type": "",
  "time_sent": "",
  "time_of_report": "",
  "implants_location": "",
  "packing_drains_catheters": [
    {"type": "", "size": "", "site": "", "drain_type": "", "drain_size": "", "amount": "", "sign": ""}
  ],
  "counts": {
    "pre_op":   {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "relief":   {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "at_close": {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "final":    {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""}
  },
  "count_correct": "",
  "surgeon_informed_time": "",
  "notes": "",
  "scrub_nurse_name": "",
  "circulating_nurse_name": ""
}"""

            elif document_type == "PRE OPERATIVE CHECKLIST":
                base_prompt = """You are reading a CROPPED image of a KIMS Hospital PRE OPERATIVE CHECKLIST.
This image shows ONLY two parts of the form:
  LEFT SIDE: Item numbers (1-23) with a narrow strip
  RIGHT SIDE: Three checkbox columns labeled: Yes | No | N/A

For each item number visible, ONE of the three columns has a hand-written tick mark (✓ or /).

YOUR TASK: For each item number 1-23, look at the right side and identify which column has a tick.

RULES:
- Tick in the "Yes" column → write "Yes"
- Tick in the "No" column → write "No"
- Tick in the "N/A" column → write "N/A"
- No tick visible → write ""
- The grid borders/lines are NOT ticks — only hand-drawn marks count

Notes for specific items:
- Item 8 (NBM): If Yes, there is a Time written — extract it (e.g. "2am")
- Item 20 (Blood): If Yes, there are blood product details written — extract them
- Item 22 (Films): Extract any CT/MRI/X-RAY counts written

Do NOT include patient name, IP number, signatures, or "done by" info.

Return ONLY this JSON:
{
  "patient_name": "",
  "ip_no": "",
  "date": "",
  "vitals": {"bp": "", "pulse": "", "respiratory_rate": "", "spo2": "", "temperature": ""},
  "checklist": [
    {"item_no": 1, "description": "Preoperative preparation documented", "status": ""},
    {"item_no": 2, "description": "Vital Signs Recorded", "status": ""},
    {"item_no": 3, "description": "AM Care / Sponge / Level of Consciousness", "status": ""},
    {"item_no": 4, "description": "Urinary Output Amount / Time / On Catheter", "status": ""},
    {"item_no": 5, "description": "Enema / Bowel wash / Laxatives", "status": ""},
    {"item_no": 6, "description": "Pre-op medication given", "status": ""},
    {"item_no": 7, "description": "Skin preparation", "status": ""},
    {"item_no": 8, "description": "NBM", "status": "", "time": ""},
    {"item_no": 9, "description": "Consent for surgery", "status": ""},
    {"item_no": 10, "description": "Marking of site", "status": ""},
    {"item_no": 11, "description": "Patient UHID/IP number & band numbers identification", "status": ""},
    {"item_no": 12, "description": "Medication profile on chart", "status": ""},
    {"item_no": 13, "description": "Allergies", "status": ""},
    {"item_no": 14, "description": "Dentures/Partial Plates on chart", "status": ""},
    {"item_no": 15, "description": "Hearing aids", "status": ""},
    {"item_no": 16, "description": "False eye (L/R)", "status": ""},
    {"item_no": 17, "description": "Prosthesis removed", "status": ""},
    {"item_no": 18, "description": "Jewellery/other metal removed", "status": ""},
    {"item_no": 19, "description": "High risk Consent", "status": ""},
    {"item_no": 20, "description": "Blood requirement", "status": "", "details": ""},
    {"item_no": 21, "description": "X Rays, CT Scan & MRI film sent", "status": ""},
    {"item_no": 22, "description": "Total no. of films sent to OT", "status": "", "details": ""},
    {"item_no": 23, "description": "PAC Done", "status": ""}
  ],
  "done_by": "",
  "done_by_date_time": "",
  "handed_over": "",
  "handed_over_date_time": ""
}"""

            elif document_type == "PREANESTHETIC EVALUATION":
                base_prompt = """You are extracting data from a KIMS Hospital Preanesthetic Evaluation form.
This is a handwritten form. Extract EVERY visible value — do not leave fields empty if data is present.

IMPORTANT: The form has a patient sticker or handwritten name at top. Read all sections carefully.

Return ONLY this JSON (no explanation, no markdown):
{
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
  "comorbidities": {
    "dm": "",
    "htn": "",
    "asthma": "",
    "angina": "",
    "dyspnoea": "",
    "apd": "",
    "jaundice": "",
    "allergy": "",
    "hypothyroid": ""
  },
  "previous_anaes_experience": "",
  "medication": "",
  "cvs": {
    "pr": "",
    "pp": "",
    "bp": "",
    "heart_sounds": "",
    "cyanosis": "",
    "clubbing": "",
    "stress_tolerance": ""
  },
  "respiration": {
    "cough_uri": "",
    "expectoration": "",
    "trachea": "",
    "lungs": ""
  },
  "cns": {
    "level_of_consciousness": "",
    "cva": "",
    "carotid_bruit": "",
    "seizures": ""
  },
  "git": {
    "abdomen": "",
    "liver": "",
    "spleen": ""
  },
  "musculo_skeletal": {
    "neck_movements": "",
    "teeth": "",
    "oral_hygiene": "",
    "spine": "",
    "tmj": "",
    "intubation_difficulty": ""
  },
  "investigations": {
    "blood_group": "",
    "rh_type": "",
    "hb": "",
    "tlc": "",
    "pcv": "",
    "platelets": "",
    "pt": "",
    "inr": "",
    "aptt": "",
    "bt": "",
    "ct": "",
    "bs": "",
    "bu": "",
    "s_creatinine": "",
    "s_electrolytes": "",
    "lft": "",
    "tsh": "",
    "ft4": "",
    "crp": "",
    "serology": ""
  },
  "special_investigations": {
    "ekg": "",
    "cxr": "",
    "echo": "",
    "cath_angio": "",
    "pft": "",
    "mri_ct": ""
  },
  "advice": [],
  "remarks_problems": "",
  "anaesthetist_name": "",
  "date": ""
}

EXTRACTION RULES:
1. patient_name: from handwritten name at top of form
2. age_gender: e.g. "2y/F", "65Y/Female"
3. diagnosis: from the diagnosis field (may be multiple lines)
4. asa_grade: Roman numeral e.g. "IV"
5. comorbidities: write the value if present (e.g. htn="Yes", dm="No"), leave "" if blank
6. investigations: extract every lab value visible (e.g. hb="17.1", tlc="12,240")
7. special_investigations: write full text for each (e.g. ekg="NSR 112, RVH")
8. advice: each advice point as a separate string in the array
9. Extract ALL handwritten values — nothing should be left blank if data is visible"""

            elif document_type == "DOCTOR NOTES":
                base_prompt = """You are transcribing a DOCTOR'S NOTES page from a hospital.
Read ALL handwritten text visible on this page. This is a single page.

The form columns are: Date & Time | Dept | Doctor's Notes | Sign.

TASK: Read and transcribe every word written in the Doctor's Notes column.
Include: drug names, dosages, clinical findings, instructions, diagnoses — everything written.
Ignore: patient sticker at top-left (name, IP number, age, doctor name printed on sticker).

Return ONLY this JSON, nothing else:
{
  "doctor_notes": [
    {
      "date_time": "date and time from the Date & Time column, e.g. 30/12/25 9:45pm",
      "dept": "department if written",
      "raw_note": "complete transcription of all handwritten text in the notes column, one line per \\n",
      "sign": "signature/initials if visible"
    }
  ]
}"""

            elif document_type == "INVESTIGATION RESULT CHART":
                base_prompt = """You are extracting data from a KIMS Hospital INVESTIGATION RESULT CHART.

This is a HANDWRITTEN GRID with:
- LEFT COLUMN: parameter/test names (row headers)
- TOP ROW: DATE headers written as DD/MM/YY
- CELLS: handwritten values — each cell belongs to ONE specific row AND ONE specific column

STRICT RULES:
1. Each value belongs to EXACTLY ONE date column — do NOT copy a value to other date columns.
2. If a cell is BLANK for a date, do NOT include it — leave it out entirely.
3. SKIP "Non reactive", "Non-reactive" — do not include these.
4. Read dates from the TOP ROW exactly as written (DD/MM/YY). Copy EXACTLY — do not change.
5. Do NOT include patient sticker details (name, IP, doctor).
6. Values only appear ONCE — in their actual column. Never duplicate.

PARAMETER ROW LABELS to scan (left column):
Hb, PCV, RBC, WBC, N/L/E/M, Platelets, ESR, MP (Smear), Dengue IgM, Para F/V,
Ca, Mg, PO4, INR, NR, APTT-Test, Control, RBS (Glucose), PT, Urea, Creatinine,
Sodium, Potassium, Chlorides, Total bilirubin, Direct bilirubin, Indirect bilirubin,
SGPT/ALT, SGOT/AST, Alk.Phosphatase, Total proteins, Albumin, Globulin,
CPK, CPK-MB, Trop-I, Trop-T, FDP, IL-6, CRP, D Dimer, LDH, PCT,
Fibrinogen, HIV-I&II, HBsAg, Anti-HCV, Ferritin, C/S Blood, C/S Urine, C/S ET

EXAMPLE showing correct extraction (values only in their actual column, NOT repeated):
Image has dates: 19/11/25, 20/11/25, 21/11/25
Image has: Hb=17.1 on 19/11/25, Hb=12.8 on 20/11/25 only; NR=1.15 on 19/11/25 only; Creatinine=0.23 on 19/11/25 AND 0.43 on 20/11/25

Correct output:
{
  "results": [
    {
      "date": "19/11/25",
      "parameters": [
        {"name": "Hb", "value": "17.1"},
        {"name": "PCV", "value": "52.0"},
        {"name": "WBC", "value": "12,240"},
        {"name": "Platelets", "value": "2.31"},
        {"name": "NR", "value": "1.15"},
        {"name": "RBS (Glucose)", "value": "85"},
        {"name": "Urea", "value": "47"},
        {"name": "Creatinine", "value": "0.23"},
        {"name": "Sodium", "value": "141.4"},
        {"name": "Potassium", "value": "5.1"},
        {"name": "Chlorides", "value": "106.8"},
        {"name": "CRP", "value": "0.1"}
      ]
    },
    {
      "date": "20/11/25",
      "parameters": [
        {"name": "Hb", "value": "12.8"},
        {"name": "PCV", "value": "38.1"},
        {"name": "WBC", "value": "11,860"},
        {"name": "Platelets", "value": "1.7"},
        {"name": "Creatinine", "value": "0.43"}
      ]
    },
    {
      "date": "21/11/25",
      "parameters": [
        {"name": "Hb", "value": "11.9"},
        {"name": "PCV", "value": "35.4"},
        {"name": "WBC", "value": "12,970"},
        {"name": "Platelets", "value": "55,000"}
      ]
    }
  ]
}

Return ONLY valid JSON. No explanation. No markdown.
{
  "results": [
    {
      "date": "DD/MM/YY",
      "parameters": [
        {"name": "parameter name as on form", "value": "value as written"}
      ]
    }
  ]
}"""

            elif document_type == "OTHER INVESTIGATION RESULT":
                base_prompt = """You are extracting data from a KIMS Hospital OTHER INVESTIGATION RESULT page.
This page has a CRITICAL RESULTS REPORTING section with up to 4 numbered boxes.
Each box has: Critical Result, Received by, Date, Time, Read back verified, Received from, Informed to, Action taken.
Extract only boxes that have data filled in. Skip completely blank boxes.
Return ONLY this JSON (no explanation):
{
  "critical_results": [
    {
      "box_no": 1,
      "critical_result": "",
      "received_by": "",
      "date": "",
      "time": "",
      "read_back_verified": "",
      "received_from": "",
      "informed_to": "",
      "action_taken": ""
    }
  ]
}"""

            elif document_type == "NURSING INITIAL ASSESSMENT":
                base_prompt = """You are extracting data from a NURSING INITIAL ASSESSMENT form.

This form captures the initial nursing assessment when a patient is admitted.
Extract ALL visible fields carefully.

The form has these sections:
- Patient details (top): Patient Name, UMR Number, Age/Gender, Doctor Name, Department, DOA, IP Number, NS/Room
- Receiving: DOC date/time, mode (Wheel-Chair/Stretcher/Walking), Receiving Time, Duty Doctor
- Handing of Valuables: value shown in a box (None/list of items)
- Vitals: BP (mmHg), SpO2 (%), Level of Consciousness, HR (BPM), Temp (°F), RR (RPM), Weight (Kg), Height (cm), BMI
- Orientation to Patient: checked boxes (Room/A/C/TV/Nurse call bell/F&B Service)
- Speech: value in box (Normal/Slurred/Aphasia etc.)
- Impairment/Disability: value
- Ability to eat: value (Fully dependent/Independent etc.)
- Ability to bath: value
- Allergies/Adverse reactions: value
- Medication Reconciliation list: NA or details
- Sleeping pattern: Normal/Abnormal
- Respiration Breathing Pattern: Normal/Abnormal
- Gastrointestinal condition: Normal/Abnormal
- Bowel: Regular/Irregular
- Bladder: Normal/Abnormal
- Skin: Warm/Cool/Dry etc.
- Pressure sore: None/present
- Fluid Intake process: Oral/IV etc.
- Appetite: Good/Fair/Poor
- Diet: Yes/No
- Intake mode: Oral/NG etc.
- Coping mechanism: value
- Family Needs: Yes/No
- Spiritual needs: Yes/No
- Language Spoken: value (Telugu/Hindi/English etc.)
- Pain Assessment (Verbal Descriptor Scale): No Pain(0) or pain level
- Nursing Initial Assessment Done By: nurse name
- Task completed time: datetime

IMPORTANT: If a field is not visible on THIS page, return empty string "" — do NOT write "NA".
"NA" means the patient has no data for that field.
Use "" only when the field simply does not appear on this page.

Return ONLY this JSON (no explanation):
{
  "patient_details": {
    "patient_name": "",
    "umr_no": "",
    "age_gender": "",
    "doctor_name": "",
    "department": "",
    "doa": "",
    "ip_no": "",
    "ward_room_bed": ""
  },
  "receiving_details": {
    "received_via": "",
    "doc_date": "",
    "receiving_date_time": "",
    "duty_doctor": ""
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
  "orientation_to_patient": "",
  "speech": "",
  "impairment_disability": "",
  "ability_to_eat": "",
  "ability_to_bath": "",
  "allergies_adverse_reactions": "",
  "sleeping_pattern": "",
  "respiration_breathing_pattern": "",
  "gastrointestinal_condition": "",
  "bowel": "",
  "bladder": "",
  "skin": "",
  "pressure_sore": "",
  "fluid_intake_process": "",
  "appetite": "",
  "diet": "",
  "intake_mode": "",
  "coping_mechanism": "",
  "family_needs": "",
  "spiritual_needs": "",
  "language_spoken": "",
  "pain_assessment": "",
  "completed_by": "",
  "task_completed_time": ""
}"""

            elif document_type == "NURSE PROGRESS NOTES":
                base_prompt = """You are extracting data from a NURSE'S PROGRESS NOTES page.

The page contains nursing progress note entries. Each entry has this format:
  "Progress Notes Documented By <NURSE_NAME> on <DD-MM-YYYY> <HH:MM>"
  followed by bullet points or lines of nursing activities.

EXAMPLE 1 — clean entry:
  Progress Notes Documented By Indhuja on 23-11-2025 04:01
  MONITORED VITALS AND RECORDED IN POST OPERATIVE CARDIO THORACIC CHART
  MEASURED DRAINS
  MEASURED URINE OUTPUT
  POSITION CHANGED
  CHEST PHYSIO GIVEN

Extract as:
  documented_by = "Indhuja"
  documented_on = "23-11-2025"
  time = "04:01"
  notes = ["MONITORED VITALS AND RECORDED IN POST OPERATIVE CARDIO THORACIC CHART",
           "MEASURED DRAINS", "MEASURED URINE OUTPUT", "POSITION CHANGED",
           "CHEST PHYSIO GIVEN"]

EXAMPLE 2 — faded/sparse page (Image_284):
  Progress Notes Documented By G Manisree on 17-11-2025 02:08
  WAITNG FOR SURGERY
  NO FEVER SPIKES
  CHILD IS SLEEPING WELL

Extract as:
  documented_by = "G Manisree"
  documented_on = "17-11-2025"
  time = "02:08"
  notes = ["WAITNG FOR SURGERY", "NO FEVER SPIKES", "CHILD IS SLEEPING WELL"]

RULES:
1. Each "Progress Notes Documented By..." line starts a NEW entry.
2. Extract documented_by (nurse name), documented_on (date), time from the header line.
3. All lines AFTER the header line and BEFORE the next header line = notes for that entry.
4. Do NOT include investigation values, medication names, or lab results in notes —
   only include the nursing activity text visible on this page.
5. If text is garbled or merged (e.g. "MONITOREDVITALSANDRECORDED"), reconstruct by
   inserting spaces at obvious word boundaries.
6. summary_period = date range covered by all entries on this page.

Return ONLY this JSON (no explanation):
{
  "summary_period": "",
  "progress_notes": [
    {
      "documented_by": "",
      "documented_on": "",
      "time": "",
      "notes": []
    }
  ]
}"""

            elif document_type == "ECG REPORT":
                base_prompt = """You are extracting data from an ECG (Electrocardiogram) report printout.

The ECG measurement block contains these fields in this EXACT ORDER (left to right, top to bottom):
  Rate (bpm) | PR (ms) | QRSD (ms) | QT (ms)
  QTc (ms)   | Axis P  | Axis QRS  | Axis T

CRITICAL — field definitions (do NOT confuse these):
- "Rate" or "Rate (bpm)" → rate field (e.g. 143)
- "PR" or "PR (ms)"      → pr field (e.g. 123)
- "QRSD" or "QRS" or "QRSD (ms)" → qrsd field (e.g. 124) — this is QRS DURATION
- "QT" or "QT (ms)"     → qt field (e.g. 329) — this is QT INTERVAL, comes AFTER QRSD
- "QTc" or "QTC (ms)"   → qtc field (e.g. 508) — this is CORRECTED QT, comes AFTER QT
- "--AXIS--" block: P value → axis.p, QRS value → axis.qrs, T value → axis.t

EXAMPLE — if the ECG shows:
  Rate 143  PR 123  QRSD 124  QT 329  QTc 508
  Axis: P=49  QRS=144  T=-34
Then extract:
  rate=143, pr=123, qrsd=124, qt=329, qtc=508, axis_p=49, axis_qrs=144, axis_t=-34

WARNING: The image may be ROTATED or SIDEWAYS. Read all visible numbers regardless of orientation.

Return ONLY this JSON (no explanation):
{
  "date_time": "",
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
    "chest_mm_per_mv": ""
  }
}"""

            elif document_type == "GRBS CHART":
                base_prompt = """You are reading a BLOOD SUGAR MONITORING GRBS CHART image.

The table has 15 columns. Read EVERY row and extract ALL 15 values per row.

Here is the EXACT column order — assign values by POSITION (left to right):
Position 1  → "sno"              (row group number: 1, 2, 3, 4...)
Position 2  → "date"             (DD-MM-YYYY, one date per group of rows)
Position 3  → "time"             (HH:MM — READ HANDWRITTEN VALUES INCLUDING RED INK)
Position 4  → "grbs_value"       (number — READ HANDWRITTEN VALUES INCLUDING RED INK)
Position 5  → "diet"             (NBM / Clear Liquid / Clear Liquid Diet / NG Feed — NEVER contains "Fasting" or "Random")
Position 6  → "meal_status"      (Fasting / Random — these words ALWAYS go here, never in diet)
Position 7  → "informed_to"      (doctor name, starts with "Dr.")
Position 8  → "urine_sugar"      (NA / negative / value)
Position 9  → "ketones"          (NA / negative / value)
Position 10 → "remarks"          (NIL / 10DBOLUS GIVEN 12ML / Increased 25%D / free text)
Position 11 → "medication_advice"(-- or free text)
Position 12 → "instruction"      (-- or free text)
Position 13 → "administered_by"  (No data / nurse name)
Position 14 → "submitted_by"     (nurse name: vijayalakshmi/Vanaja/Shima/Samhitha/Vijaya/Indhija)
Position 15 → "source"           (GRBS / Nutritional Reassessment Form)

EXAMPLES — extract each visible row exactly like this:
Row with NBM:
  1 | 04-12-2025 | 09:00 | 45 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | 10DBOLUS GIVEN 12ML | -- | -- | No data | vijayalakshmi | GRBS
  → sno=1, date=04-12-2025, time=09:00, grbs_value=45, diet=NBM, meal_status=Fasting,
    informed_to=Dr. Anil Kumar Dharmapuram, urine_sugar=NA, ketones=NA,
    remarks=10DBOLUS GIVEN 12ML, medication_advice=--, instruction=--,
    administered_by=No data, submitted_by=vijayalakshmi, source=GRBS

Row with Clear Liquid Diet (continuation page, no heading visible):
  11 | 24-11-2025 | 07:28 | 70 | Clear Liquid | Random | Dr. Anil Kumar Dharmapuram | NA | NA | NIL | -- | -- | No data | Indhuja | GRBS
  → sno=11, date=24-11-2025, time=07:28, grbs_value=70, diet=Clear Liquid Diet, meal_status=Random,
    informed_to=Dr. Anil Kumar Dharmapuram, urine_sugar=NA, ketones=NA,
    remarks=NIL, medication_advice=--, instruction=--,
    administered_by=No data, submitted_by=Indhuja, source=GRBS

CRITICAL — Multiple rows under same S.No+Date group (each time entry = one separate row):
  SCENARIO A — S.No label appears mid-group (label is next to middle row, not first):
  On the page you see date=21-11-2025 with the "14" label appearing next to the 16:00 row,
  but 19:00 ALSO has date=21-11-2025 and appears ABOVE the "14" label.
  ALL rows with date=21-11-2025 are sno=14:
      14 | 21-11-2025 | 19:00 | 83  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | RESTARTED 25%D INFUSION | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 16:00 | 91  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | negative | 25%D 12ML GIVEN BOLUS | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 11:00 | 105 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | NIL | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 09:16 | 208 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | nil | -- | -- | No data | SARASWATHI | GRBS
      14 | 21-11-2025 | 23:51 | 90  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | Dextrose given | -- | -- | No data | SARASWATHI | GRBS
      14 | 21-11-2025 | 20:01 | 54  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL | -- | -- | No data | Vanaja | GRBS
      14 | 21-11-2025 | 17:00 | 65  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | nil | -- | -- | No data | Vanaja | GRBS
      14 | 21-11-2025 | 14:00 | 80  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL | -- | -- | No data | Vanaja | GRBS
  → Produce EIGHT separate JSON rows, ALL with sno="14", date="21-11-2025".
  The 19:00 row has NO "14" label next to it — but it still belongs to sno=14 because the date matches.

  SCENARIO B — Top-of-page orphan rows with NO S.No AND NO Date visible:
  On Image_137 (date 04-12-2025 11:44 AM header), the very top rows show:
    19:00 | 83  | NBM | Fasting | Dr. Anil Kumar | NA | NA | RESTARTED 25%D INFUSION | -- | -- | No data | vijayalakshmi | GRBS
    16:00 | 91  | NBM | Fasting | Dr. Anil Kumar | NA | negative | 25%D 12ML GIVEN BOLUS | -- | -- | No data | vijayalakshmi | GRBS
  These have NO S.No and NO date visible. The FIRST labeled group below them is "14" with date 21-11-2025.
  Therefore these orphan rows are ALSO sno="14", date="21-11-2025".
  Extract them as:
    {"sno":"14","date":"21-11-2025","time":"19:00","grbs_value":"83","diet":"NBM","meal_status":"Fasting",...}
    {"sno":"14","date":"21-11-2025","time":"16:00","grbs_value":"91","diet":"NBM","meal_status":"Fasting",...}
  NEVER skip these rows. They are visible in the image and must appear in grbs_readings.

  SCENARIO C — Rows far below S.No label (diet/nurse changes do NOT start new S.No):
  S.No 11 (24-11-2025) has early morning rows (07:xx) AND afternoon rows (13:30, 16:47).
  The afternoon rows have a different nurse (Denesh Moorthi) but same date → same S.No=11.
      11 | 24-11-2025 | 16:47 | 307 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | NILLL | -- | -- | No data | Denesh Moorthi | GRBS
      11 | 24-11-2025 | 13:30 | 10  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL  | -- | -- | No data | Denesh Moorthi | GRBS
  These belong to S.No 11, NOT to S.No 12.

  NEVER merge time entries. NEVER skip rows. The sno+date columns are merged cells in the image
  — all other columns (time, grbs_value, diet, remarks, nurse) have individual values per row.

RULES:
1. READ ALL 15 CELLS per row — do not skip any cell even if its column heading is not visible.
2. Read handwritten and RED INK numbers for time and grbs_value.
3. S.No AND Date are BOTH shared across ALL rows in a group. A single S.No+Date group
   can have MANY rows (one per time entry). Extract EVERY time entry as a separate row,
   repeating the same sno and date for each. DO NOT collapse multiple time entries into one row.

   CRITICAL — ROW OWNERSHIP RULES (apply these to EVERY page, for ANY date/S.No):
   a) S.No label position: The S.No number appears ONCE in the left margin, typically
      aligned with only ONE of the rows in its group (often the middle row, not the first).
      ALL rows sharing the SAME DATE — both ABOVE and BELOW the S.No label — belong to
      that S.No group, until the next different date/S.No boundary.
   b) Top-of-page orphan rows — ALWAYS EXTRACT THESE: On continuation pages, rows at the
      very TOP of the image may have NO visible S.No AND NO visible Date. DO NOT skip them.
      To assign sno and date to these rows:
        STEP 1 — Look at the FIRST S.No label that appears lower on the page (e.g. "14").
        STEP 2 — Look at its date (e.g. 21-11-2025).
        STEP 3 — The top orphan rows belong to THAT SAME S.No and date ONLY if they share
                 the same date. If the date is also missing, assign the same sno as the
                 first labeled group and infer the date from context (header or nearby rows).
        STEP 4 — If you truly cannot determine the date, still extract the row with
                 sno=<first_labeled_sno>, date="" rather than skipping it.
   c) S.No label appears mid-group: The S.No marker appears ONCE in the left margin, often
      next to the 2nd, 3rd, or 4th row — NOT the first. ALL rows with that same date
      (including those ABOVE the S.No label on the same page) belong to that S.No.
      Example: "14" is next to 16:00 row, but 19:00 with the same date is ALSO sno=14.
   g) NEXT-S.No inference rule: If orphan rows at top have no S.No AND no date visible,
      look at the NEXT S.No group that appears below them. The orphan rows belong to
      S.No = (next_visible_sno + 1) with the continuation date from the page header or
      from the patient footer line. Example: if next visible S.No is "14" and orphan rows
      are above it → orphan rows are sno="14" (they are the last rows of group 14 that
      started on the previous page but the "14" label is printed only once mid-group).
   d) Bottom rows of a group: All rows between S.No N and S.No N-1 (next group up) belong
      to S.No N, even rows far below the label, even if the nurse name or diet changes.
   e) Date is the ONLY reliable group boundary: every row with the SAME date belongs to
      the SAME S.No group. When S.No is unclear or missing, use the date to assign it.
   f) NEVER skip rows: every visible row in the table — whether at the top, middle, or
      bottom of the page, whether or not S.No is visible — MUST appear in grbs_readings.
4. If a cell is blank → "". If it shows "--" → "--". If it shows "NA" → "NA".
5. "No data" in administered_by column → keep as "No data".
6. Diet (col 5) and meal_status (col 6) are TWO SEPARATE columns. CRITICAL SPLIT RULE:
   - "Fasting" and "Random" ALWAYS go into meal_status (col 6), NEVER into diet (col 5).
   - Diet contains only the food type: "NBM", "Clear Liquid Diet", "NG Feed", etc.
   - EXAMPLE: if you see "Clear Liquid Fasting Diet" → diet="Clear Liquid Diet", meal_status="Fasting"
   - EXAMPLE: if you see "NBM Fasting" → diet="NBM", meal_status="Fasting"
   - EXAMPLE: if you see "NBM Random" → diet="NBM", meal_status="Random"
7. The two "NA" values after the doctor name → first is urine_sugar, second is ketones.
8. After the two NA values → next cell is remarks (NIL or text).
9. After remarks → "--" is medication_advice, then "--" is instruction.
10. After instruction → "No data" is administered_by.
11. CONTINUATION PAGES: This image may be a continuation page with no GRBS heading visible,
    or with only partial column headers at the top. Extract ALL rows visible in the image
    regardless. Do not stop early — scroll through the entire table top to bottom and
    extract every single row you can see.
12. The source column (col 15) typically shows "GRBS" for all rows. If the source column
    text is garbled or unclear, default source to "GRBS".

Return ONLY this JSON (no explanation):
{
  "patient_details": {
    "patient_name": "",
    "umr_no": "",
    "ip_no": "",
    "age_gender": "",
    "doctor_name": "",
    "department": "",
    "doa": ""
  },
  "grbs_readings": [
    {
      "sno": "",
      "date": "",
      "time": "",
      "grbs_value": "",
      "diet": "",
      "meal_status": "",
      "informed_to": "",
      "urine_sugar": "",
      "ketones": "",
      "remarks": "",
      "medication_advice": "",
      "instruction": "",
      "administered_by": "",
      "submitted_by": "",
      "source": ""
    }
  ],
  "total_readings": 0
}"""
            prompt = (
                f"{base_prompt}\n\n"
                f"NOTE: This document spans {len(b64_images)} pages. "
                f"All pages are provided as images. Extract data from ALL pages "
                f"into ONE complete JSON object.\n\n"
                f"OCR TEXT (all pages):\n{combined_ocr}"
            )
            print(f"    → Multi-image call: {len(b64_images)} pages | "
                  f"doc={document_type} num_ctx={num_ctx} num_predict={num_predict}")
            last_error = None
            for attempt in range(1, MAX_RETRIES + 1):
                payload = {
                    "model": OLLAMA_MODEL,
                    "messages": [{"role": "user", "content": prompt, "images": b64_images}],
                    "stream": False,
                    "options": {"temperature": 0.0, "num_ctx": num_ctx,
                                "num_predict": num_predict, "num_thread": 96}
                }
                try:
                    with QwenModel._ollama_semaphore:
                        resp = requests.post(OLLAMA_URL, json=payload, timeout=(10, 1800))
                    if resp.status_code == 500 and attempt < MAX_RETRIES:
                        print(f"    ↩️  HTTP 500 retry {attempt}")
                        continue
                    if resp.status_code != 200:
                        return {"error": f"ollama_http_{resp.status_code}"}
                    content = resp.json().get("message", {}).get("content", "")
                    if not content:
                        last_error = "empty response"
                        continue
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                    content = content.replace("```json", "").replace("```", "").strip()
                    start = content.find("{")
                    if start != -1:
                        # Brace-match to find the correct closing }
                        _depth = 0; _in_str = False; _end = -1; _j = start
                        while _j < len(content):
                            _c = content[_j]
                            if _c == '\\' and _in_str: _j += 2; continue
                            if _c == '"': _in_str = not _in_str
                            elif not _in_str:
                                if _c == '{': _depth += 1
                                elif _c == '}':
                                    _depth -= 1
                                    if _depth == 0: _end = _j; break
                            _j += 1
                    if start != -1 and _end != -1:
                        parsed = json.loads(content[start:_end+1])
                        parsed = self._normalize_death_summary(parsed, document_type)
                        parsed["_document_type"] = document_type
                        return parsed
                    last_error = "no JSON in response"
                except requests.Timeout:
                    last_error = "timeout"
                    print(f"    ⚠️  Timeout on attempt {attempt}")
                    # On timeout for GRBS CHART, reduce image size to speed up next attempt
                    if document_type == "GRBS CHART" and attempt < MAX_RETRIES:
                        _size_steps = [840, 560, 448]
                        _ctx_steps  = [12288, 8192, 6144]
                        new_sz  = _size_steps[min(attempt - 1, len(_size_steps) - 1)]
                        num_ctx = _ctx_steps[min(attempt - 1, len(_ctx_steps) - 1)]
                        print(f"    ↩️  GRBS timeout → img={new_sz}px num_ctx={num_ctx}")
                        b64_images = [
                            self.encode_image(rb, img_size=new_sz)
                            for rb in raw_bytes_list
                        ]
                    continue
                except Exception as e:
                    last_error = str(e)
                    continue
            return {"error": f"multi_extract_failed: {last_error}"}
        except Exception as e:
            return {"error": str(e)}

    def _normalize_death_summary(self, parsed: dict, doc_type: str) -> dict:
        if doc_type != "DEATH SUMMARY" or not isinstance(parsed, dict):
            return parsed
        cih = parsed.get("course_in_hospital", "")
        if isinstance(cih, dict):
            parsed["course_in_hospital"] = (
                cih.get("summary", "") or
                cih.get("clinical_course", "") or
                " ".join(str(v) for v in cih.values()
                         if v and isinstance(v, str) and len(str(v)) > 20))
        cod = parsed.get("cause_of_death", {})
        if isinstance(cod, dict):
            key_map = {"immediate_cause": "immediate",
                       "antecedent_cause": "antecedent",
                       "underlying_cause": "underlying"}
            for old_key, new_key in key_map.items():
                if old_key in cod and new_key not in cod:
                    cod[new_key] = cod.pop(old_key)
            parsed["cause_of_death"] = cod
        op = parsed.get("operative_details", {})
        if isinstance(op, dict):
            if not op.get("surgery"):
                diag = parsed.get("diagnosis", {})
                if isinstance(diag, dict) and diag.get("surgery"):
                    op["surgery"] = diag["surgery"]
            parsed["operative_details"] = op
        return parsed

    # =========================================================================
    # SINGLE-PAGE EXTRACTION
    # =========================================================================

    def extract_json(self, file, ocr_text, document_type="GENERAL"):

        try:
            file.seek(0)
            image_bytes = file.read()

            if self.is_blank_image(image_bytes):
                print("    ⚠️  Blank/Faded page skipped")
                return {"skip": "blank_image"}

            doc_type = document_type

            _, _, img_size = DOC_TYPE_SETTINGS.get(doc_type, DOC_TYPE_SETTINGS["DEFAULT"])

            base64_image = self.encode_image(image_bytes, img_size=img_size)

            base_prompt = PROMPTS.get(doc_type, PROMPTS["GENERAL"])

            # Override GRBS CHART prompt — the default prompt misses colored
            # text (red GRBS values) and doesn't handle column misalignment.
            if doc_type == "SURGICAL SAFETY CHECKLIST":
                base_prompt = """You are reading a KIMS Hospital SURGICAL SAFETY CHECKLIST image.
The form may be rotated sideways or upside-down. Read it regardless of orientation.

For each field below, look at the actual checkbox that is TICKED (has a mark inside it).
Report ONLY what the ticked checkbox says. Do not guess. If unclear, write "".

Important: Some items have both a Yes box AND a No box. Tick = that box is selected.
- If the "Yes" box is ticked → write "Yes"
- If the "No" box is ticked → write "No"  
- If a single checkbox is ticked (confirm-type) → write "Yes"
- If no box is ticked → write ""
- For Time fields → write the actual time shown

Do NOT include patient name, age, sex, or IP number.

Return ONLY this JSON:
{
  "date": "",
  "sign_in": {
    "time": "",
    "patient_confirmed_identity": "",
    "patient_confirmed_site": "",
    "patient_confirmed_procedure": "",
    "patient_confirmed_consent": "",
    "surgeon_confirmed_marking": "",
    "anaesthetist_confirmed_completeness": "",
    "anaesthetist_confirmed_pulse_oximeter": "",
    "anaesthetist_confirmed_following": "",
    "known_allergy": "",
    "difficult_airway_aspiration_risk": "",
    "risk_of_blood_loss": "",
    "diathermy_pad_electrosurgical": "",
    "surgical_profile_virology": "",
    "warmers_present": "",
    "hair_removal_checked": ""
  },
  "time_out": {
    "time": "",
    "team_introductions_confirmed": "",
    "surgeon_anaes_nurse_verbally_confirmed_patient": "",
    "surgeon_anaes_nurse_verbally_confirmed_site": "",
    "surgeon_anaes_nurse_verbally_confirmed_procedure": "",
    "surgeon_reviewed_critical_steps": "",
    "anaesthesia_team_reviewed_concerns": "",
    "nursing_team_confirmed_sterility": "",
    "antibiotic_prophylaxis_given": "",
    "dvt_prophylaxis_given": "",
    "diabetes_glycemic_control": "",
    "essential_imaging_displayed": ""
  },
  "sign_out": {
    "time": "",
    "procedure_name_recorded": "",
    "instrument_sponge_needle_counts_correct": "",
    "specimen_labelling_confirmed": "",
    "equipment_problems_addressed": "",
    "surgeon_anaes_nurse_reviewed_recovery_concerns": ""
  },
  "surgeon_name": "",
  "anaesthetist_name": "",
  "coordinator_nurse_name": "",
  "time_final": ""
}"""

            if doc_type == "INTRAOPERATIVE NURSING RECORD":
                base_prompt = """You are extracting data from a KIMS Hospital INTRAOPERATIVE NURSING RECORD form.
This form records surgical procedure details, drain/catheter info, instrument counts, and nursing staff.
The form may have a patient sticker covering part of the heading — ignore the sticker and extract all visible data.

Return ONLY this JSON (no explanation):
{
  "procedure_start_time": "",
  "end_time": "",
  "specimen": "",
  "pathology_type": "",
  "time_sent": "",
  "time_of_report": "",
  "implants_location": "",
  "packing_drains_catheters": [
    {"type": "", "size": "", "site": "", "drain_type": "", "drain_size": "", "amount": "", "sign": ""}
  ],
  "counts": {
    "pre_op":   {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "relief":   {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "at_close": {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""},
    "final":    {"sponges": "", "gauze": "", "peanut": "", "cottonoid": "", "vessel_loop": "", "roller_gauze": "", "instrument": "", "needle": "", "circ_nurse": "", "scrub_nurse": ""}
  },
  "count_correct": "",
  "surgeon_informed_time": "",
  "notes": "",
  "scrub_nurse_name": "",
  "circulating_nurse_name": ""
}"""

            elif doc_type == "PRE OPERATIVE CHECKLIST":
                base_prompt = """You are reading a CROPPED image of a KIMS Hospital PRE OPERATIVE CHECKLIST.
This image shows ONLY two parts of the form:
  LEFT SIDE: Item numbers (1-23) with a narrow strip
  RIGHT SIDE: Three checkbox columns labeled: Yes | No | N/A

For each item number visible, ONE of the three columns has a hand-written tick mark (✓ or /).

YOUR TASK: For each item number 1-23, look at the right side and identify which column has a tick.

RULES:
- Tick in the "Yes" column → write "Yes"
- Tick in the "No" column → write "No"
- Tick in the "N/A" column → write "N/A"
- No tick visible → write ""
- The grid borders/lines are NOT ticks — only hand-drawn marks count

Notes for specific items:
- Item 8 (NBM): If Yes, there is a Time written — extract it (e.g. "2am")
- Item 20 (Blood): If Yes, there are blood product details written — extract them
- Item 22 (Films): Extract any CT/MRI/X-RAY counts written

Do NOT include patient name, IP number, signatures, or "done by" info.

Return ONLY this JSON:
{
  "patient_name": "",
  "ip_no": "",
  "date": "",
  "vitals": {"bp": "", "pulse": "", "respiratory_rate": "", "spo2": "", "temperature": ""},
  "checklist": [
    {"item_no": 1, "description": "Preoperative preparation documented", "status": ""},
    {"item_no": 2, "description": "Vital Signs Recorded", "status": ""},
    {"item_no": 3, "description": "AM Care / Sponge / Level of Consciousness", "status": ""},
    {"item_no": 4, "description": "Urinary Output Amount / Time / On Catheter", "status": ""},
    {"item_no": 5, "description": "Enema / Bowel wash / Laxatives", "status": ""},
    {"item_no": 6, "description": "Pre-op medication given", "status": ""},
    {"item_no": 7, "description": "Skin preparation", "status": ""},
    {"item_no": 8, "description": "NBM", "status": "", "time": ""},
    {"item_no": 9, "description": "Consent for surgery", "status": ""},
    {"item_no": 10, "description": "Marking of site", "status": ""},
    {"item_no": 11, "description": "Patient UHID/IP number & band numbers identification", "status": ""},
    {"item_no": 12, "description": "Medication profile on chart", "status": ""},
    {"item_no": 13, "description": "Allergies", "status": ""},
    {"item_no": 14, "description": "Dentures/Partial Plates on chart", "status": ""},
    {"item_no": 15, "description": "Hearing aids", "status": ""},
    {"item_no": 16, "description": "False eye (L/R)", "status": ""},
    {"item_no": 17, "description": "Prosthesis removed", "status": ""},
    {"item_no": 18, "description": "Jewellery/other metal removed", "status": ""},
    {"item_no": 19, "description": "High risk Consent", "status": ""},
    {"item_no": 20, "description": "Blood requirement", "status": "", "details": ""},
    {"item_no": 21, "description": "X Rays, CT Scan & MRI film sent", "status": ""},
    {"item_no": 22, "description": "Total no. of films sent to OT", "status": "", "details": ""},
    {"item_no": 23, "description": "PAC Done", "status": ""}
  ],
  "done_by": "",
  "done_by_date_time": "",
  "handed_over": "",
  "handed_over_date_time": ""
}"""

            elif doc_type == "PREANESTHETIC EVALUATION":
                base_prompt = """You are extracting data from a KIMS Hospital Preanesthetic Evaluation form.
This is a handwritten form. Extract EVERY visible value — do not leave fields empty if data is present.

IMPORTANT: The form has a patient sticker or handwritten name at top. Read all sections carefully.

Return ONLY this JSON (no explanation, no markdown):
{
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
  "comorbidities": {
    "dm": "",
    "htn": "",
    "asthma": "",
    "angina": "",
    "dyspnoea": "",
    "apd": "",
    "jaundice": "",
    "allergy": "",
    "hypothyroid": ""
  },
  "previous_anaes_experience": "",
  "medication": "",
  "cvs": {
    "pr": "",
    "pp": "",
    "bp": "",
    "heart_sounds": "",
    "cyanosis": "",
    "clubbing": "",
    "stress_tolerance": ""
  },
  "respiration": {
    "cough_uri": "",
    "expectoration": "",
    "trachea": "",
    "lungs": ""
  },
  "cns": {
    "level_of_consciousness": "",
    "cva": "",
    "carotid_bruit": "",
    "seizures": ""
  },
  "git": {
    "abdomen": "",
    "liver": "",
    "spleen": ""
  },
  "musculo_skeletal": {
    "neck_movements": "",
    "teeth": "",
    "oral_hygiene": "",
    "spine": "",
    "tmj": "",
    "intubation_difficulty": ""
  },
  "investigations": {
    "blood_group": "",
    "rh_type": "",
    "hb": "",
    "tlc": "",
    "pcv": "",
    "platelets": "",
    "pt": "",
    "inr": "",
    "aptt": "",
    "bt": "",
    "ct": "",
    "bs": "",
    "bu": "",
    "s_creatinine": "",
    "s_electrolytes": "",
    "lft": "",
    "tsh": "",
    "ft4": "",
    "crp": "",
    "serology": ""
  },
  "special_investigations": {
    "ekg": "",
    "cxr": "",
    "echo": "",
    "cath_angio": "",
    "pft": "",
    "mri_ct": ""
  },
  "advice": [],
  "remarks_problems": "",
  "anaesthetist_name": "",
  "date": ""
}

EXTRACTION RULES:
1. patient_name: from handwritten name at top of form
2. age_gender: e.g. "2y/F", "65Y/Female"
3. diagnosis: from the diagnosis field (may be multiple lines)
4. asa_grade: Roman numeral e.g. "IV"
5. comorbidities: write the value if present (e.g. htn="Yes", dm="No"), leave "" if blank
6. investigations: extract every lab value visible (e.g. hb="17.1", tlc="12,240")
7. special_investigations: write full text for each (e.g. ekg="NSR 112, RVH")
8. advice: each advice point as a separate string in the array
9. Extract ALL handwritten values — nothing should be left blank if data is visible"""

            elif doc_type == "DOCTOR NOTES":
                base_prompt = """You are transcribing a DOCTOR'S NOTES page from a hospital.
Read ALL handwritten text visible on this page. This is a single page.

The form columns are: Date & Time | Dept | Doctor's Notes | Sign.

TASK: Read and transcribe every word written in the Doctor's Notes column.
Include: drug names, dosages, clinical findings, instructions, diagnoses — everything written.
Ignore: patient sticker at top-left (name, IP number, age, doctor name printed on sticker).

Return ONLY this JSON, nothing else:
{
  "doctor_notes": [
    {
      "date_time": "date and time from the Date & Time column, e.g. 30/12/25 9:45pm",
      "dept": "department if written",
      "raw_note": "complete transcription of all handwritten text in the notes column, one line per \\n",
      "sign": "signature/initials if visible"
    }
  ]
}"""

            elif doc_type == "INVESTIGATION RESULT CHART":
                base_prompt = """You are extracting data from a KIMS Hospital INVESTIGATION RESULT CHART.

This is a HANDWRITTEN GRID with:
- LEFT COLUMN: parameter/test names (row headers)
- TOP ROW: DATE headers written as DD/MM/YY
- CELLS: handwritten values — each cell belongs to ONE specific row AND ONE specific column

STRICT RULES:
1. Each value belongs to EXACTLY ONE date column — do NOT copy a value to other date columns.
2. If a cell is BLANK for a date, do NOT include it — leave it out entirely.
3. SKIP "Non reactive", "Non-reactive" — do not include these.
4. Read dates from the TOP ROW exactly as written (DD/MM/YY). Copy EXACTLY — do not change.
5. Do NOT include patient sticker details (name, IP, doctor).
6. Values only appear ONCE — in their actual column. Never duplicate.

PARAMETER ROW LABELS to scan (left column):
Hb, PCV, RBC, WBC, N/L/E/M, Platelets, ESR, MP (Smear), Dengue IgM, Para F/V,
Ca, Mg, PO4, INR, NR, APTT-Test, Control, RBS (Glucose), PT, Urea, Creatinine,
Sodium, Potassium, Chlorides, Total bilirubin, Direct bilirubin, Indirect bilirubin,
SGPT/ALT, SGOT/AST, Alk.Phosphatase, Total proteins, Albumin, Globulin,
CPK, CPK-MB, Trop-I, Trop-T, FDP, IL-6, CRP, D Dimer, LDH, PCT,
Fibrinogen, HIV-I&II, HBsAg, Anti-HCV, Ferritin, C/S Blood, C/S Urine, C/S ET

EXAMPLE showing correct extraction (values only in their actual column, NOT repeated):
Image has dates: 19/11/25, 20/11/25, 21/11/25
Image has: Hb=17.1 on 19/11/25, Hb=12.8 on 20/11/25 only; NR=1.15 on 19/11/25 only; Creatinine=0.23 on 19/11/25 AND 0.43 on 20/11/25

Correct output:
{
  "results": [
    {
      "date": "19/11/25",
      "parameters": [
        {"name": "Hb", "value": "17.1"},
        {"name": "PCV", "value": "52.0"},
        {"name": "WBC", "value": "12,240"},
        {"name": "Platelets", "value": "2.31"},
        {"name": "NR", "value": "1.15"},
        {"name": "RBS (Glucose)", "value": "85"},
        {"name": "Urea", "value": "47"},
        {"name": "Creatinine", "value": "0.23"},
        {"name": "Sodium", "value": "141.4"},
        {"name": "Potassium", "value": "5.1"},
        {"name": "Chlorides", "value": "106.8"},
        {"name": "CRP", "value": "0.1"}
      ]
    },
    {
      "date": "20/11/25",
      "parameters": [
        {"name": "Hb", "value": "12.8"},
        {"name": "PCV", "value": "38.1"},
        {"name": "WBC", "value": "11,860"},
        {"name": "Platelets", "value": "1.7"},
        {"name": "Creatinine", "value": "0.43"}
      ]
    },
    {
      "date": "21/11/25",
      "parameters": [
        {"name": "Hb", "value": "11.9"},
        {"name": "PCV", "value": "35.4"},
        {"name": "WBC", "value": "12,970"},
        {"name": "Platelets", "value": "55,000"}
      ]
    }
  ]
}

Return ONLY valid JSON. No explanation. No markdown.
{
  "results": [
    {
      "date": "DD/MM/YY",
      "parameters": [
        {"name": "parameter name as on form", "value": "value as written"}
      ]
    }
  ]
}"""

            elif doc_type == "OTHER INVESTIGATION RESULT":
                base_prompt = """You are extracting data from a KIMS Hospital OTHER INVESTIGATION RESULT page.
This page has a CRITICAL RESULTS REPORTING section with up to 4 numbered boxes.
Each box has: Critical Result, Received by, Date, Time, Read back verified, Received from, Informed to, Action taken.
Extract only boxes that have data filled in. Skip completely blank boxes.
Return ONLY this JSON (no explanation):
{
  "critical_results": [
    {
      "box_no": 1,
      "critical_result": "",
      "received_by": "",
      "date": "",
      "time": "",
      "read_back_verified": "",
      "received_from": "",
      "informed_to": "",
      "action_taken": ""
    }
  ]
}"""

            elif doc_type == "NURSING INITIAL ASSESSMENT":
                base_prompt = """You are extracting data from a NURSING INITIAL ASSESSMENT form.

This form captures the initial nursing assessment when a patient is admitted.
Extract ALL visible fields carefully.

The form has these sections:
- Patient details (top): Patient Name, UMR Number, Age/Gender, Doctor Name, Department, DOA, IP Number, NS/Room
- Receiving: DOC date/time, mode (Wheel-Chair/Stretcher/Walking), Receiving Time, Duty Doctor
- Handing of Valuables: value shown in a box (None/list of items)
- Vitals: BP (mmHg), SpO2 (%), Level of Consciousness, HR (BPM), Temp (°F), RR (RPM), Weight (Kg), Height (cm), BMI
- Orientation to Patient: checked boxes (Room/A/C/TV/Nurse call bell/F&B Service)
- Speech: value in box (Normal/Slurred/Aphasia etc.)
- Impairment/Disability: value
- Ability to eat: value (Fully dependent/Independent etc.)
- Ability to bath: value
- Allergies/Adverse reactions: value
- Medication Reconciliation list: NA or details
- Sleeping pattern: Normal/Abnormal
- Respiration Breathing Pattern: Normal/Abnormal
- Gastrointestinal condition: Normal/Abnormal
- Bowel: Regular/Irregular
- Bladder: Normal/Abnormal
- Skin: Warm/Cool/Dry etc.
- Pressure sore: None/present
- Fluid Intake process: Oral/IV etc.
- Appetite: Good/Fair/Poor
- Diet: Yes/No
- Intake mode: Oral/NG etc.
- Coping mechanism: value
- Family Needs: Yes/No
- Spiritual needs: Yes/No
- Language Spoken: value (Telugu/Hindi/English etc.)
- Pain Assessment (Verbal Descriptor Scale): No Pain(0) or pain level
- Nursing Initial Assessment Done By: nurse name
- Task completed time: datetime

Return ONLY this JSON (no explanation):
{
  "patient_details": {
    "patient_name": "",
    "umr_no": "",
    "age_gender": "",
    "doctor_name": "",
    "department": "",
    "doa": "",
    "ip_no": "",
    "ward_room_bed": ""
  },
  "receiving_details": {
    "received_via": "",
    "doc_date": "",
    "receiving_date_time": "",
    "duty_doctor": ""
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
  "orientation_to_patient": "",
  "speech": "",
  "impairment_disability": "",
  "ability_to_eat": "",
  "ability_to_bath": "",
  "allergies_adverse_reactions": "",
  "sleeping_pattern": "",
  "respiration_breathing_pattern": "",
  "gastrointestinal_condition": "",
  "bowel": "",
  "bladder": "",
  "skin": "",
  "pressure_sore": "",
  "fluid_intake_process": "",
  "appetite": "",
  "diet": "",
  "intake_mode": "",
  "coping_mechanism": "",
  "family_needs": "",
  "spiritual_needs": "",
  "language_spoken": "",
  "pain_assessment": "",
  "completed_by": "",
  "task_completed_time": ""
}"""

            elif doc_type == "NURSE PROGRESS NOTES":
                base_prompt = """You are extracting data from a NURSE'S PROGRESS NOTES page.

The page contains nursing progress note entries. Each entry has this format:
  "Progress Notes Documented By <NURSE_NAME> on <DD-MM-YYYY> <HH:MM>"
  followed by bullet points or lines of nursing activities.

EXAMPLE 1 — clean entry:
  Progress Notes Documented By Indhuja on 23-11-2025 04:01
  MONITORED VITALS AND RECORDED IN POST OPERATIVE CARDIO THORACIC CHART
  MEASURED DRAINS
  MEASURED URINE OUTPUT
  POSITION CHANGED
  CHEST PHYSIO GIVEN

Extract as:
  documented_by = "Indhuja"
  documented_on = "23-11-2025"
  time = "04:01"
  notes = ["MONITORED VITALS AND RECORDED IN POST OPERATIVE CARDIO THORACIC CHART",
           "MEASURED DRAINS", "MEASURED URINE OUTPUT", "POSITION CHANGED",
           "CHEST PHYSIO GIVEN"]

EXAMPLE 2 — faded/sparse page (Image_284):
  Progress Notes Documented By G Manisree on 17-11-2025 02:08
  WAITNG FOR SURGERY
  NO FEVER SPIKES
  CHILD IS SLEEPING WELL

Extract as:
  documented_by = "G Manisree"
  documented_on = "17-11-2025"
  time = "02:08"
  notes = ["WAITNG FOR SURGERY", "NO FEVER SPIKES", "CHILD IS SLEEPING WELL"]

RULES:
1. Each "Progress Notes Documented By..." line starts a NEW entry.
2. Extract documented_by (nurse name), documented_on (date), time from the header line.
3. All lines AFTER the header line and BEFORE the next header line = notes for that entry.
4. Do NOT include investigation values, medication names, or lab results in notes —
   only include the nursing activity text visible on this page.
5. If text is garbled or merged (e.g. "MONITOREDVITALSANDRECORDED"), reconstruct by
   inserting spaces at obvious word boundaries.
6. summary_period = date range covered by all entries on this page.

Return ONLY this JSON (no explanation):
{
  "summary_period": "",
  "progress_notes": [
    {
      "documented_by": "",
      "documented_on": "",
      "time": "",
      "notes": []
    }
  ]
}"""

            elif doc_type == "ECG REPORT":
                base_prompt = """You are extracting data from an ECG (Electrocardiogram) report printout.

The ECG measurement block contains these fields in this EXACT ORDER (left to right, top to bottom):
  Rate (bpm) | PR (ms) | QRSD (ms) | QT (ms)
  QTc (ms)   | Axis P  | Axis QRS  | Axis T

CRITICAL — field definitions (do NOT confuse these):
- "Rate" or "Rate (bpm)" → rate field (e.g. 143)
- "PR" or "PR (ms)"      → pr field (e.g. 123)
- "QRSD" or "QRS" or "QRSD (ms)" → qrsd field (e.g. 124) — this is QRS DURATION
- "QT" or "QT (ms)"     → qt field (e.g. 329) — this is QT INTERVAL, comes AFTER QRSD
- "QTc" or "QTC (ms)"   → qtc field (e.g. 508) — this is CORRECTED QT, comes AFTER QT
- "--AXIS--" block: P value → axis.p, QRS value → axis.qrs, T value → axis.t

EXAMPLE — if the ECG shows:
  Rate 143  PR 123  QRSD 124  QT 329  QTc 508
  Axis: P=49  QRS=144  T=-34
Then extract:
  rate=143, pr=123, qrsd=124, qt=329, qtc=508, axis_p=49, axis_qrs=144, axis_t=-34

WARNING: The image may be ROTATED or SIDEWAYS. Read all visible numbers regardless of orientation.

Return ONLY this JSON (no explanation):
{
  "date_time": "",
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
    "chest_mm_per_mv": ""
  }
}"""

            elif doc_type == "GRBS CHART":
                base_prompt = """You are reading a BLOOD SUGAR MONITORING GRBS CHART image.

The table has 15 columns. Read EVERY row and extract ALL 15 values per row.

Here is the EXACT column order — assign values by POSITION (left to right):
Position 1  → "sno"              (row group number: 1, 2, 3, 4...)
Position 2  → "date"             (DD-MM-YYYY, one date per group of rows)
Position 3  → "time"             (HH:MM — READ HANDWRITTEN VALUES INCLUDING RED INK)
Position 4  → "grbs_value"       (number — READ HANDWRITTEN VALUES INCLUDING RED INK)
Position 5  → "diet"             (NBM / Clear Liquid / Clear Liquid Diet / NG Feed — NEVER contains "Fasting" or "Random")
Position 6  → "meal_status"      (Fasting / Random — these words ALWAYS go here, never in diet)
Position 7  → "informed_to"      (doctor name, starts with "Dr.")
Position 8  → "urine_sugar"      (NA / negative / value)
Position 9  → "ketones"          (NA / negative / value)
Position 10 → "remarks"          (NIL / 10DBOLUS GIVEN 12ML / Increased 25%D / free text)
Position 11 → "medication_advice"(-- or free text)
Position 12 → "instruction"      (-- or free text)
Position 13 → "administered_by"  (No data / nurse name)
Position 14 → "submitted_by"     (nurse name: vijayalakshmi/Vanaja/Shima/Samhitha/Vijaya/Indhija)
Position 15 → "source"           (GRBS / Nutritional Reassessment Form)

EXAMPLES — extract each visible row exactly like this:
Row with NBM:
  1 | 04-12-2025 | 09:00 | 45 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | 10DBOLUS GIVEN 12ML | -- | -- | No data | vijayalakshmi | GRBS
  → sno=1, date=04-12-2025, time=09:00, grbs_value=45, diet=NBM, meal_status=Fasting,
    informed_to=Dr. Anil Kumar Dharmapuram, urine_sugar=NA, ketones=NA,
    remarks=10DBOLUS GIVEN 12ML, medication_advice=--, instruction=--,
    administered_by=No data, submitted_by=vijayalakshmi, source=GRBS

Row with Clear Liquid Diet (continuation page, no heading visible):
  11 | 24-11-2025 | 07:28 | 70 | Clear Liquid | Random | Dr. Anil Kumar Dharmapuram | NA | NA | NIL | -- | -- | No data | Indhuja | GRBS
  → sno=11, date=24-11-2025, time=07:28, grbs_value=70, diet=Clear Liquid Diet, meal_status=Random,
    informed_to=Dr. Anil Kumar Dharmapuram, urine_sugar=NA, ketones=NA,
    remarks=NIL, medication_advice=--, instruction=--,
    administered_by=No data, submitted_by=Indhuja, source=GRBS

CRITICAL — Multiple rows under same S.No+Date group (each time entry = one separate row):
  SCENARIO A — S.No label appears mid-group (label is next to middle row, not first):
  On the page you see date=21-11-2025 with the "14" label appearing next to the 16:00 row,
  but 19:00 ALSO has date=21-11-2025 and appears ABOVE the "14" label.
  ALL rows with date=21-11-2025 are sno=14:
      14 | 21-11-2025 | 19:00 | 83  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | RESTARTED 25%D INFUSION | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 16:00 | 91  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | negative | 25%D 12ML GIVEN BOLUS | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 11:00 | 105 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | NIL | -- | -- | No data | vijayalakshmi | GRBS
      14 | 21-11-2025 | 09:16 | 208 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | nil | -- | -- | No data | SARASWATHI | GRBS
      14 | 21-11-2025 | 23:51 | 90  | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | Dextrose given | -- | -- | No data | SARASWATHI | GRBS
      14 | 21-11-2025 | 20:01 | 54  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL | -- | -- | No data | Vanaja | GRBS
      14 | 21-11-2025 | 17:00 | 65  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | nil | -- | -- | No data | Vanaja | GRBS
      14 | 21-11-2025 | 14:00 | 80  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL | -- | -- | No data | Vanaja | GRBS
  → Produce EIGHT separate JSON rows, ALL with sno="14", date="21-11-2025".
  The 19:00 row has NO "14" label next to it — but it still belongs to sno=14 because the date matches.

  SCENARIO B — Top-of-page orphan rows with NO S.No AND NO Date visible:
  On Image_137 (date 04-12-2025 11:44 AM header), the very top rows show:
    19:00 | 83  | NBM | Fasting | Dr. Anil Kumar | NA | NA | RESTARTED 25%D INFUSION | -- | -- | No data | vijayalakshmi | GRBS
    16:00 | 91  | NBM | Fasting | Dr. Anil Kumar | NA | negative | 25%D 12ML GIVEN BOLUS | -- | -- | No data | vijayalakshmi | GRBS
  These have NO S.No and NO date visible. The FIRST labeled group below them is "14" with date 21-11-2025.
  Therefore these orphan rows are ALSO sno="14", date="21-11-2025".
  Extract them as:
    {"sno":"14","date":"21-11-2025","time":"19:00","grbs_value":"83","diet":"NBM","meal_status":"Fasting",...}
    {"sno":"14","date":"21-11-2025","time":"16:00","grbs_value":"91","diet":"NBM","meal_status":"Fasting",...}
  NEVER skip these rows. They are visible in the image and must appear in grbs_readings.

  SCENARIO C — Rows far below S.No label (diet/nurse changes do NOT start new S.No):
  S.No 11 (24-11-2025) has early morning rows (07:xx) AND afternoon rows (13:30, 16:47).
  The afternoon rows have a different nurse (Denesh Moorthi) but same date → same S.No=11.
      11 | 24-11-2025 | 16:47 | 307 | NBM | Fasting | Dr. Anil Kumar Dharmapuram | NA | NA | NILLL | -- | -- | No data | Denesh Moorthi | GRBS
      11 | 24-11-2025 | 13:30 | 10  | NBM | Random  | Dr. Anil Kumar Dharmapuram | NA | NA | NILL  | -- | -- | No data | Denesh Moorthi | GRBS
  These belong to S.No 11, NOT to S.No 12.

  NEVER merge time entries. NEVER skip rows. The sno+date columns are merged cells in the image
  — all other columns (time, grbs_value, diet, remarks, nurse) have individual values per row.

RULES:
1. READ ALL 15 CELLS per row — do not skip any cell even if its column heading is not visible.
2. Read handwritten and RED INK numbers for time and grbs_value.
3. S.No AND Date are BOTH shared across ALL rows in a group. A single S.No+Date group
   can have MANY rows (one per time entry). Extract EVERY time entry as a separate row,
   repeating the same sno and date for each. DO NOT collapse multiple time entries into one row.

   CRITICAL — ROW OWNERSHIP RULES (apply these to EVERY page, for ANY date/S.No):
   a) S.No label position: The S.No number appears ONCE in the left margin, typically
      aligned with only ONE of the rows in its group (often the middle row, not the first).
      ALL rows sharing the SAME DATE — both ABOVE and BELOW the S.No label — belong to
      that S.No group, until the next different date/S.No boundary.
   b) Top-of-page orphan rows — ALWAYS EXTRACT THESE: On continuation pages, rows at the
      very TOP of the image may have NO visible S.No AND NO visible Date. DO NOT skip them.
      To assign sno and date to these rows:
        STEP 1 — Look at the FIRST S.No label that appears lower on the page (e.g. "14").
        STEP 2 — Look at its date (e.g. 21-11-2025).
        STEP 3 — The top orphan rows belong to THAT SAME S.No and date ONLY if they share
                 the same date. If the date is also missing, assign the same sno as the
                 first labeled group and infer the date from context (header or nearby rows).
        STEP 4 — If you truly cannot determine the date, still extract the row with
                 sno=<first_labeled_sno>, date="" rather than skipping it.
   c) S.No label appears mid-group: The S.No marker appears ONCE in the left margin, often
      next to the 2nd, 3rd, or 4th row — NOT the first. ALL rows with that same date
      (including those ABOVE the S.No label on the same page) belong to that S.No.
      Example: "14" is next to 16:00 row, but 19:00 with the same date is ALSO sno=14.
   g) NEXT-S.No inference rule: If orphan rows at top have no S.No AND no date visible,
      look at the NEXT S.No group that appears below them. The orphan rows belong to
      S.No = (next_visible_sno + 1) with the continuation date from the page header or
      from the patient footer line. Example: if next visible S.No is "14" and orphan rows
      are above it → orphan rows are sno="14" (they are the last rows of group 14 that
      started on the previous page but the "14" label is printed only once mid-group).
   d) Bottom rows of a group: All rows between S.No N and S.No N-1 (next group up) belong
      to S.No N, even rows far below the label, even if the nurse name or diet changes.
   e) Date is the ONLY reliable group boundary: every row with the SAME date belongs to
      the SAME S.No group. When S.No is unclear or missing, use the date to assign it.
   f) NEVER skip rows: every visible row in the table — whether at the top, middle, or
      bottom of the page, whether or not S.No is visible — MUST appear in grbs_readings.
4. If a cell is blank → "". If it shows "--" → "--". If it shows "NA" → "NA".
5. "No data" in administered_by column → keep as "No data".
6. Diet (col 5) and meal_status (col 6) are TWO SEPARATE columns. CRITICAL SPLIT RULE:
   - "Fasting" and "Random" ALWAYS go into meal_status (col 6), NEVER into diet (col 5).
   - Diet contains only the food type: "NBM", "Clear Liquid Diet", "NG Feed", etc.
   - EXAMPLE: if you see "Clear Liquid Fasting Diet" → diet="Clear Liquid Diet", meal_status="Fasting"
   - EXAMPLE: if you see "NBM Fasting" → diet="NBM", meal_status="Fasting"
   - EXAMPLE: if you see "NBM Random" → diet="NBM", meal_status="Random"
7. The two "NA" values after the doctor name → first is urine_sugar, second is ketones.
8. After the two NA values → next cell is remarks (NIL or text).
9. After remarks → "--" is medication_advice, then "--" is instruction.
10. After instruction → "No data" is administered_by.
11. CONTINUATION PAGES: This image may be a continuation page with no GRBS heading visible,
    or with only partial column headers at the top. Extract ALL rows visible in the image
    regardless. Do not stop early — scroll through the entire table top to bottom and
    extract every single row you can see.
12. The source column (col 15) typically shows "GRBS" for all rows. If the source column
    text is garbled or unclear, default source to "GRBS".

Return ONLY this JSON (no explanation):
{
  "patient_details": {
    "patient_name": "",
    "umr_no": "",
    "ip_no": "",
    "age_gender": "",
    "doctor_name": "",
    "department": "",
    "doa": ""
  },
  "grbs_readings": [
    {
      "sno": "",
      "date": "",
      "time": "",
      "grbs_value": "",
      "diet": "",
      "meal_status": "",
      "informed_to": "",
      "urine_sugar": "",
      "ketones": "",
      "remarks": "",
      "medication_advice": "",
      "instruction": "",
      "administered_by": "",
      "submitted_by": "",
      "source": ""
    }
  ],
  "total_readings": 0
}"""

            prompt = f"{base_prompt}\n\nOCR TEXT:\n{ocr_text}"

            last_error   = None
            last_cleaned = None    # keep last raw response for recovery
            last_raw_len = None    # track response length to detect truncation
            # num_ctx / num_predict from settings — only modified on truncation or timeout
            _base_ctx, num_predict_override, _ = DOC_TYPE_SETTINGS.get(
                doc_type, DOC_TYPE_SETTINGS["DEFAULT"])
            num_ctx_override = _base_ctx   # current effective ctx (may escalate on truncation)

            # Separate timeout-only state so it does NOT interfere with truncation escalation
            _timeout_count  = 0            # how many timeouts so far
            _timeout_sizes  = [700, 560, 448, 360, 280]   # image size steps on timeout
            _timeout_ctxs   = [6144, 4096, 4096, 4096, 4096]   # ctx steps on timeout (start small)
            # NOTE: timeout reduces ctx; truncation escalates ctx — these are independent

            grbs_max_retries = 6 if doc_type == "GRBS CHART" else MAX_RETRIES
            for attempt in range(1, grbs_max_retries + 1):

                raw = self._call_ollama(base64_image, prompt, doc_type=doc_type,
                                        num_ctx_override=num_ctx_override,
                                        num_predict_override=num_predict_override)

                # ── HTTP 500: retry with smaller image + reduced ctx ──────────
                if isinstance(raw, dict) and "ollama_http_500" in str(raw.get("error", "")):
                    if attempt < MAX_RETRIES:
                        smaller_size = img_size - 280 * attempt
                        smaller_size = max(smaller_size, 560)
                        # Also reset ctx to safe level — GGML_ASSERT crash is
                        # triggered by high num_ctx on this server
                        if num_ctx_override > 20480:
                            num_ctx_override = 20480
                            print(f"    ↩️  HTTP 500 GGML crash → resetting num_ctx to 20480")
                        print(f"    ↩️  HTTP 500 → retrying with smaller image ({smaller_size}px)")
                        base64_image = self.encode_image(image_bytes, img_size=smaller_size)
                        time.sleep(RETRY_DELAY)
                        continue
                    else:
                        return {"error": f"ollama_http_500_after_{MAX_RETRIES}_retries"}

                if isinstance(raw, dict):
                    err = str(raw.get("error", ""))
                    # Timeout only: reduce image size AND ctx independently of truncation path
                    if "timeout" in err and attempt < grbs_max_retries:
                        idx = min(_timeout_count, len(_timeout_sizes) - 1)
                        smaller_size     = _timeout_sizes[idx]
                        num_ctx_override = _timeout_ctxs[idx]
                        _timeout_count  += 1
                        print(f"    ↩️  Timeout #{_timeout_count} → img={smaller_size}px num_ctx={num_ctx_override}")
                        base64_image = self.encode_image(image_bytes, img_size=smaller_size)
                        time.sleep(RETRY_DELAY)
                        continue
                    return raw  # connection_failed / other unrecoverable error

                # Empty response from Ollama — retry rather than parse "{}"
                if not raw or not raw.strip():
                    last_error = "empty_response"
                    print(f"    ⚠️  Empty response on attempt {attempt} — retrying")
                    time.sleep(RETRY_DELAY)
                    continue

                cleaned = self.clean_response(raw)
                last_cleaned = cleaned    # save for truncation recovery

                current_len = len(raw)
                if last_raw_len is not None and abs(current_len - last_raw_len) < 50:
                    # Qwen is hitting the output token limit (num_predict).
                    # Escalate num_predict first; also bump num_ctx if needed.
                    # CAP num_ctx at 32768 — values above this cause GGML_ASSERT
                    # crash on this server (49152 triggers 'a->ne[2]*4==b->ne[0]').
                    if num_predict_override < 16000:
                        num_predict_override = min(num_predict_override + 4000, 16000)
                        print(f"    ↗️  Truncation → escalating num_predict to {num_predict_override}")
                    if num_ctx_override < 32768:
                        num_ctx_override = min(num_ctx_override * 2, 32768)
                        print(f"    ↗️  Also escalating num_ctx to {num_ctx_override}")
                last_raw_len = current_len

                try:
                    parsed = json.loads(cleaned)

                    if not isinstance(parsed, dict):
                        raise ValueError("Response is not a JSON object")
                    # Empty dict means Qwen returned nothing useful
                    if not parsed or parsed == {"_document_type": doc_type}:
                        raise ValueError("Empty JSON response")

                    if doc_type in ("VENTILATOR BUNDLE", "NURSING CARE PLAN",
                                    "NURSING INITIAL ASSESSMENT"):
                        for key in ["initial_insertion", "maintenance_bundle",
                                    "care_plans", "vitals", "assessment"]:
                            if key in parsed:
                                v = parsed[key]
                                if isinstance(v, list):
                                    print(f"    ✅ '{key}': {len(v)} item(s)")
                                elif isinstance(v, dict):
                                    filled = sum(1 for val in v.values()
                                                 if val not in (None, "", [], {}))
                                    print(f"    ✅ '{key}': {filled}/{len(v)} fields filled")

                    if doc_type == "PRESCRIPTION":
                        parsed = self.fix_prescription_data(parsed, ocr_text)
                        parsed = self.clean_narcotic_output(parsed)

                    parsed = self._normalize_death_summary(parsed, doc_type)
                    parsed["_document_type"] = doc_type
                    return parsed

                except Exception as e:
                    last_error = str(e)
                    print(f"    ⚠️  JSON parse failed (attempt {attempt}): {e}")
                    print(f"    Snippet: {repr(cleaned[:200])}")
                    time.sleep(RETRY_DELAY)

            # ── All retries failed — try truncation recovery ──────────────────
            # When num_predict is hit, Qwen returns identical truncated JSON
            # on every retry. Instead of giving up, attempt to close the
            # unclosed braces/strings so main.py can use whatever was captured.
            if last_cleaned and last_cleaned != "{}":
                try:
                    recovered = self._recover_truncated_json(last_cleaned)
                    parsed = json.loads(recovered)
                    if isinstance(parsed, dict) and len(parsed) > 0:
                        print(f"    ✅ Truncated JSON recovered — "
                              f"keys: {list(parsed.keys())[:5]}")
                        parsed = self._normalize_death_summary(parsed, doc_type)
                        parsed["_document_type"] = doc_type
                        return parsed
                except Exception as _re:
                    print(f"    ⚠️  Truncation recovery failed: {_re}")

            # ── Recovery also failed — return error with raw for main.py OCR fallback
            return {"error": last_error or "invalid_json",
                    "raw_response": last_cleaned or ""}

        except Exception as e:
            return {"error": str(e)}

    # =========================================================================
    # JSON TRUNCATION RECOVERY
    # =========================================================================

    def _recover_truncated_json(self, text: str) -> str:
        """
        When Qwen hits the num_predict token limit the JSON response is cut off
        mid-string. Close unclosed strings then unclosed braces/brackets so
        json.loads() can parse whatever was generated before the cutoff.
        """
        text = text.strip()
        if not text:
            return text

        # Remove trailing comma (common at truncation point)
        text = re.sub(r',\s*$', '', text)

        # Detect and close an unclosed string value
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

        # Remove trailing comma again after closing string
        text = re.sub(r',\s*$', '', text.strip())

        # Strip trailing commas before any closing brace/bracket
        # e.g. "field": "value",\n  }  — most common truncation artifact
        text = re.sub(r',(\s*[}\]])', r'\1', text)

        # Close unclosed { and [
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


# =============================================================================
# VISUAL DOCUMENT CLASSIFIER
# =============================================================================

VISUAL_CLASSIFICATION_PROMPT = """Look at this hospital document image carefully.

Identify which ONE document type this is from the list below.
Look at the TITLE, HEADINGS, COLUMN HEADERS, and overall layout.

IMPORTANT — PATIENT STICKERS: In KIMS Hospital casesheets, a patient sticker
(with name, IP number, age, doctor name) is often stuck at the top-left corner.
This sticker may COVER part of the form title. Do NOT let the sticker confuse you.
Look at the REST of the form — column headers, table structure, form code (KIMS/C.S/F-XX)
— to identify the document type even when the main title is partially hidden.

DOCUMENT TYPES:
1. DEATH SUMMARY — Has "DEATH SUMMARY" heading OR is the continuation page of a Death Summary.
   Continuation page (page 2) has NO title but contains:
   "ON EXAMINATION" section (Weight, PR, RR, BP, SPO2, CVS, RS, P/A, CNS),
   "COURSE IN THE HOSPITAL" section, "Operation Notes", "Findings", "Procedure" paragraph,
   "Course in the Hospital" narrative. If you see any of these → DEATH SUMMARY.
2. PRESCRIPTION — YELLOW coloured form (bright yellow background). Title: "NARCOTIC/CONTROL DRUG PRESCRIPTION FORM" or "NARCOTIC/CONTROL DRUG". Form code KIMS/SEC/NUR/F-11, Form No 3E. Has Prescription No, Date, Dept/Ward fields. Drug table has columns: Drug Name | Prescribed Dosage (mcg/mg) | Issued Dose | Issued by Name & ID | Received by Name & ID. Bottom has "List of Narcotic/Opioid Drugs" printed. YELLOW BACKGROUND is the key identifier.
3. IV INFUSION CHART — Green table, "INTRAVENOUS FLUIDS & MEDICATION INFUSION CHART", columns: Date/IV Fluid/ML-HR/Drops Per Min/Start Time/End Time
4. GRBS CHART — Table with columns: S.No/Date/Time/GRBS Value/Diet/Meal Status/Informed To/Urine Sugar/Ketones/Remarks/Submitted By/Source
5. NURSING CARE PLAN — "Nursing Care Plan" heading, columns: Date/Assessment/Intervention/Rationale/Evaluation
6. NURSE PROGRESS NOTES — "Nurse's Progress Notes" heading, rows with "Progress Notes Documented By NAME on DATE TIME"
7. VENTILATOR BUNDLE — Table with rows like "Head end elevation", "Cuff Pressure", "Sedation vacation", Morning/Evening/Night columns
8. NURSING INITIAL ASSESSMENT — "Nursing Initial Assessment" heading, vital signs, patient assessment fields
9. DOCTOR NOTES — Handwritten clinical notes (KIMS/C.S/F-114), columns: Date/Dept/Doctor's Notes/Sign
10. PREANESTHETIC EVALUATION — "Preanesthetic Evaluation" heading, ASA Grade, NYHA Grade, Mallampati Score, CVS/CNS/GIT exam sections
11. CARDIO PULMONARY REHABILITATION — "CARDIO PULMONARY REHABILITATION" heading, KIMS-C.S-F-44, table with Date/Pre/Post vitals/Treatment
12. FAMILY COUNSELLING — Form KIMS/C.S/F-91. Heading: "PATIENT & FAMILY COUNSELING RECORD" or "FAMILY COUNSELING RECORD".
    Table columns: Date / Time / Information Provided / To Whom / Patient/Attendant Name / Counselor Name.
    NOTE: Patient sticker may cover part of the heading. If you see columns "Information Provided", "To Whom",
    "Counselor" or partial heading "COUNSELING RECORD" → this is FAMILY COUNSELLING.
13. BLOOD TRANSFUSION RECORD — "Blood Transfusion Record" heading, columns: Blood Product/Quantity/Bag Number/Expiry Date/Start Time/Stop Time/Reaction
14. ECG REPORT — ECG strip/printout. May be ROTATED (sideways or upside down). Patient sticker on corner.
    Key visual features: graph paper background with waveform traces (I/II/III/aVR/aVL/aVF/V1-V6 leads),
    measurement block showing Rate/PR/QRSD/QT/QTC numbers, AXIS values (P/QRS/T),
    "DEFECTIVE ECG" or "Unconfirmed Diagnosis" text, "12 Lead; Standard Placement",
    "Speed: 25 mm/sec", "Limb: 10 mm/mV", KIMS HOSPITAL stamp.
    Even if rotated 90° or sticker covers part → the waveform grid and measurement numbers identify it as ECG REPORT.
    Machine-printed measurements like "Ventricular Rate", "PR Interval", "QRS Duration" are always visible.
15. SURGICAL SAFETY CHECKLIST — "SURGICAL SAFETY CHECKLIST" heading, three columns (Sign In/Time Out/Sign Out)
16. WARD TRANSFER RECORD — Green form KIMS/C.S/F-28. Has TWO sections:
    TOP: Ward Transfers table with columns: S.No / FROM / TO / DATE / TIME / SIGN
    BOTTOM: "CONSULTANT VISITS RECORD" table with: S.No / DATE/TIME / ROOM/BED No. / NAME OF THE CONSULTANT / SIGNATURE
    NOTE: A patient sticker is often attached at the top-left, covering part of "WARD TRANSFERS RECORD" title.
    If you see "CONSULTANT VISITS RECORD" or "NAME OF THE CONSULTANT" → this is WARD TRANSFER RECORD.
    Partial title like "FERS RECORD" or "TRANSFERS RECORD" also identifies it.
17. DRUG PRESCRIPTION RECORD — "DRUG PRESCRIPTION RECORD" heading, form KIMS/C.S/F-16A.
    White form with TWO sections: "STAT ORDERS" table and "VERBAL/TELEPHONE DRUG ORDERS" table.
    NOT yellow, NOT narcotic form.
18. REGULAR PRESCRIPTION — "REGULAR PRESCRIPTIONS" heading. WHITE form (NOT yellow). Numbered drug entries (1, 2, 3...). Each entry has: DRUG: name, then Dose/Route/Start Date/Frequency/Duration row, Additional Instructions, Dr's Name & Sign. Has a date-tracking grid on the right. Form is WHITE — if the form is YELLOW it is a PRESCRIPTION (narcotic), not this type.
19. INTRAOPERATIVE NURSING RECORD — Form KIMS/C.S/F-36. Title: "INTRAOPERATIVE NURSING RECORD".
    Has sections: Procedure Start/End Time, Specimen, Packing/Drains/Catheters table,
    Counts table (rows: Pre-op/Relief/At close/Final, columns: Sponges/Gauze/Peanut etc.),
    Count Correct checkbox, Scrub Nurse and Circulating Nurse names at bottom.
    Patient sticker may cover part of the heading — but the counts table and nurse names identify it.
20. INVESTIGATION RESULT CHART — Green-lined grid with KIMS HOSPITALS logo. Title: "INVESTIGATION RESULT CHART".
    LEFT COLUMN has parameter names: Hb, PCV, WBC, Platelets, ESR, Creatinine, Sodium, Potassium, Bilirubin, CRP etc.
    TOP ROW has DATE columns (DD/MM/YY format e.g. 19/11/25, 20/11/25).
    Patient sticker on top-left. Green horizontal lines. Handwritten values in cells.
    Even if the OCR is garbled, the GREEN GRID + KIMS LOGO + parameter row names identify it.
21. OTHER INVESTIGATION RESULT — Title: "OTHER INVESTIGATION RESULT" at top.
    Bottom half has "CRITICAL RESULTS REPORTING" section with 4 numbered boxes (1,2,3,4).
    Each box has: Critical Result, Received by, Date, Time, Read back & verified Yes/No.
    May show the back/bleed-through of an INVESTIGATION RESULT CHART.
22. OTHER — Anything not matching above

For CONTINUATION pages (no title visible):
- GRBS CHART continuation: has columns for blood sugar values, meal status, nurse names, "GRBS" in source column
- IV INFUSION CHART continuation: rows of medication names with ml/hr and times
- NURSING CARE PLAN continuation: rows with assessment/intervention text
- NURSE PROGRESS NOTES continuation: timestamped nursing notes
- FAMILY COUNSELLING continuation: rows with date/information/to whom/counselor columns
- INVESTIGATION RESULT CHART continuation: same green grid, no title visible, but has parameter rows and date columns with values

Return ONLY a JSON object like this:
{
  "document_type": "GRBS CHART",
  "confidence": "high",
  "evidence": "visible column headers: GRBS Value, Meal Status, Informed To, Submitted By"
}

Valid document_type values: DEATH SUMMARY, PRESCRIPTION, IV INFUSION CHART, GRBS CHART, NURSING CARE PLAN, NURSE PROGRESS NOTES, VENTILATOR BUNDLE, NURSING INITIAL ASSESSMENT, DOCTOR NOTES, INVESTIGATION RESULT CHART, OTHER INVESTIGATION RESULT, INTRAOPERATIVE NURSING RECORD, OTHER
"""


def classify_document_visually(
    image_bytes: bytes,
    previous_section: str = None,
) -> dict:
    result = {
        "document_type": "OTHER",
        "confidence": "low",
        "evidence": "",
    }
    try:
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        prompt = VISUAL_CLASSIFICATION_PROMPT
        if previous_section and previous_section not in ("GENERAL", "OTHER"):
            prompt += (
                f"\n\nHINT: The previous document in this batch was: {previous_section}. "
                f"If this appears to be a continuation page (same form, no title), "
                f"consider returning the same type."
            )
        payload = {
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False,
            "options": {"temperature": 0.0, "num_ctx": 4096,
                        "num_predict": 200, "num_thread": 96}
        }
        resp = requests.post(OLLAMA_URL, json=payload, timeout=(3, 15))
        if resp.status_code != 200:
            print(f"    ⚠️  Visual classifier HTTP {resp.status_code}")
            return result
        content = resp.json().get("message", {}).get("content", "")
        if not content:
            return result
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
        content = content.replace("```json", "").replace("```", "").strip()
        start = content.find("{")
        if start != -1:
            _depth = 0; _in_str = False; _end = -1; _j = start
            while _j < len(content):
                _c = content[_j]
                if _c == '\\' and _in_str: _j += 2; continue
                if _c == '"': _in_str = not _in_str
                elif not _in_str:
                    if _c == '{': _depth += 1
                    elif _c == '}':
                        _depth -= 1
                        if _depth == 0: _end = _j; break
                _j += 1
        if start != -1 and _end != -1:
            parsed = json.loads(content[start:_end+1])
            doc_type = parsed.get("document_type", "OTHER").strip().upper()
            valid_types = {
                "DEATH SUMMARY", "PRESCRIPTION", "IV INFUSION CHART",
                "GRBS CHART", "NURSING CARE PLAN", "NURSE PROGRESS NOTES",
                "VENTILATOR BUNDLE", "NURSING INITIAL ASSESSMENT",
                "DOCTOR NOTES", "PREANESTHETIC EVALUATION",
                "CARDIO PULMONARY REHABILITATION", "FAMILY COUNSELLING",
                "BLOOD TRANSFUSION RECORD", "ECG REPORT",
                "SURGICAL SAFETY CHECKLIST", "WARD TRANSFER RECORD",
                "REGULAR PRESCRIPTION", "DRUG PRESCRIPTION RECORD",
                "INVESTIGATION RESULT CHART", "OTHER INVESTIGATION RESULT",
                "INTRAOPERATIVE NURSING RECORD",
                "OTHER"
            }
            if doc_type not in valid_types:
                for vt in valid_types:
                    if vt in doc_type or doc_type in vt:
                        doc_type = vt
                        break
                else:
                    doc_type = "OTHER"
            result["document_type"] = doc_type
            result["confidence"]    = parsed.get("confidence", "low")
            result["evidence"]      = parsed.get("evidence", "")
    except json.JSONDecodeError as e:
        print(f"    ⚠️  Visual classifier JSON error: {e}")
    except Exception as e:
        print(f"    ⚠️  Visual classifier error: {e}")
    return result