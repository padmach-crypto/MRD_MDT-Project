"""
app/mdt/mdt_pipeline.py

THE SINGLE ENTRY POINT into the MDT integration. main.py should only ever
import and call `run()` from this module - never import loinc_coder,
fhir_generator, or abdm_enricher directly. This keeps main.py stable if
the internals of this package change later.

Pipeline: lab_sections -> LOINC coding -> FHIR generation -> (optional) ABDM

ABDM_ENRICHMENT_ENABLED is False by default - see abdm_enricher.py
docstring for why. Flip to True only after confirming an actual
institutional need.
"""

from __future__ import annotations

from app.mdt import loinc_coder, fhir_generator, abdm_enricher

ABDM_ENRICHMENT_ENABLED = False


def run(lab_sections: list, patient_id: str,
        llm_fallback=None,
        source_document_bytes: bytes = None,
        mime_type: str = "image/jpeg") -> dict:
    """
    lab_sections: your existing output from _parse_lab_sections_from_ocr()
    patient_id: stable identifier for this case (IP number if available,
                otherwise the source filename)
    llm_fallback: optional callable(analyte_name) -> {"loinc_code", "loinc_display"}
                  for LLM-assisted LOINC matching on unmatched analytes.
                  Leave None for KB-only matching (no LLM calls in this step).
    source_document_bytes / mime_type: only used if ABDM_ENRICHMENT_ENABLED

    Returns a FHIR R4 Bundle (dict). Raises on hard failures - callers
    should wrap this in try/except, since MDT enrichment must never block
    your main extraction pipeline.
    """
    coded_sections = loinc_coder.code_lab_sections(lab_sections, llm_fallback=llm_fallback)

    bundle = fhir_generator.generate_fhir_bundle(coded_sections, patient_id=patient_id)

    if ABDM_ENRICHMENT_ENABLED:
        bundle = abdm_enricher.enrich_with_abdm(
            bundle, source_document_bytes=source_document_bytes, mime_type=mime_type
        )

    return bundle
