"""CivicSync — Security, CSRF, RBAC, rate limiting, and verified image uploads."""

import hmac
import hashlib
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import g, jsonify, request

from civicsync.config import (
    ALLOWED_PHOTO_EXTENSIONS,
    CITIZEN_COOKIE,
    COOKIE_SECURE,
    CSRF_COOKIE,
    IS_VERCEL,
    MAX_PHOTO_BYTES,
    ROLE_ALIASES,
    S3_ACCESS_KEY_ID,
    S3_BUCKET,
    S3_ENDPOINT_URL,
    S3_PUBLIC_BASE_URL,
    S3_REGION,
    S3_SECRET_ACCESS_KEY,
    SECRET_KEY,
    STAFF_COOKIE,
    UPLOAD_SUBDIR,
)
from civicsync.db import get_db

logger = logging.getLogger("civicsync.security")

INDIAN_MOBILE_RE = re.compile(r"^[6-9]\d{9}$")


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_phone(raw):
    """Normalize to +91XXXXXXXXXX for a valid 10-digit Indian mobile number."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if not INDIAN_MOBILE_RE.match(digits):
        return None
    return "+91" + digits


def hash_otp(otp):
    return hmac.new(SECRET_KEY.encode(), str(otp).encode(), hashlib.sha256).hexdigest()


def normalize_role(role):
    return ROLE_ALIASES.get(role, role)


def role_matches(actual_role, allowed_roles):
    if not allowed_roles:
        return True
    norm_actual = normalize_role(actual_role)
    norm_allowed = {normalize_role(r) for r in allowed_roles}
    return actual_role in allowed_roles or norm_actual in norm_allowed


def set_session_cookie(resp, name, session_id, expires, samesite):
    resp.set_cookie(
        name,
        session_id,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=samesite,
        expires=expires,
    )
    # Also ensure a readable CSRF cookie is set for double-submit protection
    if not request.cookies.get(CSRF_COOKIE):
        csrf_val = uuid.uuid4().hex
        resp.set_cookie(
            CSRF_COOKIE,
            csrf_val,
            httponly=False,
            secure=COOKIE_SECURE,
            samesite="Lax",
            expires=expires,
        )


def apply_security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault(
        "Permissions-Policy",
        "geolocation=(self), microphone=(self), camera=(self)",
    )
    return resp


def verify_csrf_origin():
    """Enforce Same-Origin / CSRF check on mutating API calls using session cookies."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if not request.path.startswith("/api/"):
        return None

    has_session_cookie = bool(
        request.cookies.get(CITIZEN_COOKIE) or request.cookies.get(STAFF_COOKIE)
    )
    if not has_session_cookie:
        return None

    # Allow explicit double-submit CSRF token if provided
    csrf_cookie = request.cookies.get(CSRF_COOKIE)
    csrf_header = request.headers.get("X-CSRF-Token")
    if csrf_cookie and csrf_header and hmac.compare_digest(csrf_cookie, csrf_header):
        return None

    # Validate Origin or Referer matches Host when present
    origin = request.headers.get("Origin")
    referer = request.headers.get("Referer")
    host = request.host
    if origin:
        # e.g. http://127.0.0.1:5000 -> 127.0.0.1:5000
        origin_host = origin.split("://", 1)[-1].split("/", 1)[0]
        if origin_host != host:
            return jsonify({"error": "Cross-origin request blocked (CSRF protection)"}), 403
    elif referer:
        ref_host = referer.split("://", 1)[-1].split("/", 1)[0]
        if ref_host != host:
            return jsonify({"error": "Cross-origin referer blocked (CSRF protection)"}), 403
    else:
        # If neither Origin nor Referer is sent on a cookie-authenticated request,
        # require XMLHttpRequest or JSON/multipart content type (blocks plain HTML form CSRF).
        ct = (request.content_type or "").lower()
        if ct.startswith("application/x-www-form-urlencoded") or ct.startswith("text/plain"):
            return jsonify({"error": "Missing CSRF origin or token"}), 403
    return None


def check_rate_limit(cur, bucket_key, ip_address, max_attempts, window_minutes):
    """Sliding-window DB rate limiter. Returns (allowed: bool, retry_after_sec: int)."""
    now = utcnow()
    window_start = now - timedelta(minutes=window_minutes)
    cur.execute(
        "DELETE FROM auth_rate_limits WHERE attempted_at < %s",
        (now - timedelta(hours=24),),
    )
    cur.execute(
        "SELECT COUNT(*) AS n, MIN(attempted_at) AS oldest FROM auth_rate_limits "
        "WHERE bucket_key = %s AND attempted_at > %s",
        (bucket_key, window_start),
    )
    row = cur.fetchone()
    if row and row["n"] >= max_attempts:
        oldest = row["oldest"] or now
        retry_after = max(1, int(window_minutes * 60 - (now - oldest).total_seconds()))
        return False, retry_after
    cur.execute(
        "INSERT INTO auth_rate_limits (bucket_key, ip_address, attempted_at) VALUES (%s, %s, %s)",
        (bucket_key, ip_address, now),
    )
    return True, 0


class PhotoUploadError(ValueError):
    """Raised for invalid file uploads; safe to display to end-users."""


