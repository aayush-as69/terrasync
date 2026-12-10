"""
TerraSync — Flask backend
Wires the four HTML prototypes (citizen login/app, admin login/app) to a
real MySQL database for authentication and session handling.

Auth flows implemented:
  Citizen  -> phone number + OTP (matches the default "Phone · OTP" tab
              in terrasync-citizen-login.html)
  Staff    -> employee code + password, then OTP sent to registered number
              (matches terrasync-admin-login.html)

Run:
  cp .env.example .env      # fill in real values
  pip install -r requirements.txt
  mysql -u root -p < schema.sql
  flask --app app run --debug
"""

import os
import posixpath
import math
import re
import uuid
import json
import logging
import secrets
import string
import hmac
import hashlib
import base64
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timedelta, timezone
from functools import wraps

import click
import bcrypt
import pymysql
import pymysql.cursors
from dotenv import load_dotenv
from flask import Flask, request, jsonify, g, send_from_directory, abort

import evidence
import locations
import notification_jobs
import operations_management

load_dotenv()

import gemini_service  # noqa: E402  (after load_dotenv so GEMINI_* env vars are visible)

# In dev, print the OTP to the console instead of sending a real SMS.
# Swap send_sms() for a real provider (Twilio, MSG91, etc.) before going live.
# This also drives the SECRET_KEY / COOKIE_SECURE defaults below, so it's
# resolved before anything else touches the environment.
DEV_MODE = os.environ.get("FLASK_DEBUG", "0") == "1" or os.environ.get("FLASK_ENV") == "development"

_DEFAULT_DEV_SECRET = "dev-secret-change-me"
SECRET_KEY = os.environ.get("SECRET_KEY")

if not SECRET_KEY:
    if DEV_MODE:
        SECRET_KEY = _DEFAULT_DEV_SECRET
    else:
        # Refuse to boot with an unset/guessable secret outside of dev —
        # a fallback here would silently make every session forgeable.
        raise RuntimeError(
            "SECRET_KEY is not set. Set a long random SECRET_KEY in your "
            "environment before running outside of development "
            "(FLASK_DEBUG=1 / FLASK_ENV=development)."
        )
elif SECRET_KEY in (_DEFAULT_DEV_SECRET, "change-me-to-a-long-random-string") and not DEV_MODE:
    raise RuntimeError(
        "SECRET_KEY is still set to the placeholder dev value. Set a real, "
        "random SECRET_KEY before running outside of development."
    )

app = Flask(__name__, static_folder=None)
app.static_folder = "public"
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.secret_key = SECRET_KEY

DB_CONFIG = dict(
    host=os.environ.get("DB_HOST", "localhost"),
    port=int(os.environ.get("DB_PORT", 3306)),
    user=os.environ.get("DB_USER", "terrasync_app"),
    password=os.environ.get("DB_PASSWORD", ""),
    database=os.environ.get("DB_NAME", "terrasync"),
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=True,
)

DEMO_MODE = os.getenv("TERRASYNC_DEMO", "false").lower() == "true"
if DEMO_MODE and (not re.fullmatch(r"terrasync_demo(?:_[a-z0-9]+)?", DB_CONFIG["database"]) or os.getenv("S3_BUCKET")):
    raise RuntimeError("Demo requires a dedicated terrasync_demo database and private local evidence storage.")

CITIZEN_COOKIE = "terrasync_demo_citizen" if DEMO_MODE else "terrasync_session"
STAFF_COOKIE = "terrasync_demo_staff" if DEMO_MODE else "terrasync_admin_session"
CITIZEN_SESSION_DAYS = 30
STAFF_SESSION_HOURS = 12
OTP_TTL_MINUTES = 5
OTP_RESEND_COOLDOWN_SECONDS = 30    # min gap between two sends to the same phone/staff
OTP_MAX_ATTEMPTS = 5                # wrong codes allowed against one outstanding OTP
OTP_MAX_SENDS_PER_WINDOW = 5        # sends per phone/staff within OTP_RATE_WINDOW_MINUTES
OTP_MAX_SENDS_PER_IP_WINDOW = 10    # sends per IP within OTP_RATE_WINDOW_MINUTES
OTP_RATE_WINDOW_MINUTES = 15

# Secure cookies require HTTPS. Default to "secure" everywhere except when
# we can tell we're in local dev (FLASK_DEBUG=1 / FLASK_ENV=development),
# which is normally plain http://127.0.0.1. COOKIE_SECURE in the
# environment always wins if it's explicitly set, so a real deployment
# that forgets to flip DEV_MODE off can still force this via .env.
_cookie_secure_env = os.environ.get("COOKIE_SECURE")
if _cookie_secure_env is not None:
    COOKIE_SECURE = _cookie_secure_env.lower() == "true"
else:
    COOKIE_SECURE = not DEV_MODE

# Gemini AI configuration. The API key, model names and timeout are read by
# gemini_service.py from GEMINI_API_KEY / GEMINI_MODEL / GEMINI_FALLBACK_MODEL /
# GEMINI_TIMEOUT_SECONDS. The key is server-side only and never reaches the browser.
GEMINI_ENABLED = os.environ.get("GEMINI_ENABLED", "true").lower() == "true"
# Auto-assign only confident, non-duplicate AI tickets; everything else goes to a human.
AI_AUTO_ASSIGN = not DEMO_MODE and os.environ.get("AI_AUTO_ASSIGN", "true").lower() == "true"
# Cost guard: max Gemini-analysed reports per citizen per hour (extra reports are still filed).
AI_MAX_PER_CITIZEN_PER_HOUR = int(os.environ.get("AI_MAX_PER_CITIZEN_PER_HOUR", 10))
AI_MAX_PER_HOUR = int(os.environ.get("AI_MAX_PER_HOUR", 120))
# Duplicate check: only open issues within this radius count as candidates.
DUPLICATE_RADIUS_METERS = int(os.environ.get("DUPLICATE_RADIUS_METERS", 300))

# SMS. SMS_PROVIDER = "console" (prints to the server log; default in dev) or
# "twilio" (REST API over HTTPS, no SDK needed). Used for OTPs and for
# complaint-tracking notifications.
SMS_PROVIDER = "console" if DEMO_MODE else os.environ.get("SMS_PROVIDER", "console" if DEV_MODE else "").strip().lower()
SMS_NOTIFICATIONS_ENABLED = not DEMO_MODE and os.environ.get("SMS_NOTIFICATIONS_ENABLED", "true").lower() == "true"
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM = os.environ.get("TWILIO_FROM", "").strip()  # sender number, or leave blank and use the service SID
TWILIO_MESSAGING_SERVICE_SID = os.environ.get("TWILIO_MESSAGING_SERVICE_SID", "").strip()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("terrasync")


# ---------------------------------------------------------------------------
# DB connection (one per request, closed automatically)
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = pymysql.connect(**DB_CONFIG)
        # TerraSync stores authentication/session timestamps as UTC.
        # Force this MySQL connection to UTC so NOW(), CURRENT_TIMESTAMP,
        # cleanup queries, OTP expiry checks, and session expiry checks all
        # use the same clock regardless of the server's local timezone.
        with g.db.cursor() as cur:
            cur.execute("SET time_zone = '+00:00'")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def gen_otp(length=6):
    return "".join(secrets.choice(string.digits) for _ in range(length))


def hash_otp(otp):
    """HMAC-SHA256 of the code, keyed with SECRET_KEY.

    We never store the raw code — only this hash — so a DB dump doesn't
    hand over usable OTPs. Comparison is done with hmac.compare_digest to
    avoid timing side-channels.
    """
    return hmac.new(SECRET_KEY.encode(), otp.encode(), hashlib.sha256).hexdigest()


def cleanup_expired_otps(cur):
    """Best-effort delete of rows that can no longer be used.

    Called opportunistically on every send-otp request so the tables don't
    grow unbounded even without a cron job wired up. Cheap (indexed on
    otp_id/phone or staff_id) and safe to run concurrently.
    """
    cur.execute("DELETE FROM citizen_otp_codes WHERE expires_at < NOW()")
    cur.execute("DELETE FROM staff_otp_codes WHERE expires_at < NOW()")


def _send_twilio(phone, message):
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN or not (TWILIO_FROM or TWILIO_MESSAGING_SERVICE_SID):
        raise RuntimeError("Twilio is not configured (TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_FROM)")
    fields = {"To": phone, "Body": message}
    if TWILIO_MESSAGING_SERVICE_SID:
        fields["MessagingServiceSid"] = TWILIO_MESSAGING_SERVICE_SID
    else:
        fields["From"] = TWILIO_FROM
    req = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json",
        data=urllib.parse.urlencode(fields).encode(),
        method="POST",
    )
    token = base64.b64encode(f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(req, timeout=10) as response:
        response_data = json.load(response)
        return response_data.get("sid")


def send_sms(phone, message):
    """Return provider acceptance evidence when available."""
    if SMS_PROVIDER == "console":
        if DEV_MODE and "code is " in message:
            print(f"[DEV SMS]: {message}")
        return None
    if SMS_PROVIDER == "twilio":
        return _send_twilio(phone, message)
    raise NotImplementedError("Configure an SMS provider.")


SEVERITY_LABEL = {"high": "High", "med": "Medium", "low": "Low"}
STATUS_LABEL = {"Acknowledged": "Acknowledged", "InProgress": "In Progress",
                "Resolved": "Resolved", "Verified": "Verified"}


def build_sms_text(event, code, category, severity, detail):
    ref = f"#{code}"
    if event == "received":
        msg = f"TerraSync: Your complaint {ref} has been received."
        if category:
            msg += f" Category: {category}."
        msg += f" Priority: {SEVERITY_LABEL.get(severity, 'Medium')}."
        if detail:
            msg += f" Assigned to {detail}."
        return msg
    if event == "assigned":
        return f"TerraSync: Complaint {ref} has been assigned to {detail or 'the relevant department'}."
    if detail == "Delayed":
        return f"TerraSync: Work on complaint {ref} is delayed and has been escalated."
    label = STATUS_LABEL.get(detail, detail)
    if detail == "Resolved":
        return f"TerraSync: Complaint {ref} has been marked Resolved. Please confirm in the TerraSync app if it is fixed."
    if detail == "Acknowledged":
        return f"TerraSync: Complaint {ref} has been Acknowledged by the city team."
    return f"TerraSync: Complaint {ref} is now {label}."


def queue_sms(cur, issue_id, event, detail=None):
    if not SMS_NOTIFICATIONS_ENABLED:
        return
    cur.execute(
        """SELECT i.issue_code,i.severity,c.citizen_id,c.phone,cat.category_name,
                  COALESCE(p.notify_status_changes,TRUE) AS wants_sms
           FROM issues i JOIN citizens c ON c.citizen_id=i.citizen_id
           LEFT JOIN issue_categories cat ON cat.category_id=i.category_id
           LEFT JOIN citizen_notification_prefs p ON p.citizen_id=c.citizen_id
           WHERE i.issue_id=%s""", (issue_id,),
    )
    row = cur.fetchone()
    if not row:
        return
    message = build_sms_text(event, row["issue_code"], row["category_name"], row["severity"], detail)
    queued = bool(row["phone"] and row["wants_sms"])
    cur.execute(
        """INSERT INTO sms_log (issue_id,citizen_id,event,phone,message,status,next_attempt_at)
           VALUES (%s,%s,%s,%s,%s,%s,IF(%s,NOW(),NULL))""",
        (issue_id, row["citizen_id"], detail if event == "status" else event,
         row["phone"], message, "queued" if queued else "skipped", queued),
    )


INDIAN_MOBILE_RE = re.compile(r"^[6-9]\d{9}$")


def normalize_phone(raw):
    """Normalize to +91XXXXXXXXXX for a valid 10-digit Indian mobile number.

    Returns None for anything that isn't a valid Indian mobile number
    (wrong length, wrong leading digit, junk input) instead of silently
    producing a malformed value like "+12345".
    """
    digits = re.sub(r"\D", "", raw or "")

    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]

    if not INDIAN_MOBILE_RE.match(digits):
        return None

    return "+91" + digits


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def set_session_cookie(resp, name, session_id, expires, samesite):
    resp.set_cookie(
        name,
        session_id,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=samesite,
        expires=expires,
    )


