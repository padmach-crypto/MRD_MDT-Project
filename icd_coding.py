"""
icd_coding.py
--------------
ICD-11 diagnosis coding stage for the MRD pipeline.

Pipeline position (additive — does not touch existing stages):

    Gemma extraction -> HIMS Master Mapping -> [ICD-11 Coding]  -> LOINC/MDT Mapping -> FHIR Generation -> PDF

Usage:
    from icd_coding import ICD11Client, code_diagnoses

    icd_client = ICD11Client(base_url="http://10.20.100.56:8382")

    # extracted_json is your existing structured document dict
    extracted_json = code_diagnoses(extracted_json, icd_client, hims_diagnosis_lookup)

This ONLY adds an "icd" key to each diagnosis entry. It does not rename or
remove any existing keys, so downstream consumers (LOINC stage, PDF builder,
FHIR generator) that don't know about ICD yet keep working unchanged.
"""

import os
import re
import json
import time
import pickle
import logging
import requests
from urllib.parse import quote
from typing import Optional, Dict, Any, List

logger = logging.getLogger("icd_coding")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ICD_RELEASE = "11"
ICD_VERSION = "2026-01"     # matches the release you were querying in Postman
ICD_LINEARIZATION = "MMS"
CACHE_PATH = os.environ.get("ICD_CACHE_PATH", "icd_cache.pkl")

# Codes/entities we generally don't want to accept as a "final" answer if a
# more specific match exists, because they carry little clinical value in an
# M&M / audit context. We don't discard them outright — we just deprioritize.
RESIDUAL_PENALTY = 0.5


class ICD11Client:
    def __init__(self, base_url: str, release: str = ICD_RELEASE,
                 version: str = ICD_VERSION, linearization: str = ICD_LINEARIZATION,
                 timeout: int = 10, use_post: bool = False):
        self.base_url = base_url.rstrip("/")
        self.release = release
        self.version = version
        self.linearization = linearization
        self.timeout = timeout
        self.use_post = use_post  # flip to True if your local mirror truly requires POST
        self.session = requests.Session()
        self.session.headers.update({
            "API-Version": "v2",
            "Accept-Language": "en",
            "Content-Type": "application/json",
        })

    def _search_url(self) -> str:
        return f"{self.base_url}/icd/release/{self.release}/{self.version}/{self.linearization}/search"

    def search(self, query: str) -> Optional[Dict[str, Any]]:
        """
        Calls the ICD-11 search endpoint for a single diagnosis string.
        Returns the parsed JSON response, or None on failure.
        """
        if not query or not query.strip():
            return None

        params = {
            "q": query.strip(),
            "flatResults": "true",
            "useFlexisearch": "false",
            "highlightingEnabled": "false",
        }

        try:
            if self.use_post:
                # Some self-hosted mirrors expect POST with an empty body and
                # query params on the URL, matching your original Postman call.
                qs = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
                resp = self.session.post(f"{self._search_url()}?{qs}",
                                          json={}, timeout=self.timeout)
            else:
                resp = self.session.get(self._search_url(), params=params,
                                         timeout=self.timeout)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            logger.warning(f"ICD-11 search failed for '{query}': {e}")
            return None


def _clean_title(raw_title: str) -> str:
    """Strip the <em class='found'> highlight markup ICD-11 puts in titles/PVs."""
    return re.sub(r"</?em[^>]*>", "", raw_title or "").strip()


def select_best_match(response: Dict[str, Any], original_query: str) -> Optional[Dict[str, Any]]:
    """
    Picks the best destinationEntity from an ICD-11 search response.

    Heuristic (in priority order):
      1. Prefer entities whose title or a matchingPV is an exact
         case-insensitive match to the query.
      2. Prefer isLeaf == True (codeable) entities over category headers.
      3. Prefer entities that are NOT residual/unspecified, unless nothing
         else scores close.
      4. Otherwise fall back to the API's own 'score' field, with a penalty
         applied to residual/unspecified entities.
    """
    if not response or "destinationEntities" not in response:
        return None

    entities = response["destinationEntities"]
    if not entities:
        return None

    query_norm = original_query.strip().lower()
    scored: List[Dict[str, Any]] = []

    for ent in entities:
        title = _clean_title(ent.get("title", ""))
        score = ent.get("score", 0.0)
        is_leaf = ent.get("isLeaf", False)
        is_residual = ent.get("isResidualOther", False) or ent.get("isResidualUnspecified", False)

        exact_match = title.strip().lower() == query_norm
        if not exact_match:
            for pv in ent.get("matchingPVs", []):
                if _clean_title(pv.get("label", "")).strip().lower() == query_norm:
                    exact_match = True
                    break

        adj_score = score
        if is_residual:
            adj_score -= RESIDUAL_PENALTY
        if not is_leaf:
            adj_score -= RESIDUAL_PENALTY
        if exact_match:
            adj_score += 1.0  # exact match should dominate ranking

        scored.append({
            "entity": ent,
            "title": title,
            "code": ent.get("theCode"),
            "adj_score": adj_score,
            "exact_match": exact_match,
            "is_leaf": is_leaf,
            "is_residual": is_residual,
        })

    scored.sort(key=lambda x: x["adj_score"], reverse=True)
    best = scored[0]

    if not best["code"]:
        # Some entities (e.g. chapter/block headers) have no theCode — skip to
        # the next codeable candidate if the top hit isn't actually codeable.
        for cand in scored[1:]:
            if cand["code"]:
                best = cand
                break

    return best


