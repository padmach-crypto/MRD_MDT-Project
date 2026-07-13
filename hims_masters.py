"""
hims_masters.py
───────────────
HIMS master data integration for the KIMS M&M and MRD pipelines.

CACHING STRATEGY:
  - First run: connects to HIMS PostgreSQL, downloads all masters,
    saves them to hims_masters.pkl in the same folder as this file.
  - Every subsequent run: loads from pkl in <1 second. Zero DB call.
  - To refresh: run  python hims_masters.py --refresh

USAGE IN main.py / app.py:
  from hims_masters import load_masters, enrich_case_with_masters
  load_masters()                         # at startup
  final_json = enrich_case_with_masters(final_json)  # after extraction

DIAGNOSIS MASTER (added for ICD-11 coding stage):
  from hims_masters import lookup_diagnosis, get_diagnosis_lookup_dict
  standardized = lookup_diagnosis("puerpural sepsis")   # -> standardized name or None
  # or, for icd_coding.py's dict-based interface:
  hims_diag_dict = get_diagnosis_lookup_dict()
"""

import os
import sys
import logging
import pickle
import re
import threading
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_CACHE_FILE = os.path.join(_THIS_DIR, "hims_masters.pkl")

DB_CONFIG = {
    "host": "kims-app-db1.cpgbwhcnqsgs.ap-south-2.rds.amazonaws.com",
    "port": 5432,
    "dbname": "bidatabase",
    "user": "postgres",
    "password": "2tVmGlUs9vrRXgjHBYJ2",  # ← fill in
    "connect_timeout": 10,
}

DRUG_FUZZY_THRESHOLD = 80
GENERAL_FUZZY_THRESHOLD = 85
DIAGNOSIS_FUZZY_THRESHOLD = 85

_drug_cache: dict = {}
_surgery_cache: dict = {}
_procedure_cache: dict = {}
_investigation_cache: dict = {}
_diagnosis_cache: dict = {}
_drug_names: list = []
_surgery_names: list = []
_procedure_names: list = []
_investigation_names: list = []
_diagnosis_names: list = []
_lock = threading.Lock()


# ─────────────────────────────────────────────────────────────────────────────
# NORMALISE
# ─────────────────────────────────────────────────────────────────────────────
def _normalise(text: str) -> str:
    if not text:
        return ""
    text = text.lower()
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


