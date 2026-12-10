"""CivicSync — Municipal Command Center, Work Orders, Field Workforce, and Settings routes."""

import json
from flask import Blueprint, current_app, g, jsonify, request

from civicsync.config import STAFF_ADMIN_ROLES, STAFF_SUPERVISOR_ROLES
from civicsync.db import get_db, tx_cursor
from civicsync.security import PhotoUploadError, normalize_role, require_any_auth, require_staff, save_uploaded_photo
from civicsync.services.audit import record_audit_event
from civicsync.services.intelligence import compute_priority_explanation, recommend_workers_for_work_order
from civicsync.services.notifications import create_in_app_notification
from civicsync.services.sla import adjust_sla_deadline, compute_sla_state, run_sla_escalation_sweep
from civicsync.services.workflow import transition_work_order
import gemini_service

operations_bp = Blueprint("operations", __name__)


@operations_bp.get("/api/staff/dashboard-kpis")
@require_staff()
def staff_dashboard_kpis():
    db = get_db()
    with db.cursor() as cur:
        # Run lightweight escalation sweep so breaches stay current
        run_sla_escalation_sweep(cur)

        cur.execute(
            """SELECT
                COUNT(i.issue_id) AS total_issues,
                SUM(CASE WHEN i.status = 'Reported' THEN 1 ELSE 0 END) AS reported,
                SUM(CASE WHEN i.status IN ('Acknowledged', 'Under Review') THEN 1 ELSE 0 END) AS acknowledged,
                SUM(CASE WHEN i.status IN ('InProgress', 'Reopened') THEN 1 ELSE 0 END) AS in_progress,
                SUM(CASE WHEN i.status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END) AS resolved,
                SUM(CASE WHEN i.status = 'Verified' THEN 1 ELSE 0 END) AS verified,
                SUM(CASE WHEN i.ai_needs_review = TRUE AND i.status NOT IN ('Resolved','Verified','Duplicate','Rejected') THEN 1 ELSE 0 END) AS needs_review,
                ROUND(
                    100 * SUM(CASE WHEN i.status IN ('Resolved', 'Verified') AND r.resolved_at IS NOT NULL
                                         AND TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at) <= COALESCE(w.sla_hours, 48)
                                    THEN 1 ELSE 0 END)
                    / NULLIF(SUM(CASE WHEN i.status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END), 0),
                1) AS sla_performance_pct
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id"""
        )
        totals = cur.fetchone()

        cur.execute(
            """SELECT
                 COUNT(*) AS total_wo,
                 SUM(CASE WHEN status NOT IN ('Resolved','Duplicate','Rejected','Cancelled') THEN 1 ELSE 0 END) AS open_wo,
                 SUM(CASE WHEN assigned_staff_id IS NULL AND status NOT IN ('Resolved','Duplicate','Rejected','Cancelled') THEN 1 ELSE 0 END) AS unassigned_wo,
                 SUM(CASE WHEN status NOT IN ('Resolved','Duplicate','Rejected','Cancelled','Awaiting Verification')
                           AND sla_due_at IS NOT NULL AND sla_due_at < NOW() AND sla_paused_at IS NULL THEN 1 ELSE 0 END) AS overdue_wo,
                 SUM(CASE WHEN priority IN ('critical','high') AND status NOT IN ('Resolved','Duplicate','Rejected','Cancelled') THEN 1 ELSE 0 END) AS critical_wo
               FROM work_orders"""
        )
        wo_totals = cur.fetchone()

        cur.execute(
            """SELECT COUNT(*) AS available_workers FROM staff
               WHERE is_active = TRUE AND role IN ('field_worker','field_officer') AND duty_status IN ('available','onsite')"""
        )
        workforce = cur.fetchone()

        cur.execute("SELECT * FROM v_ward_stats ORDER BY total_issues DESC")
        ward_stats = cur.fetchall()
        cur.execute("SELECT * FROM v_department_stats ORDER BY total_issues DESC")
        dept_stats = cur.fetchall()
        cur.execute(
            """SELECT z.zone_id, z.zone_name, COUNT(i.issue_id) AS total_issues,
                      SUM(CASE WHEN i.status IN ('Resolved','Verified') THEN 1 ELSE 0 END) AS resolved
               FROM zones z
               LEFT JOIN wards w ON w.zone_id = z.zone_id
               LEFT JOIN issues i ON i.ward_id = w.ward_id
               GROUP BY z.zone_id, z.zone_name"""
        )
        zone_stats = cur.fetchall()
        cur.execute(
            """SELECT e.escalation_id, e.level, e.escalated_to_role, e.reason, e.status, e.created_at,
                      wo.work_order_id, wo.work_order_code, wo.title, w.ward_name, d.dept_name,
                      s.full_name AS escalated_to_name
               FROM escalations e
               JOIN work_orders wo ON wo.work_order_id = e.work_order_id
               LEFT JOIN wards w ON w.ward_id = wo.ward_id
               LEFT JOIN departments d ON d.dept_id = wo.dept_id
               LEFT JOIN staff s ON s.staff_id = e.escalated_to_staff_id
               WHERE e.status = 'open'
               ORDER BY e.level DESC, e.created_at DESC LIMIT 20"""
        )
        escalations = cur.fetchall()

    return jsonify(
        {
            "totals": totals,
            "work_orders": wo_totals,
            "workforce": workforce,
            "zones": zone_stats,
            "wards": ward_stats,
            "departments": dept_stats,
            "escalations": escalations,
        }
    )


