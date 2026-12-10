# CivicSync — Security & Privacy Architecture

## Implemented Controls
- **Authentication & Sessions:** Server-side UUID sessions stored in MySQL (`sessions`), `HttpOnly` cookies, `SameSite=Strict` for staff, `SameSite=Lax` for citizens, bcrypt password hashing, and HMAC-SHA256 hashed OTPs (`SECRET_KEY` required outside `development`).
- **CSRF Protection:** `verify_csrf_origin()` validates `X-CSRF-Token` double-submit header or matching `Origin`/`Referer` host on all cookie-authenticated mutating `/api/*` requests.
- **Rate Limiting:** Sliding-window `auth_rate_limits` throttling on citizen login/registration, staff login, and per-phone/per-IP OTP requests.
- **File Upload Verification:** `save_uploaded_photo()` inspects raw file magic bytes (`FF D8 FF` JPEG, `\x89PNG` PNG, `RIFF....WEBP` WEBP) alongside extension and 4 MB size limits, writing to UUID filenames locally or S3 object storage.
- **XSS Prevention:** All dynamic HTML rendering uses `CivicSync.escapeHtml()`.
- **HTTP Security Headers:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy`, and `Permissions-Policy`.
- **RBAC & Scoping:** `field_worker` and `contractor` roles can only read/update assigned work orders; `dept_head` is scoped to their department; citizens can only verify/reopen their own reports.
- **PII Protection:** `/api/public/transparency` and `/api/issues/feed` omit citizen phone numbers, emails, exact home addresses, and internal staff notes, and round public coordinates.
- **Audit Logging:** `audit_events` records state transitions, assignments, SLA adjustments, location corrections, AI overrides, and settings changes. (Note: database-level `REVOKE UPDATE, DELETE` on `audit_events` should be enforced for the production DB user.)