# ─────────────────────────────────────────────────────────────────────────────
# LOAD FROM POSTGRESQL
# ─────────────────────────────────────────────────────────────────────────────
def _load_from_db() -> dict:
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        raise ImportError("psycopg2 not installed. Run: pip install psycopg2-binary")

    logger.info("Connecting to HIMS PostgreSQL at %s ...", DB_CONFIG["host"])
    conn = psycopg2.connect(**DB_CONFIG, cursor_factory=psycopg2.extras.RealDictCursor)
    cur = conn.cursor()

    # ── DRUG MASTER ───────────────────────────────────────────────────────────

    # New columns available: itemcd, itemdesc, itemlevelicd,
    # itemlevelidesc, itemlevel2cd, itemlevel2desc, itemlevel3cd,
    # itemlevel3desc
    # These level columns represent the pharmacy item hierarchy:
    # level1 = item category        (e.g. "MEDICAL", "NON-MEDICAL")
    # level2 = generic item/drug    (e.g. "FENTANYL 50MCG/ML 10ML")
    # level3 = dosage form          (e.g. "INJECTION", "TABLET", "CAPSULE")
    cur.execute("""
        SELECT
            itemcd, 
	    itemdesc, 
            itemlevelicd, 
	    itemlevelidesc, 
	    itemlevel2cd, 
	    itemlevel2desc, 
	    itemlevel3cd, 
	    itemlevel3desc
        FROM item_master
    """)
    drug_rows = cur.fetchall()

    # ── SURGERY MASTER ────────────────────────────────────────────────────────
    base = """
        SELECT servicecd, servicename, servicetype, servicegroupcd,
               ispackage, isprocedure, servicefor, charge, billinghead
        FROM master_sofcharge0_kimsec
        WHERE servicetype = 'I'
          AND isactive    = 'Y'
          AND (servicefor NOT IN ('OP', 'Y') AND servicefor IS NOT NULL)
          AND {extra}
    """
    cur.execute(base.format(extra="ispackage = 'Y'"))
    surgery_rows = cur.fetchall()

    cur.execute(base.format(extra="isprocedure = 'Y' AND ispackage = 'N'"))
    procedure_rows = cur.fetchall()

    cur.execute(base.format(extra="ispackage = 'N' AND isprocedure = 'N'"))
    investigation_rows = cur.fetchall()

    # ── DIAGNOSIS MASTER ──────────────────────────────────────────────────────
    # NOTE: table/column names below are a PLACEHOLDER matching the naming
    # convention of master_sofcharge0_kimsec. Confirm the real table name and
    # swap it in — this query is isolated in its own try/except so a wrong
    # name here won't break drug/surgery/procedure/investigation loading.
    diagnosis_rows = []
    try:
        cur.execute("""
            SELECT
                diagnosiscd,
                diagnosisname
            FROM master_diagnosis0_kimsec
            WHERE isactive = 'Y'
        """)
        diagnosis_rows = cur.fetchall()
    except Exception as e:
        logger.warning(
            "Diagnosis master query failed (%s). Confirm the real table/column "
            "names in _load_from_db() — skipping diagnosis master for this load.",
            e,
        )
        conn.rollback()  # clear the failed-transaction state so other queries in this session still work

    cur.close()
    conn.close()

    logger.info(
        "DB fetch complete — drugs:%d surgeries:%d procedures:%d investigations:%d diagnoses:%d",
        len(drug_rows),
        len(surgery_rows),
        len(procedure_rows),
        len(investigation_rows),
        len(diagnosis_rows),
    )

    return {
        "drug": [dict(r) for r in drug_rows],
        "surgery": [dict(r) for r in surgery_rows],
        "procedure": [dict(r) for r in procedure_rows],
        "investigation": [dict(r) for r in investigation_rows],
        "diagnosis": [dict(r) for r in diagnosis_rows],
        "_loaded_at": datetime.now().isoformat(),
    }