@operations_bp.get("/api/staff/work-orders")
@require_staff()
def list_work_orders():
    role = normalize_role(g.staff["role"])
    ward_id = request.args.get("ward_id")
    dept_id = request.args.get("dept_id")
    category_id = request.args.get("category_id")
    priority = request.args.get("priority")
    status = request.args.get("status")
    assigned_staff_id = request.args.get("assigned_staff_id")
    sla_status = request.args.get("sla_status")
    escalated = request.args.get("escalated")
    needs_review = request.args.get("needs_review")
    q = (request.args.get("q") or "").strip()
    limit = min(200, max(1, int(request.args.get("limit", 100))))
    offset = max(0, int(request.args.get("offset", 0)))

    where = ["1=1"]
    params = []

    # Enforce role-level scoping
    if role == "field_worker":
        where.append("wo.assigned_staff_id = %s")
        params.append(g.staff["staff_id"])
    elif role == "contractor":
        where.append("wo.assigned_staff_id = %s")
        params.append(g.staff["staff_id"])
    elif role == "dept_head" and g.staff.get("dept_id"):
        where.append("(wo.dept_id = %s OR wo.dept_id IS NULL)")
        params.append(g.staff["dept_id"])

    if ward_id:
        where.append("wo.ward_id = %s")
        params.append(ward_id)
    if dept_id:
        where.append("wo.dept_id = %s")
        params.append(dept_id)
    if category_id:
        where.append("i.category_id = %s")
        params.append(category_id)
    if priority:
        where.append("wo.priority = %s")
        params.append(priority)
    if status:
        where.append("wo.status = %s")
        params.append(status)
    if assigned_staff_id == "unassigned":
        where.append("wo.assigned_staff_id IS NULL")
    elif assigned_staff_id:
        where.append("wo.assigned_staff_id = %s")
        params.append(assigned_staff_id)
    if escalated == "true":
        where.append("wo.escalated_level > 0")
    if needs_review == "true":
        where.append("i.ai_needs_review = TRUE")
    if q:
        like = f"%{q}%"
        where.append("(wo.work_order_code LIKE %s OR i.issue_code LIKE %s OR wo.title LIKE %s OR w.ward_name LIKE %s OR wo.location_text LIKE %s)")
        params.extend([like, like, like, like, like])

    sql = f"""
        SELECT wo.work_order_id, wo.work_order_code, wo.primary_issue_id, wo.dept_id, wo.ward_id,
               wo.assigned_staff_id, wo.asset_id, wo.title, wo.description, wo.priority, wo.status,
               wo.latitude, wo.longitude, wo.location_text, wo.sla_due_at, wo.sla_paused_at,
               wo.escalated_level, wo.blocker_reason, wo.is_preventive, wo.created_at, wo.updated_at,
               i.issue_code, i.category_id, cat.category_name, i.photo_url, i.corroboration_count,
               i.reopened_count, i.ai_summary, i.ai_confidence, i.ai_model, i.ai_needs_review,
               i.ai_duplicate_signal, i.ai_similar_issue_code,
               w.ward_name, d.dept_name, s.full_name AS assigned_worker_name,
               TIMESTAMPDIFF(HOUR, wo.created_at, NOW()) AS age_hours
        FROM work_orders wo
        LEFT JOIN issues i ON i.issue_id = wo.primary_issue_id
        LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
        LEFT JOIN wards w ON w.ward_id = wo.ward_id
        LEFT JOIN departments d ON d.dept_id = wo.dept_id
        LEFT JOIN staff s ON s.staff_id = wo.assigned_staff_id
        WHERE {' AND '.join(where)}
        ORDER BY FIELD(wo.priority, 'critical', 'high', 'med', 'low'), wo.escalated_level DESC, wo.created_at DESC
        LIMIT %s OFFSET %s
    """
    params.extend([limit, offset])

    db = get_db()
    with db.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    out = []
    for r in rows:
        sla = compute_sla_state(r["created_at"], r["sla_due_at"], r["status"], r["sla_paused_at"])
        if sla_status and sla["key"] != sla_status:
            continue
        r["sla"] = sla
        r["priority_explanation"] = compute_priority_explanation(
            {
                "severity": r["priority"],
                "corroboration_count": r["corroboration_count"],
                "reopened_count": r["reopened_count"],
                "age_hours": r["age_hours"],
            }
        )
        out.append(r)

    return jsonify({"items": out, "count": len(out), "limit": limit, "offset": offset})


