<div align="center">

# TerraSync

**Gemini-assisted civic intelligence for turning citizen reports into routed, trackable and citizen-verified civic issues.**

[![Civic operations CI](https://github.com/aayush-as69/terrasync/actions/workflows/civic-operations.yml/badge.svg)](https://github.com/aayush-as69/terrasync/actions/workflows/civic-operations.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.0-000000?logo=flask&logoColor=white)
![MySQL](https://img.shields.io/badge/MySQL-8.0-4479A1?logo=mysql&logoColor=white)
![Gemini](https://img.shields.io/badge/Google_Gemini-8E75B2?logo=googlegemini&logoColor=white)
![Leaflet](https://img.shields.io/badge/Leaflet-199900?logo=leaflet&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

Built by **BitBenders** for HackBase HackDays (Edition 2).

<img src="public/product/operations-preview.png" alt="City operations workspace with demo records" width="90%">

</div>

---

## Table of contents

- [Overview](#overview)
- [Features](#features)
- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Usage](#usage)
- [Isolated demo](#isolated-demo)
- [Testing and CI](#testing-and-ci)
- [Deployment](#deployment)
- [Project structure](#project-structure)
- [Documentation](#documentation)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)
- [License and credits](#license-and-credits)

## Overview

TerraSync lets a citizen submit a civic complaint with text or voice, a photo and GPS context. Flask coordinates authentication, workflow, routing, notifications and AI analysis. Gemini produces a structured recommendation, while a server-side trust layer validates that recommendation before any automated routing is allowed.

Civic complaints are difficult to route consistently: descriptions are incomplete, photos add context, the responsible department varies by issue, and automated classification can be wrong. TerraSync treats AI as an **advisory layer**, not the system of record:

**Citizen report → AI analysis → validation → confidence/duplicate gates → human or automatic routing → resolution → citizen verification**

If Gemini is unavailable or uncertain, the complaint is still stored and routed for human review.

## Features

### Civic case workflow
- **Citizen reporting** with text, browser voice input (English `en-IN` and Hindi `hi-IN`), photo upload and GPS. The incident ward is confirmed independently of the citizen's home ward, with optional official boundaries.
- **Case lifecycle:** Reported → Acknowledged → InProgress → Resolved → Verified, with Blocked (returns to InProgress) and Reopened (citizen rejects a repair with a reason). Transitions are validated server-side, use row locks and revisions to reject stale updates, and write history atomically.
- **Private evidence:** photos are decoded, normalized and stripped of metadata, stored outside `public/` (or in a private S3-compatible bucket) and served only to the reporting citizen or scoped staff.
- **Citizen updates:** following reports, a personal event stream and an SMS status preference.

### Operations
- **Role-scoped workspaces:** city administrators see all cases, department supervisors see their department's cases, field officers see assigned work, and platform administrators get a separate health view.
- **Queue and map:** assignment to eligible field officers, notes, evidence, map clusters and a density view, queue change detection, light and dark themes, and role-scoped CSV export.
- **Reports and audit:** date-filtered analytics grouped by day, ward, department, category or worker, prior-period comparison, printable reports, privacy-preserving inspection cells and a paginated audit trail.
- **SLA management:** SLA policies for future deadlines, per-case UTC deadline snapshots, manual escalation and a scheduled sweep that escalates each overdue case once.
- **Durable jobs:** SMS is queued in the case transaction and delivered by a separate operations worker with bounded retries on rate limits.

### AI trust layer
- Gemini returns category, severity, summary, department, civic risk, language and a duplicate signal.
- Output is constrained to a schema and validated against live categories, departments and duplicate candidates; confidence is checked; citizen text is quoted as data.
- Only confident, civic, non-duplicate results can be auto-assigned. Everything else goes to the department queue for a human.
- Primary model → fallback model → deterministic local fallback, with per-citizen and global hourly AI budgets reserved in MySQL before each call.

### Security
- Citizen phone OTP or email/password; staff employee code + password + OTP. Server-side, revocable sessions.
- Atomic OTP consumption, MySQL-backed login and OTP rate limits, request identifiers, no-cache API responses and defensive headers.
- Gemini, database, SMS and storage secrets stay on the server.

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, Flask 3.0.3, Gunicorn |
| Database | MySQL 8.0 via PyMySQL 1.1.1 |
| AI | Google Gemini (`google-genai`) with model fallback and a deterministic fallback |
| Images and geometry | Pillow (evidence normalization), Shapely (ward boundary matching) |
| Storage | Private local directory or S3-compatible bucket (boto3) |
| Frontend | HTML, CSS, vanilla JavaScript, Leaflet (vendored in `public/vendor/leaflet`) |
| SMS | Console provider or Twilio REST API |
| Ops | Docker, Docker Compose, Caddy (HTTPS), GitHub Actions |

## Architecture

```mermaid
flowchart TD
    C["Citizen and staff workspaces<br/>(public/*.html, *.js)"] --> A["Flask API and role policy<br/>app.py, operations_management.py"]
    A --> M[("MySQL<br/>case state, SLA, jobs, audit")]
    A --> G["Gemini advisory service<br/>gemini_service.py"]
    A --> E["Private evidence storage<br/>evidence.py"]
    J["Operations worker<br/>flask process-operations"] --> M
    J --> S["SMS provider<br/>console or Twilio"]
```

The browser never calls Gemini directly. The server owns the Gemini key and decides what model output is allowed to change. A report and its status history commit together, and notification jobs are written in the same transaction and delivered after commit by the worker. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/AI.md](docs/AI.md).

## Getting started

### Prerequisites

- Python **3.12+**
- MySQL **8.0**, or Docker with Compose
- Optional: a Gemini API key and a Twilio account

### Local

```bash
git clone https://github.com/aayush-as69/terrasync.git
cd terrasync
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp env.example .env           # set SECRET_KEY and the DB_* values

mysql -u root -p < schema.sql # creates the `terrasync` database with the full current schema
python seed_data.py           # demo departments, wards, staff, citizens and issues
flask --app app run --debug
```

Open **http://127.0.0.1:5000**. `env.example` expects a `terrasync_app` MySQL user; create it with access to `terrasync`, or point `DB_USER`/`DB_PASSWORD` at an existing user. Run `flask --app app process-operations --watch` in a second terminal to process SLA escalations and queued SMS.

### Docker

```bash
cp env.example .env           # set SECRET_KEY, DB_PASSWORD and DB_ROOT_PASSWORD
docker compose up -d --build
docker compose run --rm web python seed_data.py --reset
```

Compose starts MySQL (loading `schema.sql` into a new volume), the Gunicorn web service and the operations worker. Open **http://localhost:8000**.

### Database migrations

Fresh installs use `schema.sql`, which already contains every migration. Existing databases apply the missing numbered migrations in order:

| Migration | Adds |
|---|---|
| `001_gemini_ai.sql` | Gemini analysis columns |
| `002_verified_status.sql` | `Verified` status in KPI views |
| `003_sms_log.sql` | SMS log |
| `004_ai_review_guard.sql` | AI status and human-review flag |
| `005_civic_operations.sql` | Incident ward provenance, department ownership, SLA deadlines, revisions, triage snapshots, case event fields, evidence and follower tables |
| `006_operations_management.sql` | SLA policies and escalation fields, SMS delivery retry fields, authentication request counters |

A database created from the pre-release full schema already has 001–004, so it needs `005` and `006`. Backup, restore and evidence migration steps are in [docs/CIVIC_OPERATIONS.md](docs/CIVIC_OPERATIONS.md#upgrade-and-restore).

## Configuration

Copy [`env.example`](env.example) to `.env`. Never put Gemini, database, storage or Twilio secrets in frontend JavaScript.

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | – | Session signing key; required outside development |
| `FLASK_ENV`, `FLASK_DEBUG` | – | `development` / `1` enables dev mode (dev OTP shortcut, non-Secure cookies). Use `production` and remove `FLASK_DEBUG` when hosted |
| `COOKIE_SECURE` | on outside dev | `true` behind HTTPS |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` | `localhost`, `3306`, `terrasync_app`, –, `terrasync` | MySQL connection |
| `GEMINI_API_KEY` | – | Server-side Gemini key (`GOOGLE_API_KEY` also works). Blank runs without AI; reports are filed and flagged for review |
| `GEMINI_ENABLED` | `true` | Turn Gemini analysis off |
| `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` | `gemini-3.8-flash`, `gemini-3.5-flash-lite` | Primary and fallback models. Use model IDs your key can access |
| `GEMINI_TIMEOUT_SECONDS`, `GEMINI_THINKING_LEVEL` | `25`, – | Per-call timeout and optional thinking level |
| `AI_AUTO_ASSIGN` | `true` | Allow safe automatic assignment (always off in demo mode) |
| `AI_MAX_PER_CITIZEN_PER_HOUR`, `AI_MAX_PER_HOUR` | `10`, `120` | Per-citizen and global AI budgets |
| `DUPLICATE_RADIUS_METERS` | `300` | Duplicate-candidate radius around the report's GPS point |
| `SMS_PROVIDER` | `console` in dev | `console` logs messages; `twilio` sends real SMS |
| `SMS_NOTIFICATIONS_ENABLED` | `true` | Case status SMS |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM` / `TWILIO_MESSAGING_SERVICE_SID` | – | Twilio credentials and sender |
| `EVIDENCE_DIR` | `instance/evidence` | Private local evidence directory |
| `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | – (`S3_REGION=auto`) | Private S3-compatible evidence storage, used whenever `S3_BUCKET` is set (required on Vercel) |
| `WARD_BOUNDARIES_FILE` | – | Operator-supplied WGS84 GeoJSON of ward boundaries |
| `TERRASYNC_DEMO`, `DEMO_EVIDENCE_DIR` | `false`, `instance/demo-evidence` | Run as the isolated demo instance |
| `TERRASYNC_DEMO_URL` | – | On the main deployment, shows **Try Demo** linking to the separate demo host |
| `PORT`, `WEB_CONCURRENCY`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT`, `FORWARDED_ALLOW_IPS` | `8000`, `2`, `4`, `90`, `*` | Gunicorn settings |
| `DB_ROOT_PASSWORD`, `DOMAIN`, `WEB_BIND` | –, –, `0.0.0.0` | `docker-compose.yml` only: MySQL root password, Caddy HTTPS domain, web port bind address |

## Usage

| Path | Purpose |
|---|---|
| `/` | Landing page |
| `/terrasync-citizen-login.html`, `/terrasync-citizen-app.html` | Citizen sign-in and reporting app |
| `/terrasync-admin-login.html`, `/terrasync-admin-app.html` | Staff sign-in and operations workspace |
| `/demo` | Role picker (demo instance only) |
| `/healthz` | Liveness: `{"status": "ok", "service": "terrasync"}` |
| `/readyz` | Readiness: checks MySQL and the current schema (`503` when unavailable) |

The JSON API lives under `/api/*` (citizen auth and reports, staff auth, queue, KPIs, SLA, evidence, reports, audit, platform health). See [docs/API.md](docs/API.md).

Flask CLI commands:

```bash
flask --app app process-operations --watch      # SLA escalations + queued SMS, every 30 s
flask --app app process-operations --limit 50   # one bounded run (for a scheduler)
flask --app app cleanup-otps                    # delete expired OTP rows
flask --app app seed-demo [--reset]             # demo instance only
```

`python seed_data.py --export-xlsx seed_logins.xlsx` writes the generated demo logins to a workbook. Seeded credentials are for local demonstration only.

## Isolated demo

The shareable demo runs as a separate instance with `TERRASYNC_DEMO=true`, a dedicated `terrasync_demo*` database, separate cookies and local evidence. It sends no external SMS, refuses object storage and supports both a simulated Gemini recommendation and a provider outage.

```bash
mysql -u root -p -e 'CREATE DATABASE terrasync_demo'
sed '1,2d' schema.sql | mysql -u root -p terrasync_demo
export DB_NAME=terrasync_demo TERRASYNC_DEMO=true
python -m flask --app app seed-demo
python -m flask --app app run
```

Open `/demo` and pick Citizen, Supervisor or Field worker. The walkthrough is in [docs/DEMO.md](docs/DEMO.md).

## Testing and CI

```bash
python -m unittest discover -s tests -v
```

Without a database this runs the offline suites (Gemini trust layer, triage fixtures, boundary matching). The MySQL lifecycle suite runs only with `TERRASYNC_TEST_MYSQL=1` against a disposable database initialized from `schema.sql` (or upgraded with 005 and 006):

```bash
TERRASYNC_TEST_MYSQL=1 python -m unittest discover -s tests -v
```

Browser walkthrough (needs Playwright with Chromium and a seeded demo database):

```bash
pip install playwright && python -m playwright install chromium
PYTHONPATH=. python scripts/demo_smoke.py --screenshots /tmp/terrasync-previews
```

[GitHub Actions](.github/workflows/civic-operations.yml) runs on every push and pull request: a compile check, the full suite on a fresh schema, the full suite after upgrading the legacy schema with 005 and 006, and the Chromium demo walkthrough. `scripts/benchmark_operations.py` measures local endpoint latency on a seeded demo database. See [docs/TESTING.md](docs/TESTING.md).

## Deployment

The repository includes a `Dockerfile` (non-root, Gunicorn), `docker-compose.yml` (MySQL, web, operations worker, optional Caddy) and a `Caddyfile`. There is no `render.yaml` or `vercel.json`.

- **Single server:** `docker compose up -d --build`. For public HTTPS (needed for microphone and GPS), set `DOMAIN` and `WEB_BIND=127.0.0.1` in `.env` and run `docker compose --profile https up -d --build`.
- **Other hosts:** run Gunicorn (`gunicorn -c gunicorn.conf.py app:app`) and keep `flask --app app process-operations --watch` running under a supervisor, or schedule bounded runs.
- **Vercel:** see [VERCEL_DEPLOYMENT.md](VERCEL_DEPLOYMENT.md).

Compose does not re-run database initialization on an existing volume, so apply missing migrations first. Production settings, backups and the operational checklist are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Project structure

```
terrasync/
├── app.py                      # Flask app: routes, auth, transactions, case transitions, CLI
├── operations_management.py    # reports, audit, SLA policies, escalation, platform health
├── notification_jobs.py        # MySQL-backed SMS job dispatch
├── gemini_service.py           # Gemini triage, validation and fallback
├── evidence.py                 # private photo normalization and storage
├── locations.py                # ward boundary matching
├── seed_data.py                # demo data
├── schema.sql                  # full fresh-install schema
├── migrations/                 # 001–006
├── public/                     # HTML/CSS/JS workspaces, vendored Leaflet, product screenshots
├── scripts/                    # demo_smoke.py, benchmark_operations.py
├── tests/                      # offline and MySQL test suites
├── docs/                       # technical documentation
├── Dockerfile · docker-compose.yml · Caddyfile · gunicorn.conf.py
└── .github/workflows/civic-operations.yml
```

## Documentation

| Guide | Purpose |
|---|---|
| [Documentation index](docs/README.md) | All technical guides |
| [Setup](docs/SETUP.md) | Environment and database setup |
| [Architecture](docs/ARCHITECTURE.md) | Components, transactions and failure boundaries |
| [Civic operations](docs/CIVIC_OPERATIONS.md) | Role matrix, workflow, location and SLA rules, upgrade/restore, demo |
| [API](docs/API.md) | Endpoint inventory and access rules |
| [AI](docs/AI.md) · [Gemini setup](GEMINI_SETUP.md) | Gemini trust layer, fallback and configuration |
| [Security](docs/SECURITY.md) | Auth, secrets and threat boundaries |
| [Testing](docs/TESTING.md) | Automated suites and manual verification |
| [Deployment](docs/DEPLOYMENT.md) · [Vercel](VERCEL_DEPLOYMENT.md) | Docker, Gunicorn, Caddy and hosted deployment |
| [Operations](docs/OPERATIONS.md) | Database, worker, SMS and incident procedures |
| [Demo](docs/DEMO.md) | Isolated demo walkthrough |
| [Release report](docs/MASTER_RELEASE.md) · [Changelog](CHANGELOG.md) | Release audit, verification record and changes |

## Known limitations

TerraSync is a **working prototype**, not a production municipal platform.

- Cloud deployment is not implied by the included Docker/Caddy configuration.
- Live Gemini, Twilio delivery, S3-compatible storage and hosted map tiles require environment-specific verification. There are no provider delivery callbacks yet.
- Browser speech recognition depends on browser support and HTTPS/localhost. Mixed Hindi/English is not claimed as a separate recognizer.
- Production use of SMS in India requires sender/template registration.
- Real municipal use needs sourced ward boundaries; the console draws report pins but not boundaries.
- `app.py` is still a single large module and could be split into Blueprints.
- Production deployments still need monitoring, backups, external security review and a retention policy.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). In short: add numbered migrations for persistent changes and update `schema.sql`, run the offline and MySQL suites, and exercise the browser demo for workspace changes.

## License and credits

Released under the [MIT License](LICENSE). Leaflet is bundled under its own license in [`public/vendor/leaflet/LICENSE`](public/vendor/leaflet/LICENSE).

**Team:** BitBenders · **Project:** TerraSync · **Hackathon:** HackBase HackDays — Edition 2

The strongest architectural feature is the separation between AI recommendation and application authority: Gemini can suggest a classification, but the server validates it and decides whether it is safe to automate.
