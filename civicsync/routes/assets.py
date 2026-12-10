"""CivicSync — Infrastructure Asset Registry, Preventive Maintenance, Resources & Contractors."""

from datetime import timedelta
import uuid

from flask import Blueprint, g, jsonify, request

from civicsync.config import STAFF_SUPERVISOR_ROLES
from civicsync.db import get_db, tx_cursor
from civicsync.security import require_any_auth, require_staff, utcnow
from civicsync.services.audit import record_audit_event
from civicsync.services.workflow import parse_coord

assets_bp = Blueprint("assets", __name__)


@assets_bp.get("/api/assets")
@require_any_auth
def list_assets():
    ward_id = request.args.get("ward_id")
    asset_type = request.args.get("asset_type")
    q = (request.args.get("q") or "").strip()

    where = ["1=1"]
    params = []
    if ward_id:
        where.append("a.ward_id = %s")
        params.append(ward_id)
    if asset_type:
        where.append("a.asset_type = %s")
        params.append(asset_type)
    if q:
        like = f"%{q}%"
        where.append("(a.asset_code LIKE %s OR a.asset_name LIKE %s OR a.location_text LIKE %s)")
        params.extend([like, like, like])

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            f"""SELECT a.*, w.ward_name, d.dept_name,
                       (SELECT COUNT(*) FROM issues i WHERE i.asset_id = a.asset_id) AS linked_issues,
                       (SELECT COUNT(*) FROM work_orders wo WHERE wo.asset_id = a.asset_id AND wo.status NOT IN ('Resolved','Cancelled')) AS open_work_orders
                FROM infrastructure_assets a
                LEFT JOIN wards w ON w.ward_id = a.ward_id
                LEFT JOIN departments d ON d.dept_id = a.dept_id
                WHERE {' AND '.join(where)}
                ORDER BY FIELD(a.condition_status, 'critical', 'poor', 'fair', 'good', 'decommissioned'), a.asset_code
                LIMIT 200""",
            params,
        )
        return jsonify(cur.fetchall())


@assets_bp.post("/api/assets")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def create_asset():
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get("asset_name") or "").strip()[:180]
    atype = (data.get("asset_type") or "").strip()[:60]
    lat = parse_coord(data.get("latitude"), -90, 90)
    lng = parse_coord(data.get("longitude"), -180, 180)
    if not name or not atype or lat is None or lng is None:
        return jsonify({"error": "asset_name, asset_type, latitude, and longitude are required"}), 400

    code = (data.get("asset_code") or f"AST-{uuid.uuid4().hex[:6].upper()}").strip()[:50]
    qr_token = f"CS-QR-{uuid.uuid4().hex[:12].upper()}"
    cond = data.get("condition_status", "good")
    if cond not in ("good", "fair", "poor", "critical", "decommissioned"):
        cond = "good"

    with tx_cursor() as cur:
        cur.execute(
            """INSERT INTO infrastructure_assets
               (asset_code, qr_token, asset_name, asset_type, dept_id, ward_id, latitude, longitude, location_text, condition_status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                code, qr_token, name, atype, data.get("dept_id") or None, data.get("ward_id") or None,
                lat, lng, (data.get("location_text") or "").strip()[:255] or None, cond,
            ),
        )
        aid = cur.lastrowid
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="asset.create",
            entity_type="asset",
            entity_id=code,
            new_value={"asset_type": atype, "condition": cond},
        )
    return jsonify({"asset_id": aid, "asset_code": code, "qr_token": qr_token}), 201


@assets_bp.get("/api/assets/qr/<qr_token>")
def lookup_asset_by_qr(qr_token):
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT a.asset_id, a.asset_code, a.qr_token, a.asset_name, a.asset_type,
                      a.ward_id, w.ward_name, a.dept_id, d.dept_name,
                      a.latitude, a.longitude, a.location_text, a.condition_status
               FROM infrastructure_assets a
               LEFT JOIN wards w ON w.ward_id = a.ward_id
               LEFT JOIN departments d ON d.dept_id = a.dept_id
               WHERE a.qr_token = %s OR a.asset_code = %s""",
            (qr_token, qr_token),
        )
        asset = cur.fetchone()
    if not asset:
        return jsonify({"error": "Asset not found"}), 404
    return jsonify(asset)