@operations_bp.get("/api/staff/work-orders/<int:wo_id>")
@require_staff()
def get_work_order_detail(wo_id):
    role = normalize_role(g.staff["role"])
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT wo.*, i.issue_code, i.category_id, cat.category_name, i.photo_url,
                      i.corroboration_count, i.reopened_count, i.citizen_rating, i.citizen_feedback,
                      i.ai_summary, i.ai_department, i.ai_risk, i.ai_confidence, i.ai_model,
                      i.ai_needs_review, i.ai_duplicate_signal, i.ai_similar_issue_code, i.ai_duplicate_reason,
                      w.ward_name, d.dept_name, s.full_name AS assigned_worker_name,
                      a.asset_code, a.asset_name,
                      TIMESTAMPDIFF(HOUR, wo.created_at, NOW()) AS age_hours
               FROM work_orders wo
               LEFT JOIN issues i ON i.issue_id = wo.primary_issue_id
               LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
               LEFT JOIN wards w ON w.ward_id = wo.ward_id
               LEFT JOIN departments d ON d.dept_id = wo.dept_id
               LEFT JOIN staff s ON s.staff_id = wo.assigned_staff_id
               LEFT JOIN infrastructure_assets a ON a.asset_id = wo.asset_id
               WHERE wo.work_order_id = %s""",
            (wo_id,),
        )
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Work order not found"}), 404
        if role in ("field_worker", "contractor") and wo["assigned_staff_id"] != g.staff["staff_id"]:
            return jsonify({"error": "Not authorized to inspect unassigned work orders"}), 403

        wo["sla"] = compute_sla_state(wo["created_at"], wo["sla_due_at"], wo["status"], wo["sla_paused_at"])
        cur.execute(
            """SELECT woi.link_type, i.issue_id, i.issue_code, i.title, i.status, i.created_at
               FROM work_order_issues woi
               JOIN issues i ON i.issue_id = woi.issue_id
               WHERE woi.work_order_id = %s""",
            (wo_id,),
        )
        wo["linked_issues"] = cur.fetchall()

        cur.execute(
            "SELECT * FROM issue_evidence WHERE work_order_id = %s OR issue_id = %s ORDER BY created_at ASC",
            (wo_id, wo["primary_issue_id"] or 0),
        )
        wo["evidence"] = cur.fetchall()

        cur.execute("SELECT * FROM work_order_history WHERE work_order_id = %s ORDER BY changed_at ASC, id ASC", (wo_id,))
        wo["history"] = cur.fetchall()

        cur.execute(
            "SELECT * FROM issue_comments WHERE work_order_id = %s OR issue_id = %s ORDER BY created_at ASC",
            (wo_id, wo["primary_issue_id"] or 0),
        )
        wo["comments"] = cur.fetchall()

        cur.execute("SELECT * FROM ai_decisions WHERE work_order_id = %s OR issue_id = %s ORDER BY created_at DESC", (wo_id, wo["primary_issue_id"] or 0))
        wo["ai_decisions"] = cur.fetchall()

        cur.execute(
            """SELECT wor.*, r.resource_name, r.resource_type, r.unit_label
               FROM work_order_resources wor
               JOIN resources r ON r.resource_id = wor.resource_id
               WHERE wor.work_order_id = %s""",
            (wo_id,),
        )
        wo["resources"] = cur.fetchall()

        wo["worker_recommendations"] = recommend_workers_for_work_order(cur, wo)
    return jsonify(wo)


@operations_bp.patch("/api/staff/work-orders/<int:wo_id>")
@require_staff(roles=["supervisor", "dept_head", "municipal_admin", "super_admin", "field_worker", "field_officer"])
def update_work_order(wo_id):
    data = request.get_json(force=True, silent=True) or {}
    role = normalize_role(g.staff["role"])
    new_status = data.get("status")
    note = (data.get("note") or "").strip()[:500] or None
    has_assign = "assigned_staff_id" in data
    assigned_staff_id = data.get("assigned_staff_id")
    new_dept_id = data.get("dept_id")
    new_priority = data.get("priority")
    internal_note = (data.get("internal_note") or "").strip()[:1000]
    required_resources = data.get("required_resources")

    with tx_cursor() as cur:
        cur.execute("SELECT * FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Work order not found"}), 404

        if role == "field_worker":
            if wo["assigned_staff_id"] != g.staff["staff_id"]:
                return jsonify({"error": "Field workers can only update work orders assigned to them"}), 403
            if has_assign and assigned_staff_id != g.staff["staff_id"]:
                return jsonify({"error": "Field workers cannot reassign work orders"}), 403
            if new_status == "Resolved":
                return jsonify({"error": "Field workers must submit to Awaiting Verification; citizens verify completion"}), 403

        if role == "dept_head":
            if wo["dept_id"] is not None and g.staff.get("dept_id") and wo["dept_id"] != g.staff["dept_id"]:
                return jsonify({"error": "Work order belongs to another department"}), 403
            if has_assign and assigned_staff_id is not None:
                cur.execute("SELECT dept_id FROM staff WHERE staff_id = %s AND is_active = TRUE", (assigned_staff_id,))
                t = cur.fetchone()
                if not t or (g.staff.get("dept_id") and t["dept_id"] != g.staff["dept_id"]):
                    return jsonify({"error": "Can only assign active staff within your department"}), 403

        if new_dept_id and int(new_dept_id) != wo["dept_id"]:
            cur.execute("SELECT dept_id, dept_name FROM departments WHERE dept_id = %s", (new_dept_id,))
            drow = cur.fetchone()
            if not drow:
                return jsonify({"error": "Invalid department"}), 400
            cur.execute("UPDATE work_orders SET dept_id = %s WHERE work_order_id = %s", (new_dept_id, wo_id))
            if wo["primary_issue_id"]:
                cur.execute("UPDATE issues SET dept_id = %s WHERE issue_id = %s", (new_dept_id, wo["primary_issue_id"]))
            record_audit_event(
                cur,
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                action="work_order.department_transfer",
                entity_type="work_order",
                entity_id=wo["work_order_code"],
                prev_value={"dept_id": wo["dept_id"]},
                new_value={"dept_id": new_dept_id, "dept_name": drow["dept_name"]},
                reason=note or "Department transfer",
            )

        if new_priority and new_priority in ("critical", "high", "med", "low") and new_priority != wo["priority"]:
            cur.execute("UPDATE work_orders SET priority = %s WHERE work_order_id = %s", (new_priority, wo_id))
            record_audit_event(
                cur,
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                action="work_order.priority_change",
                entity_type="work_order",
                entity_id=wo["work_order_code"],
                prev_value={"priority": wo["priority"]},
                new_value={"priority": new_priority},
                reason=note,
            )

        if required_resources is not None:
            cur.execute("UPDATE work_orders SET required_resources = %s WHERE work_order_id = %s", (str(required_resources)[:500], wo_id))

        if internal_note and wo["primary_issue_id"]:
            cur.execute(
                """INSERT INTO issue_comments (issue_id, work_order_id, author_type, author_id, author_label, body, is_internal)
                   VALUES (%s, %s, 'staff', %s, %s, %s, TRUE)""",
                (wo["primary_issue_id"], wo_id, g.staff["staff_id"], f"{g.staff['full_name']} ({g.staff['role']})", internal_note),
            )

        if new_status:
            try:
                transition_work_order(
                    cur,
                    work_order_id=wo_id,
                    to_status=new_status,
                    actor_type="staff",
                    actor_id=g.staff["staff_id"],
                    actor_name=g.staff["full_name"],
                    note=note,
                    assigned_staff_id=assigned_staff_id if has_assign else "UNCHANGED",
                )
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
        elif has_assign:
            target_status = "Assigned" if (assigned_staff_id is not None and wo["status"] in ("Reported", "Under Review", "Accepted")) else wo["status"]
            try:
                transition_work_order(
                    cur,
                    work_order_id=wo_id,
                    to_status=target_status,
                    actor_type="staff",
                    actor_id=g.staff["staff_id"],
                    actor_name=g.staff["full_name"],
                    note=note or ("Assigned worker" if assigned_staff_id else "Unassigned worker"),
                    assigned_staff_id=assigned_staff_id,
                )
            except ValueError as e:
                return jsonify({"error": str(e)}), 400

    return jsonify({"success": True})


@operations_bp.post("/api/staff/work-orders/<int:wo_id>/sla")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def staff_adjust_sla(wo_id):
    data = request.get_json(force=True, silent=True) or {}
    action = data.get("action")
    reason = (data.get("reason") or "").strip()
    hours_delta = data.get("hours_delta", 0)
    try:
        with tx_cursor() as cur:
            res = adjust_sla_deadline(
                cur,
                work_order_id=wo_id,
                staff=g.staff,
                action=action,
                hours_delta=hours_delta,
                reason=reason,
            )
        return jsonify({"success": True, "sla_due_at": res["sla_due_at"], "sla_paused_at": res["sla_paused_at"]})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@operations_bp.post("/api/staff/work-orders/<int:wo_id>/merge")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def merge_issue_into_work_order(wo_id):
    data = request.get_json(force=True, silent=True) or {}
    issue_id = data.get("issue_id")
    reason = (data.get("reason") or "Merged duplicate report").strip()[:300]
    if not issue_id:
        return jsonify({"error": "issue_id required"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT work_order_id, work_order_code, primary_issue_id FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Work order not found"}), 404
        cur.execute("SELECT issue_id, issue_code, status FROM issues WHERE issue_id = %s FOR UPDATE", (issue_id,))
        iss = cur.fetchone()
        if not iss:
            return jsonify({"error": "Issue not found"}), 404
        if iss["issue_id"] == wo["primary_issue_id"]:
            return jsonify({"error": "Cannot merge a work order's primary issue into itself"}), 400

        cur.execute(
            "INSERT IGNORE INTO work_order_issues (work_order_id, issue_id, link_type) VALUES (%s, %s, 'merged')",
            (wo_id, issue_id),
        )
        cur.execute(
            "UPDATE issues SET status = 'Duplicate', duplicate_of_issue_id = %s WHERE issue_id = %s",
            (wo["primary_issue_id"], issue_id),
        )
        cur.execute("INSERT INTO issue_status_history (issue_id, status) VALUES (%s, 'Duplicate')", (issue_id,))
        if wo["primary_issue_id"]:
            cur.execute("UPDATE issues SET corroboration_count = corroboration_count + 1 WHERE issue_id = %s", (wo["primary_issue_id"],))

        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="work_order.merge_duplicate",
            entity_type="work_order",
            entity_id=wo["work_order_code"],
            new_value={"merged_issue_code": iss["issue_code"]},
            reason=reason,
        )
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Backwards-compatible /api/staff/issues endpoints (wired to work orders & audit)
# ---------------------------------------------------------------------------
@operations_bp.get("/api/staff/issues")
@require_staff()
def staff_get_issues():
    role = normalize_role(g.staff["role"])
    where = ["1=1"]
    params = []
    if role in ("field_worker", "contractor"):
        where.append("COALESCE(wo.assigned_staff_id, i.assigned_staff_id) = %s")
        params.append(g.staff["staff_id"])
    elif role == "dept_head" and g.staff.get("dept_id"):
        where.append("(COALESCE(wo.dept_id, i.dept_id) = %s OR COALESCE(wo.dept_id, i.dept_id) IS NULL)")
        params.append(g.staff["dept_id"])

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            f"""SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                       i.severity AS sev, i.status, i.latitude AS lat, i.longitude AS lng,
                       i.location_text, i.photo_url, i.created_at,
                       COALESCE(wo.assigned_staff_id, i.assigned_staff_id) AS assigned_staff_id,
                       c.display_name AS citizen_name,
                       w.ward_name AS ward, w.ward_id, cat.category_id AS cat, cat.category_name AS cat_label,
                       ast.full_name AS officer_name, d.dept_name AS department,
                       wo.work_order_id, wo.work_order_code, wo.status AS work_order_status, wo.sla_due_at,
                       i.corroboration_count AS votes, i.reopened_count,
                       i.ai_summary, i.ai_department, i.ai_risk, i.ai_detected_language,
                       i.ai_duplicate_signal, i.ai_similar_issue_code, i.ai_duplicate_reason,
                       i.ai_confidence, i.ai_model, i.ai_needs_review, i.ai_status
                FROM issues i
                LEFT JOIN citizens c ON i.citizen_id = c.citizen_id
                LEFT JOIN wards w ON i.ward_id = w.ward_id
                LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
                LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
                LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
                LEFT JOIN staff ast ON COALESCE(wo.assigned_staff_id, i.assigned_staff_id) = ast.staff_id
                LEFT JOIN departments d ON COALESCE(wo.dept_id, i.dept_id) = d.dept_id
                WHERE {' AND '.join(where)}
                ORDER BY i.created_at DESC
                LIMIT 300""",
            params,
        )
        return jsonify(cur.fetchall())


@operations_bp.patch("/api/staff/issues/<int:issue_id>")
@require_staff()
def staff_update_issue(issue_id):
    data = request.get_json(force=True, silent=True) or {}
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT work_order_id FROM work_order_issues WHERE issue_id = %s AND link_type = 'primary' LIMIT 1", (issue_id,))
        row = cur.fetchone()
    if row:
        return update_work_order(row["work_order_id"])
    return jsonify({"error": "Associated work order not found"}), 404


# ---------------------------------------------------------------------------
# Field Workforce Workspace endpoints
# ---------------------------------------------------------------------------
@operations_bp.get("/api/field/tasks")
@require_staff()
def field_list_tasks():
    db = get_db()
    staff_id = g.staff["staff_id"]
    with db.cursor() as cur:
        cur.execute(
            """SELECT wo.work_order_id, wo.work_order_code, wo.primary_issue_id, wo.title, wo.description,
                      wo.priority, wo.status, wo.latitude, wo.longitude, wo.location_text,
                      wo.sla_due_at, wo.sla_paused_at, wo.blocker_reason, wo.required_resources,
                      wo.completion_notes, wo.created_at,
                      i.issue_code, i.photo_url, w.ward_name, d.dept_name, cat.category_name
               FROM work_orders wo
               LEFT JOIN issues i ON i.issue_id = wo.primary_issue_id
               LEFT JOIN wards w ON w.ward_id = wo.ward_id
               LEFT JOIN departments d ON d.dept_id = wo.dept_id
               LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
               WHERE wo.assigned_staff_id = %s
               ORDER BY FIELD(wo.status, 'Assigned', 'In Progress', 'Reopened', 'Blocked', 'Awaiting Verification', 'Resolved'),
                        FIELD(wo.priority, 'critical', 'high', 'med', 'low'),
                        wo.sla_due_at ASC""",
            (staff_id,),
        )
        tasks = cur.fetchall()
        for t in tasks:
            t["sla"] = compute_sla_state(t["created_at"], t["sla_due_at"], t["status"], t["sla_paused_at"])
    return jsonify(tasks)


@operations_bp.post("/api/field/tasks/<int:wo_id>/accept")
@require_staff()
def field_accept_task(wo_id):
    with tx_cursor() as cur:
        cur.execute("SELECT assigned_staff_id, status FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Task not found"}), 404
        if wo["assigned_staff_id"] != g.staff["staff_id"]:
            return jsonify({"error": "Task is not assigned to you"}), 403
        # If already Assigned, keep Assigned and log acceptance; if Accepted/Reported, advance to Assigned
        target = "Assigned"
        if wo["status"] not in ("Assigned", "Accepted", "Reported", "Reopened"):
            return jsonify({"error": f"Cannot accept task in status {wo['status']}"}), 400
        res = transition_work_order(
            cur,
            work_order_id=wo_id,
            to_status=target,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            note="Field worker accepted task assignment",
        )
    return jsonify({"success": True, **res})


@operations_bp.post("/api/field/tasks/<int:wo_id>/start")
@require_staff()
def field_start_task(wo_id):
    with tx_cursor() as cur:
        cur.execute("SELECT assigned_staff_id FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Task not found"}), 404
        if wo["assigned_staff_id"] != g.staff["staff_id"]:
            return jsonify({"error": "Task is not assigned to you"}), 403
        try:
            res = transition_work_order(
                cur,
                work_order_id=wo_id,
                to_status="In Progress",
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                note="Field work started on site",
            )
            cur.execute("UPDATE staff SET duty_status = 'onsite' WHERE staff_id = %s", (g.staff["staff_id"],))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, **res})


@operations_bp.post("/api/field/tasks/<int:wo_id>/progress")
@require_staff()
def field_progress_task(wo_id):
    is_multipart = (request.content_type or "").startswith("multipart/form-data")
    data = request.form if is_multipart else (request.get_json(force=True, silent=True) or {})
    note = (data.get("note") or "").strip()[:500]
    blocker = (data.get("blocker_reason") or "").strip()[:500]
    req_res = (data.get("required_resources") or "").strip()[:400]

    photo_url = None
    if is_multipart and request.files.get("photo"):
        try:
            photo_url, _, _ = save_uploaded_photo(request.files.get("photo"), current_app.static_folder)
        except PhotoUploadError as e:
            return jsonify({"error": str(e)}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT work_order_id, work_order_code, primary_issue_id, assigned_staff_id, status FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Task not found"}), 404
        if wo["assigned_staff_id"] != g.staff["staff_id"]:
            return jsonify({"error": "Task is not assigned to you"}), 403

        if req_res:
            cur.execute("UPDATE work_orders SET required_resources = %s WHERE work_order_id = %s", (req_res, wo_id))
        if photo_url:
            cur.execute(
                """INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, caption, uploaded_by_type, uploaded_by_id)
                   VALUES (%s, %s, 'progress', %s, %s, 'staff', %s)""",
                (wo["primary_issue_id"], wo_id, photo_url, note or "Field progress update", g.staff["staff_id"]),
            )
        if blocker:
            try:
                transition_work_order(
                    cur,
                    work_order_id=wo_id,
                    to_status="Blocked",
                    actor_type="staff",
                    actor_id=g.staff["staff_id"],
                    actor_name=g.staff["full_name"],
                    note=note or "Reported field blocker",
                    blocker_reason=blocker,
                )
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
        elif note:
            cur.execute(
                """INSERT INTO work_order_history (work_order_id, from_status, to_status, actor_type, actor_id, actor_name, note)
                   VALUES (%s, %s, %s, 'staff', %s, %s, %s)""",
                (wo_id, wo["status"], wo["status"], g.staff["staff_id"], g.staff["full_name"], note),
            )
    return jsonify({"success": True, "photo_url": photo_url})


@operations_bp.post("/api/field/tasks/<int:wo_id>/complete")
@require_staff()
def field_complete_task(wo_id):
    is_multipart = (request.content_type or "").startswith("multipart/form-data")
    data = request.form if is_multipart else (request.get_json(force=True, silent=True) or {})
    completion_notes = (data.get("completion_notes") or "").strip()[:1000]
    if not completion_notes:
        return jsonify({"error": "Completion notes are required"}), 400

    after_photos = []
    after_inputs = []
    if is_multipart:
        files = request.files.getlist("photos") or ([request.files.get("photo")] if request.files.get("photo") else [])
        for f in files[:3]:
            if f and f.filename:
                try:
                    url, raw, ext = save_uploaded_photo(f, current_app.static_folder)
                    if url:
                        after_photos.append(url)
                        after_inputs.append((raw, ext))
                except PhotoUploadError as e:
                    return jsonify({"error": str(e)}), 400

    with tx_cursor() as cur:
        cur.execute(
            """SELECT wo.*, i.title AS issue_title, i.description AS issue_desc
               FROM work_orders wo
               LEFT JOIN issues i ON i.issue_id = wo.primary_issue_id
               WHERE wo.work_order_id = %s FOR UPDATE""",
            (wo_id,),
        )
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Task not found"}), 404
        if wo["assigned_staff_id"] != g.staff["staff_id"] and normalize_role(g.staff["role"]) not in STAFF_SUPERVISOR_ROLES:
            return jsonify({"error": "Task is not assigned to you"}), 403

        # If task was Assigned, seamlessly transition Assigned -> In Progress -> Awaiting Verification
        if wo["status"] == "Assigned":
            transition_work_order(
                cur,
                work_order_id=wo_id,
                to_status="In Progress",
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                note="Started on-site completion",
            )

        try:
            res = transition_work_order(
                cur,
                work_order_id=wo_id,
                to_status="Awaiting Verification",
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                note=completion_notes,
                completion_notes=completion_notes,
            )
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        for idx, purl in enumerate(after_photos):
            cur.execute(
                """INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, caption, uploaded_by_type, uploaded_by_id)
                   VALUES (%s, %s, 'repair_after', %s, %s, 'staff', %s)""",
                (wo["primary_issue_id"], wo_id, purl, f"Repair evidence {idx + 1}", g.staff["staff_id"]),
            )
        cur.execute("UPDATE staff SET duty_status = 'available' WHERE staff_id = %s", (g.staff["staff_id"],))

        # Advisory AI repair evidence check (non-blocking)
        repair_ai = gemini_service.analyze_repair_evidence(
            issue_title=wo.get("issue_title") or wo["title"],
            issue_description=wo.get("issue_desc") or wo["description"],
            completion_notes=completion_notes,
            after_images=after_inputs,
        )
        from civicsync.services.intelligence import record_ai_decision

        record_ai_decision(
            cur,
            issue_id=wo["primary_issue_id"],
            work_order_id=wo_id,
            task_type="repair_check",
            model_used=repair_ai["model"],
            fallback_used=(repair_ai["status"] != "done"),
            input_summary={"after_photo_count": len(after_inputs), "has_notes": bool(completion_notes)},
            output_obj=repair_ai,
            confidence_indicator=None,
            validation_passed=(repair_ai["status"] == "done"),
            accepted_decision={"work_order_status": "Awaiting Verification"},
            latency_ms=repair_ai.get("latency_ms"),
            status=repair_ai["status"] if repair_ai["status"] in ("done", "failed", "skipped") else "skipped",
            error_message=repair_ai.get("error"),
        )

    return jsonify({"success": True, "repair_photos": after_photos, "ai_advisory": repair_ai, **res})


@operations_bp.post("/api/field/sync")
@require_staff()
def field_offline_sync():
    """Synchronize queued offline field updates with conflict detection."""
    data = request.get_json(force=True, silent=True) or {}
    actions = data.get("actions") or []
    results = []
    with tx_cursor() as cur:
        for item in actions[:30]:
            wo_id = item.get("work_order_id")
            action = item.get("action")
            note = (item.get("note") or "").strip()[:500]
            client_status = item.get("expected_status")
            cur.execute("SELECT work_order_id, status, assigned_staff_id FROM work_orders WHERE work_order_id = %s FOR UPDATE", (wo_id,))
            wo = cur.fetchone()
            if not wo or wo["assigned_staff_id"] != g.staff["staff_id"]:
                results.append({"work_order_id": wo_id, "ok": False, "error": "Unauthorized or missing"})
                continue
            if client_status and wo["status"] != client_status and wo["status"] in ("Resolved", "Cancelled"):
                results.append({"work_order_id": wo_id, "ok": False, "conflict": True, "server_status": wo["status"]})
                continue
            target = {"start": "In Progress", "block": "Blocked", "complete": "Awaiting Verification"}.get(action)
            if target:
                try:
                    transition_work_order(
                        cur,
                        work_order_id=wo_id,
                        to_status=target,
                        actor_type="staff",
                        actor_id=g.staff["staff_id"],
                        actor_name=g.staff["full_name"],
                        note=f"[Offline sync] {note}" if note else "[Offline sync]",
                        completion_notes=note if target == "Awaiting Verification" else None,
                        blocker_reason=note if target == "Blocked" else None,
                    )
                    results.append({"work_order_id": wo_id, "ok": True, "status": target})
                except ValueError as e:
                    results.append({"work_order_id": wo_id, "ok": False, "error": str(e)})
            else:
                results.append({"work_order_id": wo_id, "ok": False, "error": "Unknown action"})
    return jsonify({"synced": results})


# ---------------------------------------------------------------------------
# Workforce, Citizens, Broadcasts, Saved Filters, Settings, Search
# ---------------------------------------------------------------------------
@operations_bp.get("/api/staff/officers")
@require_staff()
def staff_get_officers():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT s.staff_id AS id, s.full_name AS name, s.role, s.skills_text,
                      s.is_contractor, s.contractor_org,
                      d.dept_name AS dept, d.dept_id, w.ward_name AS ward, w.ward_id,
                      COALESCE(s.duty_status, 'available') AS status,
                      COALESCE(res.resolved_count, 0) AS resolved,
                      COALESCE(ROUND(res.avg_hrs), 0) AS avgHrs,
                      COALESCE(act.active_count, 0) AS active_load
               FROM staff s
               LEFT JOIN departments d ON s.dept_id = d.dept_id
               LEFT JOIN wards w ON s.ward_id = w.ward_id
               LEFT JOIN (
                   SELECT wo.assigned_staff_id, COUNT(*) AS resolved_count,
                          AVG(TIMESTAMPDIFF(HOUR, wo.created_at, COALESCE(wo.completed_at, wo.verified_at))) AS avg_hrs
                   FROM work_orders wo
                   WHERE wo.status IN ('Awaiting Verification', 'Resolved') AND wo.assigned_staff_id IS NOT NULL
                   GROUP BY wo.assigned_staff_id
               ) res ON res.assigned_staff_id = s.staff_id
               LEFT JOIN (
                   SELECT assigned_staff_id, COUNT(*) AS active_count
                   FROM work_orders
                   WHERE status NOT IN ('Resolved', 'Duplicate', 'Rejected', 'Cancelled')
                   GROUP BY assigned_staff_id
               ) act ON act.assigned_staff_id = s.staff_id
               WHERE s.is_active = TRUE
               ORDER BY s.full_name"""
        )
        return jsonify(cur.fetchall())


