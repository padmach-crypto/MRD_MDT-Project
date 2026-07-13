"""
app/mdt/abdm_enricher.py

Adds India-specific ABDM (Ayushman Bharat Digital Mission) extensions to a
FHIR bundle - specifically a DocumentReference wrapper, as required for
submitting data through India's national health data exchange.

STATUS: DISABLED BY DEFAULT. Do not enable this until KIMS Hospitals has
confirmed an actual institutional need to integrate with ABDM. ABDM
integration is a hospital-level compliance/IT decision involving HIP
(Health Information Provider) registration and consent-manager gateway
integration - this module alone does not make your pipeline "ABDM
compliant"; it only produces one correctly-shaped artifact that would be
one small piece of that larger integration.

Call enrich_with_abdm() explicitly and only if ABDM_ENRICHMENT_ENABLED
is True (see mdt_pipeline.py) - it is never called automatically.
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime, timezone


def enrich_with_abdm(fhir_bundle: dict, source_document_bytes: bytes = None,
                      mime_type: str = "application/pdf") -> dict:
    """
    Wraps the given FHIR bundle with an ABDM-style DocumentReference entry.

    This is a minimal, illustrative implementation covering the structural
    shape ABDM expects - NOT a validated, production ABDM submission
    artifact. Treat this as a starting point requiring review against
    the current ABDM FHIR implementation guide before any real submission.
    """
    doc_ref_id = str(uuid.uuid4())

    doc_reference = {
        "resourceType": "DocumentReference",
        "id": doc_ref_id,
        "status": "current",
        "type": {"text": "Lab Report"},
        "date": datetime.now(timezone.utc).isoformat(),
        "content": [],
        "meta": {
            "profile": [
                "https://nrces.in/ndhm/fhir/r4/StructureDefinition/DocumentReference"
            ]
        },
    }

    if source_document_bytes:
        doc_reference["content"].append({
            "attachment": {
                "contentType": mime_type,
                "data": base64.b64encode(source_document_bytes).decode("ascii"),
            }
        })

    enriched = dict(fhir_bundle)
    enriched["entry"] = list(fhir_bundle.get("entry", [])) + [{
        "fullUrl": f"urn:uuid:{doc_ref_id}",
        "resource": doc_reference,
    }]
    return enriched
