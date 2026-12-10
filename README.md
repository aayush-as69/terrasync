# CivicSync

**Intelligence for Better Cities.**

CivicSync is a production-oriented, AI-assisted municipal operations and urban infrastructure platform built with **Python**, **Flask**, **MySQL**, **Google Gemini**, and **Leaflet**. It connects citizens, municipal administrators, department supervisors, field crews, contractors, and auditors across the complete civic lifecycle:

**Report → Validate → Classify → Locate → Prioritize → Route → Assign → Resolve → Verify → Analyze → Prevent**

---

## Key Capabilities

- **Citizen Experience Platform (`/citizen`)**: Multi-photo & voice (EN/HI) issue reporting, interactive map pin confirmation, pre-submit AI classification & duplicate check, location-derived ward jurisdiction, saved drafts, community corroboration/following, and before-and-after repair verification or reopening.
- **Municipal Command Center (`/command`)**: Split-panel operations workspace, drill-down (`City → Zone → Ward → Department → Issue → Work Order`), saved filter presets, validated 13-state work-order state machine, intelligent worker assignment recommendations, audited SLA pause/extend controls, and `Ctrl/Cmd+K` command palette.
- **Geospatial Intelligence System**: Leaflet map with `MarkerCluster`, `Leaflet.heat` heatmaps, synthetic demonstration ward GeoJSON boundaries (explicitly labeled), infrastructure asset layers, viewport loading, spatial hotspot analytics, and 8 selectable intelligence modes.
- **Field Operations Workspace (`/field`)**: Mobile-first crew task management, navigation links, blocker & resource reporting, repair photo uploads (`Awaiting Verification`), and explicit offline caching with conflict-aware sync (`/api/field/sync`).
- **Explainable AI Trust Center & Copilot**: Server-validated Gemini triage, persistent `ai_decisions` log, human override tracking, deterministic fallback when Gemini is unavailable, and a role-scoped **CivicSync Copilot** backed strictly by parameterized SQL queries.
- **Infrastructure Lifecycle**: Asset Registry (with QR tokens), idempotent Preventive Maintenance Planner, City Pulse health index (with documented formula & limitations), heuristic recurrence risk indicators, and a PII-anonymized **Public Transparency Portal (`/transparency`)**.

---

## Architecture

```text
Browser Workspaces (/ , /citizen , /command , /field , /transparency)
                                │
                                ▼
             Flask Application Factory (civicsync/)
    CSRF & Security Headers · RBAC · Rate Limiting · Request IDs
    auth | citizen | operations | geospatial | assets | intelligence
         │                      │                      │
         ▼                      ▼                      ▼
   Google Gemini            MySQL 8.0            Notifications
  gemini_service.py     Work Orders · SLA       In-App + SMS Log
  (advisory sandbox)    Assets · Audit Log      (Console / Twilio)
```

---

## Application Screenshots

### 1. Public Landing Page & Live Map Preview
![CivicSync Landing Page](docs/screenshots/01-landing.png)

### 2. Municipal Command Center & Operations Workspace
![CivicSync Command Overview](docs/screenshots/04-command-overview.png)
![CivicSync Operations Workspace](docs/screenshots/05-operations-workspace.png)

### 3. Geospatial Intelligence & AI Trust Center
![CivicSync Geospatial Intelligence](docs/screenshots/06-geospatial-intelligence.png)
![CivicSync AI Trust Center](docs/screenshots/07-ai-trust-center.png)

### 4. Citizen Portal, Public Transparency & Mobile Field Workspace
![CivicSync Citizen Portal](docs/screenshots/03-citizen-portal.png)
![CivicSync Public Transparency Portal](docs/screenshots/02-transparency.png)
![CivicSync Field Worker Mobile](docs/screenshots/10-field-worker-mobile.png)

---

## Quick Start

### Local Setup (Python 3.12+ & MySQL 8.0)

```bash
cp env.example .env
pip install -r requirements.txt
mysql -u root -p < schema.sql
# Or upgrade an existing TerraSync database safely:
# mysql -u root -p terrasync < migrations/005_civicsync_core.sql
python seed_data.py --reset
flask --app app run --debug
```

Open **http://127.0.0.1:5000**.

### Docker Setup

```bash
cp env.example .env
docker compose up -d --build
docker compose run --rm web python seed_data.py --reset
```

---

## Demo & Testing

See [Demo Guide](docs/DEMO_GUIDE.md) for isolated demo role accounts (`DEMO-ADMIN`, `DEMO-SUP`, `DEMO-WORK`, `demo.citizen@civicsync.demo`).

Run the automated test suite (AI trust layer, offline AI evaluation dataset, and MySQL integration tests):

```bash
python -m pytest tests -v
```

Run the Playwright browser end-to-end suite (against a running local server):

```bash
python tests/test_e2e_browser.py
```

---

## Documentation Index

- [Product Audit (Phase 0)](docs/PRODUCT_AUDIT.md)
- [Product Roadmap](docs/PRODUCT_ROADMAP.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Database Schema & Migrations](docs/DATABASE.md)
- [API Reference](docs/API_REFERENCE.md)
- [AI Architecture & Trust](docs/AI_ARCHITECTURE.md)
- [Security & Privacy](docs/SECURITY.md)
- [Deployment Guide](docs/DEPLOYMENT.md)
- [Testing & QA](docs/TESTING.md)
- [Demo Guide](docs/DEMO_GUIDE.md)

---

## Known Limitations

- **Ward Boundaries:** Included Noida/Greater Noida ward GeoJSON polygons are synthetic demonstration boundaries (`is_synthetic_boundary=TRUE`) and must be replaced with official municipal GIS shapefiles for production deployment.
- **Live Gemini & Twilio:** Live AI reasoning and SMS delivery require valid `GEMINI_API_KEY` and `TWILIO_*` credentials; without them, CivicSync runs safely via deterministic fallback and console SMS logging.
- **Local Photo Storage:** Default local development stores validated uploads under `public/uploads/issues/`; production deployments should configure S3-compatible object storage (`S3_*` env vars).
- **Database Audit Enforcement:** Application routes expose zero update/delete operations on `audit_events`; production DB administrators should additionally revoke `UPDATE` and `DELETE` privileges on `audit_events` for the application database user.