@assets_bp.post("/api/assets/<int:asset_id>/inspect")
@require_staff()
def inspect_asset(asset_id):
    data = request.get_json(force=True, silent=True) or {}
    cond = data.get("condition_status")
    notes = (data.get("notes") or "").strip()[:400]
    if cond not in ("good", "fair", "poor", "critical", "decommissioned"):
        return jsonify({"error": "Invalid condition_status"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT asset_code, condition_status FROM infrastructure_assets WHERE asset_id = %s FOR UPDATE", (asset_id,))
        asset = cur.fetchone()
        if not asset:
            return jsonify({"error": "Asset not found"}), 404
        cur.execute(
            "UPDATE infrastructure_assets SET condition_status = %s, last_inspected_at = NOW() WHERE asset_id = %s",
            (cond, asset_id),
        )
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="asset.inspect",
            entity_type="asset",
            entity_id=asset["asset_code"],
            prev_value={"condition_status": asset["condition_status"]},
            new_value={"condition_status": cond},
            reason=notes,
        )
    return jsonify({"success": True, "condition_status": cond})


# ---------------------------------------------------------------------------
# Preventive Maintenance Planner
# ---------------------------------------------------------------------------
@assets_bp.get("/api/maintenance/schedules")
@require_staff()
def list_maintenance_schedules():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT ms.*, a.asset_code, a.asset_name, w.ward_name, d.dept_name,
                      (ms.next_due_at <= NOW()) AS is_due
               FROM maintenance_schedules ms
               LEFT JOIN infrastructure_assets a ON a.asset_id = ms.asset_id
               LEFT JOIN wards w ON w.ward_id = ms.ward_id
               LEFT JOIN departments d ON d.dept_id = ms.dept_id
               WHERE ms.is_active = TRUE
               ORDER BY ms.next_due_at ASC"""
        )
        return jsonify(cur.fetchall())


@assets_bp.post("/api/maintenance/schedules")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def create_maintenance_schedule():
    data = request.get_json(force=True, silent=True) or {}
    title = (data.get("title") or "").strip()[:200]
    desc = (data.get("task_description") or "").strip()
    interval_days = max(1, min(365, int(data.get("interval_days", 30))))
    if not title or not desc:
        return jsonify({"error": "title and task_description are required"}), 400
    next_due = utcnow() + timedelta(days=int(data.get("start_in_days", 0)))

    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO maintenance_schedules
               (asset_id, dept_id, ward_id, title, task_description, interval_days, next_due_at, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                data.get("asset_id") or None,
                data.get("dept_id") or None,
                data.get("ward_id") or None,
                title,
                desc,
                interval_days,
                next_due,
                g.staff["staff_id"],
            ),
        )
        sid = cur.lastrowid
    return jsonify({"schedule_id": sid, "ok": True}), 201


@assets_bp.post("/api/maintenance/run-due")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def run_due_maintenance():
    """Idempotently generate preventive work orders for overdue maintenance schedules."""
    now = utcnow()
    generated = []
    with tx_cursor() as cur:
        cur.execute(
            """SELECT ms.*, a.latitude, a.longitude, a.location_text
               FROM maintenance_schedules ms
               LEFT JOIN infrastructure_assets a ON a.asset_id = ms.asset_id
               WHERE ms.is_active = TRUE AND ms.next_due_at <= %s
               FOR UPDATE""",
            (now,),
        )
        due_list = cur.fetchall()
        for ms in due_list:
            # Prevent duplicate open preventive work orders for the same schedule title/asset
            cur.execute(
                """SELECT work_order_id FROM work_orders
                   WHERE is_preventive = TRUE AND title = %s
                     AND (%s IS NULL OR asset_id = %s)
                     AND status NOT IN ('Resolved', 'Cancelled')
                   LIMIT 1""",
                (ms["title"], ms["asset_id"], ms["asset_id"]),
            )
            if cur.fetchone():
                continue

            wo_code = f"WO-PM-{ms['schedule_id']}-{uuid.uuid4().hex[:4].upper()}"
            sla_due = now + timedelta(hours=48)
            cur.execute(
                """INSERT INTO work_orders
                   (work_order_code, dept_id, ward_id, asset_id, title, description,
                    priority, status, latitude, longitude, location_text, sla_due_at, is_preventive)
                   VALUES (%s, %s, %s, %s, %s, %s, 'med', 'Accepted', %s, %s, %s, %s, TRUE)""",
                (
                    wo_code, ms["dept_id"], ms["ward_id"], ms["asset_id"],
                    ms["title"], ms["task_description"], ms.get("latitude"), ms.get("longitude"),
                    ms.get("location_text"), sla_due,
                ),
            )
            wo_id = cur.lastrowid
            cur.execute(
                """INSERT INTO work_order_history (work_order_id, from_status, to_status, actor_type, actor_id, actor_name, note)
                   VALUES (%s, NULL, 'Accepted', 'system', %s, %s, 'Generated from preventive maintenance schedule')""",
                (wo_id, g.staff["staff_id"], g.staff["full_name"]),
            )
            next_due = now + timedelta(days=int(ms["interval_days"] or 30))
            cur.execute(
                "UPDATE maintenance_schedules SET last_generated_at = %s, next_due_at = %s WHERE schedule_id = %s",
                (now, next_due, ms["schedule_id"]),
            )
            generated.append({"schedule_id": ms["schedule_id"], "work_order_code": wo_code})

    return jsonify({"generated_count": len(generated), "generated": generated})


# ---------------------------------------------------------------------------
# Resource & Contractor Management
# ---------------------------------------------------------------------------
@assets_bp.get("/api/resources")
@require_staff()
def list_resources():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT r.*, d.dept_name, w.ward_name
               FROM resources r
               LEFT JOIN departments d ON d.dept_id = r.dept_id
               LEFT JOIN wards w ON w.ward_id = r.ward_id
               ORDER BY r.resource_type, r.resource_name"""
        )
        resources = cur.fetchall()
        cur.execute(
            """SELECT c.*, d.dept_name
               FROM contractors c
               LEFT JOIN departments d ON d.dept_id = c.dept_id
               WHERE c.is_active = TRUE
               ORDER BY c.company_name"""
        )
        contractors = cur.fetchall()
    return jsonify({"resources": resources, "contractors": contractors})


