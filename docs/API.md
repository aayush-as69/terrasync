# TerraSync API

## API boundary

The browser communicates with Flask over HTTP. Authentication, authorization and workflow validation happen server-side.

## Main areas

| Area | Examples |
|---|---|
| Citizen auth | OTP send/verify, email registration/login, session |
| Citizen issues | Create/list/view reports, verify resolved issue |
| Staff auth | Employee login, OTP verification, session |
| Staff issues | Queue, assignment, status transitions, review |
| Analytics | Ward/department KPIs and SLA views |
| SMS | Notification log and provider status |

## Workflow

~~~text
Reported → Acknowledged → InProgress → Resolved → Verified
~~~

Verified is the final state and can be reached after a resolved issue is confirmed.

## Authentication

Protected endpoints require the appropriate server session. Staff endpoints additionally enforce staff roles.

Development-only shortcuts must not be interpreted as production authentication.

## API discovery

For exact request/response shapes, inspect the route definitions in app.py and the frontend API calls. This guide intentionally avoids inventing endpoint contracts that can drift from the implementation.

## Operations management endpoints

| Endpoint | Access | Purpose |
|---|---|---|
| `GET /api/staff/insights` | City admin or department supervisor | Date-filtered aggregate performance and coarse inspection candidates. Supports grouping by day, ward, department, category or worker. |
| `GET /api/staff/audit` | City admin or department supervisor | Scoped case events, 50 per page. Use `before` from `next_before`. |
| `GET, POST /api/staff/sla-policies` | City admin | Read or create policy rules for future SLA snapshots. |
| `POST /api/staff/issues/:id/escalate` | City admin or owning department supervisor | Escalate an active case using its current revision and a reason. |
| `GET /api/staff/platform-health` | City admin or platform operator | Database and aggregate job/provider health. |
| `GET /api/staff/queue-version` | Case staff | Scope-checked change indicator. |
| `GET /api/citizen/notifications` | Citizen | Own recent case events. |
| `GET, PATCH /api/citizen/notification-preferences` | Citizen | View or update `status_sms`. |
