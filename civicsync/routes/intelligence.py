"""CivicSync — Explainable AI Trust Center, City Pulse, Predictive Risk, Copilot, Audit & Notifications."""

from flask import Blueprint, g, jsonify, request

from civicsync.config import STAFF_SUPERVISOR_ROLES
from civicsync.db import get_db, tx_cursor
from civicsync.security import require_any_auth, require_staff
from civicsync.services.audit import record_audit_event
from civicsync.services.intelligence import (
    compute_city_pulse,
    compute_predictive_risk,
    run_copilot_query,
)
from civicsync.services.workflow import transition_work_order

intelligence_bp = Blueprint("intelligence", __name__)


@intelligence_bp.get("/api/ai/trust-center")
@require_staff()
def ai_trust_center():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT
                 COUNT(*) AS total_requests,
                 SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS successful_requests,
                 SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_requests,
                 SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_requests,
                 SUM(CASE WHEN fallback_used = TRUE THEN 1 ELSE 0 END) AS fallback_used_count,
                 SUM(CASE WHEN human_override = TRUE THEN 1 ELSE 0 END) AS override_count,
                 ROUND(AVG(latency_ms), 0) AS avg_latency_ms
               FROM ai_decisions"""
        )
        summary = cur.fetchone() or {}
        total = int(summary.get("total_requests") or 0)
        done = int(summary.get("successful_requests") or 0)
        overrides = int(summary.get("override_count") or 0)
        summary["acceptance_rate_pct"] = round(100.0 * max(0, done - overrides) / done, 1) if done else None
        summary["override_rate_pct"] = round(100.0 * overrides / total, 1) if total else None

        cur.execute(
            """SELECT ad.decision_id, ad.recommendation_uuid, ad.task_type, ad.model_used, ad.fallback_used,
                      ad.confidence_indicator, ad.validation_passed, ad.human_override, ad.override_reason,
                      ad.latency_ms, ad.status, ad.error_message, ad.created_at,
                      ad.input_summary_json, ad.output_json, ad.accepted_decision_json,
                      i.issue_code, wo.work_order_code, st.full_name AS override_by_name
               FROM ai_decisions ad
               LEFT JOIN issues i ON i.issue_id = ad.issue_id
               LEFT JOIN work_orders wo ON wo.work_order_id = ad.work_order_id
               LEFT JOIN staff st ON st.staff_id = ad.override_by_staff_id
               ORDER BY ad.created_at DESC
               LIMIT 40"""
        )
        decisions = cur.fetchall()
    return jsonify(
        {
            "summary": summary,
            "decisions": decisions,
            "calibration_note": "Confidence indicators are uncalibrated model self-estimates; server validation & human review enforce operational safety.",
        }
    )


@intelligence_bp.post("/api/ai/decisions/<rec_uuid>/override")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def override_ai_decision(rec_uuid):
    data = request.get_json(force=True, silent=True) or {}
    reason = (data.get("reason") or "").strip()[:500]
    if not reason:
        return jsonify({"error": "Override reason is required"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT decision_id, issue_id, work_order_id FROM ai_decisions WHERE recommendation_uuid = %s FOR UPDATE", (rec_uuid,))
        dec = cur.fetchone()
        if not dec:
            return jsonify({"error": "AI decision record not found"}), 404
        cur.execute(
            """UPDATE ai_decisions
               SET human_override = TRUE, override_by_staff_id = %s, override_reason = %s
               WHERE decision_id = %s""",
            (g.staff["staff_id"], reason, dec["decision_id"]),
        )
        if dec["issue_id"]:
            cur.execute("UPDATE issues SET ai_needs_review = FALSE WHERE issue_id = %s", (dec["issue_id"],))
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="ai.override",
            entity_type="ai_decision",
            entity_id=rec_uuid,
            new_value={"human_override": True},
            reason=reason,
        )
    return jsonify({"success": True})


@intelligence_bp.get("/api/analytics/city-pulse")
@require_any_auth
def api_city_pulse():
    db = get_db()
    with db.cursor() as cur:
        return jsonify(compute_city_pulse(cur))


@intelligence_bp.get("/api/analytics/predictive-risk")
@require_staff()
def api_predictive_risk():
    db = get_db()
    with db.cursor() as cur:
        return jsonify(compute_predictive_risk(cur))


@intelligence_bp.post("/api/copilot/query")
@require_staff()
def copilot_query():
    data = request.get_json(force=True, silent=True) or {}
    question = (data.get("question") or "").strip()
    try:
        db = get_db()
        with db.cursor() as cur:
            res = run_copilot_query(cur, staff=g.staff, question=question)
            record_audit_event(
                cur,
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                action="copilot.query",
                entity_type="copilot",
                entity_id=g.staff["employee_code"],
                new_value={"question": question[:180], "model": res["model"]},
            )
        return jsonify(res)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@intelligence_bp.post("/api/copilot/confirm-action")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def copilot_confirm_action():
    """Explicit confirmation endpoint for copilot-proposed operational mutations."""
    data = request.get_json(force=True, silent=True) or {}
    if not data.get("confirmed"):
        return jsonify({"error": "Explicit confirmation required before modifying operational records"}), 400
    wo_id = data.get("work_order_id")
    to_status = data.get("to_status")
    note = (data.get("note") or "Confirmed via CivicSync Copilot").strip()[:400]
    if not wo_id or not to_status:
        return jsonify({"error": "work_order_id and to_status required"}), 400
    try:
        with tx_cursor() as cur:
            res = transition_work_order(
                cur,
                work_order_id=int(wo_id),
                to_status=to_status,
                actor_type="staff",
                actor_id=g.staff["staff_id"],
                actor_name=g.staff["full_name"],
                note=note,
            )
        return jsonify({"success": True, **res})
    except (ValueError, LookupError) as e:
        return jsonify({"error": str(e)}), 400


@intelligence_bp.get("/api/audit/events")
@require_staff(roles=["supervisor", "dept_head", "municipal_admin", "super_admin", "auditor"])
def list_audit_events():
    entity_type = request.args.get("entity_type")
    limit = min(200, max(1, int(request.args.get("limit", 80))))
    where = ["1=1"]
    params = []
    if entity_type:
        where.append("entity_type = %s")
        params.append(entity_type)
    params.append(limit)
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            f"SELECT * FROM audit_events WHERE {' AND '.join(where)} ORDER BY audit_id DESC LIMIT %s",
            params,
        )
        return jsonify(cur.fetchall())


@intelligence_bp.get("/api/notifications")
@require_any_auth
def get_notifications():
    db = get_db()
    with db.cursor() as cur:
        if g.staff:
            cur.execute(
                """SELECT * FROM notifications
                   WHERE recipient_type = 'staff' AND recipient_id = %s
                   ORDER BY created_at DESC LIMIT 50""",
                (g.staff["staff_id"],),
            )
        else:
            cur.execute(
                """SELECT * FROM notifications
                   WHERE recipient_type = 'citizen' AND recipient_id = %s
                   ORDER BY created_at DESC LIMIT 50""",
                (g.citizen["citizen_id"],),
            )
        rows = cur.fetchall()
    return jsonify(rows)


@intelligence_bp.post("/api/notifications/read-all")
@require_any_auth
def mark_all_notifications_read():
    db = get_db()
    with db.cursor() as cur:
        if g.staff:
            cur.execute("UPDATE notifications SET is_read = TRUE WHERE recipient_type = 'staff' AND recipient_id = %s", (g.staff["staff_id"],))
        else:
            cur.execute("UPDATE notifications SET is_read = TRUE WHERE recipient_type = 'citizen' AND recipient_id = %s", (g.citizen["citizen_id"],))
    return jsonify({"success": True})