class DiskCache:
    """Simple pickle-backed cache so repeat runs / repeat diagnoses don't re-hit the API."""

    def __init__(self, path: str = CACHE_PATH):
        self.path = path
        self._data: Dict[str, Any] = {}
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    self._data = pickle.load(f)
            except Exception:
                self._data = {}

    def get(self, key: str):
        return self._data.get(key.strip().lower())

    def set(self, key: str, value: Any):
        self._data[key.strip().lower()] = value
        try:
            with open(self.path, "wb") as f:
                pickle.dump(self._data, f)
        except Exception as e:
            logger.warning(f"ICD cache write failed: {e}")


def resolve_diagnosis_text(raw_text: str, hims_diagnosis_lookup: Optional[Dict[str, str]]) -> str:
    """
    Step: check HIMS Diagnosis Master first.
    hims_diagnosis_lookup is expected as {raw_or_alias_text_lower: standardized_name},
    built the same way your existing hims_masters.py builds its drug/procedure lookups.
    """
    if not raw_text:
        return raw_text
    if hims_diagnosis_lookup:
        standardized = hims_diagnosis_lookup.get(raw_text.strip().lower())
        if standardized:
            return standardized
    return raw_text


def code_one_diagnosis(diagnosis_text: str, client: ICD11Client,
                        hims_diagnosis_lookup: Optional[Dict[str, str]] = None,
                        cache: Optional[DiskCache] = None) -> Dict[str, Any]:
    """
    Full single-diagnosis flow: HIMS standardize -> ICD search -> best match.
    Returns a dict ready to attach as diagnosis["icd"].
    """
    standardized_text = resolve_diagnosis_text(diagnosis_text, hims_diagnosis_lookup)

    cache_key = standardized_text
    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    response = client.search(standardized_text)
    best = select_best_match(response, standardized_text) if response else None

    if best:
        result = {
            "icd_code": best["code"],
            "icd_title": best["title"],
            "matched_query": standardized_text,
            "match_score": round(best["adj_score"], 4),
            "is_residual": best["is_residual"],
            "status": "matched",
        }
    else:
        result = {
            "icd_code": None,
            "icd_title": None,
            "matched_query": standardized_text,
            "match_score": None,
            "is_residual": None,
            "status": "no_match" if response is not None else "api_error",
        }

    if cache is not None:
        cache.set(cache_key, result)

    return result


def code_diagnoses(structured_json: Dict[str, Any], client: ICD11Client,
                    hims_diagnosis_lookup: Optional[Dict[str, str]] = None,
                    diagnosis_path_key: str = "diagnoses",
                    diagnosis_text_key: str = "text",
                    request_delay_sec: float = 0.15) -> Dict[str, Any]:
    """
    Walks structured_json[diagnosis_path_key] (a list of diagnosis dicts, each
    with at least a diagnosis_text_key field) and attaches an "icd" key to
    each entry in place. Adjust diagnosis_path_key/diagnosis_text_key to match
    your actual extraction schema — this is written generically since I don't
    have your exact Gemma output schema in front of me.

    Returns the same structured_json object (mutated + returned for convenience).
    """
    cache = DiskCache()
    diagnoses = structured_json.get(diagnosis_path_key, [])

    for diag in diagnoses:
        raw_text = diag.get(diagnosis_text_key, "")
        if not raw_text:
            diag["icd"] = {"icd_code": None, "icd_title": None, "status": "empty_input"}
            continue

        diag["icd"] = code_one_diagnosis(raw_text, client, hims_diagnosis_lookup, cache)
        time.sleep(request_delay_sec)  # be polite to a local single-instance API server

    return structured_json


# ---------------------------------------------------------------------------
# FHIR + PDF integration helpers
# ---------------------------------------------------------------------------

ICD11_SYSTEM_URI = "http://id.who.int/icd/release/11/mms"


def diagnosis_to_fhir_coding(diag: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Builds a FHIR Coding element for Condition.code.coding[] from a diagnosis
    dict that already has diag["icd"] populated by code_diagnoses().
    Returns None if there was no ICD match (caller should fall back to
    text-only Condition.code.text in that case, per FHIR practice).
    """
    icd = diag.get("icd") or {}
    if not icd.get("icd_code"):
        return None
    return {
        "system": ICD11_SYSTEM_URI,
        "code": icd["icd_code"],
        "display": icd["icd_title"],
    }


def diagnosis_to_pdf_row(diag: Dict[str, Any]) -> List[str]:
    """
    Returns a row for your ReportLab diagnosis table:
    [Original Text, Standardized/ICD Title, ICD Code]
    Falls back gracefully when there's no ICD match, so the report still
    renders instead of breaking on a missing key.
    """
    icd = diag.get("icd") or {}
    original = diag.get("text", "")
    if icd.get("icd_code"):
        return [original, icd["icd_title"], icd["icd_code"]]
    return [original, "— no ICD-11 match —", "—"]
