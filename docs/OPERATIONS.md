# TerraSync Operations

## Database

Fresh installations use `schema.sql`, which includes migrations 001–006. Existing databases use the numbered migration files. Keep schema and migration changes synchronized when adding new workflow or AI fields.

## Commands

| Command | Purpose |
|---|---|
| `flask --app app process-operations --watch` | Long-running operations worker: SLA escalation sweep and queued SMS delivery every 30 seconds (the `operations` service in Docker Compose) |
| `flask --app app process-operations --limit 50` | One bounded run (limit 1–500), for a cron-style scheduler |
| `flask --app app cleanup-otps` | Delete expired citizen and staff OTP rows (also done opportunistically on OTP requests) |
| `flask --app app seed-demo [--reset]` | Seed or reset the isolated demo instance only |
| `python seed_data.py [--reset]` | Seed local demo data |

## Health checks

Probe `/healthz` for liveness and `/readyz` for MySQL readiness (it returns `503` when the database or the 006 schema is unavailable). Platform health (`/api/staff/platform-health`) shows job and provider aggregates to platform and city administrators.

## AI operations

Monitor AI success/failure status, review rate, fallback usage, duplicate signals and per-citizen AI usage. A sudden increase in fallback or failed analyses can indicate provider, quota, configuration or prompt/schema problems.

## SMS operations

Development uses the console provider by default. Live Twilio operation requires credentials and the applicable India sender/template registration. SMS is best-effort and should not roll back complaint creation or status transitions.

## Seed data

Seeded data is for demos. Use `--reset` for a clean repeatable demo state. Never use demo passwords or seeded accounts in a production database.

## Incident response

If an API key or credential is exposed, rotate it immediately, remove it from tracked files/logs, review recent access, replace the affected environment configuration and rerun relevant tests.

If Gemini behaves unexpectedly, set `GEMINI_ENABLED=false` or `AI_AUTO_ASSIGN=false` while investigating; complaints can continue through the human-review path.

## SLA and notification jobs

The operations worker evaluates overdue active cases and records each escalation once. SMS is queued in the case transaction and sent after commit. The console sink marks messages simulated. A definite HTTP 429 is retried after bounded backoff; interrupted claims and ambiguous failures require provider-side reconciliation. Inspect the provider reference when present before considering a new send. The application records provider acceptance as sent. Live delivery callbacks are pending.

The global and per-citizen AI limits use fixed UTC hour buckets. Short-lived IP counters are hashed and age out through the worker. Follow the deployment backup and restore instructions in [Civic operations](CIVIC_OPERATIONS.md#upgrade-and-restore).