# ---------------------------------------------------------------------------
# Gemini civic intelligence
# ---------------------------------------------------------------------------
def gemini_ready():
    return bool(GEMINI_ENABLED and gemini_service.is_configured())


DEPT_BY_CATEGORY = {
    "road": "Roads", "drain": "Roads", "waste": "Sanitation", "dump": "Sanitation",
    "water": "Water", "light": "Electrical", "green": "Parks", "air": "Health & Enforcement",
}


def local_triage_fallback(title, description, selected_category, selected_severity, categories, departments):
    """Safe fallback so civic reporting never depends on an external API."""
    cat_ids = {cid for cid, _ in categories}
    dept_by_cat = DEPT_BY_CATEGORY
    category_id = selected_category if selected_category in cat_ids else "road"
    severity = selected_severity if selected_severity in {"high", "med", "low"} else "med"
    department = dept_by_cat.get(category_id, departments[0] if departments else "Roads")
    return {
        "category_id": category_id,
        "severity": severity,
        "summary": (description or title).strip()[:240],
        "suggested_title": title[:90],
        "department": department,
        "risk": "none",
        "detected_language": "English / unknown",
        "duplicate_signal": "none",
        "similar_issue_code": "",
        "duplicate_reason": "",
        "confidence": 0.0,
    }


def get_ai_context(cur, ward_id, category=None):
    cur.execute("SELECT category_id, category_name FROM issue_categories ORDER BY category_id")
    categories = [(r["category_id"], r["category_name"]) for r in cur.fetchall()]
    cur.execute("SELECT dept_name FROM departments ORDER BY dept_name")
    departments = [r["dept_name"] for r in cur.fetchall()]
    cur.execute(
        """SELECT issue_code, category_id, severity, title, description, location_text,
                  latitude, longitude
           FROM issues
           WHERE ward_id = %s AND status NOT IN ('Resolved', 'Verified')
             AND created_at >= NOW() - INTERVAL 30 DAY AND (%s IS NULL OR category_id = %s)
           ORDER BY created_at DESC LIMIT 100""",
        (ward_id, category, category),
    )
    similar_issues = cur.fetchall()
    return categories, departments, similar_issues


def haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def parse_coord(value, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def duplicate_candidates(similar_issues, lat, lng):
    """Open ward issues that could be the same physical problem.

    With a GPS fix: only issues within DUPLICATE_RADIUS_METERS, nearest first.
    Without one: the 5 most recent ward issues (no distance), since location
    can't rule anything out. Max 5 either way."""
    out = []
    for r in similar_issues:
        cand = {
            "code": r["issue_code"], "title": r["title"],
            "description": (r["description"] or "")[:200], "category": r["category_id"],
            "distance_m": None,
        }
        if lat is not None and lng is not None:
            rlat = parse_coord(r.get("latitude"), -90, 90)
            rlng = parse_coord(r.get("longitude"), -180, 180)
            if rlat is None or rlng is None:
                continue
            d = haversine_m(lat, lng, rlat, rlng)
            if d > DUPLICATE_RADIUS_METERS:
                continue
            cand["distance_m"] = int(d)
        out.append(cand)
    if lat is not None and lng is not None:
        out.sort(key=lambda c: c["distance_m"])
    return out[:5]


def reserve_ai_analysis(citizen_id):
    """Reserve both quotas atomically before starting any provider call."""
    limits = {"gemini:system": AI_MAX_PER_HOUR, f"gemini:citizen:{citizen_id}": AI_MAX_PER_CITIZEN_PER_HOUR}
    bucket = (int(time.time()) // 3600) * 4
    with transaction() as cur:
        hashes = []
        for name, limit in limits.items():
            fingerprint = hmac.new(SECRET_KEY.encode(), name.encode(), hashlib.sha256).digest()
            cur.execute("""INSERT INTO auth_request_counts (bucket,key_hash,attempts) VALUES (%s,%s,0)
                           ON DUPLICATE KEY UPDATE key_hash=key_hash""", (bucket, fingerprint))
            cur.execute("SELECT attempts FROM auth_request_counts WHERE bucket=%s AND key_hash=%s FOR UPDATE",
                        (bucket, fingerprint))
            if cur.fetchone()["attempts"] >= limit:
                return False
            hashes.append(fingerprint)
        cur.executemany("UPDATE auth_request_counts SET attempts=attempts+1 WHERE bucket=%s AND key_hash=%s",
                        [(bucket, fingerprint) for fingerprint in hashes])
    return True


def auto_route_to_department(cur, department, ward_id):
    """Assign to an available/on-site officer in the recommended department.

    If no officer is available, the issue remains unassigned but keeps the AI
    department recommendation for the admin work queue.
    """
    if not department:
        return None
    cur.execute(
        """SELECT s.staff_id
           FROM staff s
           JOIN departments d ON d.dept_id = s.dept_id
           WHERE d.dept_name = %s
             AND s.ward_id = %s
             AND s.is_active = TRUE AND s.role = 'field_officer' AND s.duty_status IN ('available', 'onsite')
           ORDER BY (SELECT COUNT(*) FROM issues x WHERE x.assigned_staff_id=s.staff_id
                       AND x.status NOT IN ('Resolved','Verified')),
                    CASE s.duty_status WHEN 'available' THEN 0 ELSE 1 END,s.staff_id
           LIMIT 1""",
        (department, ward_id),
    )
    row = cur.fetchone()
    return row["staff_id"] if row else None


# ---------------------------------------------------------------------------
# Auth guards
# ---------------------------------------------------------------------------
def require_citizen(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        session_id = request.cookies.get(CITIZEN_COOKIE)
        if not session_id:
            return jsonify({"error": "Not logged in"}), 401

        db = get_db()
        with db.cursor() as cur:
            cur.execute(
                """SELECT c.citizen_id, c.display_name, c.phone, c.home_ward_id, c.points
                   FROM sessions s JOIN citizens c ON c.citizen_id = s.citizen_id
                   WHERE s.session_id = %s AND s.actor_type = 'citizen' AND s.expires_at > NOW()""",
                (session_id,),
            )
            citizen = cur.fetchone()

        if not citizen:
            return jsonify({"error": "Session expired"}), 401

        g.citizen = citizen
        return f(*args, **kwargs)

    return wrapper


def require_staff(roles=None):
    """roles: optional list, e.g. ['super_admin', 'dept_head']"""

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            session_id = request.cookies.get(STAFF_COOKIE)
            if not session_id:
                return jsonify({"error": "Not logged in"}), 401

            db = get_db()
            with db.cursor() as cur:
                cur.execute(
                    """SELECT s.staff_id, s.full_name, s.role, s.dept_id, s.ward_id, s.employee_code
                       FROM sessions ses JOIN staff s ON s.staff_id = ses.staff_id
                       WHERE ses.session_id = %s AND ses.actor_type = 'staff' AND ses.expires_at > NOW() AND s.is_active = TRUE""",
                    (session_id,),
                )
                staff = cur.fetchone()

            if not staff:
                return jsonify({"error": "Session expired"}), 401
            if staff["role"] not in (roles or ("super_admin", "dept_head", "field_officer")):
                return jsonify({"error": "Forbidden"}), 403

            g.staff = staff
            return f(*args, **kwargs)

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Citizen auth — phone + OTP (default flow on terrasync-citizen-login.html)
#
# Real per-request OTPs, generated and stored in citizen_otp_codes and
# validated on verify — mirrors the staff OTP flow below (same TTL,
# same "consume on use" pattern) instead of a hardcoded shortcut.
# ---------------------------------------------------------------------------
@app.post("/api/citizen/send-otp")
def citizen_send_otp():
    data = request.get_json(force=True)
    phone = normalize_phone(data.get("phone", ""))

    if not phone:
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number"}), 400

    ip = request.remote_addr
    now = utcnow()
    window_start = now - timedelta(minutes=OTP_RATE_WINDOW_MINUTES)

    db = get_db()
    with db.cursor() as cur:
        cleanup_expired_otps(cur)

        cur.execute(
            "SELECT created_at FROM citizen_otp_codes WHERE phone = %s ORDER BY otp_id DESC LIMIT 1",
            (phone,),
        )
        last = cur.fetchone()
        if last and (now - last["created_at"]).total_seconds() < OTP_RESEND_COOLDOWN_SECONDS:
            wait = OTP_RESEND_COOLDOWN_SECONDS - int((now - last["created_at"]).total_seconds())
            return jsonify({"error": f"Please wait {wait}s before requesting another code"}), 429

        cur.execute(
            "SELECT COUNT(*) AS n FROM citizen_otp_codes WHERE phone = %s AND created_at > %s",
            (phone, window_start),
        )
        if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_WINDOW:
            return jsonify({"error": "Too many codes requested for this number. Try again later."}), 429

        if ip:
            cur.execute(
                "SELECT COUNT(*) AS n FROM citizen_otp_codes WHERE ip_address = %s AND created_at > %s",
                (ip, window_start),
            )
            if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_IP_WINDOW:
                return jsonify({"error": "Too many codes requested. Try again later."}), 429

        otp = gen_otp()
        expires = now + timedelta(minutes=OTP_TTL_MINUTES)
        cur.execute(
            "INSERT INTO citizen_otp_codes (phone, otp_hash, ip_address, expires_at) VALUES (%s, %s, %s, %s)",
            (phone, hash_otp(otp), ip, expires),
        )

    send_sms(phone, f"Your TerraSync verification code is {otp}. It expires in {OTP_TTL_MINUTES} minutes.")

    masked = phone[:6] + "••••" + phone[-2:]
    resp = {"phone_masked": masked}
    if DEV_MODE:
        resp["dev_otp"] = otp  # only present in dev, same as the staff flow
    return jsonify(resp), 200


@app.post("/api/citizen/verify-otp")
def citizen_verify_otp():
    data = request.get_json(force=True)
    phone = normalize_phone(data.get("phone", ""))
    otp = data.get("otp", "")
    display_name = data.get("display_name")  # optional, used on first signup

    if not phone:
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number"}), 400

    with transaction() as cur:
        cur.execute(
            """SELECT otp_id, otp_hash, attempts FROM citizen_otp_codes
               WHERE phone = %s AND consumed_at IS NULL AND expires_at > NOW()
               ORDER BY otp_id DESC LIMIT 1 FOR UPDATE""",
            (phone,),
        )
        row = cur.fetchone()

        if not row:
            return jsonify({"error": "Invalid or expired code"}), 400

        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            # Lock this code out rather than let it be brute-forced forever;
            # the user has to request a fresh one.
            cur.execute("UPDATE citizen_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Too many incorrect attempts. Request a new code."}), 429

        if not hmac.compare_digest(hash_otp(otp), row["otp_hash"]):
            cur.execute("UPDATE citizen_otp_codes SET attempts = attempts + 1 WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Invalid or expired code"}), 400

        cur.execute("UPDATE citizen_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
        # find or create the citizen — OTP login doubles as signup on first use
        cur.execute("SELECT citizen_id FROM citizens WHERE phone = %s", (phone,))
        citizen = cur.fetchone()
        if not citizen:
            cur.execute(
                "INSERT INTO citizens (display_name, phone, is_verified) VALUES (%s, %s, TRUE)",
                (display_name or "Citizen", phone),
            )
            citizen_id = cur.lastrowid
            cur.execute(
                "INSERT INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (citizen_id,)
            )
        else:
            citizen_id = citizen["citizen_id"]
            cur.execute("UPDATE citizens SET is_verified = TRUE WHERE citizen_id = %s", (citizen_id,))

        session_id = str(uuid.uuid4())
        expires = utcnow() + timedelta(days=CITIZEN_SESSION_DAYS)
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, citizen_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'citizen', %s, %s, %s, %s)""",
            (session_id, citizen_id, request.remote_addr, request.headers.get("User-Agent", ""), expires),
        )

    resp = jsonify({"success": True, "citizen_id": citizen_id})
    set_session_cookie(resp, CITIZEN_COOKIE, session_id, expires, "Lax")
    return resp


@app.post("/api/citizen/register")
def citizen_register():
    data = request.get_json(force=True)
    name = data.get("name", "").strip()
    email = data.get("email", "").strip()
    raw_phone = data.get("phone", "").strip()
    # Run through the same normalize_phone() used by OTP login so a citizen
    # who registers with email+password and later logs in with phone OTP
    # (or vice versa) resolves to one consistent +91XXXXXXXXXX row instead
    # of silently creating a second citizen record.
    phone = normalize_phone(raw_phone) if raw_phone else None
    password = data.get("password", "")

    if not name or not email or not password:
        return jsonify({"error": "Name, email, and password are required"}), 400

    if raw_phone and not phone:
        # Phone is optional, but if one was supplied it must be a real
        # 10-digit Indian mobile number — don't silently drop it and let
        # this citizen end up with no phone on file.
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number, or leave phone blank"}), 400

    hashed_pw = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO citizens (display_name, email, phone, password_hash, is_verified) VALUES (%s, %s, %s, %s, TRUE)",
                (name, email, phone, hashed_pw)
            )
            citizen_id = cur.lastrowid

            # Setup notification preferences
            cur.execute("INSERT INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (citizen_id,))

        return jsonify({"ok": True, "message": "Account created successfully"}), 201
    except pymysql.err.IntegrityError:
        return jsonify({"error": "An account with this email or phone already exists"}), 409


@app.post("/api/citizen/login-email")
def citizen_login_email():
    data = request.get_json(force=True)
    email = data.get("email", "").strip()
    password = data.get("password", "")

    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT citizen_id, password_hash FROM citizens WHERE email = %s", (email,))
        citizen = cur.fetchone()

    # Verify user exists and password matches
    if not citizen or not citizen.get("password_hash") or not bcrypt.checkpw(password.encode('utf-8'), citizen["password_hash"].encode('utf-8')):
        return jsonify({"error": "Invalid email or password"}), 401

    # Create session
    session_id = str(uuid.uuid4())
    expires = utcnow() + timedelta(days=CITIZEN_SESSION_DAYS)
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, citizen_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'citizen', %s, %s, %s, %s)""",
            (session_id, citizen["citizen_id"], request.remote_addr, request.headers.get("User-Agent", ""), expires),
        )

    resp = jsonify({"ok": True, "citizen_id": citizen["citizen_id"]})
    set_session_cookie(resp, CITIZEN_COOKIE, session_id, expires, "Lax")
    return resp


