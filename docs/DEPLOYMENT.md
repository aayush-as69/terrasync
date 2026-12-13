# TerraSync Deployment

## Included deployment assets

The repository includes a `Dockerfile` (Python 3.12, non-root user, Gunicorn), a `docker-compose.yml` with `db` (MySQL 8.0), `web`, `operations` and an optional `caddy` service, a `Caddyfile` and `gunicorn.conf.py`. There is no `render.yaml` or `vercel.json`.

## Container deployment

~~~bash
docker compose up -d --build
~~~

On a new volume MySQL is initialized from `schema.sql`. The web container serves Gunicorn on port 8000 (`PORT`, `WEB_CONCURRENCY`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT` and `FORWARDED_ALLOW_IPS` tune it), with `uploads` and `evidence` named volumes. Use a production .env and a scoped database user. On existing volumes, apply the missing migrations before rebuilding the web service. Compose does not re-run database initialization on an existing volume. See [Civic operations](CIVIC_OPERATIONS.md) for backups, restore, evidence migration, and demo setup.

## Reverse proxy

When Caddy fronts the application, bind the application privately so the plain HTTP port is not exposed directly. Set `DOMAIN` and `WEB_BIND=127.0.0.1` in `.env`, then run `docker compose --profile https up -d --build`; Caddy obtains certificates automatically. Use HTTPS for the public site, especially because browser microphone access normally requires a secure context.

## Production configuration

Set `FLASK_ENV=production`, remove `FLASK_DEBUG`, and set a strong `SECRET_KEY`, `COOKIE_SECURE=true`, production database credentials and valid Gemini/SMS settings when those integrations are enabled. Outside development `SMS_PROVIDER` has no default, so set `console` or `twilio` explicitly. Development OTP shortcuts are off once dev mode is off.

## Operational requirements

Before a public deployment:

- Add edge or reverse-proxy rate limiting (the app already applies MySQL-backed login and OTP limits)
- Set `S3_BUCKET` (with `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` and, if needed, `S3_REGION` / `S3_ENDPOINT_URL`) to a private bucket for durable remote evidence storage, or use a private durable evidence volume at `EVIDENCE_DIR`
- Configure database backups
- Monitor AI failure/review rates
- Rotate secrets
- Verify SMS delivery and India sender/template requirements
- Test restore procedures
- Run the application behind HTTPS and probe `/healthz` for liveness and `/readyz` for MySQL readiness

The deployment files do not by themselves prove that TerraSync has been deployed to or validated on a cloud provider.

## Operations worker

Compose starts the `operations` service alongside the web process. For a non-Compose deployment run `flask --app app process-operations --watch` under a supervised worker, or schedule bounded invocations of `flask --app app process-operations --limit 50`. The worker requires migration 006. Monitor the last worker run and the count of long-running sends in Platform health. Shared reverse proxies must preserve trustworthy client IPs for authentication rate limits.
