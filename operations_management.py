"""SLA policy, escalation scanning and scoped operational reporting."""

from datetime import date, datetime, timedelta, timezone

from flask import abort, g, jsonify, request


ACTIVE = "i.status NOT IN ('Resolved','Verified')"
CLOSED = "i.status IN ('Resolved','Verified')"
ANALYTICS_GROUPS = {
    "ward": ("i.ward_id", "w.ward_name", "LEFT JOIN wards w ON i.ward_id=w.ward_id"),
    "department": ("i.department_id", "d.dept_name", "LEFT JOIN departments d ON i.department_id=d.dept_id"),
    "category": ("i.category_id", "c.category_name", "LEFT JOIN issue_categories c ON i.category_id=c.category_id"),
    "day": ("DATE(i.created_at)", "DATE(i.created_at)", ""),
    "worker": ("i.assigned_staff_id", "s.full_name", "LEFT JOIN staff s ON i.assigned_staff_id=s.staff_id"),
}


def select_sla(cur, category, department, severity, fallback):
    cur.execute(
        """SELECT resolution_hours, warning_hours, escalation_hours FROM sla_policies
           WHERE (category_id IS NULL OR category_id=%s) AND (department_id IS NULL OR department_id=%s)
             AND (severity IS NULL OR severity=%s)
           ORDER BY ((category_id IS NOT NULL)+(department_id IS NOT NULL)+(severity IS NOT NULL)) DESC,
                    policy_id DESC LIMIT 1""",
        (category, department, severity),
    )
    return cur.fetchone() or {"resolution_hours": fallback, "warning_hours": 4, "escalation_hours": 0}


def escalate_due_cases(transaction, record_event, queue_sms, limit):
    with transaction() as cur:
        cur.execute(
            f"""SELECT i.issue_id,i.status,i.sla_due_at FROM issues i
                WHERE i.escalation_level=0 AND i.sla_due_at < NOW() AND {ACTIVE}
                  AND DATE_ADD(i.sla_due_at, INTERVAL i.sla_escalation_hours HOUR) < NOW()
                ORDER BY i.sla_due_at, i.issue_id LIMIT %s FOR UPDATE SKIP LOCKED""", (limit,),
        )
        issues = cur.fetchall()
        for issue in issues:
            issue_id = issue["issue_id"]
            cur.execute("UPDATE issues SET escalation_level=1, revision=revision+1 WHERE issue_id=%s", (issue_id,))
            record_event(cur, issue_id, issue["status"], "escalated", "system", None, "SLA escalation threshold reached")
            queue_sms(cur, issue_id, "status", "Delayed")
    return len(issues)


