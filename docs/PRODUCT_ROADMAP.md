# CivicSync — Product & Engineering Roadmap

## Vision
Transform the TerraSync civic reporting prototype into **CivicSync — Intelligence for Better Cities**, a unified municipal operations platform managing the full lifecycle:

`Report → Validate → Classify → Locate → Prioritize → Route → Assign → Resolve → Verify → Analyze → Prevent`

## Phase Breakdown

### Phase 0 — Discovery & Baseline *(Completed)*
- Full source-code audit (`docs/PRODUCT_AUDIT.md`)
- Baseline unit test run (24/24 passing)
- Architecture, security, and schema gap identification

### Phase 1 — Reliable Operational Foundation
- **Backend Modularization:** Split monolithic `app.py` into `civicsync/` (`config.py`, `db.py`, `auth.py`, `security.py`, `routes/`, `services/`) while preserving `app:app` WSGI entrypoint for Gunicorn/Flask.
- **Database Schema & Migrations:** Idempotent SQL migration runner (`migrations/005_civicsync_core.sql`+) adding foreign keys, `work_orders`, `work_order_history`, `issue_evidence`, `issue_votes`, `issue_followers`, `issue_comments`, `issue_reopenings`, `citizen_drafts`, `notifications`, `broadcasts`, `saved_filters`, `audit_events`, and `ai_decisions`.
- **Security Hardening:** Origin/CSRF protection, HTTP security headers, login & upload rate limiting, magic-byte image validation (JPG/PNG/WEBP), XSS-safe rendering, strict RBAC (`citizen`, `field_worker`, `supervisor`, `dept_head`, `municipal_admin`, `auditor`, `contractor`, `urban_planner`).
- **Location-Based Jurisdiction:** Determine `ward_id` from issue GPS coordinates / ward boundary lookup or citizen confirmation rather than `home_ward_id`.
- **Validated Work Order Lifecycle:** Enforce state machine (`Reported → Under Review → Accepted → Assigned → In Progress → Awaiting Verification → Resolved`, plus `Reopened`, `Escalated`, `Rejected`, `Duplicate`, `Blocked`, `Cancelled`).

### Phase 2 — Flagship Operational Experience
- **Design System:** Shared CSS tokens (`static/css/civicsync.css`), light & dark themes, semantic status colors, WCAG 2.2 AA contrast & focus states, `Ctrl/Cmd+K` Command Palette (`static/js/civicsync-core.js`).
- **Landing Page (`/`):** Editorial hero ("The operating system for better cities."), interactive live operations map preview, 12 structured product sections, zero fabricated metrics/testimonials.
- **Citizen Platform (`/citizen`):** Multi-photo & voice upload, interactive map pin picker, pre-submit Gemini preview with citizen correction & duplicate check, drafts, My Reports with before/after repair comparison & reopen flow, real community voting/confirming/following.
- **Municipal Command Center (`/command`):** Split-panel operations workspace, drill-down (`City → Zone → Ward → Department → Issue → Work Order`), advanced multi-criteria filters & saved views, live metrics from MySQL.
- **Field Workforce Workspace (`/field`):** Mobile-first task view, accept/start/progress/blocker/resource requests, repair evidence upload, intelligent assignment recommendations with explanations.
- **Geospatial Intelligence:** Leaflet + MarkerCluster + Heatmap + GeoJSON ward polygons + 8 selectable intelligence modes + spatial hotspot analytics.

### Phase 3 — AI Intelligence & Trust Center
- **Multimodal Intake & Pre-Submit Triage:** Photo + text analysis, missing info detection, multilingual support, duplicate candidate scoring.
- **Resolution Evidence Analysis:** Before-and-after repair evidence check (advisory only).
- **Explainable AI Trust Center:** Persistent `ai_decisions` audit trail, human override capture with reason, AI telemetry dashboard (success/failure/fallback/override/latency), and offline AI evaluation dataset + runner.

### Phase 4 — Municipal Intelligence
- **Infrastructure Asset Registry:** Persistent asset catalog (`streetlights`, `roads`, `drains`, `bins`, `parks`, `water`, `facilities`), QR asset codes, linked issues & work orders.
- **Preventive Maintenance Planner:** Scheduled inspections, intervals, idempotent preventive work order generation, maintenance calendar.
- **SLA & Escalation Engine:** Configurable policies by dept/category/severity/ward, breach detection, escalation chains, pause/adjustment audit.
- **City Pulse & Predictive Risk:** Composite civic health score with documented formula/limitations, recurring hotspot & reopening risk analysis.

### Phase 5 — Advanced Product Capabilities
- **CivicSync Copilot:** Authorized staff assistant using parameterized backend query tools (no raw SQL), explicit confirmation for mutations, grounded issue/work-order citations.
- **Public Transparency Portal (`/transparency`):** Anonymized public issues, ward/dept metrics, SLA compliance, no PII/internal notes exposed.
- **Resource & Contractor Management:** Teams, equipment, vehicles, materials, contractor scoping, cost tracking.
- **Multilingual (`EN` / `HI`) & Offline Field Sync:** Localized UI strings, IndexedDB offline task cache & queued evidence/progress sync.
- **Unified Notification Center:** Event-driven in-app notifications, preferences persistence, SMS/email hooks.

### Phase 6 — Production Hardening & Release Readiness
- Structured JSON logging, request IDs, DB + AI `/healthz` diagnostics (sanitized).
- Comprehensive test suite (`pytest` unit, MySQL integration, security, Playwright E2E, accessibility, AI eval).
- Real MySQL 8.0 + Playwright live verification & screenshot capture.
- Complete `docs/` suite and updated `README.md`.
