"""CivicSync — Configurable SLA policy & escalation engine."""

from datetime import timedelta

from civicsync.security import utcnow
from civicsync.services.audit import record_audit_event
from civicsync.services.notifications import create_in_app_notification
from civicsync.services.workflow import CLOSED_WO_STATUSES


def resolve_sla_policy(cur, *, dept_id=None, category_id=None, severity="med", ward_id=None):
    """Find the most specific matching active SLA policy, falling back to ward sla_hours."""
    cur.execute(
        """SELECT policy_id, name, target_hours, warning_pct, escalation_role
           FROM sla_policies
           WHERE is_active = TRUE
             AND (dept_id IS NULL OR dept_id = %s)
             AND (category_id IS NULL OR category_id = %s)
             AND (severity IS NULL OR severity = %s)
             AND (ward_id IS NULL OR ward_id = %s)
           ORDER BY
             ((dept_id IS NOT NULL) + (category_id IS NOT NULL) + (severity IS NOT NULL) + (ward_id IS NOT NULL)) DESC,
             target_hours ASC
           LIMIT 1""",
        (dept_id, category_id, severity, ward_id),
    )
    policy = cur.fetchone()
    if policy:
        return policy

    ward_hours = 48
    if ward_id:
        cur.execute("SELECT sla_hours FROM wards WHERE ward_id = %s", (ward_id,))
        w = cur.fetchone()
        if w and w.get("sla_hours"):
            ward_hours = int(w["sla_hours"])

    # Deterministic severity multiplier if no explicit policy row exists
    mult = {"critical": 0.25, "high": 0.5, "med": 1.0, "low": 1.5}.get(severity, 1.0)
    target = max(6, int(round(ward_hours * mult)))
    return {
        "policy_id": None,
        "name": f"Ward default ({severity})",
        "target_hours": target,
        "warning_pct": 75,
        "escalation_role": "supervisor",
    }


def compute_sla_state(created_at, sla_due_at, status, paused_at=None, now=None):
    """Compute SLA status badge & remaining hours from deterministic timestamps."""
    if status in CLOSED_WO_STATUSES or status in ("Verified", "Resolved"):
        return {"key": "resolved", "label": "Resolved", "remaining_hours": 0, "pct_elapsed": 100}
    if paused_at is not None:
        return {"key": "paused", "label": "SLA Paused", "remaining_hours": None, "pct_elapsed": None}
    now = now or utcnow()
    if not sla_due_at or not created_at:
        return {"key": "ontrack", "label": "On track", "remaining_hours": 48, "pct_elapsed": 0}
    total_sec = max(1.0, (sla_due_at - created_at).total_seconds())
    elapsed_sec = (now - created_at).total_seconds()
    rem_hours = round((sla_due_at - now).total_seconds() / 3600.0, 1)
    pct = min(200, max(0, round(100.0 * elapsed_sec / total_sec)))
    if rem_hours < 0:
        return {"key": "overdue", "label": "Overdue", "remaining_hours": rem_hours, "pct_elapsed": pct}
    if pct >= 75:
        return {"key": "duesoon", "label": "Due soon", "remaining_hours": rem_hours, "pct_elapsed": pct}
    return {"key": "ontrack", "label": "On track", "remaining_hours": rem_hours, "pct_elapsed": pct}


