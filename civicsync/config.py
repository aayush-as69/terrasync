"""CivicSync — centralized configuration & domain constants."""

import os
from dotenv import load_dotenv

load_dotenv()

DEV_MODE = os.environ.get("FLASK_DEBUG", "0") == "1" or os.environ.get("FLASK_ENV") == "development"
DEFAULT_DEV_SECRET = "dev-secret-change-me"


def resolve_secret_key():
    key = os.environ.get("SECRET_KEY")
    if not key:
        if DEV_MODE:
            return DEFAULT_DEV_SECRET
        raise RuntimeError(
            "SECRET_KEY is not set. Set a long random SECRET_KEY before running outside development."
        )
    if key == DEFAULT_DEV_SECRET and not DEV_MODE:
        raise RuntimeError(
            "SECRET_KEY is still set to the placeholder dev value. Set a real, random SECRET_KEY."
        )
    return key


SECRET_KEY = resolve_secret_key()


def get_db_config():
    return dict(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", 3306)),
        user=os.environ.get("DB_USER", "terrasync_app"),
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ.get("DB_NAME", "terrasync"),
        autocommit=True,
    )


CITIZEN_COOKIE = "terrasync_session"
STAFF_COOKIE = "terrasync_admin_session"
CSRF_COOKIE = "civicsync_csrf"

CITIZEN_SESSION_DAYS = 30
STAFF_SESSION_HOURS = 12
OTP_TTL_MINUTES = 5
OTP_RESEND_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
OTP_MAX_SENDS_PER_WINDOW = 5
OTP_MAX_SENDS_PER_IP_WINDOW = 10
OTP_RATE_WINDOW_MINUTES = 15

LOGIN_MAX_ATTEMPTS_PER_WINDOW = 10
LOGIN_RATE_WINDOW_MINUTES = 15

ALLOWED_PHOTO_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
MAX_PHOTO_BYTES = 4 * 1024 * 1024  # 4 MB
MAX_PHOTOS_PER_SUBMISSION = 5
UPLOAD_SUBDIR = "uploads/issues"

IS_VERCEL = os.environ.get("VERCEL", "").lower() == "1"
S3_BUCKET = os.environ.get("S3_BUCKET", "").strip()
S3_REGION = os.environ.get("S3_REGION", "auto").strip()
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "").strip() or None
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "").strip()
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "").strip()
S3_PUBLIC_BASE_URL = os.environ.get("S3_PUBLIC_BASE_URL", "").strip().rstrip("/")

_cookie_secure_env = os.environ.get("COOKIE_SECURE")
COOKIE_SECURE = (_cookie_secure_env.lower() == "true") if _cookie_secure_env is not None else (not DEV_MODE)

GEMINI_ENABLED = os.environ.get("GEMINI_ENABLED", "true").lower() == "true"
AI_AUTO_ASSIGN = os.environ.get("AI_AUTO_ASSIGN", "true").lower() == "true"
AI_MAX_PER_CITIZEN_PER_HOUR = int(os.environ.get("AI_MAX_PER_CITIZEN_PER_HOUR", 15))
DUPLICATE_RADIUS_METERS = int(os.environ.get("DUPLICATE_RADIUS_METERS", 350))

SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "console" if DEV_MODE else "").strip().lower()
SMS_NOTIFICATIONS_ENABLED = os.environ.get("SMS_NOTIFICATIONS_ENABLED", "true").lower() == "true"
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM = os.environ.get("TWILIO_FROM", "").strip()
TWILIO_MESSAGING_SERVICE_SID = os.environ.get("TWILIO_MESSAGING_SERVICE_SID", "").strip()

DEMO_MODE_ENABLED = os.environ.get("CIVICSYNC_DEMO_MODE", "true" if DEV_MODE else "false").lower() == "true"

