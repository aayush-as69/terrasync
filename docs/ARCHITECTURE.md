# TerraSync architecture

Flask serves the JavaScript workspaces and authenticates citizens and staff. MySQL owns identities, report state, SLA snapshots, queue jobs, and audit events. A report and its status history commit together. Notification jobs are written with the corresponding report change and handled by a separate Flask CLI process. Gemini returns a recommendation. The Flask trust policy checks the recommendation and records how routing was decided.

```mermaid
flowchart TD
    C["Citizen and staff workspaces"] --> A["Flask API and role policy"]
    A --> M["MySQL case state and audit"]
    A --> G["Gemini advisory service"]
    A --> E["Private evidence storage"]
    J["Operations worker"] --> M
    J --> S["SMS provider"]
```

## Implementation

- `app.py` owns routes, authentication, transaction boundaries, and case transitions. A revision protects updates against stale clients.
- `operations_management.py` implements scoped reports, audit pagination, policy selection, and escalation. The most specific matching policy wins, with the latest policy breaking ties. Existing SLA deadlines stay attached to their cases. A scheduled sweep claims overdue cases once.
- `notification_jobs.py` claims MySQL jobs with row locks and skips already-claimed rows. It backs off on a definite rate-limit rejection and preserves an interrupted or uncertain send for reconciliation. An accepted provider reference records acceptance. Delivery requires separate provider confirmation.
- `gemini_service.py` validates against live categories, departments, and duplicate candidates. MySQL reserves per-citizen and global model budget before a provider call. Reports can be submitted through deterministic fallback after either budget is exhausted.
- `locations.py` matches incident coordinates to operator-supplied WGS84 boundaries. Staff maps group nearby display markers and can show density. Inspection reports suppress cells without three distinct reporters.
- `evidence.py` normalizes and serves images from an authorized local or remote private store.
- Platform operators can see readiness and job aggregates. City administrators can see city cases, and department supervisors see only the cases their department owns.

## Failure boundaries

Browser-side field drafts are opt-in and scoped to the browser tab and case. The app sends writes only when a user confirms. Conflicts keep the latest database state and show a refresh message. Queue polling checks a lightweight version while the page is visible. Staff refresh explicitly so an update cannot replace an open form.

The architecture uses MySQL rather than a separate broker. Run the operations process alongside Gunicorn or invoke it periodically on an equivalent scheduler. A schema backup and an evidence backup form a pair for recovery. Production SMS credentials, object storage, boundary data, and deployment configuration require operator setup.