def run_sla_escalation_sweep(cur, *, actor_name="SLA Engine"):
    """Detect breached work orders and record escalation rows idempotently."""
    now = utcnow()
    cur.execute(
        """SELECT wo.work_order_id, wo.work_order_code, wo.primary_issue_id, wo.dept_id,
                  wo.ward_id, wo.escalated_level, wo.sla_due_at, wo.status
           FROM work_orders wo
           WHERE wo.status NOT IN ('Resolved', 'Verified', 'Duplicate', 'Rejected', 'Cancelled', 'Awaiting Verification')
             AND wo.sla_paused_at IS NULL
             AND wo.sla_due_at IS NOT NULL
             AND wo.sla_due_at < %s""",
        (now,),
    )
    breached = cur.fetchall()
    created = 0
    for wo in breached:
        overdue_hrs = (now - wo["sla_due_at"]).total_seconds() / 3600.0
        target_level = 2 if overdue_hrs >= 24 else 1
        if (wo["escalated_level"] or 0) >= target_level:
            continue
        target_role = "dept_head" if target_level >= 2 else "supervisor"
        cur.execute(
            """SELECT staff_id, full_name FROM staff
               WHERE is_active = TRUE AND role IN (%s, 'municipal_admin', 'super_admin')
                 AND (%s IS NULL OR dept_id = %s)
               ORDER BY CASE WHEN dept_id = %s THEN 0 ELSE 1 END, staff_id
               LIMIT 1""",
            (target_role, wo["dept_id"], wo["dept_id"], wo["dept_id"]),
        )
        esc_staff = cur.fetchone()
        esc_staff_id = esc_staff["staff_id"] if esc_staff else None
        reason = f"SLA deadline breached by {round(overdue_hrs, 1)}h (level {target_level})"

        cur.execute(
            """INSERT INTO escalations
               (work_order_id, issue_id, level, escalated_to_role, escalated_to_staff_id, reason, status)
               VALUES (%s, %s, %s, %s, %s, %s, 'open')""",
            (wo["work_order_id"], wo["primary_issue_id"] or 0, target_level, target_role, esc_staff_id, reason),
        )
        cur.execute(
            "UPDATE work_orders SET escalated_level = %s WHERE work_order_id = %s",
            (target_level, wo["work_order_id"]),
        )
        if esc_staff_id:
            create_in_app_notification(
                cur,
                recipient_type="staff",
                recipient_id=esc_staff_id,
                issue_id=wo["primary_issue_id"],
                work_order_id=wo["work_order_id"],
                event_type="sla_escalation",
                title=f"SLA Breach: {wo['work_order_code']}",
                body=reason,
                dedup_key=f"esc:{wo['work_order_id']}:lvl:{target_level}",
            )
        record_audit_event(
            cur,
            actor_type="system",
            actor_id=None,
            actor_name=actor_name,
            action="sla.escalate",
            entity_type="work_order",
            entity_id=wo["work_order_code"],
            prev_value={"escalated_level": wo["escalated_level"]},
            new_value={"escalated_level": target_level, "escalated_to": esc_staff_id},
            reason=reason,
        )
        created += 1
    return created


def adjust_sla_deadline(cur, *, work_order_id, staff, action, hours_delta=0, reason=""):
    """Authorized SLA pause, resume, or extension with mandatory audit reason."""
    if not (reason or "").strip():
        raise ValueError("A documented reason is required for any SLA adjustment")

    cur.execute(
        "SELECT work_order_id, work_order_code, sla_due_at, sla_paused_at FROM work_orders WHERE work_order_id = %s FOR UPDATE",
        (work_order_id,),
    )
    wo = cur.fetchone()
    if not wo:
        raise LookupError("Work order not found")

    now = utcnow()
    prev = {"sla_due_at": str(wo["sla_due_at"]), "sla_paused_at": str(wo["sla_paused_at"])}

    if action == "pause":
        if wo["sla_paused_at"]:
            raise ValueError("SLA is already paused")
        cur.execute(
            "UPDATE work_orders SET sla_paused_at = %s, sla_pause_reason = %s WHERE work_order_id = %s",
            (now, reason[:255], work_order_id),
        )
    elif action == "resume":
        if not wo["sla_paused_at"]:
            raise ValueError("SLA is not currently paused")
        paused_delta = now - wo["sla_paused_at"]
        new_due = (wo["sla_due_at"] or now) + paused_delta
        cur.execute(
            "UPDATE work_orders SET sla_due_at = %s, sla_paused_at = NULL, sla_pause_reason = NULL WHERE work_order_id = %s",
            (new_due, work_order_id),
        )
    elif action == "extend":
        hrs = int(hours_delta)
        if hrs <= 0 or hrs > 720:
            raise ValueError("Extension must be between 1 and 720 hours")
        new_due = (wo["sla_due_at"] or now) + timedelta(hours=hrs)
        cur.execute("UPDATE work_orders SET sla_due_at = %s WHERE work_order_id = %s", (new_due, work_order_id))
    else:
        raise ValueError("Invalid SLA action; expected pause, resume, or extend")

    cur.execute("SELECT sla_due_at, sla_paused_at FROM work_orders WHERE work_order_id = %s", (work_order_id,))
    after = cur.fetchone()
    record_audit_event(
        cur,
        actor_type="staff",
        actor_id=staff["staff_id"],
        actor_name=staff["full_name"],
        action=f"sla.{action}",
        entity_type="work_order",
        entity_id=wo["work_order_code"],
        prev_value=prev,
        new_value={"sla_due_at": str(after["sla_due_at"]), "sla_paused_at": str(after["sla_paused_at"])},
        reason=reason,
    )
    return after
