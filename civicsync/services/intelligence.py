"""CivicSync — Intelligence orchestration, Explainable AI Trust Center, Analytics & Copilot."""

import json
import uuid

from civicsync.config import AI_MAX_PER_CITIZEN_PER_HOUR, DEPT_BY_CATEGORY, DEPT_FALLBACK_MAP
from civicsync.services.workflow import haversine_m, parse_coord
import gemini_service


def local_triage_fallback(title, description, selected_category, selected_severity, categories, departments):
    """Deterministic fallback classification so civic workflows never stall."""
    cat_ids = {cid for cid, _ in categories}
    text_l = f"{title} {description}".lower()

    inferred_cat = None
    keyword_map = [
        ("pothole", ("pothole", "crater", "road pit", "gaddha")),
        ("road", ("road", "pavement", "asphalt", "footpath", "sadak")),
        ("light", ("streetlight", "street light", "lamp", "dark", "bulb", "pole light")),
        ("water", ("water", "pipe", "leak", "burst", "paani")),
        ("flood", ("flood", "waterlog", "submerged", "jalbharav")),
        ("drain", ("drain", "manhole", "sewer", "gutter", "nala")),
        ("waste", ("garbage", "trash", "bin", "waste", "kachra")),
        ("dump", ("dumping", "debris", "rubble", "illegal dump")),
        ("sanitation", ("toilet", "sanitation", "hygiene", "urinal", "sewage")),
        ("green", ("tree", "branch", "park", "overgrown", "vegetation")),
        ("air", ("smoke", "noise", "dust", "pollution", "burning")),
        ("infra", ("bench", "railing", "signage", "bus shelter", "damaged public")),
    ]
    for cid, kws in keyword_map:
        if cid in cat_ids and any(k in text_l for k in kws):
            inferred_cat = cid
            break

    if selected_category in cat_ids:
        category_id = selected_category
    elif inferred_cat:
        category_id = inferred_cat
    else:
        category_id = "road" if "road" in cat_ids else (next(iter(cat_ids)) if cat_ids else "road")

    if selected_severity in {"high", "med", "low"}:
        severity = selected_severity
    elif any(w in text_l for w in ("urgent", "danger", "live wire", "open manhole", "flooding", "accident")):
        severity = "high"
    else:
        severity = "med"

    target_dept = DEPT_BY_CATEGORY.get(category_id, "Roads")
    if target_dept not in departments:
        target_dept = DEPT_FALLBACK_MAP.get(target_dept, departments[0] if departments else "Roads")

    return {
        "category_id": category_id,
        "severity": severity,
        "summary": (description or title or "Civic report queued for manual review.").strip()[:240],
        "suggested_title": (title or "Civic issue report")[:90],
        "department": target_dept,
        "risk": "Safety hazard" if severity == "high" else "Service disruption",
        "detected_language": "English / unknown",
        "duplicate_signal": "none",
        "similar_issue_code": "",
        "duplicate_reason": "",
        "confidence": 0.0,
        "missing_info": [] if (description and len(description) > 15) else ["Add more detail or landmark for faster dispatch"],
    }


def ai_over_hourly_limit(cur, citizen_id):
    cur.execute(
        """SELECT COUNT(*) AS n FROM issues
           WHERE citizen_id = %s AND ai_status = 'done'
             AND ai_processed_at > (NOW() - INTERVAL 1 HOUR)""",
        (citizen_id,),
    )
    row = cur.fetchone()
    return (row["n"] if row else 0) >= AI_MAX_PER_CITIZEN_PER_HOUR