@app.post("/api/citizen/logout")
def citizen_logout():
    session_id = request.cookies.get(CITIZEN_COOKIE)
    if session_id:
        db = get_db()
        with db.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
    resp = jsonify({"ok": True})
    resp.delete_cookie(CITIZEN_COOKIE)
    return resp


@app.get("/api/citizen/me")
@require_citizen
def citizen_me():
    return jsonify(g.citizen)


@app.patch("/api/citizen/me")
@require_citizen
def citizen_update_me():
    data = request.get_json(force=True)
    db = get_db()

    fields = []
    values = []

    if "display_name" in data:
        display_name = (data.get("display_name") or "").strip()
        if not display_name:
            return jsonify({"error": "Display name cannot be empty"}), 400
        fields.append("display_name = %s")
        values.append(display_name)

    if "home_ward_id" in data:
        home_ward_id = data.get("home_ward_id")
        if home_ward_id is not None:
            with db.cursor() as cur:
                cur.execute("SELECT ward_id FROM wards WHERE ward_id = %s", (home_ward_id,))
                if not cur.fetchone():
                    return jsonify({"error": "Invalid ward"}), 400
        fields.append("home_ward_id = %s")
        values.append(home_ward_id)

    if not fields:
        return jsonify({"error": "Nothing to update"}), 400

    values.append(g.citizen["citizen_id"])
    with db.cursor() as cur:
        cur.execute(f"UPDATE citizens SET {', '.join(fields)} WHERE citizen_id = %s", values)
        cur.execute(
            "SELECT citizen_id, display_name, phone, home_ward_id, points FROM citizens WHERE citizen_id = %s",
            (g.citizen["citizen_id"],),
        )
        updated = cur.fetchone()

    return jsonify(updated)


@app.get("/api/wards")
def list_wards():
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT ward_id, ward_name FROM wards ORDER BY ward_name")
        wards = cur.fetchall()
    return jsonify(wards)


# ---------------------------------------------------------------------------
# Staff auth — employee code + password, then OTP (terrasync-admin-login.html)
# ---------------------------------------------------------------------------
@app.post("/api/staff/login")
def staff_login():
    data = request.get_json(force=True)
    employee_code = data.get("employee_code", "").strip()
    password = data.get("password", "")

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT staff_id, password_hash, full_name, role, phone
               FROM staff WHERE employee_code = %s AND is_active = TRUE""",
            (employee_code,),
        )
        staff = cur.fetchone()

    if not staff or not staff["password_hash"] or not bcrypt.checkpw(
        password.encode(), staff["password_hash"].encode()
    ):
        return jsonify({"error": "Invalid employee ID or password"}), 401

    ip = request.remote_addr
    now = utcnow()
    window_start = now - timedelta(minutes=OTP_RATE_WINDOW_MINUTES)
    staff_id = staff["staff_id"]

    with db.cursor() as cur:
        cleanup_expired_otps(cur)

        cur.execute(
            "SELECT created_at FROM staff_otp_codes WHERE staff_id = %s ORDER BY otp_id DESC LIMIT 1",
            (staff_id,),
        )
        last = cur.fetchone()
        if last and (now - last["created_at"]).total_seconds() < OTP_RESEND_COOLDOWN_SECONDS:
            wait = OTP_RESEND_COOLDOWN_SECONDS - int((now - last["created_at"]).total_seconds())
            return jsonify({"error": f"Please wait {wait}s before requesting another code"}), 429

        cur.execute(
            "SELECT COUNT(*) AS n FROM staff_otp_codes WHERE staff_id = %s AND created_at > %s",
            (staff_id, window_start),
        )
        if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_WINDOW:
            return jsonify({"error": "Too many codes requested for this account. Try again later."}), 429

        if ip:
            cur.execute(
                "SELECT COUNT(*) AS n FROM staff_otp_codes WHERE ip_address = %s AND created_at > %s",
                (ip, window_start),
            )
            if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_IP_WINDOW:
                return jsonify({"error": "Too many codes requested. Try again later."}), 429

        otp = gen_otp()
        expires = now + timedelta(minutes=OTP_TTL_MINUTES)
        cur.execute(
            "INSERT INTO staff_otp_codes (staff_id, otp_hash, ip_address, expires_at) VALUES (%s, %s, %s, %s)",
            (staff_id, hash_otp(otp), ip, expires),
        )

    send_sms(staff["phone"], f"Your TerraSync admin code is {otp}. It expires in {OTP_TTL_MINUTES} minutes.")

    resp = {"staff_id": staff["staff_id"], "requires_otp": True}
    if DEV_MODE:
        resp["dev_otp"] = otp
    return jsonify(resp)


@app.post("/api/staff/verify-otp")
def staff_verify_otp():
    data = request.get_json(force=True)
    staff_id = data.get("staff_id")
    otp = data.get("otp", "")

    with transaction() as cur:
        cur.execute(
            """SELECT otp_id, otp_hash, attempts FROM staff_otp_codes
               WHERE staff_id = %s AND consumed_at IS NULL AND expires_at > NOW()
               ORDER BY otp_id DESC LIMIT 1 FOR UPDATE""",
            (staff_id,),
        )
        row = cur.fetchone()

        if not row:
            return jsonify({"error": "Invalid or expired code"}), 401

        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            cur.execute("UPDATE staff_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Too many incorrect attempts. Request a new code."}), 429

        if not hmac.compare_digest(hash_otp(otp), row["otp_hash"]):
            cur.execute("UPDATE staff_otp_codes SET attempts = attempts + 1 WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Invalid or expired code"}), 401

        cur.execute("UPDATE staff_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))

        session_id = str(uuid.uuid4())
        expires = utcnow() + timedelta(hours=STAFF_SESSION_HOURS)
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, staff_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'staff', %s, %s, %s, %s)""",
            (session_id, staff_id, request.remote_addr, request.headers.get("User-Agent", ""), expires),
        )

    resp = jsonify({"ok": True})
    set_session_cookie(resp, STAFF_COOKIE, session_id, expires, "Strict")
    return resp


