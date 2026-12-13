# TerraSync Setup

## Requirements

- Python 3.12+
- MySQL 8.0 (or Docker with Compose)
- Optional Gemini API key
- Optional Twilio account for live SMS

## Local setup

macOS / Linux:

~~~bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp env.example .env
mysql -u root -p < schema.sql
python seed_data.py
flask --app app run --debug
~~~

Windows Command Prompt:

~~~cmd
python -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
copy env.example .env
mysql -u root -p < schema.sql
python seed_data.py
flask --app app run --debug
~~~

Open http://127.0.0.1:5000.

To process SLA escalations and queued SMS locally, run the operations worker in a second terminal:

~~~bash
flask --app app process-operations --watch
~~~

## Environment

Edit `.env` (copied from `env.example`):

- `SECRET_KEY`: any value in development; a long random value outside development.
- `DB_*`: `env.example` expects a `terrasync_app` user on the `terrasync` database. Create it, or use an existing MySQL user.
- `GEMINI_API_KEY`: enables live Gemini analysis. Leave blank to run with the deterministic fallback.
- `SMS_PROVIDER=console`: messages, including OTPs, are printed to the server log.
- `EVIDENCE_DIR` / `S3_*`: private photo storage. By default photos go to `instance/evidence`.
- `WARD_BOUNDARIES_FILE`: optional WGS84 GeoJSON ward boundaries (see [CIVIC_OPERATIONS.md](CIVIC_OPERATIONS.md#location-and-policy)).

The full variable list is in the [README](../README.md#configuration).

## Database updates

Fresh installs use `schema.sql`, which already contains migrations 001–006. Existing installations apply the missing numbered migrations in `migrations/` in order; a database from the pre-release full schema needs `005_civic_operations.sql` and then `006_operations_management.sql`.

## Seed data

~~~bash
python seed_data.py
python seed_data.py --reset
python seed_data.py --reset --staff 15 --citizens 120 --issues 40 --export-xlsx seed_logins.xlsx
~~~

`--export-xlsx` writes the generated logins to a workbook. Seeded credentials are for local demonstration only. The isolated role-switching demo uses `flask --app app seed-demo` instead; see [CIVIC_OPERATIONS.md](CIVIC_OPERATIONS.md#try-demo).

## Docker

~~~bash
cp env.example .env          # set SECRET_KEY, DB_PASSWORD and DB_ROOT_PASSWORD
docker compose up -d --build
docker compose run --rm web python seed_data.py --reset
~~~

Compose runs MySQL (initialized from `schema.sql` on a new volume), the web service on http://localhost:8000 and the operations worker. A successful Docker build does not prove cloud deployment readiness.
