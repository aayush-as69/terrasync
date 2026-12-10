# CivicSync — Testing & Quality Assurance

## Automated Test Suite
Run all unit, AI evaluation, and MySQL integration tests:
```bash
python -m pytest tests -v
```

### Coverage Areas
1. **`tests/test_gemini_service.py` (24 tests):** Schema enum validation, confidence clamping, hallucinated duplicate filtering, fallback model failover, timeout configuration, prompt-injection escaping, and trust policy gates.
2. **`tests/test_ai_eval_dataset.py`:** Representative evaluation dataset covering clear reports, wrong citizen category overrides, low-confidence ambiguity, duplicate matches, Hinglish multilingual input, non-civic spam, prompt-injection attacks, and offline fallback behavior.
3. **`tests/test_civicsync_integration.py` (MySQL integration):**
   - `/healthz` and security headers
   - CSRF cross-origin blocking
   - Magic-byte image upload validation (spoofed `.jpg` rejection)
   - Flagship E2E streetlight workflow (location-derived ward jurisdiction, work order creation, invalid state-jump rejection, worker recommendation & assignment, field worker RBAC, repair evidence submission, citizen reopen & verification, audit log)
   - Community corroboration deduplication & transparency PII omission
   - CivicSync Copilot grounding, confirmation gate, and idempotent preventive maintenance generation
4. **`tests/test_e2e_browser.py` (Playwright):** Live Chromium verification across Landing, Transparency, Citizen Portal, Command Center (Overview, Split-panel Workspace, Geospatial Map, AI Trust Center, City Pulse, Copilot, `Ctrl+K` Palette), and Mobile Field Worker Workspace.
