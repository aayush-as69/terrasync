# CivicSync — AI Architecture & Trust Center

## Advisory Sandbox Model
Google Gemini (`google-genai`, `gemini-2.5-flash` primary / `gemini-2.5-flash-lite` fallback) acts strictly as an advisory reasoning layer in `gemini_service.py`:
1. **Constrained Output Schemas:** Enums for `category`, `department`, and `duplicate_of` are injected dynamically from live MySQL tables.
2. **Prompt-Injection Hardening:** Citizen input is JSON-serialized inside `<citizen_report>` with `<` escaped as `\u003c`, accompanied by system instructions to treat report text solely as untrusted data.
3. **Post-Response Re-Validation:** `validate()` verifies every enum, clamps confidence to `[0, 1]`, drops hallucinated duplicate codes, and strips invalid responses.
4. **Confidence Gate & Human Review:** Below `MIN_CONFIDENCE` (`0.5`), non-civic reports, or AI errors keep citizen selections and set `ai_needs_review = TRUE`.
5. **Graceful Resilience:** If `GEMINI_API_KEY` is missing, quota is exhausted, or requests fail/time out, `local_triage_fallback()` classifies deterministically and files the report normally.

## AI Capabilities
- **Pre-Submit Intake Intelligence (`POST /api/issues/preview`):** Multimodal photo + text analysis, missing-information suggestions, duplicate candidate detection, and location-derived jurisdiction.
- **Repair Evidence Advisory (`analyze_repair_evidence`):** Compares before/after images and completion notes as an advisory signal only; citizens or authorized reviewers still control verification.
- **Explainable Worker Assignment (`recommend_workers_for_work_order`):** Transparent deterministic scoring across department match, duty status, active workload, ward/base proximity, and skills.
- **CivicSync Copilot (`POST /api/copilot/query`):** Parameterized, role-scoped SQL queries feed grounded context to Gemini (or deterministic template synthesis when offline). Mutations require explicit confirmation via `/api/copilot/confirm-action`.

## Explainable AI Trust Center
Every recommendation is recorded in `ai_decisions` with `recommendation_uuid`, `model_used`, `fallback_used`, `input_summary_json`, `output_json`, `confidence_indicator`, `validation_passed`, `accepted_decision_json`, `human_override`, `override_reason`, and `latency_ms`.
Note: Model self-reported confidence values are explicitly labeled as uncalibrated indicators, not calibrated statistical probabilities.
