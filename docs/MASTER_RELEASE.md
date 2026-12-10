# TerraSync master-prompt implementation report

## Executive summary

The implementation starts from the locally merged flagship release at `b5efc90`. It adds operational management around the verified citizen-to-repair workflow. Flask, MySQL, and browser JavaScript remain the application stack.

## Initial engineering audit

| Severity | Evidence at the baseline | User impact | Change and verification |
|---|---|---|---|
| High | `app.py:_deliver_sms_async` used process-local daemon threads | A recycled web process could lose delivery work | Transactional MySQL jobs and a separate worker. Integration tests cover a definite 429 and provider acceptance. |
| High | SLA thresholds depended on ward hours, with no scheduled sweep | Overdue cases could remain in the queue without escalation | Migration 006 adds policy snapshots. The worker escalates once and the case audit records the decision. |
| High | OTP read and consumption used separate cursor scopes without a row lock | Concurrent verification did not share an atomic decision | The verification transaction locks the code. Existing citizen and staff paths remain supported. |
| Medium | `staff_dashboard_kpis` supplied counts for the current queue only | Supervisors could not compare performance over time | Date-filtered analytics, prior-period comparison, aggregate inspection cells, printable reports, and an audit view. |
| Medium | The citizen Updates view constructed messages from current case state | Citizens could miss the sequence of case events | Updates now read the reporting citizen’s own event stream and support a persisted SMS preference. |
| Medium | The queue required manual refresh to detect other users’ changes | Staff could work with old state without noticing | Foreground polling checks the scoped version every 45 seconds and prompts refresh without replacing form inputs. |
| Medium | Provider limit was checked against earlier results | Concurrent calls could exceed the intended analysis count | The app now reserves each configured system and citizen budget value before calling the provider. |

## Architecture and UI changes

- [Architecture](ARCHITECTURE.md) maps case transactions, provider calls, delivery jobs, and role boundaries.
- [API](API.md) documents analytics, audit pagination, escalation, policy rules, platform health, and citizen updates.
- The command center adds a reports dialog, date comparisons, print-to-PDF through the browser, map clustering, a density toggle, and light and dark themes. The field view adds reassignment requests and opt-in tab-local work notes.
- City, department, field, and platform scopes are server-enforced. Exact incident coordinates and evidence stay within authorized case views. Inspection cells omit small groups and suppress multiple reports from a single person.
- [Demo](DEMO.md) describes the repeatable role-switching workflow. The product screenshot below uses synthetic demo records.

![Civic reporting in the operations workspace](../public/product/terrasync-civic-report.png)

## Verification

| Check | Result |
|---|---|
| Baseline MySQL lifecycle | Passed, including browser-style photo intake and staff OTP login. |
| Fresh and upgraded MySQL 8.0.46 | All 28 tests passed in each schema path. A legacy report, its ward, full history, and private photo retrieval survived migration. |
| Chromium demo | Passed in simulated Gemini and provider-outage modes. Exercises role switching, image evidence, dispatch, verification, in-app updates, network retry, keyboard selection, filtered CSV, reports, prior-period comparison, audit, theme, and density toggle. |
| AI fixture evaluation | Seven bilingual or failure-policy scenarios and three invalid confidence variants. These measure validation and fallback decisions. Live model accuracy, cost, and provider latency were not measured. |
| Local benchmark | 25 measured requests per endpoint with 500 synthetic rows in a disposable demo database. Flask and MySQL were on the same host. |

| Endpoint | p50 | p95 |
|---|---:|---:|
| Queue version | 1.44 ms | 1.65 ms |
| Issue list | 20.76 ms | 39.66 ms |
| Dashboard KPIs | 3.30 ms | 3.72 ms |
| Daily reporting | 6.49 ms | 14.92 ms |
| Audit trail | 1.11 ms | 1.30 ms |

The benchmark uses a Flask test client. It excludes TLS, network round trips outside the host, browser rendering, and external providers. Run `PYTHONPATH=. python scripts/benchmark_operations.py` on a seeded demo database to reproduce it. Exact test commands are in [Testing](TESTING.md).

## Deployment and outstanding work

Apply [migration 006](../migrations/006_operations_management.sql) after 005 and start the supervised operations worker from the [deployment guide](DEPLOYMENT.md). Review backups and restore with the deployed data and storage before going live. The workspace verified MySQL migrations and Chromium. Live Gemini, Twilio, object storage, hosted basemaps, and cloud deployment still need environment-specific acceptance.

| Priority | Remaining work |
|---|---|
| High | Validate live providers with test credentials. Wire signed delivery receipts when the deployment has a supported provider endpoint. Define retention for citizen evidence and SMS metadata. |
| Medium | Add a cursor-backed full case queue for large cities, feed provider-specific identifiers into delivery reconciliation, and validate restoration in the target infrastructure. |
| Medium | Add dispatch skill and asset registries when real data is available, configurable SLA pause rules, and offline background synchronization with conflict resolution. |
| Medium | Complete WCAG and assistive-technology audits. Expand platform administration beyond health into server-managed permissions and configuration. |
| Low | Add PDF templates without browser print, alert rules by department and priority, optional email, and historical geographic overlays beyond date-bounded inspection cells. |

## Release scorecard

| Area | Score | Evidence |
|---|---:|---|
| Product workflow | 8/10 | End-to-end case flow, isolated demo, and working escalation and reporting. |
| Engineering | 8/10 | Transactional transitions, queue jobs, migration coverage, and bounded audit pagination. |
| Security | 7/10 | Case scope, private evidence, OTP and login controls. Deployment hardening and independent review remain. |
| UX | 8/10 | Three role workspaces, accessible keyboard paths, mobile views, and selectable operations theme. |
| AI reliability | 7/10 | Bilingual deterministic tests, budget reservations, and outage path. Live evaluation is pending. |
| Testing | 8/10 | MySQL fresh and migration paths plus two browser flows. Full accessibility and load tests are pending. |
| Deployment readiness | 7/10 | Reproducible local schema and worker guidance. Cloud and live dependencies require validation. |