# ─────────────────────────────────────────────────────────────────────────────
# BUILD IN-MEMORY CACHES
# ─────────────────────────────────────────────────────────────────────────────
def _build_caches(data: dict):
    global _drug_cache, _surgery_cache, _procedure_cache, _investigation_cache, _diagnosis_cache
    global _drug_names, _surgery_names, _procedure_names, _investigation_names, _diagnosis_names

    drug_cache = {}
    for row in data.get("drug", []):
        # Primary key: normalised itemdesc
        key = _normalise(row.get("itemdesc", ""))
        if key:
            drug_cache[key] = row
        # Secondary key: itemcd (exact code lookup)
        code_key = _normalise(row.get("itemcd", ""))
        if code_key and code_key not in drug_cache:
            drug_cache[code_key] = row
        # Tertiary keys: level names for category-based lookup
        for level_field in ("itemlevel1desc", "itemlevel2desc", "itemlevel3desc"):
            lv = _normalise(row.get(level_field, ""))
            if lv and len(lv) > 4 and lv not in drug_cache:
                drug_cache[lv] = row

    surgery_cache = {}
    for row in data.get("surgery", []):
        key = _normalise(row.get("servicename", ""))
        if key:
            surgery_cache[key] = row

    procedure_cache = {}
    for row in data.get("procedure", []):
        key = _normalise(row.get("servicename", ""))
        if key:
            procedure_cache[key] = row

    investigation_cache = {}
    for row in data.get("investigation", []):
        key = _normalise(row.get("servicename", ""))
        if key:
            investigation_cache[key] = row

    diagnosis_cache = {}
    for row in data.get("diagnosis", []):
        key = _normalise(row.get("diagnosisname", ""))
        if key:
            diagnosis_cache[key] = row
        code_key = _normalise(row.get("diagnosiscd", ""))
        if code_key and code_key not in diagnosis_cache:
            diagnosis_cache[code_key] = row

    with _lock:
        _drug_cache = drug_cache
        _surgery_cache = surgery_cache
        _procedure_cache = procedure_cache
        _investigation_cache = investigation_cache
        _diagnosis_cache = diagnosis_cache
        _drug_names = [k for k in _drug_cache if len(k) > 4]
        _surgery_names = list(_surgery_cache.keys())
        _procedure_names = list(_procedure_cache.keys())
        _investigation_names = list(_investigation_cache.keys())
        _diagnosis_names = [k for k in _diagnosis_cache if len(k) > 3]

    logger.info(
        "Caches built — drugs:%d surgeries:%d procedures:%d investigations:%d diagnoses:%d",
        len(_drug_cache),
        len(_surgery_cache),
        len(_procedure_cache),
        len(_investigation_cache),
        len(_diagnosis_cache),
    )


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC: load_masters()
# ─────────────────────────────────────────────────────────────────────────────
def load_masters(force_refresh: bool = False):
    global _drug_cache

    if not force_refresh and os.path.exists(_CACHE_FILE):
        try:
            logger.info("Loading HIMS masters from cache: %s", _CACHE_FILE)
            with open(_CACHE_FILE, "rb") as f:
                data = pickle.load(f)
            loaded_at = data.get("_loaded_at", "unknown")
            _build_caches(data)
            print(
                f"  [HIMS] Masters loaded from cache "
                f"(last refreshed: {loaded_at}) — "
                f"drugs:{len(_drug_cache)} "
                f"surgeries:{len(_surgery_cache)} "
                f"investigations:{len(_investigation_cache)} "
                f"diagnoses:{len(_diagnosis_cache)}"
            )
            return
        except Exception as e:
            logger.warning("Cache load failed (%s) — falling back to DB", e)

    try:
        data = _load_from_db()
        with open(_CACHE_FILE, "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        logger.info("Masters saved to cache: %s", _CACHE_FILE)
        print(f"  [HIMS] Masters fetched from DB and saved to {_CACHE_FILE}")
        _build_caches(data)
    except Exception as e:
        logger.error("Failed to load HIMS masters from DB: %s", e)
        print(
            f"  [HIMS] WARNING: Could not load masters ({e}). "
            f"Enrichment will be skipped."
        )


def refresh_masters():
    load_masters(force_refresh=True)


# ─────────────────────────────────────────────────────────────────────────────
# FUZZY LOOKUP
# ─────────────────────────────────────────────────────────────────────────────
def _fuzzy_lookup(
    raw_name: str, cache: dict, name_list: list, threshold: int
) -> Optional[dict]:
    if not raw_name or not cache:
        return None

    from rapidfuzz import process, fuzz

    key = _normalise(raw_name)
    if key in cache:
        return cache[key]

    if not name_list:
        return None

    result = process.extractOne(
        key, name_list, scorer=fuzz.WRatio, score_cutoff=threshold
    )
    if result:
        matched_key, score, _ = result
        logger.debug("Fuzzy: '%s' → '%s' (score %d)", raw_name, matched_key, score)
        return cache.get(matched_key)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# ENRICHMENT HELPERS
# ─────────────────────────────────────────────────────────────────────────────
def _enrich_drug_entry(entry: dict) -> dict:
    """
    Enrich a single drug dict in-place.
    Now uses level1/2/3 hierarchy from local_stitem2_with_levels
    to provide therapeutic category information to the LLM.
    """
    name = entry.get("drug_name") or entry.get("name", "")
    if not name:
        return entry
    rec = _fuzzy_lookup(name, _drug_cache, _drug_names, DRUG_FUZZY_THRESHOLD)
    if not rec:
        return entry

    # Core fields (from old stitem0)
    entry["drug_name"] = rec["itemdesc"]
    entry.pop("name", None)
    entry["is_narcotic"] = str(rec.get("isnarcotic", "")).upper() == "Y"
    entry["unit"] = rec.get("unit") or ""

    # NEW: Level hierarchy from local_stitem2_with_levels
    # level1 = broad therapeutic category  e.g. "ANTIBIOTICS"
    # level2 = sub-category                e.g. "PENICILLINS"
    # level3 = specific drug group         e.g. "BROAD SPECTRUM"
    entry["drug_category"] = rec.get("itemlevel1desc") or ""  # broadest
    entry["drug_subcategory"] = rec.get("itemlevel2desc") or ""  # mid-level
    entry["drug_group"] = rec.get("itemlevel3desc") or ""  # most specific
    entry["itemlevel1cd"] = rec.get("itemlevel1cd") or ""
    entry["itemlevel2cd"] = rec.get("itemlevel2cd") or ""
    entry["itemlevel3cd"] = rec.get("itemlevel3cd") or ""
    entry["stock_point"] = rec.get("stpointname") or ""
    entry["itemcd"] = rec.get("itemcd") or ""

    entry["_master_match"] = True
    return entry


def _enrich_surgery_entry(op: dict) -> dict:
    name = op.get("surgery", "")
    if not name:
        return op
    rec = _fuzzy_lookup(name, _surgery_cache, _surgery_names, GENERAL_FUZZY_THRESHOLD)
    if not rec:
        return op
    op["surgery"] = rec["servicename"]
    op["surgery_code"] = rec.get("servicecd") or ""
    op["surgery_billing"] = rec.get("billinghead") or ""
    op["_master_match"] = True
    return op


def _enrich_investigation_entry(entry: dict) -> dict:
    name = (
        entry.get("name_of_investigation")
        or entry.get("investigation_name")
        or entry.get("name", "")
    )
    if not name:
        return entry
    rec = _fuzzy_lookup(
        name, _investigation_cache, _investigation_names, GENERAL_FUZZY_THRESHOLD
    )
    if not rec:
        return entry
    entry["name_of_investigation"] = rec["servicename"]
    entry["service_code"] = rec.get("servicecd") or ""
    entry["service_group"] = rec.get("servicegroupcd") or ""
    entry["_master_match"] = True
    return entry


# ─────────────────────────────────────────────────────────────────────────────
# DIAGNOSIS MASTER — lookup helpers (for the ICD-11 coding stage)
# ─────────────────────────────────────────────────────────────────────────────
def lookup_diagnosis(raw_name: str) -> Optional[str]:
    """
    Standardizes a raw diagnosis string against the HIMS diagnosis master.
    Returns the standardized diagnosisname, or None if no match found
    (in which case the caller — e.g. icd_coding.py — should fall back to
    sending the original raw text to the ICD-11 search API).
    """
    rec = _fuzzy_lookup(
        raw_name, _diagnosis_cache, _diagnosis_names, DIAGNOSIS_FUZZY_THRESHOLD
    )
    if not rec:
        return None
    return rec.get("diagnosisname")


def get_diagnosis_lookup_dict() -> dict:
    """
    Returns {normalised_diagnosis_text: standardized_diagnosisname} for every
    entry in the diagnosis master. This matches the dict-based interface
    icd_coding.py's resolve_diagnosis_text() expects for hims_diagnosis_lookup.
    Fuzzy matching (typos, partial names) is NOT applied here — this is exact
    normalised-key lookup only. Use lookup_diagnosis() instead if you want
    fuzzy matching for a single string.
    """
    return {
        key: rec.get("diagnosisname")
        for key, rec in _diagnosis_cache.items()
        if rec.get("diagnosisname")
    }


def _enrich_diagnosis_entry(entry: dict, field: str = "diagnosis") -> dict:
    """
    Enrich a single diagnosis dict in-place, following the same pattern as
    _enrich_drug_entry/_enrich_surgery_entry/_enrich_investigation_entry.
    Not yet wired into enrich_case_with_masters() below because the exact
    JSON path(s) for diagnoses in your schema (death_summaries, discharge
    summary, etc.) weren't specified — add a block in enrich_case_with_masters()
    mirroring section 5/6 below once you confirm the path, or call
    lookup_diagnosis() directly from icd_coding.py as already wired up.
    """
    name = entry.get(field, "")
    if not name:
        return entry
    standardized = lookup_diagnosis(name)
    if not standardized:
        return entry
    entry[field] = standardized
    entry["_master_match"] = True
    return entry


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC: enrich_case_with_masters()
# ─────────────────────────────────────────────────────────────────────────────
def enrich_case_with_masters(final_json: dict) -> dict:
    if not final_json or not _drug_cache:
        return final_json

    stats = {
        "drugs": 0,
        "drugs_total": 0,
        "surgeries": 0,
        "surgeries_total": 0,
        "investigations": 0,
        "investigations_total": 0,
    }

    def _count(matched: bool, key: str):
        stats[key + "_total"] += 1
        if matched:
            stats[key] += 1

    # 1. prescriptions[]
    for rx in final_json.get("prescriptions", []):
        if not isinstance(rx, dict):
            continue
        if rx.get("drug_name"):
            _enrich_drug_entry(rx)
            _count(rx.get("_master_match", False), "drugs")

    # 2. regular_prescriptions[].medications[]
    for rp in final_json.get("regular_prescriptions", []):
        if not isinstance(rp, dict):
            continue
        for med in rp.get("medications", []):
            if not isinstance(med, dict):
                continue
            if med.get("drug_name"):
                _enrich_drug_entry(med)
                _count(med.get("_master_match", False), "drugs")

    # 3. drug_prescription_records[].stat_orders[] + verbal_telephone_orders[]
    for dpr in final_json.get("drug_prescription_records", []):
        if not isinstance(dpr, dict):
            continue
        for key in ("stat_orders", "verbal_telephone_orders"):
            for order in dpr.get(key, []):
                if not isinstance(order, dict):
                    continue
                if order.get("drug_name"):
                    _enrich_drug_entry(order)
                    _count(order.get("_master_match", False), "drugs")

    # 4. treatment_charts[].drugs[]
    for tc in final_json.get("treatment_charts", []):
        if not isinstance(tc, dict):
            continue
        for drug in tc.get("drugs", []):
            if not isinstance(drug, dict):
                continue
            if drug.get("drug_name") or drug.get("name"):
                _enrich_drug_entry(drug)
                _count(drug.get("_master_match", False), "drugs")

    # 5. death_summaries[].operative_details.surgery
    for ds in final_json.get("death_summaries", []):
        if not isinstance(ds, dict):
            continue
        op = ds.get("operative_details", {})
        if not isinstance(op, dict):
            continue
        if op.get("surgery"):
            stats["surgeries_total"] += 1
            _enrich_surgery_entry(op)
            if op.get("_master_match"):
                stats["surgeries"] += 1
            ds["operative_details"] = op

    # 6. investigation_records[]
    for ir in final_json.get("investigation_records", []):
        if not isinstance(ir, dict):
            continue
        for section in (
            "laboratory_services",
            "radiology_services",
            "other_services",
            "investigations",
        ):
            for item in ir.get(section, []):
                if not isinstance(item, dict):
                    continue
                if item.get("name_of_investigation") or item.get("name"):
                    stats["investigations_total"] += 1
                    _enrich_investigation_entry(item)
                    if item.get("_master_match"):
                        stats["investigations"] += 1

    # 7. investigation_result_charts[].investigations[]
    for irc in final_json.get("investigation_result_charts", []):
        if not isinstance(irc, dict):
            continue
        for inv in irc.get("investigations", []):
            if not isinstance(inv, dict):
                continue
            if inv.get("investigation_name") or inv.get("name"):
                stats["investigations_total"] += 1
                _enrich_investigation_entry(inv)
                if inv.get("_master_match"):
                    stats["investigations"] += 1

    final_json["_master_enrichment"] = stats
    print(
        f"  [HIMS] Enrichment done — "
        f"drugs:{stats['drugs']}/{stats['drugs_total']} | "
        f"surgeries:{stats['surgeries']}/{stats['surgeries_total']} | "
        f"investigations:{stats['investigations']}/{stats['investigations_total']}"
    )
    return final_json


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    if "--refresh" in sys.argv:
        print("Refreshing HIMS masters from PostgreSQL...")
        refresh_masters()
        print(f"Done. Cache saved to: {_CACHE_FILE}")

    elif "--status" in sys.argv:
        if os.path.exists(_CACHE_FILE):
            with open(_CACHE_FILE, "rb") as f:
                data = pickle.load(f)
            print(f"Cache file:     {_CACHE_FILE}")
            print(f"Last refreshed: {data.get('_loaded_at', 'unknown')}")
            print(f"Drugs:          {len(data.get('drug', []))}")
            print(f"Surgeries:      {len(data.get('surgery', []))}")
            print(f"Procedures:     {len(data.get('procedure', []))}")
            print(f"Investigations: {len(data.get('investigation', []))}")
            print(f"Diagnoses:      {len(data.get('diagnosis', []))}")
        else:
            print(f"No cache file found at: {_CACHE_FILE}")
            print("Run: python hims_masters.py --refresh")

    elif "--show" in sys.argv:
        if not os.path.exists(_CACHE_FILE):
            print(f"No cache file found. Run: python hims_masters.py --refresh")
            sys.exit(0)
        with open(_CACHE_FILE, "rb") as f:
            data = pickle.load(f)
        if len(sys.argv) < 3:
            print(
                "Usage: python hims_masters.py --show drugs|surgeries|procedures|investigations|diagnoses|all"
            )
            sys.exit(0)
        show_type = sys.argv[2].lower()
        masters = {
            "drugs": ("drug", "itemdesc"),
            "surgeries": ("surgery", "servicename"),
            "procedures": ("procedure", "servicename"),
            "investigations": ("investigation", "servicename"),
            "diagnoses": ("diagnosis", "diagnosisname"),
        }
        selected = (
            list(masters.keys())
            if show_type == "all"
            else ([show_type] if show_type in masters else [])
        )
        if not selected:
            print(
                "Invalid type. Use: drugs / surgeries / procedures / investigations / diagnoses / all"
            )
            sys.exit(0)
        for master in selected:
            data_key, field = masters[master]
            records = sorted(
                data.get(data_key, []), key=lambda x: str(x.get(field, "")).lower()
            )
            print(f"\n{'='*100}")
            print(f"{master.upper()} ({len(records)})")
            print(f"{'='*100}")
            for i, row in enumerate(records, 1):
                # For drugs: also show level hierarchy
                if master == "drugs":
                    lvl1 = row.get("itemlevel1desc", "") or ""
                    lvl2 = row.get("itemlevel2desc", "") or ""
                    lvl3 = row.get("itemlevel3desc", "") or ""
                    hierarchy = " > ".join(x for x in [lvl1, lvl2, lvl3] if x)
                    print(f"{i:6d}. {row.get(field, ''):<50}  [{hierarchy}]")
                else:
                    print(f"{i:6d}. {row.get(field, '')}")

    else:
        print("Usage:")
        print("  python hims_masters.py --refresh")
        print("  python hims_masters.py --status")
        print("  python hims_masters.py --show drugs")
        print("  python hims_masters.py --show surgeries")
        print("  python hims_masters.py --show procedures")
        print("  python hims_masters.py --show investigations")
        print("  python hims_masters.py --show diagnoses")
        print("  python hims_masters.py --show all")
