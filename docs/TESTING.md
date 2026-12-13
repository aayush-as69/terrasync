# TerraSync Testing

## Automated tests

Run the suite with:

~~~bash
python -m unittest discover -s tests -v
~~~

Without extra configuration this runs the offline suites, which need no database, network or Gemini key:

| File | Covers |
|---|---|
| `tests/test_gemini_service.py` | Schema re-validation, invalid category/department values, hallucinated duplicate identifiers, fallback-model behaviour, provider failures, timeouts, prompt-injection quoting, confidence gating and human-review decisions |
| `tests/test_triage_cases.py` | English/Hindi triage fixtures and failure-policy cases |
| `tests/test_locations.py` | Ward boundary matching from `WARD_BOUNDARIES_FILE` |
| `tests/test_operations_mysql.py` | MySQL lifecycle suite; skipped unless `TERRASYNC_TEST_MYSQL=1` |

## Manual smoke test

1. Citizen login.
2. Text complaint.
3. Photo and GPS submission.
4. Browser voice input.
5. Gemini success path.
6. Gemini-disabled/fallback path.
7. Low-confidence review path.
8. Duplicate candidate behavior.
9. Staff assignment.
10. Status transitions through Verified.
11. Citizen verification.
12. SMS console provider.
13. Twilio path only when a real test account is configured.

## MySQL integration

Run the integration suite against a disposable MySQL database created from `schema.sql`, or from the baseline schema upgraded with 005 and 006, using the development environment with console SMS:

~~~bash
TERRASYNC_TEST_MYSQL=1 python -m unittest discover -s tests -v
~~~

It verifies case scope, the audit log, policy selection, escalation uniqueness, notification preferences, SMS retry classification, and all report groupings.

## Browser and benchmark

With Playwright and Chromium installed and a seeded demo database (see [CIVIC_OPERATIONS.md](CIVIC_OPERATIONS.md#try-demo)):

~~~bash
pip install playwright
python -m playwright install chromium
PYTHONPATH=. python scripts/demo_smoke.py --screenshots /tmp/terrasync-previews   # add --chromium /path/to/chromium to use a system browser
PYTHONPATH=. python scripts/benchmark_operations.py                               # local latency measurements
~~~

The browser script runs the lifecycle in simulated Gemini and provider-outage modes.

## Continuous integration

`.github/workflows/civic-operations.yml` runs on every push and pull request. It compiles the main modules, runs the full suite with `TERRASYNC_TEST_MYSQL=1` on a fresh schema, repeats it after upgrading the legacy schema with 005 and 006, then seeds a `terrasync_demo` database and runs the Chromium walkthrough.

## Test boundary

The suites cover the Gemini trust policy and the MySQL case lifecycle. Live Gemini, SMS, object storage, hosted map tiles and cloud deployment still need environment-specific checks.