def register_management_routes(app, db, require_staff, staff_scope, transaction, record_event):
    supervisors = ["super_admin", "dept_head"]

    @app.get("/api/staff/sla-policies")
    @require_staff(["super_admin"])
    def list_sla_policies():
        with db().cursor() as cur:
            cur.execute("SELECT * FROM sla_policies ORDER BY policy_id DESC")
            return jsonify(cur.fetchall())

    @app.post("/api/staff/sla-policies")
    @require_staff(["super_admin"])
    def create_sla_policy():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Supply a policy object."), 400
        hours, warning, escalation = (data.get(key) for key in ("resolution_hours", "warning_hours", "escalation_hours"))
        if any(type(value) is not int for value in (hours, warning, escalation)) or not (
            1 <= hours <= 720 and 0 <= warning <= hours and 0 <= escalation <= 168
        ):
            return jsonify(error="Use valid hours. Warning cannot exceed the resolution target."), 400
        category, department, severity = (data.get(key) for key in ("category_id", "department_id", "severity"))
        if ((category is not None and not isinstance(category, str))
                or (department is not None and type(department) is not int)
                or severity not in (None, "low", "med", "high")):
            return jsonify(error="Select a valid category, department, and priority."), 400
        with transaction() as cur:
            for value, statement in (
                (category, "SELECT 1 FROM issue_categories WHERE category_id=%s"),
                (department, "SELECT 1 FROM departments WHERE dept_id=%s"),
            ):
                if value is not None:
                    cur.execute(statement, (value,))
                    if not cur.fetchone():
                        return jsonify(error="The selected category or department does not exist."), 400
            cur.execute(
                """INSERT INTO sla_policies (category_id,department_id,severity,resolution_hours,warning_hours,
                           escalation_hours,created_by) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (category, department, severity, hours, warning, escalation, g.staff["staff_id"]),
            )
            policy_id = cur.lastrowid
        return jsonify(policy_id=policy_id), 201

    @app.post("/api/staff/issues/<int:issue_id>/escalate")
    @require_staff(supervisors)
    def manual_escalation(issue_id):
        data = request.get_json(silent=True)
        reason = data.get("reason") if isinstance(data, dict) else None
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
            return jsonify(error="Enter an escalation reason of up to 500 characters."), 400
        scope, params = staff_scope(g.staff)
        with transaction() as cur:
            cur.execute(f"SELECT i.status,i.escalation_level,i.revision FROM issues i WHERE i.issue_id=%s AND {scope} FOR UPDATE",
                        (issue_id, *params))
            issue = cur.fetchone()
            if not issue:
                abort(404)
            if issue["status"] in ("Resolved", "Verified"):
                return jsonify(error="Closed reports cannot be escalated."), 409
            if issue["escalation_level"]:
                return jsonify(escalated=True)
            if type(data.get("revision")) is not int or issue["revision"] != data["revision"]:
                return jsonify(error="The issue changed. Refresh before escalating."), 409
            cur.execute("UPDATE issues SET escalation_level=1,revision=revision+1 WHERE issue_id=%s", (issue_id,))
            record_event(cur, issue_id, issue["status"], "escalated", "staff", g.staff["staff_id"], reason.strip())
        return jsonify(escalated=True)

    @app.get("/api/staff/audit")
    @require_staff(supervisors)
    def audit_trail():
        scope, params = staff_scope(g.staff)
        cursor = request.args.get("before", type=int)
        if cursor is not None and cursor <= 0:
            return jsonify(error="Invalid cursor."), 400
        with db().cursor() as cur:
            cur.execute(
                f"""SELECT h.id,i.issue_code,h.changed_at,h.status,h.action,h.actor_type,h.actor_id,h.reason
                    FROM issue_status_history h JOIN issues i ON i.issue_id=h.issue_id
                    WHERE {scope} AND (%s IS NULL OR h.id < %s) ORDER BY h.id DESC LIMIT 51""",
                (*params, cursor, cursor),
            )
            entries = cur.fetchall()
        for entry in entries:
            entry["changed_at"] = entry["changed_at"].isoformat() + "Z"
        return jsonify(entries=entries[:50], next_before=entries[49]["id"] if len(entries) == 51 else None)

    @app.get("/api/staff/platform-health")
    @require_staff(["platform_admin", "super_admin"])
    def platform_health():
        with db().cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS total FROM sms_log GROUP BY status")
            delivery = cur.fetchall()
            cur.execute("""SELECT COALESCE(ai_status,'unprocessed') AS status,COUNT(*) AS total,
                                  ROUND(AVG(CASE WHEN JSON_TYPE(JSON_EXTRACT(triage,'$.provider_latency_ms')) IN ('INTEGER','DOUBLE')
                                            THEN JSON_EXTRACT(triage,'$.provider_latency_ms') + 0 END)) AS average_latency_ms
                           FROM issues WHERE created_at >= NOW() - INTERVAL 1 DAY GROUP BY ai_status""")
            triage = cur.fetchall()
            cur.execute("""SELECT COUNT(*) AS total FROM sms_log
                           WHERE status='sending' AND attempted_at < NOW() - INTERVAL 10 MINUTE""")
            uncertain = cur.fetchone()["total"]
        return jsonify(database="ready", sms=delivery, triage=triage, interrupted_sms=uncertain)

    @app.get("/api/staff/queue-version")
    @require_staff()
    def queue_version():
        scope, params = staff_scope(g.staff)
        with db().cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS cases,MAX(i.issue_id) AS latest,SUM(i.revision) AS revisions FROM issues i WHERE {scope}", params)
            return jsonify(cur.fetchone())

    @app.get("/api/staff/insights")
    @require_staff(supervisors)
    def insights():
        group = request.args.get("group", "ward")
        if group not in ANALYTICS_GROUPS:
            return jsonify(error="Choose a supported grouping."), 400
        today = datetime.now(timezone.utc).date()
        try:
            start = date.fromisoformat(request.args.get("start", (today - timedelta(days=29)).isoformat()))
            end = date.fromisoformat(request.args.get("end", today.isoformat()))
        except ValueError:
            return jsonify(error="Use ISO dates."), 400
        if start.year < 1000 or end < start or (end - start).days > 365 or end >= date(9999, 12, 31):
            return jsonify(error="Choose a date range of up to 366 days."), 400
        scope, params = staff_scope(g.staff)
        condition = f"{scope} AND i.created_at >= %s AND i.created_at < %s"
        arguments = (*params, start, end + timedelta(days=1))
        identifier, label, join = ANALYTICS_GROUPS[group]
        with db().cursor() as cur:
            cur.execute(
                f"""SELECT COALESCE(CAST(MIN({label}) AS CHAR),'Unspecified') AS label, COUNT(*) AS reports,
                    COUNT(IF({ACTIVE},1,NULL)) AS active,
                    COUNT(IF(i.status='Verified',1,NULL)) AS verified,
                    COUNT(IF(i.escalation_level>0,1,NULL)) AS escalated,
                    COUNT(IF(EXISTS(SELECT 1 FROM issue_status_history h
                         WHERE h.issue_id=i.issue_id AND h.action='reopened'),1,NULL)) AS reopened,
                    COUNT(IF({CLOSED} AND r.resolved_at<=i.sla_due_at,1,NULL)) AS sla_met,
                    COUNT(IF({CLOSED} AND r.resolved_at IS NOT NULL AND i.sla_due_at IS NOT NULL,1,NULL)) AS sla_sample,
                    ROUND(AVG(IF({CLOSED},TIMESTAMPDIFF(SECOND,i.created_at,r.resolved_at)/3600,NULL)),1) AS avg_hours
                    FROM issues i {join} LEFT JOIN v_issue_resolved_at r ON r.issue_id=i.issue_id
                    WHERE {condition} GROUP BY {identifier},{label} ORDER BY reports DESC,label LIMIT 400""",
                arguments,
            )
            groups = cur.fetchall()
            cur.execute(
                f"""SELECT CAST(FLOOR(i.latitude*100)/100 AS CHAR) AS lat_cell,
                           CAST(FLOOR(i.longitude*100)/100 AS CHAR) AS lng_cell,
                           c.category_name AS category, COUNT(*) AS reports
                    FROM issues i JOIN issue_categories c ON i.category_id=c.category_id
                    WHERE {condition} AND i.latitude IS NOT NULL AND i.longitude IS NOT NULL
                    GROUP BY lat_cell,lng_cell,i.category_id,c.category_name
                    HAVING COUNT(*)>=3 AND COUNT(DISTINCT i.citizen_id)>=3
                    ORDER BY reports DESC,category,lat_cell,lng_cell LIMIT 20""", arguments,
            )
            hotspots = cur.fetchall()
        return jsonify(start=start.isoformat(), end=end.isoformat(), group=group, groups=groups, hotspots=hotspots)