def detect_image_format(header_bytes):
    """Inspect magic bytes so spoofed extensions (e.g. HTML named .jpg) are rejected."""
    if not header_bytes or len(header_bytes) < 12:
        return None
    if header_bytes[:3] == b"\xff\xd8\xff":
        return "jpg"
    if header_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if header_bytes[:4] == b"RIFF" and header_bytes[8:12] == b"WEBP":
        return "webp"
    return None


def save_uploaded_photo(file_storage, static_folder, subdir=UPLOAD_SUBDIR):
    """Validate magic bytes + size + extension and persist an uploaded photo.

    Returns (url, raw_bytes, detected_ext) or (None, None, None) if empty.
    """
    if not file_storage or not file_storage.filename:
        return None, None, None

    if "." not in file_storage.filename:
        raise PhotoUploadError("Photo must be a JPG, PNG, or WEBP image")
    ext = file_storage.filename.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise PhotoUploadError("Photo must be a JPG, PNG, or WEBP image")

    file_storage.stream.seek(0)
    raw = file_storage.stream.read(MAX_PHOTO_BYTES + 1)
    file_storage.stream.seek(0)

    if len(raw) == 0:
        raise PhotoUploadError("Uploaded photo is empty")
    if len(raw) > MAX_PHOTO_BYTES:
        raise PhotoUploadError("Photo must be under 4 MB")

    detected_ext = detect_image_format(raw[:16])
    if not detected_ext:
        raise PhotoUploadError("Invalid image file content; only valid JPG, PNG, or WEBP images are allowed")

    # Normalize stored extension to the detected real image format
    filename = f"{uuid.uuid4().hex}.{detected_ext}"

    if IS_VERCEL:
        if not all((S3_BUCKET, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY, S3_PUBLIC_BASE_URL)):
            raise PhotoUploadError("Object storage is not configured for serverless deployment.")
        try:
            import boto3

            client = boto3.client(
                "s3",
                region_name=S3_REGION,
                endpoint_url=S3_ENDPOINT_URL,
                aws_access_key_id=S3_ACCESS_KEY_ID,
                aws_secret_access_key=S3_SECRET_ACCESS_KEY,
            )
            key = f"{subdir}/{filename}"
            content_type = {
                "jpg": "image/jpeg",
                "png": "image/png",
                "webp": "image/webp",
            }[detected_ext]
            client.put_object(Bucket=S3_BUCKET, Key=key, Body=raw, ContentType=content_type)
            return f"{S3_PUBLIC_BASE_URL}/{key}", raw, detected_ext
        except PhotoUploadError:
            raise
        except Exception as exc:
            logger.exception("Object storage upload failed")
            raise PhotoUploadError("Photo storage temporarily unavailable.") from exc

    target_dir = os.path.join(static_folder, *subdir.split("/"))
    os.makedirs(target_dir, exist_ok=True)
    with open(os.path.join(target_dir, filename), "wb") as f:
        f.write(raw)
    return f"/{subdir}/{filename}", raw, detected_ext


def load_citizen_from_cookie(cur):
    sid = request.cookies.get(CITIZEN_COOKIE)
    if not sid:
        return None
    cur.execute(
        """SELECT c.citizen_id, c.display_name, c.phone, c.email, c.home_ward_id,
                  c.points, c.preferred_lang
           FROM sessions s
           JOIN citizens c ON c.citizen_id = s.citizen_id
           WHERE s.session_id = %s AND s.actor_type = 'citizen' AND s.expires_at > NOW()""",
        (sid,),
    )
    return cur.fetchone()


def load_staff_from_cookie(cur):
    sid = request.cookies.get(STAFF_COOKIE)
    if not sid:
        return None
    cur.execute(
        """SELECT s.staff_id, s.full_name, s.role, s.dept_id, s.ward_id,
                  s.employee_code, s.duty_status, s.is_contractor, s.contractor_org,
                  s.preferred_lang, d.dept_name, w.ward_name
           FROM sessions ses
           JOIN staff s ON s.staff_id = ses.staff_id
           LEFT JOIN departments d ON d.dept_id = s.dept_id
           LEFT JOIN wards w ON w.ward_id = s.ward_id
           WHERE ses.session_id = %s AND ses.actor_type = 'staff'
             AND ses.expires_at > NOW() AND s.is_active = TRUE""",
        (sid,),
    )
    staff = cur.fetchone()
    if staff:
        staff["canonical_role"] = normalize_role(staff["role"])
    return staff


def require_citizen(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        db = get_db()
        with db.cursor() as cur:
            citizen = load_citizen_from_cookie(cur)
        if not citizen:
            return jsonify({"error": "Authentication required"}), 401
        g.citizen = citizen
        return f(*args, **kwargs)

    return wrapper


def require_staff(roles=None):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            db = get_db()
            with db.cursor() as cur:
                staff = load_staff_from_cookie(cur)
            if not staff:
                return jsonify({"error": "Staff authentication required"}), 401
            if roles and not role_matches(staff["role"], roles):
                return jsonify({"error": "Insufficient permissions for this action"}), 403
            g.staff = staff
            return f(*args, **kwargs)

        return wrapper

    return decorator


def require_any_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        db = get_db()
        with db.cursor() as cur:
            staff = load_staff_from_cookie(cur)
            citizen = load_citizen_from_cookie(cur) if not staff else None
        if not staff and not citizen:
            return jsonify({"error": "Authentication required"}), 401
        g.staff = staff
        g.citizen = citizen
        return f(*args, **kwargs)

    return wrapper
