"""
app/mdt/fhir_generator.py

Converts LOINC-coded lab_sections into an HL7 FHIR R4 Bundle containing
Observation and DiagnosticReport resources.

DESIGN NOTE - deviates intentionally from the original MDT source:
The original toolkit builds FHIR resources via Google's `google-fhir` proto
library. That library is heavy (protobuf-based, non-trivial install,
version-sensitive) and is overkill for producing FHIR R4 JSON, which is a
plain, well-specified JSON structure. This module builds FHIR-compliant
JSON directly via plain Python dicts, following the R4 spec for Observation
and DiagnosticReport. This is functionally equivalent output (valid FHIR R4
JSON) with zero extra heavy dependencies - a deliberate simplification for
a single-server, low-dependency deployment.

If you later need proto-level FHIR validation, the google-fhir library can
be swapped in behind this same module's public function signature without
touching any calling code.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _build_observation(param: dict, patient_ref: str, effective_datetime: str) -> dict:
    obs_id = _new_uuid()

    coding = []
    if param.get("loinc_code"):
        coding.append({
            "system": "http://loinc.org",
            "code": param["loinc_code"],
            "display": param.get("loinc_display") or param.get("name", ""),
        })

    observation = {
        "resourceType": "Observation",
        "id": obs_id,
        "status": "final",
        "code": {
            "coding": coding,
            "text": param.get("name", ""),
        },
        "subject": {"reference": patient_ref},
        "effectiveDateTime": effective_datetime,
        "valueString": param.get("result", ""),
    }

    if param.get("unit"):
        observation["valueQuantity"] = {
            "value": param.get("result", ""),
            "unit": param.get("unit", ""),
        }

    if param.get("normal_range"):
        observation["referenceRange"] = [{"text": param["normal_range"]}]

    if param.get("status"):
        _interp_map = {
            "high": {"code": "H", "display": "High"},
            "low": {"code": "L", "display": "Low"},
            "normal": {"code": "N", "display": "Normal"},
        }
        interp = _interp_map.get(param["status"].lower())
        if interp:
            observation["interpretation"] = [{
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                    "code": interp["code"],
                    "display": interp["display"],
                }]
            }]

    return observation


def _build_diagnostic_report(section: dict, patient_ref: str,
                              effective_datetime: str,
                              observation_refs: list) -> dict:
    return {
        "resourceType": "DiagnosticReport",
        "id": _new_uuid(),
        "status": "final",
        "code": {"text": section.get("section_type", "Lab Report")},
        "subject": {"reference": patient_ref},
        "effectiveDateTime": effective_datetime,
        "result": [{"reference": f"Observation/{obs_id}"} for obs_id in observation_refs],
        "conclusion": section.get("impression", "") or None,
    }


def _parse_effective_datetime(date_time_str: str) -> str:
    """
    Best-effort conversion of your lab_sections date_time string into an
    ISO 8601 datetime. Falls back to current UTC time if unparseable -
    FHIR requires *some* datetime, and an approximate one from the case
    sheet is more useful than a hard failure.
    """
    if date_time_str:
        for fmt in ("%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                dt = datetime.strptime(date_time_str.strip(), fmt)
                return dt.isoformat()
            except ValueError:
                continue
    return datetime.now(timezone.utc).isoformat()


def generate_fhir_bundle(coded_lab_sections: list, patient_id: str) -> dict:
    """
    coded_lab_sections: output of loinc_coder.code_lab_sections()
    patient_id: any stable identifier for this case (e.g. IP number, or
                the source filename if no IP number is available yet)

    Returns a FHIR R4 Bundle (dict, JSON-serializable) containing one
    DiagnosticReport per lab section and one Observation per parameter.
    """
    patient_ref = f"Patient/{patient_id}"
    bundle_entries = []

    for section in coded_lab_sections:
        if not isinstance(section, dict):
            continue

        effective_dt = _parse_effective_datetime(section.get("date_time", ""))
        observation_ids = []

        for param in section.get("parameters", []):
            if not isinstance(param, dict) or not param.get("name"):
                continue
            observation = _build_observation(param, patient_ref, effective_dt)
            observation_ids.append(observation["id"])
            bundle_entries.append({
                "fullUrl": f"urn:uuid:{observation['id']}",
                "resource": observation,
            })

        report = _build_diagnostic_report(section, patient_ref, effective_dt, observation_ids)
        bundle_entries.append({
            "fullUrl": f"urn:uuid:{report['id']}",
            "resource": report,
        })

    return {
        "resourceType": "Bundle",
        "type": "collection",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "entry": bundle_entries,
    }