# Canonical department mapping for all 12 supported civic categories
DEPT_BY_CATEGORY = {
    "pothole": "Roads",
    "road": "Roads",
    "light": "Electrical",
    "water": "Water",
    "drain": "Drainage & Stormwater",
    "waste": "Sanitation",
    "dump": "Sanitation",
    "air": "Health & Enforcement",
    "infra": "Public Works",
    "green": "Parks",
    "flood": "Drainage & Stormwater",
    "sanitation": "Sanitation",
}

# Fallback department names if DB uses the original 6-department subset
DEPT_FALLBACK_MAP = {
    "Drainage & Stormwater": "Roads",
    "Public Works": "Roads",
}

# Role hierarchy & aliases
# Canonical roles: field_worker, supervisor, dept_head, municipal_admin, auditor, contractor, urban_planner
ROLE_ALIASES = {
    "field_officer": "field_worker",
    "super_admin": "municipal_admin",
}

STAFF_ADMIN_ROLES = {"municipal_admin", "super_admin"}
STAFF_SUPERVISOR_ROLES = {"supervisor", "dept_head", "municipal_admin", "super_admin"}
STAFF_ALL_ROLES = {
    "field_worker", "field_officer", "supervisor", "dept_head",
    "municipal_admin", "super_admin", "auditor", "contractor", "urban_planner",
}

# Synthetic demonstration ward polygons & centers for Noida / Greater Noida
# Explicitly marked as synthetic/demonstration boundaries (is_synthetic_boundary=True)
DEMONSTRATION_WARDS = [
    {
        "ward_code": "W-S18",
        "ward_name": "Sector 18, Noida",
        "zone_code": "Z-NOIDA-W",
        "zone_name": "Noida West Zone",
        "sla_hours": 48,
        "center_lat": 28.5701,
        "center_lng": 77.3260,
        "polygon": [
            [28.5820, 77.3140], [28.5820, 77.3380],
            [28.5580, 77.3380], [28.5580, 77.3140], [28.5820, 77.3140],
        ],
    },
    {
        "ward_code": "W-S62",
        "ward_name": "Sector 62, Noida",
        "zone_code": "Z-NOIDA-N",
        "zone_name": "Noida North Zone",
        "sla_hours": 48,
        "center_lat": 28.6229,
        "center_lng": 77.3640,
        "polygon": [
            [28.6360, 77.3500], [28.6360, 77.3790],
            [28.6090, 77.3790], [28.6090, 77.3500], [28.6360, 77.3500],
        ],
    },
    {
        "ward_code": "W-S137",
        "ward_name": "Sector 137, Noida",
        "zone_code": "Z-NOIDA-S",
        "zone_name": "Noida Expressway Zone",
        "sla_hours": 48,
        "center_lat": 28.5109,
        "center_lng": 77.4035,
        "polygon": [
            [28.5280, 77.3860], [28.5280, 77.4200],
            [28.4940, 77.4200], [28.4940, 77.3860], [28.5280, 77.3860],
        ],
    },
    {
        "ward_code": "W-PC",
        "ward_name": "Pari Chowk, Greater Noida",
        "zone_code": "Z-GN-C",
        "zone_name": "Greater Noida Central Zone",
        "sla_hours": 48,
        "center_lat": 28.4653,
        "center_lng": 77.5109,
        "polygon": [
            [28.4750, 77.4980], [28.4750, 77.5260],
            [28.4520, 77.5260], [28.4520, 77.4980], [28.4750, 77.4980],
        ],
    },
    {
        "ward_code": "W-A1",
        "ward_name": "Alpha 1, Greater Noida",
        "zone_code": "Z-GN-C",
        "zone_name": "Greater Noida Central Zone",
        "sla_hours": 72,
        "center_lat": 28.4780,
        "center_lng": 77.4980,
        "polygon": [
            [28.4920, 77.4840], [28.4920, 77.5160],
            [28.4750, 77.5160], [28.4750, 77.4840], [28.4920, 77.4840],
        ],
    },
]