@operations_bp.get("/api/staff/citizens")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def staff_get_citizens():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT c.citizen_id, c.display_name, w.ward_name, c.points,
                      COUNT(i.issue_id) AS reports_count,
                      SUM(CASE WHEN i.status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END) AS resolved_count,
                      COALESCE(SUM(i.corroboration_count), 0) AS total_corroborations
               FROM citizens c
               LEFT JOIN wards w ON w.ward_id = c.home_ward_id
               LEFT JOIN issues i ON i.citizen_id = c.citizen_id
               GROUP BY c.citizen_id, c.display_name, w.ward_name, c.points
               HAVING reports_count > 0
               ORDER BY reports_count DESC, c.points DESC
               LIMIT 60"""
        )
        return jsonify(cur.fetchall())


@operations_bp.get("/api/staff/broadcasts")
@require_staff()
def list_broadcasts():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT b.broadcast_id, b.scope_type, b.ward_id, b.alert_type, b.title, b.message, b.created_at,
                      COALESCE(w.ward_name, 'City-wide') AS scope,
                      s.full_name AS author_name
               FROM broadcasts b
               LEFT JOIN wards w ON w.ward_id = b.ward_id
               LEFT JOIN staff s ON s.staff_id = b.created_by_staff_id
               ORDER BY b.created_at DESC LIMIT 30"""
        )
        return jsonify(cur.fetchall())