def record_ai_decision(
    cur,
    *,
    issue_id=None,
    work_order_id=None,
    task_type,
    model_used,
    fallback_used,
    input_summary,
    output_obj,
    confidence_indicator,
    validation_passed,
    validation_errors=None,
    accepted_decision=None,
    latency_ms=None,
    status="done",
    error_message=None,
):
    rec_uuid = str(uuid.uuid4())
    cur.execute(
        """INSERT INTO ai_decisions
           (recommendation_uuid, issue_id, work_order_id, task_type, model_used, fallback_used,
            input_summary_json, output_json, confidence_indicator, validation_passed,
            validation_errors, accepted_decision_json, latency_ms, status, error_message)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            rec_uuid,
            issue_id,
            work_order_id,
            task_type[:50],
            (model_used or "")[:100] or None,
            bool(fallback_used),
            json.dumps(input_summary, default=str),
            json.dumps(output_obj, default=str) if output_obj is not None else None,
            confidence_indicator,
            bool(validation_passed),
            (validation_errors or "")[:500] or None,
            json.dumps(accepted_decision, default=str) if accepted_decision is not None else None,
            latency_ms,
            status,
            (error_message or "")[:500] or None,
        ),
    )
    return rec_uuid


def compute_priority_explanation(issue):
    """Transparent, non-discriminatory priority scoring (0-100) based solely on infrastructure & safety."""
    sev_pts = {"critical": 45, "high": 38, "med": 22, "low": 10}.get(issue.get("severity") or "med", 20)
    corroboration = min(20, max(0, (int(issue.get("corroboration_count") or 1) - 1) * 5))
    reopen_pts = min(15, int(issue.get("reopened_count") or 0) * 8)
    age_hrs = max(0, float(issue.get("age_hours") or 0))
    age_pts = min(20, int(age_hrs / 6))
    total = min(100, sev_pts + corroboration + reopen_pts + age_pts)
    return {
        "score": total,
        "factors": {
            "severity_risk": sev_pts,
            "corroborating_reports": corroboration,
            "recurrence_reopened": reopen_pts,
            "pending_duration": age_pts,
        },
        "note": "Calculated strictly from severity, corroboration count, reopening history, and open duration.",
    }


def recommend_workers_for_work_order(cur, work_order):
    """Score eligible workers in the work order's department with transparent explanations."""
    dept_id = work_order.get("dept_id")
    ward_id = work_order.get("ward_id")
    wo_lat = parse_coord(work_order.get("latitude"), -90, 90)
    wo_lng = parse_coord(work_order.get("longitude"), -180, 180)
    title_l = f"{work_order.get('title', '')} {work_order.get('description', '')}".lower()

    cur.execute(
        """SELECT s.staff_id, s.full_name, s.role, s.dept_id, s.ward_id, s.duty_status,
                  s.skills_text, s.is_contractor, s.contractor_org,
                  d.dept_name, w.ward_name, w.center_lat, w.center_lng,
                  (SELECT COUNT(*) FROM work_orders wo2
                   WHERE wo2.assigned_staff_id = s.staff_id
                     AND wo2.status NOT IN ('Resolved', 'Duplicate', 'Rejected', 'Cancelled')) AS active_load
           FROM staff s
           LEFT JOIN departments d ON d.dept_id = s.dept_id
           LEFT JOIN wards w ON w.ward_id = s.ward_id
           WHERE s.is_active = TRUE
             AND s.role IN ('field_worker', 'field_officer', 'contractor', 'supervisor')
             AND (%s IS NULL OR s.dept_id = %s)""",
        (dept_id, dept_id),
    )
    candidates = cur.fetchall()
    ranked = []
    for c in candidates:
        score = 0
        reasons = []

        # Department eligibility (required filter above, bonus clarity)
        if dept_id and c["dept_id"] == dept_id:
            score += 35
            reasons.append(f"Department match ({c['dept_name']})")

        # Duty status
        duty_pts = {"available": 25, "onsite": 14, "offduty": 0}.get(c["duty_status"] or "available", 10)
        score += duty_pts
        reasons.append(f"Status: {c['duty_status']}")

        # Workload capacity
        load = int(c["active_load"] or 0)
        load_pts = max(0, 20 - load * 4)
        score += load_pts
        reasons.append(f"Active tasks: {load}")

        # Ward & distance proximity (using ward center or work-site distance when available)
        dist_km = None
        if ward_id and c["ward_id"] == ward_id:
            score += 15
            reasons.append(f"Assigned to same ward ({c['ward_name']})")
        elif wo_lat is not None and wo_lng is not None and c.get("center_lat") and c.get("center_lng"):
            d_m = haversine_m(wo_lat, wo_lng, float(c["center_lat"]), float(c["center_lng"]))
            dist_km = round(d_m / 1000.0, 1)
            prox_pts = max(0, int(12 - dist_km))
            score += prox_pts
            reasons.append(f"~{dist_km} km from ward base")

        # Skills match
        skills = [sk.strip().lower() for sk in (c.get("skills_text") or "").split(",") if sk.strip()]
        matched_skills = [sk for sk in skills if sk in title_l]
        if matched_skills:
            score += 10
            reasons.append(f"Skill match: {', '.join(matched_skills)}")

        ranked.append(
            {
                "staff_id": c["staff_id"],
                "full_name": c["full_name"],
                "role": c["role"],
                "dept_name": c["dept_name"],
                "ward_name": c["ward_name"],
                "duty_status": c["duty_status"],
                "active_load": load,
                "is_contractor": bool(c["is_contractor"]),
                "distance_km": dist_km,
                "match_score": min(100, score),
                "explanation": " · ".join(reasons),
            }
        )
    ranked.sort(key=lambda r: (-r["match_score"], r["active_load"], r["full_name"]))
    return ranked[:8]


def compute_city_pulse(cur):
    """Compute real, transparent City Pulse metrics and documented composite index."""
    cur.execute(
        """SELECT
             COUNT(*) AS total_issues,
             SUM(CASE WHEN status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END) AS closed_issues,
             SUM(CASE WHEN status = 'Verified' THEN 1 ELSE 0 END) AS verified_issues,
             SUM(CASE WHEN status = 'Reopened' OR reopened_count > 0 THEN 1 ELSE 0 END) AS reopened_issues,
             AVG(citizen_rating) AS avg_satisfaction
           FROM issues"""
    )
    iss_row = cur.fetchone() or {}

    cur.execute(
        """SELECT
             COUNT(*) AS total_wo,
             SUM(CASE WHEN status NOT IN ('Resolved', 'Duplicate', 'Rejected', 'Cancelled')
                       AND sla_due_at IS NOT NULL AND sla_due_at < NOW() AND sla_paused_at IS NULL
                 THEN 1 ELSE 0 END) AS overdue_wo,
             SUM(CASE WHEN status = 'Resolved' AND verified_at IS NOT NULL AND sla_due_at IS NOT NULL
                       AND verified_at <= sla_due_at THEN 1 ELSE 0 END) AS on_time_resolved,
             SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) AS resolved_wo,
             AVG(CASE WHEN completed_at IS NOT NULL THEN TIMESTAMPDIFF(HOUR, created_at, completed_at) END) AS avg_res_hours
           FROM work_orders"""
    )
    wo_row = cur.fetchone() or {}

    total_issues = int(iss_row.get("total_issues") or 0)
    closed_issues = int(iss_row.get("closed_issues") or 0)
    reopened_issues = int(iss_row.get("reopened_issues") or 0)
    total_wo = int(wo_row.get("total_wo") or 0)
    overdue_wo = int(wo_row.get("overdue_wo") or 0)
    resolved_wo = int(wo_row.get("resolved_wo") or 0)
    on_time_resolved = int(wo_row.get("on_time_resolved") or 0)
    avg_res_hours = round(float(wo_row["avg_res_hours"]), 1) if wo_row.get("avg_res_hours") is not None else None
    avg_sat = round(float(iss_row["avg_satisfaction"]), 2) if iss_row.get("avg_satisfaction") is not None else None

    resolution_rate = round(100.0 * closed_issues / total_issues, 1) if total_issues else 0.0
    sla_compliance = round(100.0 * on_time_resolved / resolved_wo, 1) if resolved_wo else 100.0 if total_wo == 0 else 0.0
    reopen_rate = round(100.0 * reopened_issues / max(1, closed_issues + reopened_issues), 1)
    open_wo = max(1, total_wo - resolved_wo)
    overdue_penalty = round(100.0 * overdue_wo / open_wo, 1)

    # Documented composite formula (0-100):
    #   40% SLA compliance + 35% Resolution rate + 25% Stability (100 - reopen_rate*2 - overdue_penalty*0.5)
    stability = max(0.0, 100.0 - reopen_rate * 2.0 - overdue_penalty * 0.5)
    composite_index = round(0.40 * sla_compliance + 0.35 * resolution_rate + 0.25 * stability, 1) if total_issues else None

    cur.execute(
        """SELECT w.ward_id, w.ward_name, w.sla_hours,
                  COUNT(i.issue_id) AS total_issues,
                  SUM(CASE WHEN i.status NOT IN ('Resolved','Verified','Duplicate','Rejected') THEN 1 ELSE 0 END) AS open_issues,
                  SUM(CASE WHEN i.status IN ('Resolved','Verified') THEN 1 ELSE 0 END) AS resolved_issues,
                  SUM(CASE WHEN i.reopened_count > 0 THEN 1 ELSE 0 END) AS reopened_issues,
                  ROUND(AVG(CASE WHEN r.resolved_at IS NOT NULL
                            THEN TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at) END), 1) AS avg_resolution_hours
           FROM wards w
           LEFT JOIN issues i ON i.ward_id = w.ward_id
           LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
           GROUP BY w.ward_id, w.ward_name, w.sla_hours
           ORDER BY open_issues DESC, w.ward_name"""
    )
    ward_burden = cur.fetchall()

    return {
        "composite_health_index": composite_index,
        "formula": {
            "description": "0.40 * SLA_Compliance_Pct + 0.35 * Resolution_Rate_Pct + 0.25 * Stability_Score",
            "stability_definition": "max(0, 100 - 2 * Reopen_Rate_Pct - 0.5 * Open_Overdue_Pct)",
            "limitations": "Reflects reported issues only; wards with higher citizen reporting engagement may show higher issue volumes without indicating worse physical infrastructure.",
        },
        "metrics": {
            "total_issues": total_issues,
            "closed_issues": closed_issues,
            "resolution_rate_pct": resolution_rate,
            "sla_compliance_pct": sla_compliance,
            "reopen_rate_pct": reopen_rate,
            "overdue_work_orders": overdue_wo,
            "avg_resolution_hours": avg_res_hours,
            "avg_citizen_satisfaction": avg_sat,
        },
        "ward_burden": ward_burden,
    }


def compute_predictive_risk(cur):
    """Explainable heuristic & descriptive risk indicators (no fabricated ML accuracy)."""
    cur.execute(
        """SELECT w.ward_id, w.ward_name, ic.category_id, ic.category_name,
                  COUNT(i.issue_id) AS issue_total,
                  SUM(CASE WHEN i.created_at >= NOW() - INTERVAL 14 DAY THEN 1 ELSE 0 END) AS recent_14d_total,
                  SUM(CASE WHEN i.reopened_count > 0 THEN 1 ELSE 0 END) AS reopened_total,
                  SUM(CASE WHEN i.severity = 'high' THEN 1 ELSE 0 END) AS high_sev_total
           FROM issues i
           JOIN wards w ON w.ward_id = i.ward_id
           JOIN issue_categories ic ON ic.category_id = i.category_id
           GROUP BY w.ward_id, w.ward_name, ic.category_id, ic.category_name
           HAVING issue_total >= 1
           ORDER BY (SUM(CASE WHEN i.created_at >= NOW() - INTERVAL 14 DAY THEN 1 ELSE 0 END) * 2
                     + SUM(CASE WHEN i.reopened_count > 0 THEN 1 ELSE 0 END) * 3
                     + SUM(CASE WHEN i.severity = 'high' THEN 1 ELSE 0 END) * 2
                     + COUNT(i.issue_id)) DESC
           LIMIT 12"""
    )
    patterns = []
    for r in cur.fetchall():
        risk_score = min(
            100,
            int(r["issue_total"]) * 8 + int(r["recent_14d_total"]) * 12 + int(r["reopened_total"]) * 18 + int(r["high_sev_total"]) * 10,
        )
        level = "high" if risk_score >= 65 else ("elevated" if risk_score >= 35 else "baseline")
        patterns.append(
            {
                "ward_id": r["ward_id"],
                "ward_name": r["ward_name"],
                "category_id": r["category_id"],
                "category_name": r["category_name"],
                "total_reports": int(r["issue_total"]),
                "recent_14d": int(r["recent_14d_total"]),
                "reopened_count": int(r["reopened_total"]),
                "high_severity_count": int(r["high_sev_total"]),
                "heuristic_risk_score": risk_score,
                "risk_level": level,
                "recommendation": f"Schedule preventive inspection for {r['category_name']} in {r['ward_name']}"
                if risk_score >= 35
                else "Monitor normal intake cadence",
            }
        )

    # Asset recurrence indicators
    cur.execute(
        """SELECT a.asset_id, a.asset_code, a.asset_name, a.asset_type, a.condition_status,
                  w.ward_name, COUNT(i.issue_id) AS linked_complaints
           FROM infrastructure_assets a
           LEFT JOIN wards w ON w.ward_id = a.ward_id
           LEFT JOIN issues i ON i.asset_id = a.asset_id
           GROUP BY a.asset_id, a.asset_code, a.asset_name, a.asset_type, a.condition_status, w.ward_name
           HAVING linked_complaints > 0 OR a.condition_status IN ('poor', 'critical')
           ORDER BY linked_complaints DESC, FIELD(a.condition_status, 'critical', 'poor', 'fair', 'good')
           LIMIT 10"""
    )
    at_risk_assets = cur.fetchall()

    return {
        "classification": "Descriptive trends & heuristic risk scoring (non-ML)",
        "methodology": "Weighted sum of total volume, 14-day recent surge, reopenings, and high-severity counts.",
        "hotspots": patterns,
        "at_risk_assets": at_risk_assets,
    }


def run_copilot_query(cur, *, staff, question):
    """Execute authorized, parameterized operational queries and return grounded response."""
    q = (question or "").strip()
    if not q:
        raise ValueError("Question cannot be empty")

    role = staff.get("canonical_role") or staff.get("role")
    dept_filter = staff["dept_id"] if role in ("dept_head", "field_worker", "contractor") else None
    ward_filter = staff["ward_id"] if role in ("field_worker",) else None

    # Gather scoped real operational context (parameterized SQL only)
    cur.execute(
        """SELECT w.ward_name,
                  COUNT(wo.work_order_id) AS total_wo,
                  SUM(CASE WHEN wo.status NOT IN ('Resolved','Duplicate','Rejected','Cancelled') THEN 1 ELSE 0 END) AS open_wo,
                  SUM(CASE WHEN wo.status NOT IN ('Resolved','Duplicate','Rejected','Cancelled')
                            AND wo.sla_due_at IS NOT NULL AND wo.sla_due_at < NOW() THEN 1 ELSE 0 END) AS overdue_wo
           FROM wards w
           LEFT JOIN work_orders wo ON wo.ward_id = w.ward_id
             AND (%s IS NULL OR wo.dept_id = %s)
             AND (%s IS NULL OR wo.ward_id = %s)
           GROUP BY w.ward_id, w.ward_name
           ORDER BY overdue_wo DESC, open_wo DESC""",
        (dept_filter, dept_filter, ward_filter, ward_filter),
    )
    ward_summary = cur.fetchall()

    cur.execute(
        """SELECT d.dept_name,
                  COUNT(wo.work_order_id) AS total_wo,
                  SUM(CASE WHEN wo.status NOT IN ('Resolved','Duplicate','Rejected','Cancelled') THEN 1 ELSE 0 END) AS open_wo,
                  SUM(CASE WHEN wo.status NOT IN ('Resolved','Duplicate','Rejected','Cancelled')
                            AND wo.sla_due_at IS NOT NULL AND wo.sla_due_at < NOW() THEN 1 ELSE 0 END) AS overdue_wo
           FROM departments d
           LEFT JOIN work_orders wo ON wo.dept_id = d.dept_id
             AND (%s IS NULL OR wo.dept_id = %s)
           GROUP BY d.dept_id, d.dept_name
           ORDER BY open_wo DESC""",
        (dept_filter, dept_filter),
    )
    dept_summary = cur.fetchall()

    cur.execute(
        """SELECT wo.work_order_code, i.issue_code, wo.title, wo.priority, wo.status,
                  wo.escalated_level, wo.sla_due_at, w.ward_name, d.dept_name,
                  s.full_name AS assigned_worker
           FROM work_orders wo
           LEFT JOIN issues i ON i.issue_id = wo.primary_issue_id
           LEFT JOIN wards w ON w.ward_id = wo.ward_id
           LEFT JOIN departments d ON d.dept_id = wo.dept_id
           LEFT JOIN staff s ON s.staff_id = wo.assigned_staff_id
           WHERE wo.status NOT IN ('Resolved', 'Duplicate', 'Rejected', 'Cancelled')
             AND (%s IS NULL OR wo.dept_id = %s)
             AND (%s IS NULL OR wo.ward_id = %s)
           ORDER BY FIELD(wo.priority, 'critical', 'high', 'med', 'low'), wo.escalated_level DESC, wo.created_at ASC
           LIMIT 15""",
        (dept_filter, dept_filter, ward_filter, ward_filter),
    )
    priority_work_orders = cur.fetchall()

    cur.execute(
        """SELECT e.escalation_id, wo.work_order_code, i.issue_code, e.level, e.reason, e.created_at
           FROM escalations e
           JOIN work_orders wo ON wo.work_order_id = e.work_order_id
           LEFT JOIN issues i ON i.issue_id = e.issue_id
           WHERE e.status = 'open'
             AND (%s IS NULL OR wo.dept_id = %s)
           ORDER BY e.created_at DESC LIMIT 10""",
        (dept_filter, dept_filter),
    )
    open_escalations = cur.fetchall()

    context = {
        "staff_scope": {"role": role, "dept_id": dept_filter, "ward_id": ward_filter},
        "ward_summary": ward_summary,
        "department_summary": dept_summary,
        "top_open_work_orders": priority_work_orders,
        "open_escalations": open_escalations,
    }

    gem = gemini_service.copilot_synthesize(question=q, context_data=context)
    if gem["status"] == "done" and gem["answer"]:
        answer = gem["answer"]
        mode = gem["model"]
    else:
        # Deterministic grounded synthesis when Gemini is unavailable
        ql = q.lower()
        lines = []
        if "overdue" in ql or "ward" in ql or "road" in ql:
            top_wards = [f"{w['ward_name']} ({w['overdue_wo']} overdue / {w['open_wo']} open)" for w in ward_summary[:3]]
            lines.append("Ward SLA status: " + (", ".join(top_wards) if top_wards else "No ward records found."))
        if "department" in ql or "backlog" in ql:
            top_depts = [f"{d['dept_name']} ({d['open_wo']} open, {d['overdue_wo']} overdue)" for d in dept_summary[:3]]
            lines.append("Department backlog: " + (", ".join(top_depts) if top_depts else "No department records found."))
        if "escalat" in ql:
            if open_escalations:
                lines.append(
                    "Open escalations: "
                    + "; ".join(f"{e['work_order_code']}/{e['issue_code']} L{e['level']} ({e['reason']})" for e in open_escalations[:5])
                )
            else:
                lines.append("There are currently 0 open SLA escalations in your authorized scope.")
        if not lines or "critical" in ql or "attention" in ql or "summary" in ql or "report" in ql:
            if priority_work_orders:
                lines.append(
                    "Immediate attention queue: "
                    + "; ".join(
                        f"{wo['work_order_code']} ({wo['issue_code']}, {wo['priority'].upper()}, {wo['status']}, {wo['ward_name']})"
                        for wo in priority_work_orders[:5]
                    )
                )
            else:
                lines.append("No open work orders require immediate attention in your scope.")
        answer = "\n\n".join(lines)
        mode = "deterministic-fallback"

    return {
        "question": q,
        "answer": answer,
        "model": mode,
        "citations": {
            "work_orders": [wo["work_order_code"] for wo in priority_work_orders[:6]],
            "issues": [wo["issue_code"] for wo in priority_work_orders[:6] if wo.get("issue_code")],
            "escalations": [e["work_order_code"] for e in open_escalations[:5]],
        },
        "context_snapshot": {
            "ward_summary": ward_summary,
            "department_summary": dept_summary,
        },
    }
