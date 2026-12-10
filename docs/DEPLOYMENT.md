# TerraSync Deployment

## Included deployment assets

The repository includes Docker/Gunicorn configuration and an optional Caddy reverse-proxy configuration.

## Container deployment

~~~bash
docker compose up -d --build
~~~

Use a production .env and a scoped database user. On existing volumes, apply the missing migrations before rebuilding the web service. Compose does not re-run database initialization on an existing volume. See [Civic operations](CIVIC_OPERATIONS.md) for backups, restore, evidence migration, and demo setup.

## Reverse proxy

When Caddy fronts the application, bind the application privately so the plain HTTP port is not exposed directly. Use HTTPS for the public site, especially because browser microphone access normally requires a secure context.

## Production configuration

Set FLASK_ENV=production, a strong SECRET_KEY, COOKIE_SECURE=true, production database credentials and valid Gemini/SMS settings when those integrations are enabled. Disable development OTP shortcuts.

## Operational requirements

Before a public deployment:

- Add login/OTP rate limiting
- Set `S3_BUCKET` to a private bucket for durable remote evidence storage, or use a private durable evidence volume
- Configure database backups
- Monitor AI failure/review rates
- Rotate secrets
- Verify SMS delivery and India sender/template requirements
- Test restore procedures
- Run the application behind HTTPS and probe `/healthz` for liveness and `/readyz` for MySQL readiness

The deployment files do not by themselves prove that TerraSync has been deployed to or validated on a cloud provider.

## Operations worker

Compose starts the `operations` service alongside the web process. For a non-Compose deployment run `flask --app app process-operations --watch` under a supervised worker, or schedule bounded invocations of `flask --app app process-operations --limit 50`. The worker requires migration 006. Monitor the last worker run and the count of long-running sends in Platform health. Shared reverse proxies must preserve trustworthy client IPs for authentication rate limits.