@assets_bp.post("/api/staff/work-orders/<int:wo_id>/resources")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def allocate_work_order_resource(wo_id):
    data = request.get_json(force=True, silent=True) or {}
    resource_id = data.get("resource_id")
    qty = max(1, int(data.get("qty", 1)))
    notes = (data.get("notes") or "").strip()[:255] or None
    if not resource_id:
        return jsonify({"error": "resource_id required"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT work_order_code FROM work_orders WHERE work_order_id = %s", (wo_id,))
        wo = cur.fetchone()
        if not wo:
            return jsonify({"error": "Work order not found"}), 404
        cur.execute("SELECT resource_id, resource_name, available_qty, unit_cost FROM resources WHERE resource_id = %s FOR UPDATE", (resource_id,))
        res = cur.fetchone()
        if not res:
            return jsonify({"error": "Resource not found"}), 404
        if res["available_qty"] < qty:
            return jsonify({"error": f"Only {res['available_qty']} available for {res['resource_name']}"}), 409

        est_cost = float(res["unit_cost"] or 0) * qty
        cur.execute("UPDATE resources SET available_qty = available_qty - %s WHERE resource_id = %s", (qty, resource_id))
        cur.execute(
            """INSERT INTO work_order_resources (work_order_id, resource_id, qty, estimated_cost, notes)
               VALUES (%s, %s, %s, %s, %s)""",
            (wo_id, resource_id, qty, est_cost, notes),
        )
        cur.execute(
            "UPDATE work_orders SET estimated_cost = COALESCE(estimated_cost, 0) + %s WHERE work_order_id = %s",
            (est_cost, wo_id),
        )
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="work_order.allocate_resource",
            entity_type="work_order",
            entity_id=wo["work_order_code"],
            new_value={"resource": res["resource_name"], "qty": qty, "estimated_cost": est_cost},
        )
    return jsonify({"success": True, "estimated_cost": est_cost}), 201
