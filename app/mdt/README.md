# MDT Integration - README

## What this adds
Optional LOINC coding + FHIR R4 bundle generation for pages classified as
`LAB REPORT`. Nothing else in your pipeline is touched. If this fails for
any reason, your normal JSON/PDF output is completely unaffected.

## Files added
- `app/mdt/__init__.py`
- `app/mdt/loinc_coder.py`      - CSV-based LOINC matching (+ optional LLM fallback)
- `app/mdt/fhir_generator.py`   - builds FHIR R4 Bundle as plain JSON (no google-fhir dependency)
- `app/mdt/abdm_enricher.py`    - DISABLED BY DEFAULT, see its docstring before enabling
- `app/mdt/mdt_pipeline.py`     - the only module main.py imports from this package

## Files modified (both additive, no existing logic removed)
- `main.py` - 1 import line + 1 try/except block in each of the 2 LAB REPORT
  branches (single-page in `process_llm_only`, multi-page in `process_grouped`)
- `app/services/storage_service.py` - added `save_fhir_bundle()`, a new
  function alongside the existing `save_json()`/`load_latest()`

## What you still need to provide
Put your LOINC knowledge-base CSV at:
```
data/loinc_kb/analyte_records_top_2000.csv
```
Required columns: `analyte_name`, `loinc_code`, `loinc_display`

**If this file is missing, nothing breaks** - `loinc_coder.py` logs a
warning once and returns lab_sections with empty LOINC codes. Your
pipeline keeps running normally either way.

## Output location
FHIR bundles land in `output/fhir/{case_id}_fhir.json` - a namespace
completely separate from `output/results/` and `output/pdf/`.

## Enabling ABDM enrichment (NOT recommended yet)
Only set `ABDM_ENRICHMENT_ENABLED = True` in `mdt_pipeline.py` after
confirming with KIMS administration that ABDM integration is an actual
institutional requirement. See `abdm_enricher.py`'s docstring for why.

## Enabling LLM-assisted LOINC fallback (optional)
By default, LOINC matching is KB-only (no LLM calls). To enable LLM
fallback for analytes not found in the CSV, pass a callable when invoking
the pipeline, e.g. wrapping your existing GemmaModel:

```python
def gemma_loinc_fallback(analyte_name: str) -> dict:
    # call llm_model with a small prompt asking for the LOINC code,
    # parse and return {"loinc_code": "...", "loinc_display": "..."}
    ...

fhir_bundle = mdt_pipeline.run(
    lab_sections, patient_id=file_name, llm_fallback=gemma_loinc_fallback
)
```
This is left as an opt-in extension point rather than wired in by default,
since it adds an extra Gemma call per unmatched analyte.
