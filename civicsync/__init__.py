"""CivicSync — Modular Flask Application Factory."""

import logging
import os
import time
import uuid

from flask import Flask, g, jsonify, redirect, request, send_from_directory

from civicsync.config import GEMINI_ENABLED, SECRET_KEY
from civicsync.db import check_db_health, close_db, get_db, list_migration_files
from civicsync.security import apply_security_headers, verify_csrf_origin
import gemini_service


def create_app(test_config=None):
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    static_dir = os.path.join(base_dir, "public")
    app = Flask(__name__, static_folder=static_dir, static_url_path="")
    app.secret_key = SECRET_KEY

    if test_config:
        app.config.update(test_config)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger("civicsync.http")

    app.teardown_appcontext(close_db)

    @app.before_request
    def _before_request():
        g.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        g._req_started = time.monotonic()
        csrf_err = verify_csrf_origin()
        if csrf_err is not None:
            return csrf_err
        return None

    @app.after_request
    def _after_request(resp):
        resp.headers["X-Request-ID"] = getattr(g, "request_id", "-")
        apply_security_headers(resp)
        if request.path.startswith("/api/") or request.path == "/healthz":
            dur_ms = int((time.monotonic() - getattr(g, "_req_started", time.monotonic())) * 1000)
            logger.info(
                "%s %s %s %dms req=%s",
                request.method,
                request.path,
                resp.status_code,
                dur_ms,
                getattr(g, "request_id", "-"),
            )
        return resp

    # Register modular Blueprints
    from civicsync.routes.auth import auth_bp
    from civicsync.routes.citizen import citizen_bp
    from civicsync.routes.operations import operations_bp
    from civicsync.routes.geospatial import geo_bp
    from civicsync.routes.assets import assets_bp
    from civicsync.routes.intelligence import intelligence_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(citizen_bp)
    app.register_blueprint(operations_bp)
    app.register_blueprint(geo_bp)
    app.register_blueprint(assets_bp)
    app.register_blueprint(intelligence_bp)

    # Observability health check (never exposes secrets or stack traces)
    @app.get("/healthz")
    def healthz():
        db_ok = check_db_health()
        ai_ok = bool(GEMINI_ENABLED and gemini_service.is_configured())
        code = 200 if db_ok else 503
        return (
            jsonify(
                {
                    "status": "ok" if db_ok else "degraded",
                    "service": "civicsync",
                    "database": "connected" if db_ok else "unreachable",
                    "ai_configured": ai_ok,
                }
            ),
            code,
        )

    # Flagship UI page routes
    @app.get("/")
    def landing_page():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/citizen")
    def citizen_portal():
        return send_from_directory(app.static_folder, "citizen-app.html")

    @app.get("/citizen/login")
    def citizen_login_page():
        return send_from_directory(app.static_folder, "citizen-login.html")

    @app.get("/staff/login")
    @app.get("/admin/login")
    def staff_login_page():
        return send_from_directory(app.static_folder, "staff-login.html")

    @app.get("/command")
    @app.get("/admin")
    def command_center_page():
        return send_from_directory(app.static_folder, "command-center.html")

    @app.get("/field")
    def field_worker_page():
        return send_from_directory(app.static_folder, "field-worker.html")

    @app.get("/transparency")
    def transparency_page():
        return send_from_directory(app.static_folder, "transparency.html")

    # Legacy TerraSync URL aliases so existing links redirect cleanly
    @app.get("/terrasync-opening.html")
    def legacy_opening():
        return redirect("/", code=302)

    @app.get("/terrasync-citizen-login.html")
    def legacy_cit_login():
        return redirect("/citizen/login", code=302)

    @app.get("/terrasync-citizen-app.html")
    def legacy_cit_app():
        return redirect("/citizen", code=302)

    @app.get("/terrasync-admin-login.html")
    def legacy_adm_login():
        return redirect("/staff/login", code=302)

    @app.get("/terrasync-admin-app.html")
    def legacy_adm_app():
        return redirect("/command", code=302)

    @app.get("/<path:filename>")
    def static_files(filename):
        return send_from_directory(app.static_folder, filename)

    # CLI commands
    @app.cli.command("cleanup-otps")
    def cleanup_otps_cli():
        db = get_db()
        with db.cursor() as cur:
            cur.execute("DELETE FROM citizen_otp_codes WHERE expires_at < NOW()")
            cur.execute("DELETE FROM staff_otp_codes WHERE expires_at < NOW()")
        print("Expired OTP codes removed.")

    @app.cli.command("run-sla-sweep")
    def sla_sweep_cli():
        from civicsync.db import tx_cursor
        from civicsync.services.sla import run_sla_escalation_sweep

        with tx_cursor() as cur:
            n = run_sla_escalation_sweep(cur)
        print(f"SLA sweep completed; {n} escalation(s) recorded.")

    @app.cli.command("db-status")
    def db_status_cli():
        db = get_db()
        with db.cursor() as cur:
            cur.execute("SELECT version, applied_at FROM schema_migrations ORDER BY applied_at")
            for row in cur.fetchall():
                print(f"{row['version']} ({row['applied_at']})")
        print("Available migration files:", [os.path.basename(p) for p in list_migration_files()])

    return app