@app.post("/api/staff/logout")
def staff_logout():
    session_id = request.cookies.get(STAFF_COOKIE)
    if session_id:
        db = get_db()
        with db.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
    resp = jsonify({"ok": True})
    resp.delete_cookie(STAFF_COOKIE)
    return resp


@app.get("/api/staff/me")
@require_staff(["super_admin", "dept_head", "field_officer", "platform_admin"])
def staff_me():
    return jsonify(g.staff)


# ---------------------------------------------------------------------------
# Example protected app routes — shows how the rest of the app should read
# the logged-in user instead of trusting anything from the request body
# ---------------------------------------------------------------------------
@contextmanager
def transaction():
    db = get_db()
    db.begin()
    try:
        with db.cursor() as cur:
            yield cur
        db.commit()
    except BaseException:
        db.rollback()
        raise


def record_event(cur, issue_id, status, action, actor_type, actor_id, reason=None):
    cur.execute(
        """INSERT INTO issue_status_history (issue_id, status, action, actor_type, actor_id, reason)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (issue_id, status, action, actor_type, actor_id, reason),
    )


def cleanup_upload(key):
    if key:
        try:
            evidence.discard_photo(key)
        except Exception:
            logger.exception("Could not remove unused issue evidence")


def prior_submission(cur, citizen_id, key):
    if not key:
        return None
    cur.execute(
        "SELECT issue_id, issue_code, triage FROM issues WHERE citizen_id=%s AND submission_key=%s",
        (citizen_id, key),
    )
    result = cur.fetchone()
    if result:
        snapshot = json.loads(result.pop("triage") or "{}")
        result["ai"] = snapshot.get("display", {})
        result["replayed"] = True
    return result


@app.post("/api/issues")
@require_citizen
def create_issue():
    multipart = request.mimetype == "multipart/form-data"
    data = request.form if multipart else request.get_json(silent=True)
    if data is None or not hasattr(data, "get"):
        return jsonify(error="Supply a report object."), 400
    upload = request.files.get("photo") if multipart else None
    fields = ("title", "description", "category_id", "severity", "location_text")
    if any(data.get(field) is not None and not isinstance(data[field], str) for field in fields):
        return jsonify(error="Report text fields must contain text."), 400
    title, description, selected_category, selected_severity, location_text = (
        (data.get(field) or "").strip() for field in fields
    )
    if len(title) > 255 or len(description) > 10000 or len(location_text) > 255:
        return jsonify(error="The report exceeds its text length limit."), 400
    selected_severity = selected_severity or "med"
    citizen_id = g.citizen["citizen_id"]
    key = request.headers.get("Idempotency-Key") or data.get("submission_key")
    if key and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key)):
        return jsonify(error="Invalid submission key."), 400

    latitude = parse_coord(data.get("latitude"), -90, 90)
    longitude = parse_coord(data.get("longitude"), -180, 180)
    if latitude is None or longitude is None:
        latitude = longitude = None

    with get_db().cursor() as cur:
        if existing := prior_submission(cur, citizen_id, key):
            return jsonify(existing)
        ward_id = data.get("ward_id")
        if ward_id not in (None, "") and not re.fullmatch(r"[0-9]{1,10}", str(ward_id)):
            return jsonify(error="Choose a valid incident ward."), 400
        ward_id = int(ward_id) if ward_id not in (None, "") else None
        try:
            matches = locations.matching_wards(latitude, longitude)
        except (OSError, ValueError, KeyError):
            logger.exception("Could not load incident ward boundaries")
            matches = set()
        if matches is not None:
            if ward_id is not None and matches and ward_id not in matches:
                return jsonify(error="The pin is outside the selected ward. Check the location."), 400
            ward_id = next(iter(matches)) if len(matches) == 1 else (ward_id if ward_id in matches else None)
        ward_row = None
        if ward_id is not None:
            cur.execute("SELECT ward_id, ward_name, sla_hours FROM wards WHERE ward_id=%s", (ward_id,))
            ward_row = cur.fetchone()
            if not ward_row and matches is None:
                return jsonify(error="Choose a listed incident ward."), 400
        ward_id = ward_row["ward_id"] if ward_row else None
        categories, departments, similar_issues = get_ai_context(cur, ward_id, selected_category or None)

    category_map = dict(categories)
    candidates = duplicate_candidates(similar_issues, latitude, longitude)
    if not (title or description or (upload and upload.filename)):
        return jsonify(error="Attach a photo or describe the problem."), 400
    try:
        photo_bytes = evidence.encode_photo(upload) if upload and upload.filename else None
    except evidence.InvalidEvidence as error:
        return jsonify(error=str(error)), 400

    # --- Gemini advisory analysis -------------------------------------------
    # gemini_service never raises and never touches the DB. Its output is
    # re-validated against our own category/department/candidate lists, then
    # gemini_service.decide() applies the trust policy (confidence threshold,
    # citizen override on low confidence, human-review flag).
    if DEMO_MODE:
        res = demo_triage(data.get("demo_provider"), title, description, selected_category, category_map, departments)
    elif not GEMINI_ENABLED:
        res = gemini_service.AnalysisResult(status="skipped", error="Gemini is disabled")
    elif not reserve_ai_analysis(citizen_id):
        res = gemini_service.AnalysisResult(status="skipped", error="The hourly analysis budget has been reached")
    else:
        res = gemini_service.analyze_report(
            title=title,
            description=description,
            location_text=location_text,
            ward_name=ward_row["ward_name"] if ward_row else None,
            lat=latitude,
            lng=longitude,
            categories=category_map,
            departments=departments,
            image_bytes=photo_bytes,
            image_ext="jpg" if photo_bytes else None,
            candidates=candidates,
        )

    policy = gemini_service.decide(
        res,
        category_ids=set(category_map),
        citizen_category=selected_category,
        citizen_severity=selected_severity,
    )

    fallback = local_triage_fallback(title, description, selected_category, selected_severity, categories, departments)
    category_id = policy["category"] or fallback["category_id"]
    if category_id not in category_map:
        category_id = None
    severity = policy["severity"] or fallback["severity"]
    department = res.department if policy["confident"] and res.department in departments else DEPT_BY_CATEGORY.get(category_id)
    reason = "Accepted validated recommendation"
    if not ward_row:
        reason = "Incident ward needs confirmation"
    elif res.status != "done":
        reason = "Provider unavailable" if res.status == "failed" else res.error or "AI analysis skipped"
    elif candidates or res.duplicate_code:
        reason = "Possible duplicate needs review"
    elif policy["needs_review"] or department not in departments:
        reason = "Classification or routing needs review"
    review = reason != "Accepted validated recommendation"
    display = {
        "enabled": gemini_ready(), "status": "ok" if policy["done"] else res.status,
        "model": res.model if policy["done"] or DEMO_MODE else "fallback",
        "category": category_id, "severity": severity, "department": department,
        "summary": (res.summary if policy["civic"] and res.summary else fallback["summary"])[:1000],
        "title": (res.title if policy["confident"] else title) or "Photo report",
        "risk": res.risk if policy["civic"] else "",
        "language": res.detected_language if policy["done"] else None,
        "confidence": res.confidence if policy["done"] else None,
        "duplicate_signal": "possible" if candidates or res.duplicate_code else "none",
        "similar_issue_code": res.duplicate_code or (candidates[0]["code"] if candidates else ""),
        "needs_review": review, "reason": reason, "routed_to": None,
    }
    snapshot = {
        "submitted": {"title": title, "description": description, "category": selected_category,
                      "severity": selected_severity},
        "recommendation": {"category": res.category_id, "severity": res.severity, "department": res.department,
                           "title": res.title, "summary": res.summary, "status": res.status},
        "display": display,
        "provider_latency_ms": res.latency_ms if not DEMO_MODE else None,
    }

    storage_key = None
    if photo_bytes:
        try:
            storage_key = evidence.store_photo(photo_bytes)
        except Exception:
            logger.exception("Could not store citizen evidence")
            return jsonify(error="Photo storage is temporarily unavailable. Try again or submit without a photo."), 503
    try:
        with transaction() as cur:
            cur.execute("SELECT MIN(dept_id) AS id FROM departments WHERE dept_name=%s", (department,))
            department_id = cur.fetchone()["id"]
            policy_hours = operations_management.select_sla(
                cur, category_id, department_id, severity, ward_row["sla_hours"] if ward_row else None
            )
            routed_id = auto_route_to_department(cur, department, ward_id) if AI_AUTO_ASSIGN and not review else None
            if routed_id:
                cur.execute("SELECT full_name FROM staff WHERE staff_id=%s", (routed_id,))
                display["routed_to"] = cur.fetchone()["full_name"]
            cur.execute(
                """INSERT INTO issues
                   (issue_code, citizen_id, title, description, category_id, severity, ward_id, ward_source,
                    latitude, longitude, location_text, photo_url, department_id, assigned_staff_id,
                    sla_due_at, sla_warning_hours, sla_escalation_hours, submission_key, triage, ai_status, ai_model, ai_needs_review,
                    ai_summary, ai_department, ai_risk, ai_detected_language, ai_category_id,
                    ai_severity, ai_confidence, ai_duplicate_signal, ai_similar_issue_code, ai_processed_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,DATE_ADD(NOW(), INTERVAL %s HOUR),%s,%s,
                           %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())""",
                (f"TS-PENDING-{uuid.uuid4().hex}", citizen_id, display["title"][:255],
                 description or display["summary"] or "Photo submitted for staff review.", category_id, severity,
                 ward_id, "confirmed" if ward_row else "unresolved", latitude, longitude, location_text,
                 storage_key, department_id, routed_id, policy_hours["resolution_hours"] if ward_row else None,
                 policy_hours["warning_hours"], policy_hours["escalation_hours"],
                 key, json.dumps(snapshot), res.status, display["model"], review, display["summary"], department,
                 display["risk"], display["language"], res.category_id if res.category_id in category_map else None,
                 res.severity, display["confidence"] or 0, display["duplicate_signal"], display["similar_issue_code"]),
            )
            issue_id = cur.lastrowid
            issue_code = f"TS-{2500 + issue_id}"
            cur.execute("UPDATE issues SET issue_code=%s WHERE issue_id=%s", (issue_code, issue_id))
            record_event(cur, issue_id, "Reported", "reported", "citizen", citizen_id, reason)
            if routed_id:
                record_event(cur, issue_id, "Reported", "assigned", "system", None,
                             f"Validated routing to staff {routed_id}; department, ward, active workload, availability")
            queue_sms(cur, issue_id, "received", department if routed_id else None)
    except pymysql.err.IntegrityError:
        cleanup_upload(storage_key)
        with get_db().cursor() as cur:
            if existing := prior_submission(cur, citizen_id, key):
                return jsonify(existing)
        raise
    except Exception:
        cleanup_upload(storage_key)
        raise
    return jsonify(issue_id=issue_id, issue_code=issue_code, ai=display), 201


@app.get("/api/issues")
@require_citizen
def citizen_list_issues():
    """
    'My reports' feed for the citizen app: every issue the logged-in
    citizen has filed, most recent first, with the assigned officer's
    name and department so the frontend can show status + who's on it
    without a second round trip.
    """
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                      i.severity AS sev, i.status, i.latitude AS lat, i.longitude AS lng,
                      i.location_text, i.photo_url, i.created_at, i.triage, i.revision, i.ward_source,
                      w.ward_name AS ward, cat.category_id AS cat, cat.category_name AS cat_label,
                      ast.full_name AS officer_name, d.dept_name AS officer_dept,
                      i.ai_summary, i.ai_department, i.ai_risk, i.ai_detected_language,
                      i.ai_duplicate_signal, i.ai_similar_issue_code, i.ai_confidence, i.ai_model, i.ai_needs_review,
                      r.resolved_at
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
               LEFT JOIN staff ast ON i.assigned_staff_id = ast.staff_id
               LEFT JOIN departments d ON ast.dept_id = d.dept_id
               LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
               WHERE i.citizen_id = %s
               ORDER BY i.created_at DESC""",
            (g.citizen["citizen_id"],),
        )
        issues = cur.fetchall()
    return jsonify([json_issue(issue) for issue in issues])


