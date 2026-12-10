"""CivicSync — Citizen, Staff, and Isolated Demo Role authentication routes."""

from datetime import timedelta
import hmac
import random
import string
import uuid

import bcrypt
import pymysql
from flask import Blueprint, g, jsonify, request

from civicsync.config import (
    CITIZEN_COOKIE,
    CITIZEN_SESSION_DAYS,
    DEMO_MODE_ENABLED,
    DEV_MODE,
    LOGIN_MAX_ATTEMPTS_PER_WINDOW,
    LOGIN_RATE_WINDOW_MINUTES,
    OTP_MAX_ATTEMPTS,
    OTP_MAX_SENDS_PER_IP_WINDOW,
    OTP_MAX_SENDS_PER_WINDOW,
    OTP_RATE_WINDOW_MINUTES,
    OTP_RESEND_COOLDOWN_SECONDS,
    OTP_TTL_MINUTES,
    STAFF_COOKIE,
    STAFF_SESSION_HOURS,
)
from civicsync.db import get_db
from civicsync.security import (
    check_rate_limit,
    hash_otp,
    normalize_phone,
    require_citizen,
    require_staff,
    set_session_cookie,
    utcnow,
)
from civicsync.services.audit import record_audit_event
from civicsync.services.notifications import send_sms

auth_bp = Blueprint("auth", __name__)


def _gen_otp(length=6):
    return "".join(random.SystemRandom().choices(string.digits, k=length))


def _cleanup_expired_otps(cur):
    cur.execute("DELETE FROM citizen_otp_codes WHERE expires_at < NOW()")
    cur.execute("DELETE FROM staff_otp_codes WHERE expires_at < NOW()")


@auth_bp.post("/api/citizen/send-otp")
def citizen_send_otp():
    data = request.get_json(force=True, silent=True) or {}
    phone = normalize_phone(data.get("phone", ""))
    if not phone:
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number"}), 400

    ip = request.remote_addr
    now = utcnow()
    window_start = now - timedelta(minutes=OTP_RATE_WINDOW_MINUTES)

    db = get_db()
    with db.cursor() as cur:
        _cleanup_expired_otps(cur)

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

        otp = _gen_otp()
        expires = now + timedelta(minutes=OTP_TTL_MINUTES)
        cur.execute(
            "INSERT INTO citizen_otp_codes (phone, otp_hash, ip_address, expires_at) VALUES (%s, %s, %s, %s)",
            (phone, hash_otp(otp), ip, expires),
        )

    send_sms(phone, f"Your CivicSync verification code is {otp}. It expires in {OTP_TTL_MINUTES} minutes.")
    masked = phone[:6] + "••••" + phone[-2:]
    resp = {"phone_masked": masked}
    if DEV_MODE:
        resp["dev_otp"] = otp
    return jsonify(resp), 200


@auth_bp.post("/api/citizen/verify-otp")
def citizen_verify_otp():
    data = request.get_json(force=True, silent=True) or {}
    phone = normalize_phone(data.get("phone", ""))
    otp = str(data.get("otp", "")).strip()
    display_name = (data.get("display_name") or "").strip()[:120]

    if not phone:
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number"}), 400

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT otp_id, otp_hash, attempts FROM citizen_otp_codes
               WHERE phone = %s AND consumed_at IS NULL AND expires_at > NOW()
               ORDER BY otp_id DESC LIMIT 1""",
            (phone,),
        )
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Invalid or expired code"}), 400

        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            cur.execute("UPDATE citizen_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Too many incorrect attempts. Request a new code."}), 429

        if not hmac.compare_digest(hash_otp(otp), row["otp_hash"]):
            cur.execute("UPDATE citizen_otp_codes SET attempts = attempts + 1 WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Invalid or expired code"}), 400

        cur.execute("UPDATE citizen_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
        cur.execute("SELECT citizen_id, display_name FROM citizens WHERE phone = %s", (phone,))
        citizen = cur.fetchone()
        if not citizen:
            cur.execute(
                "INSERT INTO citizens (display_name, phone, is_verified) VALUES (%s, %s, TRUE)",
                (display_name or "Citizen", phone),
            )
            citizen_id = cur.lastrowid
            cur.execute("INSERT IGNORE INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (citizen_id,))
            cname = display_name or "Citizen"
        else:
            citizen_id = citizen["citizen_id"]
            cname = citizen["display_name"]
            cur.execute("UPDATE citizens SET is_verified = TRUE WHERE citizen_id = %s", (citizen_id,))

        session_id = str(uuid.uuid4())
        expires = utcnow() + timedelta(days=CITIZEN_SESSION_DAYS)
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, citizen_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'citizen', %s, %s, %s, %s)""",
            (session_id, citizen_id, request.remote_addr, (request.headers.get("User-Agent", ""))[:500], expires),
        )
        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=citizen_id,
            actor_name=cname,
            action="citizen.login_otp",
            entity_type="citizen",
            entity_id=citizen_id,
        )

    resp = jsonify({"success": True, "citizen_id": citizen_id})
    set_session_cookie(resp, CITIZEN_COOKIE, session_id, expires, "Lax")
    return resp


