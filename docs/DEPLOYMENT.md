# CivicSync — Deployment Guide

## Prerequisites
- Python 3.12+
- MySQL 8.0+
- Optional: Docker & Docker Compose, Google Gemini API Key, Twilio account, S3-compatible object storage

## Local Installation
```bash
cp env.example .env
# Edit .env with SECRET_KEY, DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME
pip install -r requirements.txt
mysql -u root -p < schema.sql
# Or if upgrading an existing TerraSync database:
# mysql -u root -p terrasync < migrations/005_civicsync_core.sql
python seed_data.py --reset
flask --app app run --debug
```

## Production Startup (Gunicorn / Docker)
1. Set `FLASK_ENV=production`, remove `FLASK_DEBUG=1`, set a strong random `SECRET_KEY`, and set `COOKIE_SECURE=true` behind HTTPS.
2. Set `CIVICSYNC_DEMO_MODE=false` in production so isolated demo role switching is disabled.
3. Configure S3 object storage (`S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_PUBLIC_BASE_URL`) for durable evidence storage.
4. Start via Docker Compose:
   ```bash
   docker compose up -d --build
   ```
5. Verify health via `GET /healthz` (`{"status":"ok","database":"connected"}`).

## Backup & Restoration
- Back up MySQL nightly via `mysqldump --single-transaction --routines civicsync > backup.sql`.
- Back up uploaded evidence directory (`public/uploads/`) or S3 bucket versioning.
- Test restoration into a staging database and verify `flask --app app db-status`.