@app.route("/api/citizen/notification-preferences", methods=["GET", "PATCH"])
@require_citizen
def citizen_notification_preferences():
    citizen_id = g.citizen["citizen_id"]
    with get_db().cursor() as cur:
        if request.method == "PATCH":
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or type(data.get("status_sms")) is not bool:
                return jsonify(error="Supply a status_sms preference."), 400
            cur.execute(
                """INSERT INTO citizen_notification_prefs (citizen_id,notify_status_changes) VALUES (%s,%s)
                   ON DUPLICATE KEY UPDATE notify_status_changes=%s""",
                (citizen_id, data["status_sms"], data["status_sms"]),
            )
        cur.execute("SELECT notify_status_changes FROM citizen_notification_prefs WHERE citizen_id=%s", (citizen_id,))
        row = cur.fetchone()
    return jsonify(status_sms=bool(row["notify_status_changes"]) if row else True)


@app.get("/api/citizen/notifications")
@require_citizen
def citizen_notifications():
    with get_db().cursor() as cur:
        cur.execute("""
            SELECT h.id,i.issue_code,h.status,h.action,h.changed_at
            FROM issue_status_history h JOIN issues i ON i.issue_id=h.issue_id
            WHERE i.citizen_id=%s AND h.action IN ('reported','assigned','status','reopened','verified','escalated')
            ORDER BY h.id DESC LIMIT 50
        """, (g.citizen["citizen_id"],))
        return jsonify([{**event, "changed_at": event["changed_at"].isoformat() + "Z"} for event in cur.fetchall()])


