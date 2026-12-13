# TerraSync Security

## Security boundary

The browser is an untrusted client. Flask owns authentication, authorization, workflow transitions, AI orchestration and database writes.

## Authentication

Citizen access supports phone OTP and email/password. Staff access uses employee code, password and OTP. Sessions are server-side and revocable.

## AI security

Gemini is never called directly from browser code. The API key remains server-side.

Model output is treated as untrusted input and validated before it can affect routing. Prompt-injection defenses reduce the chance that citizen text is interpreted as instructions.

## Secrets

Keep SECRET_KEY, GEMINI_API_KEY, database credentials and Twilio credentials only in server environment configuration. Never commit .env or expose secrets in frontend JavaScript.

## Demo mode

Development OTP shortcuts and seeded credentials are demonstration mechanisms, not production authentication. Disable development shortcuts before deployment (`FLASK_ENV=production`, no `FLASK_DEBUG`).

The isolated demo (`TERRASYNC_DEMO=true`) refuses to start unless the database name is `terrasync_demo` (optionally with a suffix) and object storage is not configured. It uses separate cookie names, sends no external SMS and disables AI auto-assignment.

## Database

Use a dedicated application database user with only the permissions required by TerraSync. Do not run the production application with MySQL root credentials.

## Uploads

Citizen and repair photos are decoded and re-encoded with Pillow (rejecting non-images, files over 4 MB and oversized images), stripped of metadata, and stored under random keys in a private directory outside `public/` (`EVIDENCE_DIR`, default `instance/evidence`) or a private S3-compatible bucket (`S3_BUCKET`). They are served only through authorized endpoints to the reporting citizen or scoped staff. The static file route refuses `uploads/` paths; legacy local files remain readable through the authorized endpoint.

## Production controls still required

- HTTPS
- Edge or reverse-proxy rate limiting in addition to the built-in MySQL-backed login and OTP limits
- Secure production cookies (`COOKIE_SECURE=true`)
- Database backups and restore tests
- Centralized monitoring/logging
- Durable private evidence storage (a persistent volume or private bucket)
- Secret rotation
- Dependency and container scanning

This document describes implemented boundaries and recommended deployment controls. It is not a claim of independent penetration testing or production security certification.

## Release hardening

OTP verification locks the selected code until the authentication transaction finishes. Credential and OTP endpoints use MySQL-backed rate limits. Case lists, exports, audit, and analytics use role scope. Evidence uses authenticated retrieval and strips image metadata on ingestion. API responses disable caching and carry a request identifier. Platform health exposes only aggregates.

Operational gaps still include live delivery reconciliation, external penetration testing, a CSP compatible with the older citizen pages, and a jurisdiction-specific retention policy. The demo database and evidence volume should contain synthetic data only.
