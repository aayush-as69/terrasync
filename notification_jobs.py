"""Durable SMS dispatch with explicit handling of ambiguous delivery."""

import urllib.error


def dispatch_sms(transaction, send, provider, limit):
    processed = 0
    for _ in range(limit):
        with transaction() as cur:
            cur.execute(
                """SELECT l.log_id,l.phone,l.message,l.attempts,
                          COALESCE(p.notify_status_changes,TRUE) AS wants_sms
                   FROM sms_log l LEFT JOIN citizen_notification_prefs p ON p.citizen_id=l.citizen_id
                   WHERE l.status IN ('queued','retry') AND l.next_attempt_at <= NOW()
                   ORDER BY l.next_attempt_at,l.log_id LIMIT 1 FOR UPDATE SKIP LOCKED"""
            )
            job = cur.fetchone()
            if not job:
                break
            cur.execute(
                """UPDATE sms_log SET status=%s,attempts=attempts+1,attempted_at=NOW() WHERE log_id=%s""",
                ("sending" if job["wants_sms"] else "skipped", job["log_id"]),
            )
        processed += 1
        if not job["wants_sms"]:
            continue
        reference = error = None
        retry_seconds = 0
        try:
            reference = send(job["phone"], job["message"])
            state = "simulated" if provider == "console" else "sent"
        except urllib.error.HTTPError as problem:
            error = f"HTTP {problem.code}"
            if problem.code == 429 and job["attempts"] < 2:
                state = "retry"
                retry_seconds = 30 * (2 ** job["attempts"])
            else:
                state = "unknown" if problem.code >= 500 else "failed"
        except (OSError, ValueError) as problem:
            state, error = "unknown", type(problem).__name__
        except Exception as problem:
            state, error = "failed", type(problem).__name__
        with transaction() as cur:
            cur.execute(
                """UPDATE sms_log SET status=%s,error=%s,provider_reference=%s,
                       next_attempt_at=IF(%s>0,DATE_ADD(NOW(),INTERVAL %s SECOND),NULL) WHERE log_id=%s""",
                (state, error, reference, retry_seconds, retry_seconds, job["log_id"]),
            )
    return processed