@operations_bp.post("/api/staff/broadcasts")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def create_broadcast():
    data = request.get_json(force=True, silent=True) or {}
    ward_id = data.get("ward_id") or None
    alert_type = data.get("alert_type", "Advisory")
    if alert_type not in ("Advisory", "Alert", "Update"):
        alert_type = "Advisory"
    title = (data.get("title") or f"Municipal {alert_type}").strip()[:200]
    message = (data.get("message") or "").strip()[:1500]
    if not message:
        return jsonify({"error": "Broadcast message cannot be empty"}), 400

    scope_type = "ward" if ward_id else "city"
    with tx_cursor() as cur:
        cur.execute(
            """INSERT INTO broadcasts (scope_type, ward_id, alert_type, title, message, created_by_staff_id)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (scope_type, ward_id, alert_type, title, message, g.staff["staff_id"]),
        )
        bid = cur.lastrowid

        # Deliver in-app notifications to citizens in scope who opted into ward announcements
        if ward_id:
            cur.execute(
                """SELECT c.citizen_id FROM citizens c
                   LEFT JOIN citizen_notification_prefs p ON p.citizen_id = c.citizen_id
                   WHERE c.home_ward_id = %s AND COALESCE(p.notify_ward_announcements, TRUE) = TRUE""",
                (ward_id,),
            )
        else:
            cur.execute(
                """SELECT c.citizen_id FROM citizens c
                   LEFT JOIN citizen_notification_prefs p ON p.citizen_id = c.citizen_id
                   WHERE COALESCE(p.notify_ward_announcements, TRUE) = TRUE LIMIT 500"""
            )
        for c_row in cur.fetchall():
            create_in_app_notification(
                cur,
                recipient_type="citizen",
                recipient_id=c_row["citizen_id"],
                event_type=f"broadcast_{alert_type.lower()}",
                title=title,
                body=message,
                dedup_key=f"bc:{bid}:cit:{c_row['citizen_id']}",
            )

        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="broadcast.create",
            entity_type="broadcast",
            entity_id=bid,
            new_value={"scope": scope_type, "ward_id": ward_id, "alert_type": alert_type},
        )
    return jsonify({"broadcast_id": bid, "ok": True}), 201


@operations_bp.get("/api/staff/filters")
@require_staff()
def list_saved_filters():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            "SELECT filter_id, name, filter_json, is_shared, created_at FROM saved_filters WHERE staff_id = %s OR is_shared = TRUE ORDER BY created_at DESC",
            (g.staff["staff_id"],),
        )
        rows = cur.fetchall()
    for r in rows:
        try:
            r["filters"] = json.loads(r["filter_json"])
        except Exception:
            r["filters"] = {}
    return jsonify(rows)


@operations_bp.post("/api/staff/filters")
@require_staff()
def create_saved_filter():
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get("name") or "").strip()[:120]
    filters = data.get("filters") or {}
    is_shared = bool(data.get("is_shared", False)) and normalize_role(g.staff["role"]) in STAFF_SUPERVISOR_ROLES
    if not name:
        return jsonify({"error": "Filter name required"}), 400
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO saved_filters (staff_id, name, filter_json, is_shared) VALUES (%s, %s, %s, %s)",
            (g.staff["staff_id"], name, json.dumps(filters), is_shared),
        )
        fid = cur.lastrowid
    return jsonify({"filter_id": fid, "name": name, "filters": filters}), 201


@operations_bp.delete("/api/staff/filters/<int:filter_id>")
@require_staff()
def delete_saved_filter(filter_id):
    db = get_db()
    with db.cursor() as cur:
        cur.execute("DELETE FROM saved_filters WHERE filter_id = %s AND staff_id = %s", (filter_id, g.staff["staff_id"]))
    return jsonify({"deleted": True})


@operations_bp.get("/api/staff/settings")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def get_staff_settings():
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT ward_id, ward_name, sla_hours FROM wards ORDER BY ward_name")
        wards = cur.fetchall()
        cur.execute("SELECT category_id, category_name, default_dept_name, default_sla_hours FROM issue_categories ORDER BY category_name")
        categories = cur.fetchall()
        cur.execute(
            """SELECT p.*, d.dept_name, w.ward_name, c.category_name
               FROM sla_policies p
               LEFT JOIN departments d ON d.dept_id = p.dept_id
               LEFT JOIN wards w ON w.ward_id = p.ward_id
               LEFT JOIN issue_categories c ON c.category_id = p.category_id
               ORDER BY p.policy_id DESC"""
        )
        policies = cur.fetchall()
    return jsonify({"wards": wards, "categories": categories, "sla_policies": policies})


@operations_bp.patch("/api/staff/settings/wards/<int:ward_id>")
@require_staff(roles=list(STAFF_ADMIN_ROLES))
def update_ward_sla(ward_id):
    data = request.get_json(force=True, silent=True) or {}
    try:
        sla_hours = int(data.get("sla_hours", 48))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid sla_hours"}), 400
    if sla_hours < 4 or sla_hours > 720:
        return jsonify({"error": "SLA hours must be between 4 and 720"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT ward_name, sla_hours FROM wards WHERE ward_id = %s", (ward_id,))
        w = cur.fetchone()
        if not w:
            return jsonify({"error": "Ward not found"}), 404
        cur.execute("UPDATE wards SET sla_hours = %s WHERE ward_id = %s", (sla_hours, ward_id))
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="settings.ward_sla",
            entity_type="ward",
            entity_id=ward_id,
            prev_value={"sla_hours": w["sla_hours"]},
            new_value={"sla_hours": sla_hours},
        )
    return jsonify({"success": True, "ward_id": ward_id, "sla_hours": sla_hours})


@operations_bp.get("/api/staff/sms-log")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def staff_sms_log():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT l.log_id, i.issue_code, l.event, l.phone, l.message, l.status, l.error, l.created_at
               FROM sms_log l JOIN issues i ON i.issue_id = l.issue_id
               ORDER BY l.log_id DESC LIMIT 100"""
        )
        rows = cur.fetchall()
    for r in rows:
        ph = r["phone"] or ""
        r["phone"] = (ph[:6] + "****" + ph[-2:]) if len(ph) > 8 else "****"
    return jsonify(rows)