@app.get("/api/issues/feed")
@require_citizen
def citizen_feed_issues():
    """
    City-wide feed for the citizen app's Community/Home/Map tabs — every
    issue from every citizen (not just the logged-in one), most recent
    first. This is distinct from GET /api/issues, which is scoped to only
    the logged-in citizen's own reports for the "My Reports" tab.
    """
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT i.issue_id AS id, i.issue_code, cat.category_name AS title,
                      i.severity AS sev, i.status, i.created_at,
                      w.ward_name AS ward, cat.category_id AS cat, cat.category_name AS cat_label
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
               ORDER BY i.created_at DESC
               LIMIT 300""",
        )
        issues = cur.fetchall()
    return jsonify(issues)


CLOSED_STATUSES = ("Resolved", "Verified")
WORK_TRANSITIONS = {
    "Reported": ("Acknowledged",),
    "Acknowledged": ("InProgress",),
    "InProgress": ("Blocked", "Resolved"),
    "Blocked": ("InProgress",),
    "Reopened": ("Acknowledged", "InProgress"),
}


def staff_scope(staff, alias="i"):
    if staff["role"] == "super_admin":
        return "1=1", ()
    if staff["role"] == "dept_head" and staff["dept_id"] is not None:
        return f"{alias}.department_id = %s", (staff["dept_id"],)
    if staff["role"] == "field_officer":
        return f"{alias}.assigned_staff_id = %s", (staff["staff_id"],)
    return "1=0", ()


def allowed_actions(issue):
    if not issue["assigned_staff_id"]:
        return []
    return list(WORK_TRANSITIONS.get(issue["status"], ()))


def json_issue(issue):
    if "triage" in issue:
        issue["triage"] = json.loads(issue["triage"]) if issue["triage"] else None
    if issue.get("photo_url"):
        issue["photo_url"] = f'/api/issues/{issue["id"]}/photo'
    for field in ("sla_due_at", "created_at", "resolved_at"):
        if issue.get(field):
            issue[field] = issue[field].isoformat(timespec="seconds") + "Z"
    return issue


# Keep the deadline and resolution comparison identical across staff views.
SLA_STATE = """CASE
    WHEN i.sla_due_at IS NULL THEN 'unknown'
    WHEN i.status IN ('Resolved', 'Verified') THEN
        CASE WHEN r.resolved_at IS NULL THEN 'unknown'
             WHEN r.resolved_at <= i.sla_due_at THEN 'met' ELSE 'breached' END
    WHEN NOW() > i.sla_due_at THEN 'overdue'
    WHEN DATE_ADD(NOW(), INTERVAL i.sla_warning_hours HOUR) >= i.sla_due_at THEN 'duesoon'
    ELSE 'ontrack' END"""


def read_issue(cur, issue_id, lock=False):
    cur.execute("SELECT * FROM issues WHERE issue_id=%s" + (" FOR UPDATE" if lock else ""), (issue_id,))
    return cur.fetchone()


def can_read_issue(cur, issue):
    citizen_token = request.cookies.get(CITIZEN_COOKIE)
    if citizen_token:
        cur.execute(
            """SELECT 1 FROM sessions WHERE session_id=%s AND actor_type='citizen'
               AND expires_at > NOW() AND citizen_id=%s""",
            (citizen_token, issue["citizen_id"]),
        )
        if cur.fetchone():
            return True
    staff_token = request.cookies.get(STAFF_COOKIE)
    if not staff_token:
        return False
    cur.execute(
        """SELECT s.staff_id, s.role, s.dept_id FROM sessions ses
           JOIN staff s ON s.staff_id=ses.staff_id
           WHERE ses.session_id=%s AND ses.actor_type='staff' AND ses.expires_at>NOW() AND s.is_active""",
        (staff_token,),
    )
    staff = cur.fetchone()
    return bool(staff and (
        staff["role"] == "super_admin"
        or (staff["role"] == "dept_head" and staff["dept_id"] is not None and staff["dept_id"] == issue["department_id"])
        or (staff["role"] == "field_officer" and staff["staff_id"] == issue["assigned_staff_id"])
    ))


def visible_issue(cur, issue_id):
    issue = read_issue(cur, issue_id)
    if not issue or not can_read_issue(cur, issue):
        abort(404)
    return issue


@app.get("/api/issues/<int:issue_id>/history")
def issue_history(issue_id):
    with get_db().cursor() as cur:
        visible_issue(cur, issue_id)
        cur.execute(
            """SELECT id, status, action, actor_type, reason, changed_at
               FROM issue_status_history WHERE issue_id=%s ORDER BY changed_at, id""",
            (issue_id,),
        )
        return jsonify([{**row, "changed_at": row["changed_at"].isoformat() + "Z"} for row in cur.fetchall()])


@app.get("/api/issues/<int:issue_id>/photo")
@app.get("/api/issues/<int:issue_id>/evidence/<int:evidence_id>")
def download_evidence(issue_id, evidence_id=None):
    with get_db().cursor() as cur:
        issue = visible_issue(cur, issue_id)
        key = issue["photo_url"]
        if evidence_id is not None:
            cur.execute("SELECT storage_key FROM issue_evidence WHERE issue_id=%s AND evidence_id=%s", (issue_id, evidence_id))
            row = cur.fetchone()
            key = row["storage_key"] if row else None
    if not key:
        abort(404)
    try:
        response = evidence.send_photo(key, Path(app.static_folder) / "uploads" / "issues")
    except FileNotFoundError:
        abort(404)
    response.cache_control.private = True
    response.cache_control.no_store = True
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/api/issues/<int:issue_id>/evidence")
def list_evidence(issue_id):
    with get_db().cursor() as cur:
        visible_issue(cur, issue_id)
        cur.execute("SELECT evidence_id, kind, created_at FROM issue_evidence WHERE issue_id=%s ORDER BY evidence_id", (issue_id,))
        return jsonify([
            {"kind": row["kind"], "created_at": row["created_at"].isoformat() + "Z",
             "url": f'/api/issues/{issue_id}/evidence/{row["evidence_id"]}'} for row in cur.fetchall()
        ])


def clean_reason(data):
    reason = data.get("reason", "")
    return reason.strip() if isinstance(reason, str) and len(reason.strip()) <= 500 else None


def stale_response(issue):
    return jsonify(error="This report changed. Refresh before continuing.", revision=issue["revision"]), 409


@app.post("/api/issues/<int:issue_id>/verify")
@app.post("/api/issues/<int:issue_id>/reopen")
@require_citizen
def citizen_decision(issue_id):
    citizen_id = g.citizen["citizen_id"]
    reopen = request.path.endswith("/reopen")
    status = "Reopened" if reopen else "Verified"
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Supply a decision object."), 400
    reason = clean_reason(data)
    if reopen and not reason:
        return jsonify(error="Describe what still needs repair (up to 500 characters)."), 400
    with transaction() as cur:
        issue = read_issue(cur, issue_id, lock=True)
        if not issue or issue["citizen_id"] != citizen_id:
            abort(404)
        if issue["status"] == status:
            return jsonify(success=True, status=status, revision=issue["revision"])
        if data.get("revision", issue["revision"]) != issue["revision"] or issue["status"] != "Resolved":
            return stale_response(issue)
        cur.execute("UPDATE issues SET status=%s, revision=revision+1 WHERE issue_id=%s", (status, issue_id))
        record_event(cur, issue_id, status, "reopened" if reopen else "verified", "citizen", citizen_id, reason)
        if reopen:
            queue_sms(cur, issue_id, "status", status)
    return jsonify(success=True, status=status, revision=issue["revision"] + 1)


@app.get("/api/staff/issues")
@require_staff()
def staff_get_issues():
    scope, params = staff_scope(g.staff)
    with get_db().cursor() as cur:
        cur.execute(f"""
            SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                   i.severity AS sev, i.status, i.latitude AS lat, i.longitude AS lng,
                   i.photo_url, i.created_at, i.assigned_staff_id, i.department_id, i.revision,
                   i.ward_source, i.sla_due_at, i.escalation_level, {SLA_STATE} AS sla_state, i.location_text,
                   i.triage, w.ward_name AS ward, cat.category_id AS cat, cat.category_name AS cat_label,
                   ast.full_name AS officer_name, d.dept_name AS department, i.ai_summary, i.ai_department,
                   i.ai_risk, i.ai_detected_language, i.ai_duplicate_signal, i.ai_similar_issue_code,
                   i.ai_duplicate_reason, i.ai_confidence, i.ai_model, i.ai_needs_review, i.ai_status
            FROM issues i
            LEFT JOIN wards w ON i.ward_id=w.ward_id
            LEFT JOIN issue_categories cat ON i.category_id=cat.category_id
            LEFT JOIN staff ast ON i.assigned_staff_id=ast.staff_id
            LEFT JOIN departments d ON i.department_id=d.dept_id
            LEFT JOIN v_issue_resolved_at r ON r.issue_id=i.issue_id
            WHERE {scope} ORDER BY i.created_at DESC, i.issue_id DESC
        """, params)
        issues = cur.fetchall()
    for issue in issues:
        issue["allowed_statuses"] = allowed_actions(issue)
        json_issue(issue)
    return jsonify(issues)


@app.get("/api/staff/dashboard-kpis")
@require_staff()
def staff_dashboard_kpis():
    scope, params = staff_scope(g.staff)
    with get_db().cursor() as cur:
        cur.execute(f"""
            SELECT COUNT(*) AS total_issues,
                COUNT(IF(i.status='Reported', 1, NULL)) AS reported,
                COUNT(IF(i.status='Acknowledged', 1, NULL)) AS acknowledged,
                COUNT(IF(i.status IN ('InProgress','Blocked','Reopened'), 1, NULL)) AS in_progress,
                COUNT(IF(i.status IN ('Resolved','Verified'), 1, NULL)) AS resolved,
                COUNT(IF(i.status='Verified', 1, NULL)) AS verified,
                COUNT(IF(({SLA_STATE})='overdue', 1, NULL)) AS overdue,
                ROUND(100 * COUNT(IF(({SLA_STATE})='met', 1, NULL)) /
                    NULLIF(COUNT(IF(({SLA_STATE}) IN ('met','breached'), 1, NULL)), 0), 1) AS sla_performance_pct
            FROM issues i LEFT JOIN v_issue_resolved_at r ON r.issue_id=i.issue_id
            WHERE {scope}
        """, params)
        totals = cur.fetchone()
        cur.execute(f"""SELECT w.ward_name, COUNT(*) AS total_issues FROM issues i
                        JOIN wards w ON w.ward_id=i.ward_id WHERE {scope} GROUP BY w.ward_id,w.ward_name""", params)
        wards = cur.fetchall()
        cur.execute(f"""SELECT d.dept_name, COUNT(*) AS total_issues FROM issues i
                        JOIN departments d ON d.dept_id=i.department_id WHERE {scope}
                        GROUP BY d.dept_id,d.dept_name""", params)
        departments = cur.fetchall()
    return jsonify(totals=totals, wards=wards, departments=departments)


@app.get("/api/staff/ward-boundaries")
@require_staff(["super_admin", "dept_head"])
def staff_ward_boundaries():
    try:
        return jsonify(locations.ward_boundary_collection())
    except (OSError, ValueError, KeyError, TypeError):
        return jsonify(error="Ward boundaries are unavailable."), 503


@app.get("/api/staff/config")
@require_staff()
def staff_configuration():
    with get_db().cursor() as cur:
        cur.execute("SELECT ward_id, ward_name, sla_hours FROM wards ORDER BY ward_name")
        wards = cur.fetchall()
        cur.execute("SELECT dept_id, dept_name FROM departments ORDER BY dept_name")
        departments = cur.fetchall()
        cur.execute("SELECT category_id,category_name FROM issue_categories ORDER BY category_name")
        categories = cur.fetchall()
    return jsonify(wards=wards, departments=departments, categories=categories)


@app.patch("/api/staff/wards/<int:ward_id>/sla")
@require_staff(["super_admin"])
def configure_ward_sla(ward_id):
    data = request.get_json(silent=True)
    hours = data.get("hours") if isinstance(data, dict) else None
    if type(hours) is not int or not 1 <= hours <= 720:
        return jsonify(error="Enter 1–720 hours."), 400
    with transaction() as cur:
        cur.execute("SELECT ward_id FROM wards WHERE ward_id=%s FOR UPDATE", (ward_id,))
        if not cur.fetchone():
            abort(404)
        cur.execute("UPDATE wards SET sla_hours=%s WHERE ward_id=%s", (hours, ward_id))
    return jsonify(ward_id=ward_id, sla_hours=hours)


@app.patch("/api/staff/issues/<int:issue_id>")
@require_staff()
def staff_update_issue(issue_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("revision")) is not int:
        return jsonify(error="Send the current issue revision."), 400
    reason = clean_reason(data)
    if reason is None:
        return jsonify(error="Notes may contain up to 500 characters."), 400
    staff = g.staff
    assignment_requested = "assigned_staff_id" in data
    ward_requested = "ward_id" in data
    department_requested = "department_id" in data
    target = data.get("assigned_staff_id")
    requested_status = data.get("status")
    if requested_status is not None and not isinstance(requested_status, str):
        return jsonify(error="Choose a valid status."), 400
    if any(value is not None and (type(value) is not int or value < 1)
           for value in (target, data.get("ward_id"), data.get("department_id"))):
        return jsonify(error="Select a valid worker, ward, or department."), 400

    events = []
    with transaction() as cur:
        issue = read_issue(cur, issue_id, lock=True)
        scope, params = staff_scope(staff)
        cur.execute(f"SELECT 1 FROM issues i WHERE i.issue_id=%s AND {scope}", (issue_id, *params))
        if not issue or not cur.fetchone():
            abort(404)
        if data["revision"] != issue["revision"]:
            return stale_response(issue)
        if issue["status"] in CLOSED_STATUSES:
            return jsonify(error="Closed reports can only be updated through citizen verification or reopening."), 409
        if assignment_requested and staff["role"] == "field_officer":
            abort(403)
        if (ward_requested or department_requested) and staff["role"] != "super_admin":
            abort(403)
        if (ward_requested or department_requested) and not reason:
            return jsonify(error="Record why the routing was changed."), 400

        ward_id = data["ward_id"] if ward_requested else issue["ward_id"]
        department_id = data["department_id"] if department_requested else issue["department_id"]
        assigned_id = target if assignment_requested else issue["assigned_staff_id"]
        status = requested_status or issue["status"]
        if ward_requested:
            cur.execute("SELECT sla_hours FROM wards WHERE ward_id=%s", (ward_id,))
            ward = cur.fetchone()
            if not ward:
                return jsonify(error="Choose a listed incident ward."), 400
        if department_requested:
            cur.execute("SELECT dept_id FROM departments WHERE dept_id=%s", (department_id,))
            if not cur.fetchone():
                return jsonify(error="Choose a listed department."), 400
        if assigned_id and (assignment_requested or department_requested or ward_requested):
            cur.execute("""SELECT full_name FROM staff WHERE staff_id=%s AND dept_id=%s
                           AND role='field_officer' AND is_active
                           AND (ward_id IS NULL OR ward_id=%s)""", (assigned_id, department_id, ward_id))
            if not ward_id or not cur.fetchone():
                return jsonify(error="Select an eligible field worker for the incident ward and department."), 400
        if requested_status and status != issue["status"]:
            if not assigned_id or status not in WORK_TRANSITIONS.get(issue["status"], ()):
                return jsonify(error="That status is unavailable from the current state."), 409
            if status == "Blocked" and not reason:
                return jsonify(error="Explain what is blocking this job."), 400
            if status == "Resolved":
                cur.execute(
                    """SELECT 1 FROM issue_status_history e WHERE e.issue_id=%s AND e.action='evidence'
                       AND NOT EXISTS (SELECT 1 FROM issue_status_history h WHERE h.issue_id=e.issue_id
                                       AND h.action='reopened' AND h.id > e.id) LIMIT 1""",
                    (issue_id,),
                )
                if not cur.fetchone():
                    return jsonify(error="Attach a repair photo before marking the issue resolved."), 400
            events.append(("status", reason))
        if assigned_id != issue["assigned_staff_id"]:
            assignment = f"Supervisor dispatch to staff {assigned_id}" if assigned_id else "Supervisor removed assignment"
            events.append(("assigned" if assigned_id else "unassigned", f"{assignment}: {reason}"[:500] if reason else assignment))
        if ward_requested or department_requested:
            events.append(("routing", reason))
        if data.get("request_reassignment") is True:
            if staff["role"] != "field_officer" or not reason or events:
                return jsonify(error="Assigned field officers must supply a separate reassignment reason."), 400
            events.append(("reassignment_requested", reason))
        if not events and reason:
            events.append(("note", reason))
        if not events:
            return jsonify(success=True, revision=issue["revision"])
        warning = issue["sla_warning_hours"]
        escalation = issue["sla_escalation_hours"]
        deadline_hours = None
        if ward_requested and issue["sla_due_at"] is None:
            policy = operations_management.select_sla(cur, issue["category_id"], department_id, issue["severity"], ward["sla_hours"])
            deadline_hours, warning, escalation = policy["resolution_hours"], policy["warning_hours"], policy["escalation_hours"]
        cur.execute(
            """UPDATE issues SET status=%s, assigned_staff_id=%s, department_id=%s,
               ward_id=%s, ward_source=%s, sla_due_at=COALESCE(sla_due_at,DATE_ADD(NOW(),INTERVAL %s HOUR)),
               sla_warning_hours=%s,sla_escalation_hours=%s,revision=revision+1 WHERE issue_id=%s""",
            (status, assigned_id, department_id, ward_id, "confirmed" if ward_requested else issue["ward_source"],
             deadline_hours, warning, escalation, issue_id),
        )
        for action, detail in events:
            record_event(cur, issue_id, status, action, "staff", staff["staff_id"], detail)

        if status != issue["status"]:
            queue_sms(cur, issue_id, "status", status)
        if assigned_id and assigned_id != issue["assigned_staff_id"]:
            cur.execute("SELECT dept_name FROM departments WHERE dept_id=%s", (department_id,))
            queue_sms(cur, issue_id, "assigned", cur.fetchone()["dept_name"])
    return jsonify(success=True, revision=issue["revision"] + 1)


@app.post("/api/staff/issues/<int:issue_id>/evidence")
@require_staff()
def upload_repair_evidence(issue_id):
    upload = request.files.get("photo")
    if not upload:
        return jsonify(error="Select a repair photo."), 400
    key = None
    try:
        photo = evidence.encode_photo(upload)
        with transaction() as cur:
            issue = read_issue(cur, issue_id, lock=True)
            if not issue or not can_read_issue(cur, issue):
                abort(404)
            staff = g.staff
            if (staff["role"] != "super_admin" and staff["staff_id"] != issue["assigned_staff_id"]
                    and (staff["role"] != "dept_head" or staff["dept_id"] != issue["department_id"])):
                abort(403)
            if str(issue["revision"]) != request.form.get("revision") or issue["status"] not in ("InProgress", "Blocked"):
                return stale_response(issue)
            key = evidence.store_photo(photo)
            cur.execute("INSERT INTO issue_evidence (issue_id, staff_id, kind, storage_key) VALUES (%s,%s,'repair',%s)",
                        (issue_id, staff["staff_id"], key))
            evidence_id = cur.lastrowid
            cur.execute("UPDATE issues SET revision=revision+1 WHERE issue_id=%s", (issue_id,))
            record_event(cur, issue_id, issue["status"], "evidence", "staff", staff["staff_id"])
    except evidence.InvalidEvidence as error:
        return jsonify(error=str(error)), 400
    except Exception:
        cleanup_upload(key)
        raise
    return jsonify(url=f"/api/issues/{issue_id}/evidence/{evidence_id}", revision=issue["revision"] + 1), 201


@app.post("/api/issues/duplicate-check")
@require_citizen
def preview_duplicates():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Supply a location."), 400
    category = data.get("category_id")
    ward = data.get("ward_id")
    lat = parse_coord(data.get("latitude"), -90, 90)
    lng = parse_coord(data.get("longitude"), -180, 180)
    if type(ward) is not int or not isinstance(category, str) or lat is None or lng is None:
        return jsonify([])
    with get_db().cursor() as cur:
        _, _, issues = get_ai_context(cur, ward, category)
    return jsonify([{"issue_code": candidate["code"]} for candidate in duplicate_candidates(issues, lat, lng)])


@app.put("/api/issues/follow/<string:issue_code>")
@require_citizen
def follow_issue(issue_code):
    with get_db().cursor() as cur:
        cur.execute("SELECT issue_id FROM issues WHERE issue_code=%s", (issue_code,))
        issue = cur.fetchone()
        if not issue:
            abort(404)
        cur.execute("INSERT IGNORE INTO issue_followers (issue_id,citizen_id) VALUES (%s,%s)",
                    (issue["issue_id"], g.citizen["citizen_id"]))
    return jsonify(success=True, issue_code=issue_code)


@app.get("/api/issues/following")
@require_citizen
def followed_issues():
    with get_db().cursor() as cur:
        cur.execute("""SELECT i.issue_code,i.status,cat.category_name AS category
                       FROM issue_followers f JOIN issues i ON i.issue_id=f.issue_id
                       LEFT JOIN issue_categories cat ON cat.category_id=i.category_id
                       WHERE f.citizen_id=%s ORDER BY i.created_at DESC""", (g.citizen["citizen_id"],))
        return jsonify(cur.fetchall())


@app.get("/api/staff/sms-log")
@require_staff(roles=["super_admin", "dept_head"])
def staff_sms_log():
    """Latest SMS notifications (phone numbers masked) so staff can confirm
    citizens were actually told about each update."""
    db = get_db()
    with db.cursor() as cur:
        scope, params = staff_scope(g.staff)
        cur.execute(
            f"""SELECT l.log_id, i.issue_code, l.event, l.phone, l.message, l.status, l.error, l.created_at
                FROM sms_log l JOIN issues i ON i.issue_id=l.issue_id
                WHERE {scope} ORDER BY l.log_id DESC LIMIT 100""", params
        )
        rows = cur.fetchall()
    for r in rows:
        ph = r["phone"] or ""
        r["phone"] = (ph[:6] + "****" + ph[-2:]) if len(ph) > 8 else "****"
    return jsonify(rows)


# ---------------------------------------------------------------------------
# Field officers (Teams tab)
#
# ASSUMED SCHEMA — adjust table/column names below to match schema.sql:
#   departments(dept_id, dept_name)          -- staff.dept_id -> departments.dept_id
#   staff.duty_status ENUM('available','onsite','offduty')
#     If you don't have a duty_status column yet, either add one or replace
#     the COALESCE(s.duty_status, 'available') expression with a fixed value
#     / a different source of truth (e.g. a live location/heartbeat table).
#   issues.assigned_staff_id
#     "Resolved" count and avg resolution hours are computed from issues
#     assigned to each officer. issues has no updated_at column, so
#     resolution time is derived from issue_status_history instead
#     (MAX(changed_at) WHERE status='Resolved'), via the v_issue_resolved_at
#     view defined in schema.sql.
# ---------------------------------------------------------------------------
@app.get("/api/staff/officers")
@require_staff()
def staff_get_officers():
    db = get_db()
    with db.cursor() as cur:
        cur.execute("""
            SELECT s.staff_id AS id, s.full_name AS name, s.role,
                   d.dept_name AS dept, w.ward_name AS ward,
                   COALESCE(s.duty_status, 'available') AS status,
                   COALESCE(res.resolved_count, 0) AS resolved,
                   COALESCE(ROUND(res.avg_hrs), 0) AS avgHrs
            FROM staff s
            LEFT JOIN departments d ON s.dept_id = d.dept_id
            LEFT JOIN wards w ON s.ward_id = w.ward_id
            LEFT JOIN (
                SELECT i.assigned_staff_id,
                       COUNT(*) AS resolved_count,
                       AVG(TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at)) AS avg_hrs
                FROM issues i
                JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
                WHERE i.status IN ('Resolved', 'Verified') AND i.assigned_staff_id IS NOT NULL
                GROUP BY i.assigned_staff_id
            ) res ON res.assigned_staff_id = s.staff_id
            WHERE s.is_active = TRUE AND s.role='field_officer'
              AND (%s='super_admin' OR (%s='dept_head' AND s.dept_id=%s)
                   OR (%s='field_officer' AND s.staff_id=%s))
            ORDER BY s.full_name
        """, (g.staff["role"], g.staff["role"], g.staff["dept_id"], g.staff["role"], g.staff["staff_id"]))
        officers = cur.fetchall()
    return jsonify(officers)


# ---------------------------------------------------------------------------
# Serve the HTML prototypes as static files
# ---------------------------------------------------------------------------
@app.before_request
def assign_request_id():
    g.request_id = uuid.uuid4().hex


@app.before_request
def restrict_cross_origin_writes():
    origin = request.headers.get("Origin")
    if origin and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if origin not in (f"https://{request.host}", f"http://{request.host}"):
            abort(403)


LOGIN_LIMITS = {"citizen_login_email": 30, "staff_login": 30, "citizen_register": 12,
                "citizen_verify_otp": 45, "staff_verify_otp": 45, "citizen_send_otp": 20}


@app.before_request
def limit_auth_requests():
    limit = LOGIN_LIMITS.get(request.endpoint)
    if not limit or request.method != "POST":
        return
    ip = request.remote_addr or "unknown"
    secret = hmac.new(SECRET_KEY.encode(), f"{request.endpoint}:{ip}".encode(), hashlib.sha256).digest()
    bucket = int(time.time()) // 900
    with transaction() as cur:
        cur.execute("""INSERT INTO auth_request_counts (bucket,key_hash) VALUES (%s,%s)
                       ON DUPLICATE KEY UPDATE attempts=LEAST(attempts+1,65535)""", (bucket, secret))
        cur.execute("SELECT attempts FROM auth_request_counts WHERE bucket=%s AND key_hash=%s", (bucket, secret))
        if cur.fetchone()["attempts"] > limit:
            response = jsonify(error="Too many requests. Try again later.")
            response.headers["Retry-After"] = str(900 - int(time.time()) % 900)
            return response, 429


@app.after_request
def protect_response(response):
    response.headers["X-Request-ID"] = g.request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
        if response.status_code >= 500:
            logger.warning("api_failure request_id=%s endpoint=%s status=%d",
                           g.request_id, request.endpoint, response.status_code)
    return response


@app.errorhandler(413)
def oversized_request(_error):
    return jsonify(error="Choose a photo up to 4 MB."), 413



def demo_triage(mode, title, description, category, categories, departments):
    if mode == "outage":
        return gemini_service.AnalysisResult(status="failed", model="demo-outage")
    department = DEPT_BY_CATEGORY.get(category)
    if category not in categories or department not in departments:
        return gemini_service.AnalysisResult(status="skipped", model="demo-simulated")
    return gemini_service.AnalysisResult(
        status="done", model="demo-simulated", category_id=category, severity="med",
        title=title or "Synthetic photo report", summary=description[:300] or "Synthetic photo submitted for review.",
        department=department, confidence=0.9,
    )


@app.get("/api/demo")
def demo_availability():
    return jsonify(enabled=DEMO_MODE, url=None if DEMO_MODE else (os.getenv("TERRASYNC_DEMO_URL") or None))


@app.get("/demo")
def demo_page():
    if not DEMO_MODE:
        abort(404)
    return send_from_directory(app.static_folder, "demo.html")


@app.post("/api/demo/session")
def demo_session():
    if not DEMO_MODE:
        abort(404)
    data = request.get_json(silent=True)
    role = data.get("role") if isinstance(data, dict) else None
    if role not in ("citizen", "supervisor", "worker"):
        return jsonify(error="Choose a demo role."), 400
    expires = utcnow() + timedelta(hours=4)
    token = str(uuid.uuid4())
    with transaction() as cur:
        if role == "citizen":
            current = request.cookies.get(CITIZEN_COOKIE)
            cur.execute("SELECT 1 FROM sessions WHERE session_id=%s AND actor_type='citizen' AND expires_at>NOW()", (current,))
            if cur.fetchone():
                return jsonify(url="/terrasync-citizen-app.html")
            cur.execute("""INSERT INTO citizens (display_name, is_verified, home_ward_id)
                           VALUES ('Demo citizen',TRUE,(SELECT MIN(ward_id) FROM wards WHERE ward_name='Sector 62, Noida'))""")
            cur.execute("""INSERT INTO sessions (session_id,actor_type,citizen_id,expires_at)
                           VALUES (%s,'citizen',%s,%s)""", (token, cur.lastrowid, expires))
        else:
            code = "DEMO-DISPATCH" if role == "supervisor" else "DEMO-FIELD"
            cur.execute("SELECT staff_id FROM staff WHERE employee_code=%s AND is_active", (code,))
            staff = cur.fetchone()
            if not staff:
                return jsonify(error="Run the demo seed command first."), 503
            cur.execute("DELETE FROM sessions WHERE session_id=%s AND actor_type='staff'", (request.cookies.get(STAFF_COOKIE),))
            cur.execute("INSERT INTO sessions (session_id,actor_type,staff_id,expires_at) VALUES (%s,'staff',%s,%s)",
                        (token, staff["staff_id"], expires))
    response = jsonify(url="/terrasync-citizen-app.html" if role == "citizen" else "/terrasync-admin-app.html")
    set_session_cookie(response, CITIZEN_COOKIE if role == "citizen" else STAFF_COOKIE, token, expires, "Lax")
    return response


@app.cli.command("seed-demo")
@click.option("--reset", is_flag=True, help="Remove synthetic reports and demo sessions before seeding.")
def seed_demo(reset):
    if not DEMO_MODE:
        raise click.ClickException("This command requires an isolated demo instance.")
    from seed_data import CATEGORIES, DEPARTMENTS, WARDS

    with transaction() as cur:
        if reset:
            cur.execute("DELETE FROM sms_log")
            cur.execute("DELETE FROM issues")
            cur.execute("DELETE FROM sessions")
            cur.execute("DELETE FROM citizens")
        for name in DEPARTMENTS:
            cur.execute("INSERT INTO departments (dept_name) SELECT %s WHERE NOT EXISTS (SELECT 1 FROM departments WHERE dept_name=%s)", (name, name))
        for name, hours in WARDS:
            cur.execute("INSERT INTO wards (ward_name,sla_hours) SELECT %s,%s WHERE NOT EXISTS (SELECT 1 FROM wards WHERE ward_name=%s)", (name,hours,name))
        for category, name in CATEGORIES:
            cur.execute("INSERT IGNORE INTO issue_categories (category_id,category_name) VALUES (%s,%s)", (category,name))
        cur.execute("SELECT MIN(dept_id) AS id FROM departments WHERE dept_name='Electrical'")
        department_id = cur.fetchone()["id"]
        for name, code, role in (("Ira Sharma", "DEMO-DISPATCH", "dept_head"), ("Dev Mehta", "DEMO-FIELD", "field_officer")):
            cur.execute(
                """INSERT IGNORE INTO staff (full_name,employee_code,password_hash,role,dept_id)
                   VALUES (%s,%s,%s,%s,%s)""", (name,code,bcrypt.hashpw(secrets.token_bytes(32), bcrypt.gensalt(4)).decode(),role,department_id),
            )
        cur.execute("INSERT IGNORE INTO citizens (email,display_name,is_verified) VALUES ('seed@example.test','Synthetic resident',TRUE)")
        cur.execute("SELECT citizen_id FROM citizens WHERE email='seed@example.test'")
        citizen_id = cur.fetchone()["citizen_id"]
        for code, title, category, ward, latitude, longitude, days in (
            ("DEMO-101","Streetlight out at the market crossing","light","Alpha 1, Greater Noida",28.4721,77.5060,4),
            ("DEMO-102","Waste collection missed at the community hall","waste","Sector 62, Noida",28.6210,77.3620,1),
            ("DEMO-103","Pothole at the service road entrance","road","Pari Chowk, Greater Noida",28.4651,77.5145,2),
            ("DEMO-104","Street drain blocked at the school gate","drain","Sector 137, Noida",28.5108,77.4046,1),
            ("DEMO-105","Flickering lamp on the bus stop approach","light","Sector 137, Noida",28.5040,77.4060,1),
            ("DEMO-106","Pedestrian lamp out by the public square","light","Pari Chowk, Greater Noida",28.4634,77.5131,2),
        ):
            cur.execute(
                """INSERT IGNORE INTO issues (issue_code,title,description,category_id,ward_id,ward_source,
                   citizen_id,department_id,latitude,longitude,created_at,sla_due_at,ai_needs_review)
                   SELECT %s,%s,'Synthetic demonstration report.',%s,w.ward_id,'simulated',%s,
                          (SELECT MIN(dept_id) FROM departments WHERE dept_name=%s),%s,%s,
                          DATE_SUB(NOW(),INTERVAL %s DAY),DATE_ADD(DATE_SUB(NOW(),INTERVAL %s DAY),INTERVAL w.sla_hours HOUR),TRUE
                   FROM wards w WHERE ward_name=%s ORDER BY ward_id LIMIT 1""",
                (code,title,category,citizen_id,DEPT_BY_CATEGORY[category],latitude,longitude,days,days,ward),
            )
            if cur.rowcount:
                record_event(cur, cur.lastrowid, "Reported", "reported", "system", None, "Synthetic demonstration report")
    click.echo("Demo records ready. Open /demo.")


operations_management.register_management_routes(app, get_db, require_staff, staff_scope, transaction, record_event)


@app.cli.command("process-operations")
@click.option("--watch", is_flag=True, help="Run repeatedly in a separate worker process.")
@click.option("--limit", default=50, type=click.IntRange(1, 500))
def process_operations(watch, limit):
    """Sweep SLA breaches and claim a bounded batch of SMS records."""
    while True:
        with app.app_context():
            with get_db().cursor() as cur:
                cur.execute("DELETE FROM auth_request_counts WHERE bucket < %s LIMIT 1000", (int(time.time()) // 900 - 96,))
            escalated = operations_management.escalate_due_cases(transaction, record_event, queue_sms, limit)
            messages = notification_jobs.dispatch_sms(transaction, send_sms, SMS_PROVIDER, limit) if SMS_NOTIFICATIONS_ENABLED else 0
            logger.info("operations_job escalated=%s sms_processed=%s", escalated, messages)
        if not watch:
            break
        time.sleep(30)


@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok", "service": "terrasync"}), 200


@app.get("/readyz")
def readyz():
    try:
        with get_db().cursor() as cur:
            cur.execute("SELECT escalation_level FROM issues LIMIT 1")
    except pymysql.MySQLError:
        return jsonify(status="unavailable"), 503
    return jsonify(status="ready")


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "terrasync-opening.html")


@app.get("/<path:filename>")
def static_files(filename):
    filename = posixpath.normpath(filename)
    if filename.startswith(("uploads/", ".")) or (filename == "demo.html" and not DEMO_MODE):
        abort(404)
    return send_from_directory(app.static_folder, filename)


@app.cli.command("cleanup-otps")
def cleanup_otps_cli():
    """Delete expired OTP rows. Also run opportunistically on every
    send-otp request, but wiring this into a nightly cron job (see
    README) keeps the tables tidy even on a quiet server.

    Usage: flask --app app cleanup-otps
    """
    db = get_db()
    with db.cursor() as cur:
        cleanup_expired_otps(cur)
    print("Expired citizen_otp_codes and staff_otp_codes rows removed.")


if __name__ == "__main__":
    app.run(debug=True)
