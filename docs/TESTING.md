# TerraSync Testing

## Automated tests

Run the current offline suite with:

~~~bash
python -m unittest discover -s tests -v
~~~

The trust-layer tests are designed to run without a live database, network or Gemini key.

## What is covered

The AI trust tests exercise schema re-validation, invalid category/department values, hallucinated duplicate identifiers, fallback-model behavior, provider failures, timeout handling, prompt-injection quoting, confidence gating and human-review decisions.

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

## Test boundary

The current unit suite is strongest around the Gemini trust policy. Expand endpoint/database integration tests before treating TerraSync as production-ready.

## Operations release

Run the integration suite against disposable MySQL after creating the fresh schema or applying 005 and 006 to the baseline. Enable MySQL coverage with `TERRASYNC_TEST_MYSQL=1`. It verifies case scope, the audit log, policy selection, escalation uniqueness, notification preferences, SMS retry classification, and all report groupings. Chromium runs the lifecycle in simulated Gemini and outage modes. In the demo environment, run `PYTHONPATH=. python scripts/benchmark_operations.py` for repeatable local latency measurements.