@auth_bp.post("/api/citizen/register")
def citizen_register():
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get("name") or "").strip()[:120]
    email = (data.get("email") or "").strip().lower()[:255]
    raw_phone = (data.get("phone") or "").strip()
    phone = normalize_phone(raw_phone) if raw_phone else None
    password = data.get("password") or ""

    if not name or not email or not password:
        return jsonify({"error": "Name, email, and password are required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if raw_phone and not phone:
        return jsonify({"error": "Enter a valid 10-digit Indian mobile number, or leave phone blank"}), 400

    db = get_db()
    with db.cursor() as cur:
        allowed, retry = check_rate_limit(
            cur, f"cit_reg:{request.remote_addr}", request.remote_addr,
            LOGIN_MAX_ATTEMPTS_PER_WINDOW, LOGIN_RATE_WINDOW_MINUTES,
        )
        if not allowed:
            return jsonify({"error": f"Too many registration attempts. Retry in {retry}s."}), 429

    hashed_pw = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    try:
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO citizens (display_name, email, phone, password_hash, is_verified) VALUES (%s, %s, %s, %s, TRUE)",
                (name, email, phone, hashed_pw),
            )
            citizen_id = cur.lastrowid
            cur.execute("INSERT IGNORE INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (citizen_id,))
            record_audit_event(
                cur,
                actor_type="citizen",
                actor_id=citizen_id,
                actor_name=name,
                action="citizen.register",
                entity_type="citizen",
                entity_id=citizen_id,
            )
        return jsonify({"ok": True, "message": "Account created successfully"}), 201
    except pymysql.err.IntegrityError:
        return jsonify({"error": "An account with this email or phone already exists"}), 409


@auth_bp.post("/api/citizen/login-email")
def citizen_login_email():
    data = request.get_json(force=True, silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    remember = bool(data.get("remember", True))

    db = get_db()
    with db.cursor() as cur:
        allowed, retry = check_rate_limit(
            cur, f"cit_login:{request.remote_addr}:{email[:50]}", request.remote_addr,
            LOGIN_MAX_ATTEMPTS_PER_WINDOW, LOGIN_RATE_WINDOW_MINUTES,
        )
        if not allowed:
            return jsonify({"error": f"Too many login attempts. Retry in {retry}s."}), 429

        cur.execute("SELECT citizen_id, display_name, password_hash FROM citizens WHERE email = %s", (email,))
        citizen = cur.fetchone()

    if not citizen or not citizen.get("password_hash") or not bcrypt.checkpw(
        password.encode("utf-8"), citizen["password_hash"].encode("utf-8")
    ):
        return jsonify({"error": "Invalid email or password"}), 401

    session_id = str(uuid.uuid4())
    days = CITIZEN_SESSION_DAYS if remember else 1
    expires = utcnow() + timedelta(days=days)
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, citizen_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'citizen', %s, %s, %s, %s)""",
            (session_id, citizen["citizen_id"], request.remote_addr, (request.headers.get("User-Agent", ""))[:500], expires),
        )
        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=citizen["citizen_id"],
            actor_name=citizen["display_name"],
            action="citizen.login_email",
            entity_type="citizen",
            entity_id=citizen["citizen_id"],
        )

    resp = jsonify({"ok": True, "citizen_id": citizen["citizen_id"]})
    set_session_cookie(resp, CITIZEN_COOKIE, session_id, expires, "Lax")
    return resp


@auth_bp.post("/api/citizen/logout")
def citizen_logout():
    session_id = request.cookies.get(CITIZEN_COOKIE)
    if session_id:
        db = get_db()
        with db.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
    resp = jsonify({"ok": True})
    resp.delete_cookie(CITIZEN_COOKIE)
    return resp


@auth_bp.get("/api/citizen/me")
@require_citizen
def citizen_me():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT notify_status_changes, notify_officer_replies,
                      notify_nearby_incidents, notify_ward_announcements
               FROM citizen_notification_prefs WHERE citizen_id = %s""",
            (g.citizen["citizen_id"],),
        )
        prefs = cur.fetchone() or {
            "notify_status_changes": True,
            "notify_officer_replies": True,
            "notify_nearby_incidents": False,
            "notify_ward_announcements": True,
        }
    out = dict(g.citizen)
    out["notification_prefs"] = {k: bool(v) for k, v in prefs.items()}
    return jsonify(out)


@auth_bp.patch("/api/citizen/me")
@require_citizen
def citizen_update_me():
    data = request.get_json(force=True, silent=True) or {}
    db = get_db()
    fields = []
    values = []

    if "display_name" in data:
        display_name = (data.get("display_name") or "").strip()[:120]
        if not display_name:
            return jsonify({"error": "Display name cannot be empty"}), 400
        fields.append("display_name = %s")
        values.append(display_name)

    if "home_ward_id" in data:
        home_ward_id = data.get("home_ward_id")
        if home_ward_id is not None and home_ward_id != "":
            with db.cursor() as cur:
                cur.execute("SELECT ward_id FROM wards WHERE ward_id = %s", (home_ward_id,))
                if not cur.fetchone():
                    return jsonify({"error": "Invalid ward"}), 400
        else:
            home_ward_id = None
        fields.append("home_ward_id = %s")
        values.append(home_ward_id)

    if "preferred_lang" in data:
        lang = (data.get("preferred_lang") or "en").strip().lower()
        if lang not in ("en", "hi"):
            return jsonify({"error": "Unsupported language"}), 400
        fields.append("preferred_lang = %s")
        values.append(lang)

    prefs = data.get("notification_prefs")
    with db.cursor() as cur:
        if fields:
            values.append(g.citizen["citizen_id"])
            cur.execute(f"UPDATE citizens SET {', '.join(fields)} WHERE citizen_id = %s", values)

        if isinstance(prefs, dict):
            cur.execute("INSERT IGNORE INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (g.citizen["citizen_id"],))
            p_fields = []
            p_vals = []
            for key in ("notify_status_changes", "notify_officer_replies", "notify_nearby_incidents", "notify_ward_announcements"):
                if key in prefs:
                    p_fields.append(f"{key} = %s")
                    p_vals.append(bool(prefs[key]))
            if p_fields:
                p_vals.append(g.citizen["citizen_id"])
                cur.execute(
                    f"UPDATE citizen_notification_prefs SET {', '.join(p_fields)} WHERE citizen_id = %s",
                    p_vals,
                )

        if not fields and not isinstance(prefs, dict):
            return jsonify({"error": "Nothing to update"}), 400

        cur.execute(
            "SELECT citizen_id, display_name, phone, email, home_ward_id, points, preferred_lang FROM citizens WHERE citizen_id = %s",
            (g.citizen["citizen_id"],),
        )
        updated = cur.fetchone()
    return jsonify(updated)


# ---------------------------------------------------------------------------
# Staff auth
# ---------------------------------------------------------------------------
@auth_bp.post("/api/staff/login")
def staff_login():
    data = request.get_json(force=True, silent=True) or {}
    employee_code = (data.get("employee_code") or "").strip()
    password = data.get("password") or ""

    db = get_db()
    with db.cursor() as cur:
        allowed, retry = check_rate_limit(
            cur, f"staff_login:{request.remote_addr}:{employee_code[:30]}", request.remote_addr,
            LOGIN_MAX_ATTEMPTS_PER_WINDOW, LOGIN_RATE_WINDOW_MINUTES,
        )
        if not allowed:
            return jsonify({"error": f"Too many login attempts. Retry in {retry}s."}), 429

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
        _cleanup_expired_otps(cur)

        cur.execute("SELECT created_at FROM staff_otp_codes WHERE staff_id = %s ORDER BY otp_id DESC LIMIT 1", (staff_id,))
        last = cur.fetchone()
        if last and (now - last["created_at"]).total_seconds() < OTP_RESEND_COOLDOWN_SECONDS:
            wait = OTP_RESEND_COOLDOWN_SECONDS - int((now - last["created_at"]).total_seconds())
            return jsonify({"error": f"Please wait {wait}s before requesting another code"}), 429

        cur.execute("SELECT COUNT(*) AS n FROM staff_otp_codes WHERE staff_id = %s AND created_at > %s", (staff_id, window_start))
        if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_WINDOW:
            return jsonify({"error": "Too many codes requested for this account."}), 429

        if ip:
            cur.execute("SELECT COUNT(*) AS n FROM staff_otp_codes WHERE ip_address = %s AND created_at > %s", (ip, window_start))
            if cur.fetchone()["n"] >= OTP_MAX_SENDS_PER_IP_WINDOW:
                return jsonify({"error": "Too many codes requested."}), 429

        otp = _gen_otp()
        expires = now + timedelta(minutes=OTP_TTL_MINUTES)
        cur.execute(
            "INSERT INTO staff_otp_codes (staff_id, otp_hash, ip_address, expires_at) VALUES (%s, %s, %s, %s)",
            (staff_id, hash_otp(otp), ip, expires),
        )

    send_sms(staff["phone"] or "+910000000000", f"Your CivicSync staff verification code is {otp}.")
    resp = {"staff_id": staff["staff_id"], "requires_otp": True, "role": staff["role"]}
    if DEV_MODE:
        resp["dev_otp"] = otp
    return jsonify(resp)


@auth_bp.post("/api/staff/verify-otp")
def staff_verify_otp():
    data = request.get_json(force=True, silent=True) or {}
    staff_id = data.get("staff_id")
    otp = str(data.get("otp", "")).strip()

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT otp_id, otp_hash, attempts FROM staff_otp_codes
               WHERE staff_id = %s AND consumed_at IS NULL AND expires_at > NOW()
               ORDER BY otp_id DESC LIMIT 1""",
            (staff_id,),
        )
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Invalid or expired code"}), 401

        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            cur.execute("UPDATE staff_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Too many incorrect attempts."}), 429

        if not hmac.compare_digest(hash_otp(otp), row["otp_hash"]):
            cur.execute("UPDATE staff_otp_codes SET attempts = attempts + 1 WHERE otp_id = %s", (row["otp_id"],))
            return jsonify({"error": "Invalid or expired code"}), 401

        cur.execute("UPDATE staff_otp_codes SET consumed_at = NOW() WHERE otp_id = %s", (row["otp_id"],))
        cur.execute("SELECT full_name, role FROM staff WHERE staff_id = %s", (staff_id,))
        st = cur.fetchone()

        session_id = str(uuid.uuid4())
        expires = utcnow() + timedelta(hours=STAFF_SESSION_HOURS)
        cur.execute(
            """INSERT INTO sessions (session_id, actor_type, staff_id, ip_address, user_agent, expires_at)
               VALUES (%s, 'staff', %s, %s, %s, %s)""",
            (session_id, staff_id, request.remote_addr, (request.headers.get("User-Agent", ""))[:500], expires),
        )
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=staff_id,
            actor_name=st["full_name"] if st else None,
            action="staff.login",
            entity_type="staff",
            entity_id=staff_id,
        )

    resp = jsonify({"ok": True, "role": st["role"] if st else None})
    set_session_cookie(resp, STAFF_COOKIE, session_id, expires, "Strict")
    return resp


@auth_bp.post("/api/staff/logout")
def staff_logout():
    session_id = request.cookies.get(STAFF_COOKIE)
    if session_id:
        db = get_db()
        with db.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
    resp = jsonify({"ok": True})
    resp.delete_cookie(STAFF_COOKIE)
    return resp


@auth_bp.get("/api/staff/me")
@require_staff()
def staff_me():
    return jsonify(g.staff)


# ---------------------------------------------------------------------------
# Isolated Demo Environment Role Switcher (only when DEMO_MODE_ENABLED=true)
# ---------------------------------------------------------------------------
@auth_bp.get("/api/demo/roles")
def demo_roles():
    if not DEMO_MODE_ENABLED:
        return jsonify({"enabled": False, "roles": []}), 200
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT citizen_id, display_name, email, home_ward_id FROM citizens WHERE email LIKE 'demo.%@civicsync.demo' ORDER BY citizen_id LIMIT 2")
        demo_citizens = cur.fetchall()
        cur.execute(
            """SELECT s.staff_id, s.full_name, s.employee_code, s.role, d.dept_name, w.ward_name
               FROM staff s
               LEFT JOIN departments d ON d.dept_id = s.dept_id
               LEFT JOIN wards w ON w.ward_id = s.ward_id
               WHERE s.employee_code LIKE 'DEMO-%' AND s.is_active = TRUE
               ORDER BY s.staff_id"""
        )
        demo_staff = cur.fetchall()
    return jsonify({"enabled": True, "citizens": demo_citizens, "staff": demo_staff})


@auth_bp.post("/api/demo/switch")
def demo_switch():
    if not DEMO_MODE_ENABLED:
        return jsonify({"error": "Demo role switching is disabled in production mode"}), 403
    data = request.get_json(force=True, silent=True) or {}
    target_type = data.get("actor_type")
    db = get_db()

    if target_type == "citizen":
        cid = data.get("citizen_id")
        with db.cursor() as cur:
            if cid:
                cur.execute("SELECT citizen_id, display_name FROM citizens WHERE citizen_id = %s AND email LIKE %s", (cid, "demo.%@civicsync.demo"))
            else:
                cur.execute("SELECT citizen_id, display_name FROM citizens WHERE email LIKE 'demo.%@civicsync.demo' ORDER BY citizen_id LIMIT 1")
            cit = cur.fetchone()
            if not cit:
                return jsonify({"error": "Demo citizen account not seeded. Run seed_data.py."}), 404
            sid = str(uuid.uuid4())
            expires = utcnow() + timedelta(days=1)
            cur.execute(
                "INSERT INTO sessions (session_id, actor_type, citizen_id, ip_address, user_agent, expires_at) VALUES (%s, 'citizen', %s, %s, 'CivicSync-Demo', %s)",
                (sid, cit["citizen_id"], request.remote_addr, expires),
            )
            record_audit_event(
                cur,
                actor_type="demo",
                actor_id=cit["citizen_id"],
                actor_name=cit["display_name"],
                action="demo.switch_citizen",
                entity_type="citizen",
                entity_id=cit["citizen_id"],
            )
        resp = jsonify({"ok": True, "actor_type": "citizen", "redirect": "/citizen"})
        set_session_cookie(resp, CITIZEN_COOKIE, sid, expires, "Lax")
        return resp

    if target_type == "staff":
        role = data.get("role")
        emp_code = data.get("employee_code")
        with db.cursor() as cur:
            if emp_code:
                cur.execute("SELECT staff_id, full_name, role FROM staff WHERE employee_code = %s AND employee_code LIKE %s AND is_active = TRUE", (emp_code, "DEMO-%"))
            elif role:
                cur.execute("SELECT staff_id, full_name, role FROM staff WHERE role = %s AND employee_code LIKE %s AND is_active = TRUE LIMIT 1", (role, "DEMO-%"))
            else:
                cur.execute("SELECT staff_id, full_name, role FROM staff WHERE employee_code LIKE 'DEMO-%' AND is_active = TRUE LIMIT 1")
            st = cur.fetchone()
            if not st:
                return jsonify({"error": "Demo staff account not seeded. Run seed_data.py."}), 404
            sid = str(uuid.uuid4())
            expires = utcnow() + timedelta(hours=8)
            cur.execute(
                "INSERT INTO sessions (session_id, actor_type, staff_id, ip_address, user_agent, expires_at) VALUES (%s, 'staff', %s, %s, 'CivicSync-Demo', %s)",
                (sid, st["staff_id"], request.remote_addr, expires),
            )
            record_audit_event(
                cur,
                actor_type="demo",
                actor_id=st["staff_id"],
                actor_name=st["full_name"],
                action="demo.switch_staff",
                entity_type="staff",
                entity_id=st["staff_id"],
                new_value={"role": st["role"]},
            )
        redirect_map = {
            "field_worker": "/field",
            "field_officer": "/field",
        }
        dest = redirect_map.get(st["role"], "/command")
        resp = jsonify({"ok": True, "actor_type": "staff", "role": st["role"], "redirect": dest})
        set_session_cookie(resp, STAFF_COOKIE, sid, expires, "Strict")
        return resp

    return jsonify({"error": "Invalid actor_type; use 'citizen' or 'staff'"}), 400
