"""CivicSync — event-driven notification center & SMS delivery."""

import base64
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request

from civicsync.config import (
    SMS_NOTIFICATIONS_ENABLED,
    SMS_PROVIDER,
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    TWILIO_FROM,
    TWILIO_MESSAGING_SERVICE_SID,
)
from civicsync.db import connect_mysql

logger = logging.getLogger("civicsync.notifications")

SEVERITY_LABEL = {"high": "High", "med": "Medium", "low": "Low", "critical": "Critical"}
STATUS_LABEL = {
    "Reported": "Reported",
    "Under Review": "Under Review",
    "Accepted": "Accepted",
    "Acknowledged": "Acknowledged",
    "Assigned": "Assigned",
    "In Progress": "In Progress",
    "InProgress": "In Progress",
    "Awaiting Verification": "Awaiting Verification",
    "Resolved": "Resolved",
    "Verified": "Verified",
    "Reopened": "Reopened",
    "Escalated": "Escalated",
    "Blocked": "Blocked",
    "Rejected": "Rejected",
    "Duplicate": "Duplicate",
    "Cancelled": "Cancelled",
}


def _send_twilio(phone, message):
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN or not (TWILIO_FROM or TWILIO_MESSAGING_SERVICE_SID):
        raise RuntimeError("Twilio is not configured")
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
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Twilio HTTP {e.code}: {e.read().decode(errors='replace')[:200]}")


def send_sms(phone, message):
    if SMS_PROVIDER == "console":
        print(f"[DEV SMS to {phone}]: {message}")
    elif SMS_PROVIDER == "twilio":
        _send_twilio(phone, message)
    else:
        raise NotImplementedError("Set SMS_PROVIDER=twilio or console")


def build_sms_text(event, code, category, severity, detail):
    ref = f"#{code}"
    if event == "received":
        msg = f"CivicSync: Your report {ref} has been received."
        if category:
            msg += f" Category: {category}."
        msg += f" Priority: {SEVERITY_LABEL.get(severity, 'Medium')}."
        if detail:
            msg += f" Routed to {detail}."
        return msg
    if event == "assigned":
        return f"CivicSync: Report {ref} has been assigned to {detail or 'a municipal crew'}."
    label = STATUS_LABEL.get(detail, detail)
    if detail in ("Resolved", "Awaiting Verification"):
        return f"CivicSync: Work on {ref} is complete and awaiting your verification in the CivicSync app."
    if detail == "Reopened":
        return f"CivicSync: Report {ref} has been reopened for follow-up inspection."
    return f"CivicSync: Report {ref} is now {label}."


def _deliver_sms_async(log_id, phone, message):
    def run():
        status, err = "sent", None
        try:
            send_sms(phone, message)
        except Exception as e:
            status, err = "failed", str(e)[:500]
            logger.warning("SMS to %s failed: %s", phone, err)
        try:
            conn = connect_mysql(autocommit=True)
            try:
                with conn.cursor() as cur:
                    cur.execute("UPDATE sms_log SET status = %s, error = %s WHERE log_id = %s", (status, err, log_id))
            finally:
                conn.close()
        except Exception:
            logger.exception("Could not update sms_log %s", log_id)

    threading.Thread(target=run, daemon=True).start()


def create_in_app_notification(
    cur,
    *,
    recipient_type,
    recipient_id,
    event_type,
    title,
    body,
    issue_id=None,
    work_order_id=None,
    dedup_key=None,
):
    """Insert an idempotent in-app notification (ignores duplicate dedup_key)."""
    if not recipient_id:
        return
    try:
        cur.execute(
            """INSERT IGNORE INTO notifications
               (recipient_type, recipient_id, issue_id, work_order_id, event_type, title, body, channel, dedup_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 'in_app', %s)""",
            (recipient_type, recipient_id, issue_id, work_order_id, event_type, title[:200], body, dedup_key),
        )
    except Exception:
        logger.exception("Failed creating notification for %s:%s", recipient_type, recipient_id)


def notify_citizen(cur, issue_id, event, detail=None, work_order_id=None, dedup_suffix=None):
    """Best-effort citizen notification: writes in-app notification + optional SMS."""
    try:
        cur.execute(
            """SELECT i.issue_code, i.title, i.severity, c.citizen_id, c.phone, cat.category_name,
                      COALESCE(p.notify_status_changes, TRUE) AS wants_sms
               FROM issues i
               JOIN citizens c ON c.citizen_id = i.citizen_id
               LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
               LEFT JOIN citizen_notification_prefs p ON p.citizen_id = c.citizen_id
               WHERE i.issue_id = %s""",
            (issue_id,),
        )
        row = cur.fetchone()
        if not row:
            return
        log_event = detail if event == "status" else event
        message = build_sms_text(event, row["issue_code"], row["category_name"], row["severity"], detail)

        # In-app notification for reporter
        dedup = f"cit:{row['citizen_id']}:iss:{issue_id}:{log_event}:{dedup_suffix}" if dedup_suffix else None
        create_in_app_notification(
            cur,
            recipient_type="citizen",
            recipient_id=row["citizen_id"],
            issue_id=issue_id,
            work_order_id=work_order_id,
            event_type=str(log_event)[:50],
            title=f"{row['issue_code']} · {STATUS_LABEL.get(detail, event.title())}",
            body=message,
            dedup_key=dedup,
        )

        # Also notify followers on status updates
        if event == "status" and detail in ("In Progress", "InProgress", "Awaiting Verification", "Resolved", "Reopened"):
            cur.execute("SELECT citizen_id FROM issue_followers WHERE issue_id = %s AND citizen_id <> %s", (issue_id, row["citizen_id"]))
            for f_row in cur.fetchall():
                f_dedup = f"fol:{f_row['citizen_id']}:iss:{issue_id}:{log_event}:{dedup_suffix}" if dedup_suffix else None
                create_in_app_notification(
                    cur,
                    recipient_type="citizen",
                    recipient_id=f_row["citizen_id"],
                    issue_id=issue_id,
                    work_order_id=work_order_id,
                    event_type="followed_update",
                    title=f"Followed issue {row['issue_code']} updated",
                    body=f"\"{row['title']}\" is now {STATUS_LABEL.get(detail, detail)}.",
                    dedup_key=f_dedup,
                )

        if not SMS_NOTIFICATIONS_ENABLED:
            return

        skip = None
        if not row["phone"]:
            skip = "citizen has no phone number"
        elif not row["wants_sms"]:
            skip = "citizen turned off status notifications"

        cur.execute(
            """INSERT INTO sms_log (issue_id, citizen_id, event, phone, message, status, error)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (
                issue_id,
                row["citizen_id"],
                str(log_event)[:30],
                row["phone"],
                message[:500],
                "skipped" if skip else "queued",
                skip,
            ),
        )
        if not skip:
            _deliver_sms_async(cur.lastrowid, row["phone"], message)
    except Exception:
        logger.exception("Notification failed for issue %s (%s)", issue_id, event)
