# TerraSync API

## API boundary

The browser communicates with Flask over HTTP (JSON, plus multipart for photos). Authentication, authorization and workflow validation happen server-side. Routes are defined in `app.py` and `operations_management.py`; inspect those and the frontend calls in `public/` for exact request and response shapes.

## Authentication

- **Citizens:** phone OTP (`send-otp`, `verify-otp`) or email/password (`register`, `login-email`). Sessions are server-side and revocable.
- **Staff:** employee code + password (`/api/staff/login`), which always returns `requires_otp`, then `/api/staff/verify-otp`. In development the OTP is also returned as `dev_otp`; this shortcut must not be treated as production authentication.
- OTP and login endpoints are rate limited in MySQL. API responses are marked `private, no-store`.

## Staff roles

| Role | Scope |
|---|---|
| `super_admin` | City administrator: all cases, routing correction, ward SLA and SLA policies |
| `dept_head` | Department supervisor: cases owned by their department |
| `field_officer` | Field worker: assigned cases only |
| `platform_admin` | Platform health only |

"Case staff" below means `super_admin`, `dept_head` or `field_officer`; "supervisors" means `super_admin` or `dept_head`. Row-level scope is applied on top of the role check.

## Endpoint inventory

### Citizen auth and profile

| Endpoint | Access | Purpose |
|---|---|---|
| `POST /api/citizen/send-otp`, `POST /api/citizen/verify-otp` | Public | Phone OTP sign-in |
| `POST /api/citizen/register`, `POST /api/citizen/login-email` | Public | Email/password registration and sign-in |
| `POST /api/citizen/logout` | Citizen | End the session |
| `GET, PATCH /api/citizen/me` | Citizen | Profile |
| `GET, PATCH /api/citizen/notification-preferences` | Citizen | View or update `status_sms` |
| `GET /api/citizen/notifications` | Citizen | Own recent case events |

### Citizen reports

| Endpoint | Access | Purpose |
|---|---|---|
| `GET /api/wards` | Public | Ward list |
| `POST /api/issues/duplicate-check` | Citizen | Nearby duplicate candidates before submitting |
| `POST /api/issues` | Citizen | Submit a report (text, photo, GPS, incident ward) with AI triage |
| `GET /api/issues` | Citizen | Own reports |
| `GET /api/issues/feed` | Citizen | Community feed (status and category-level data) |
| `PUT /api/issues/follow/<issue_code>`, `GET /api/issues/following` | Citizen | Follow a report and list followed reports |
| `POST /api/issues/<id>/verify`, `POST /api/issues/<id>/reopen` | Reporting citizen | Confirm a resolved repair, or reopen it with a reason |
| `GET /api/issues/<id>/history` | Reporting citizen or scoped staff | Case history |
| `GET /api/issues/<id>/evidence` | Reporting citizen or scoped staff | Evidence list |
| `GET /api/issues/<id>/photo`, `GET /api/issues/<id>/evidence/<evidence_id>` | Reporting citizen or scoped staff | Authorized photo download |

### Staff

| Endpoint | Access | Purpose |
|---|---|---|
| `POST /api/staff/login`, `POST /api/staff/verify-otp` | Public | Password + OTP sign-in |
| `POST /api/staff/logout` | Staff | End the session |
| `GET /api/staff/me` | Any staff role | Current staff profile |
| `GET /api/staff/config` | Case staff | Workspace configuration |
| `GET /api/staff/issues` | Case staff | Scoped queue |
| `GET /api/staff/queue-version` | Case staff | Scope-checked change indicator |
| `GET /api/staff/dashboard-kpis` | Case staff | Scoped KPIs |
| `GET /api/staff/officers` | Case staff | Officers available for assignment |
| `PATCH /api/staff/issues/<id>` | Case staff | Status transitions, assignment, notes and routing correction (requires the current revision) |
| `POST /api/staff/issues/<id>/evidence` | Case staff | Attach repair evidence |
| `POST /api/staff/issues/<id>/escalate` | Supervisors (owning department) | Escalate an active case using its current revision and a reason |
| `GET /api/staff/insights` | Supervisors | Date-filtered aggregate performance and coarse inspection candidates, grouped by day, ward, department, category or worker |
| `GET /api/staff/audit` | Supervisors | Scoped case events, 50 per page. Use `before` from `next_before` |
| `GET /api/staff/sms-log` | Supervisors | SMS notification log |
| `GET /api/staff/ward-boundaries` | Supervisors | Configured ward boundary data |
| `PATCH /api/staff/wards/<ward_id>/sla` | `super_admin` | Ward SLA target |
| `GET, POST /api/staff/sla-policies` | `super_admin` | Read or create policy rules for future SLA snapshots |
| `GET /api/staff/platform-health` | `platform_admin`, `super_admin` | Database and aggregate job/provider health |

### Demo and health

| Endpoint | Access | Purpose |
|---|---|---|
| `GET /api/demo` | Public | Whether this is the demo instance, or the configured `TERRASYNC_DEMO_URL` |
| `GET /demo`, `POST /api/demo/session` | Public, demo instance only | Role picker and demo session (citizen, supervisor or worker) |
| `GET /healthz` | Public | Liveness: `{"status": "ok", "service": "terrasync"}` |
| `GET /readyz` | Public | Readiness: `{"status": "ready"}`, or `503` when MySQL or the current schema is unavailable |

## Workflow

~~~text
Reported → Acknowledged → InProgress → Resolved → Verified
                          InProgress ⇄ Blocked
Resolved → Reopened → Acknowledged / InProgress
~~~

Staff transitions are validated on the server and require the case's current revision; a stale revision returns a conflict. Verified is set by the reporting citizen after a resolved repair is confirmed. Reopened cases need new evidence before they can resolve again. See [CIVIC_OPERATIONS.md](CIVIC_OPERATIONS.md) for the full role matrix.
