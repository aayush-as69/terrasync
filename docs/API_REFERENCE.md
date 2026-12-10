# CivicSync — API Reference

All protected endpoints use server-side session cookies (`HttpOnly`, `SameSite=Lax|Strict`) and enforce CSRF Origin/`X-CSRF-Token` validation on mutating requests.

## Authentication & Demo
- `POST /api/citizen/send-otp`, `POST /api/citizen/verify-otp`
- `POST /api/citizen/register`, `POST /api/citizen/login-email`, `POST /api/citizen/logout`
- `GET/PATCH /api/citizen/me` (profile & notification preferences)
- `POST /api/staff/login`, `POST /api/staff/verify-otp`, `POST /api/staff/logout`, `GET /api/staff/me`
- `GET /api/demo/roles`, `POST /api/demo/switch` (isolated demo mode only)

## Citizen Reporting & Community
- `GET /api/wards`, `GET /api/categories`, `GET /api/departments`
- `POST /api/issues/preview` — Pre-submit AI triage, missing-info prompts, jurisdiction lookup, and nearby duplicate check
- `POST /api/issues` — Create citizen report (up to 5 validated photos) + linked Work Order + AI decision log
- `GET /api/issues` — Logged-in citizen's reports with work order status, SLA window, and before/after evidence
- `GET /api/issues/feed` — Community feed (PII-anonymized)
- `GET /api/issues/<id>`, `GET /api/issues/<id>/history`
- `POST /api/issues/<id>/vote` (`up`, `confirm_exists`, `down`), `POST /api/issues/<id>/follow`
- `POST /api/issues/<id>/evidence`, `GET/POST /api/issues/<id>/comments`
- `POST /api/issues/<id>/verify` — Citizen confirms resolution (`rating`, `feedback`)
- `POST /api/issues/<id>/reopen` — Citizen rejects insufficient repair (`reason`, optional photo)
- `GET/POST/DELETE /api/drafts`

## Municipal Command Center & Work Orders
- `GET /api/staff/dashboard-kpis` — City/Zone/Ward/Department KPIs & active escalations
- `GET /api/staff/work-orders` — Paginated, multi-criteria filtered work orders
- `GET /api/staff/work-orders/<id>` — Full inspector view (evidence, AI decisions, worker recommendations, timeline)
- `PATCH /api/staff/work-orders/<id>` — State transitions, assignments, department transfers, internal notes
- `POST /api/staff/work-orders/<id>/sla` — Audited `pause`, `resume`, or `extend`
- `POST /api/staff/work-orders/<id>/merge` — Merge duplicate citizen report
- `GET /api/staff/officers`, `GET /api/staff/citizens`, `GET/POST /api/staff/broadcasts`
- `GET/POST/DELETE /api/staff/filters`, `GET /api/staff/settings`, `PATCH /api/staff/settings/wards/<id>`
- `GET /api/search?q=...` — Permission-scoped `Ctrl/Cmd+K` search

## Field Workforce
- `GET /api/field/tasks`
- `POST /api/field/tasks/<id>/accept`, `/start`, `/progress`, `/complete`
- `POST /api/field/sync` — Batch offline action synchronization with conflict detection

## Geospatial, Assets, Intelligence & Public Portal
- `GET /api/geo/wards`, `GET /api/geo/issues`, `GET /api/geo/nearby`, `GET /api/geo/analytics`, `PATCH /api/geo/issues/<id>/location`
- `GET/POST /api/assets`, `GET /api/assets/qr/<token>`, `POST /api/assets/<id>/inspect`
- `GET/POST /api/maintenance/schedules`, `POST /api/maintenance/run-due`
- `GET /api/resources`, `POST /api/staff/work-orders/<id>/resources`
- `GET /api/ai/trust-center`, `POST /api/ai/decisions/<uuid>/override`
- `GET /api/analytics/city-pulse`, `GET /api/analytics/predictive-risk`
- `POST /api/copilot/query`, `POST /api/copilot/confirm-action`
- `GET /api/audit/events`, `GET /api/notifications`, `POST /api/notifications/read-all`
- `GET /api/public/landing-stats`, `GET /api/public/transparency`, `GET /healthz`