@operations_bp.get("/api/search")
@require_any_auth
def command_palette_search():
    """Permission-scoped search for Ctrl/Cmd+K command palette."""
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})
    like = f"%{q}%"
    results = []
    db = get_db()
    with db.cursor() as cur:
        if g.staff:
            role = normalize_role(g.staff["role"])
            cur.execute(
                """SELECT wo.work_order_id, wo.work_order_code, wo.title, wo.status, wo.priority, w.ward_name
                   FROM work_orders wo
                   LEFT JOIN wards w ON w.ward_id = wo.ward_id
                   WHERE (wo.work_order_code LIKE %s OR wo.title LIKE %s)
                     AND (%s NOT IN ('field_worker','contractor') OR wo.assigned_staff_id = %s)
                   LIMIT 6""",
                (like, like, role, g.staff["staff_id"]),
            )
            for r in cur.fetchall():
                results.append(
                    {
                        "type": "work_order",
                        "id": r["work_order_id"],
                        "code": r["work_order_code"],
                        "title": r["title"],
                        "subtitle": f"{r['status']} · {r['ward_name'] or 'Unassigned'}",
                        "url": f"/command?wo={r['work_order_id']}",
                    }
                )
            cur.execute(
                "SELECT issue_id, issue_code, title, status FROM issues WHERE issue_code LIKE %s OR title LIKE %s LIMIT 5",
                (like, like),
            )
            for r in cur.fetchall():
                results.append(
                    {
                        "type": "issue",
                        "id": r["issue_id"],
                        "code": r["issue_code"],
                        "title": r["title"],
                        "subtitle": r["status"],
                        "url": f"/command?q={r['issue_code']}",
                    }
                )
            cur.execute("SELECT asset_id, asset_code, asset_name, asset_type FROM infrastructure_assets WHERE asset_code LIKE %s OR asset_name LIKE %s LIMIT 4", (like, like))
            for r in cur.fetchall():
                results.append(
                    {
                        "type": "asset",
                        "id": r["asset_id"],
                        "code": r["asset_code"],
                        "title": r["asset_name"],
                        "subtitle": r["asset_type"],
                        "url": f"/assets?code={r['asset_code']}",
                    }
                )
        else:
            cur.execute(
                "SELECT issue_id, issue_code, title, status FROM issues WHERE citizen_id = %s AND (issue_code LIKE %s OR title LIKE %s) LIMIT 6",
                (g.citizen["citizen_id"], like, like),
            )
            for r in cur.fetchall():
                results.append(
                    {
                        "type": "issue",
                        "id": r["issue_id"],
                        "code": r["issue_code"],
                        "title": r["title"],
                        "subtitle": r["status"],
                        "url": "/citizen?tab=myreports",
                    }
                )
        cur.execute("SELECT ward_id, ward_name FROM wards WHERE ward_name LIKE %s LIMIT 4", (like,))
        for r in cur.fetchall():
            results.append(
                {
                    "type": "ward",
                    "id": r["ward_id"],
                    "code": f"WARD-{r['ward_id']}",
                    "title": r["ward_name"],
                    "subtitle": "Ward view",
                    "url": ("/command?ward_id=" if g.staff else "/transparency?ward_id=") + str(r["ward_id"]),
                }
            )
    return jsonify({"results": results})
