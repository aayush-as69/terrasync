"""CivicSync — Geospatial Intelligence, GeoJSON Boundaries, Map Modes & Spatial Analytics."""

import json
from flask import Blueprint, g, jsonify, request

from civicsync.config import DEMONSTRATION_WARDS, STAFF_SUPERVISOR_ROLES
from civicsync.db import get_db, tx_cursor
from civicsync.security import require_any_auth, require_staff
from civicsync.services.audit import record_audit_event
from civicsync.services.sla import compute_sla_state
from civicsync.services.workflow import find_duplicate_candidates, parse_coord, resolve_jurisdiction

geo_bp = Blueprint("geospatial", __name__)


@geo_bp.get("/api/geo/wards")
def geo_wards():
    """Return ward boundaries as a GeoJSON FeatureCollection with explicit boundary provenance."""
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT w.ward_id, w.ward_name, w.ward_code, w.sla_hours, w.center_lat, w.center_lng,
                      w.boundary_geojson, w.is_synthetic_boundary, z.zone_name,
                      COUNT(i.issue_id) AS total_issues,
                      SUM(CASE WHEN i.status NOT IN ('Resolved','Verified','Duplicate','Rejected') THEN 1 ELSE 0 END) AS open_issues
               FROM wards w
               LEFT JOIN zones z ON z.zone_id = w.zone_id
               LEFT JOIN issues i ON i.ward_id = w.ward_id
               GROUP BY w.ward_id, w.ward_name, w.ward_code, w.sla_hours, w.center_lat, w.center_lng,
                        w.boundary_geojson, w.is_synthetic_boundary, z.zone_name"""
        )
        rows = cur.fetchall()

    demo_by_name = {d["ward_name"]: d for d in DEMONSTRATION_WARDS}
    features = []
    for w in rows:
        geom = None
        if w.get("boundary_geojson"):
            try:
                geom = json.loads(w["boundary_geojson"])
            except Exception:
                geom = None
        if not geom and w["ward_name"] in demo_by_name:
            # Convert [lat, lng] to GeoJSON [lng, lat]
            ring = [[pt[1], pt[0]] for pt in demo_by_name[w["ward_name"]]["polygon"]]
            geom = {"type": "Polygon", "coordinates": [ring]}

        clat = float(w["center_lat"]) if w.get("center_lat") else demo_by_name.get(w["ward_name"], {}).get("center_lat")
        clng = float(w["center_lng"]) if w.get("center_lng") else demo_by_name.get(w["ward_name"], {}).get("center_lng")

        if geom:
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "ward_id": w["ward_id"],
                        "ward_name": w["ward_name"],
                        "ward_code": w["ward_code"],
                        "zone_name": w["zone_name"],
                        "sla_hours": w["sla_hours"],
                        "center_lat": clat,
                        "center_lng": clng,
                        "total_issues": int(w["total_issues"] or 0),
                        "open_issues": int(w["open_issues"] or 0),
                        "is_synthetic_boundary": bool(w.get("is_synthetic_boundary", True)),
                        "boundary_label": "Synthetic demonstration boundary" if w.get("is_synthetic_boundary", True) else "Verified municipal boundary",
                    },
                    "geometry": geom,
                }
            )
    return jsonify({"type": "FeatureCollection", "features": features})


@geo_bp.get("/api/geo/issues")
@require_any_auth
def geo_issues():
    """Viewport & intelligence-mode filtered map points."""
    mode = request.args.get("mode", "active")
    south = parse_coord(request.args.get("south"), -90, 90)
    north = parse_coord(request.args.get("north"), -90, 90)
    west = parse_coord(request.args.get("west"), -180, 180)
    east = parse_coord(request.args.get("east"), -180, 180)
    ward_id = request.args.get("ward_id")
    dept_id = request.args.get("dept_id")

    where = ["i.latitude IS NOT NULL", "i.longitude IS NOT NULL"]
    params = []
    if None not in (south, north, west, east):
        where.append("i.latitude BETWEEN %s AND %s AND i.longitude BETWEEN %s AND %s")
        params.extend([south, north, west, east])
    if ward_id:
        where.append("i.ward_id = %s")
        params.append(ward_id)
    if dept_id:
        where.append("COALESCE(wo.dept_id, i.dept_id) = %s")
        params.append(dept_id)

    if mode == "active":
        where.append("i.status NOT IN ('Resolved', 'Verified', 'Duplicate', 'Rejected')")
    elif mode == "critical":
        where.append("i.severity = 'high' AND i.status NOT IN ('Resolved', 'Verified', 'Duplicate', 'Rejected')")
    elif mode == "sla_violations":
        where.append("wo.status NOT IN ('Resolved','Duplicate','Rejected','Cancelled','Awaiting Verification') AND wo.sla_due_at < NOW()")
    elif mode == "resolved":
        where.append("i.status IN ('Resolved', 'Verified')")
    elif mode == "recurring":
        where.append("(i.reopened_count > 0 OR i.corroboration_count >= 2)")
    elif mode == "field_ops":
        where.append("wo.assigned_staff_id IS NOT NULL AND wo.status IN ('Assigned', 'In Progress', 'Blocked')")

    is_staff = bool(g.staff)
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            f"""SELECT i.issue_id, i.issue_code, i.title, i.category_id, cat.category_name,
                       i.severity, i.status, i.latitude, i.longitude, i.location_text,
                       i.created_at, i.reopened_count, i.corroboration_count,
                       w.ward_name, w.ward_id, d.dept_name,
                       wo.work_order_id, wo.work_order_code, wo.status AS work_order_status,
                       wo.sla_due_at, wo.sla_paused_at,
                       s.full_name AS assigned_worker
                FROM issues i
                LEFT JOIN wards w ON w.ward_id = i.ward_id
                LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
                LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
                LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
                LEFT JOIN departments d ON d.dept_id = COALESCE(wo.dept_id, i.dept_id)
                LEFT JOIN staff s ON s.staff_id = wo.assigned_staff_id
                WHERE {' AND '.join(where)}
                ORDER BY i.created_at DESC
                LIMIT 500""",
            params,
        )
        rows = cur.fetchall()

    items = []
    heat_points = []
    for r in rows:
        sla = compute_sla_state(r["created_at"], r["sla_due_at"], r["work_order_status"] or r["status"], r["sla_paused_at"])
        lat = float(r["latitude"]) if is_staff else round(float(r["latitude"]), 4)
        lng = float(r["longitude"]) if is_staff else round(float(r["longitude"]), 4)
        weight = 1.0 if r["severity"] == "high" else (0.65 if r["severity"] == "med" else 0.35)
        heat_points.append([lat, lng, weight])
        items.append(
            {
                "issue_id": r["issue_id"],
                "issue_code": r["issue_code"],
                "work_order_id": r["work_order_id"],
                "work_order_code": r["work_order_code"],
                "title": r["title"],
                "category_id": r["category_id"],
                "category_name": r["category_name"],
                "severity": r["severity"],
                "status": r["status"],
                "work_order_status": r["work_order_status"],
                "lat": lat,
                "lng": lng,
                "location_text": r["location_text"],
                "ward_id": r["ward_id"],
                "ward_name": r["ward_name"],
                "dept_name": r["dept_name"],
                "assigned_worker": r["assigned_worker"] if is_staff else None,
                "sla": sla,
                "reopened_count": r["reopened_count"],
                "corroboration_count": r["corroboration_count"],
                "created_at": r["created_at"],
            }
        )

    return jsonify({"mode": mode, "count": len(items), "items": items, "heatmap": heat_points})


@geo_bp.get("/api/geo/nearby")
@require_any_auth
def geo_nearby():
    lat = parse_coord(request.args.get("lat"), -90, 90)
    lng = parse_coord(request.args.get("lng"), -180, 180)
    cat = request.args.get("category_id")
    title = request.args.get("title", "")
    desc = request.args.get("description", "")
    db = get_db()
    with db.cursor() as cur:
        jur = resolve_jurisdiction(cur, lat=lat, lng=lng, location_text=request.args.get("location_text", ""))
        cands = find_duplicate_candidates(cur, ward_id=jur["ward_id"], category_id=cat, lat=lat, lng=lng, title=title, description=desc)
    return jsonify({"jurisdiction": jur, "nearby": cands})


@geo_bp.get("/api/geo/analytics")
@require_staff()
def geo_spatial_analytics():
    """Identify recurring infrastructure hotspots, high-density grid clusters, slow wards, and reopenings."""
    db = get_db()
    with db.cursor() as cur:
        # Spatial grid clustering (~300m cells via 3 decimal places ~111m; 0.003 deg ~330m)
        cur.execute(
            """SELECT ROUND(latitude, 3) AS cell_lat, ROUND(longitude, 3) AS cell_lng,
                      MAX(w.ward_name) AS ward_name,
                      COUNT(*) AS issue_count,
                      SUM(CASE WHEN i.status NOT IN ('Resolved','Verified') THEN 1 ELSE 0 END) AS open_count,
                      SUM(CASE WHEN i.reopened_count > 0 THEN 1 ELSE 0 END) AS reopened_total,
                      GROUP_CONCAT(DISTINCT cat.category_name SEPARATOR ', ') AS categories
               FROM issues i
               LEFT JOIN wards w ON w.ward_id = i.ward_id
               LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
               WHERE i.latitude IS NOT NULL AND i.longitude IS NOT NULL
               GROUP BY cell_lat, cell_lng
               HAVING issue_count >= 2
               ORDER BY issue_count DESC, reopened_total DESC
               LIMIT 12"""
        )
        clusters = cur.fetchall()

        cur.execute(
            """SELECT w.ward_name,
                      SUM(CASE WHEN i.created_at >= NOW() - INTERVAL 7 DAY THEN 1 ELSE 0 END) AS last_7d,
                      SUM(CASE WHEN i.created_at >= NOW() - INTERVAL 14 DAY AND i.created_at < NOW() - INTERVAL 7 DAY THEN 1 ELSE 0 END) AS prev_7d,
                      ROUND(AVG(CASE WHEN r.resolved_at IS NOT NULL THEN TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at) END), 1) AS avg_res_hrs,
                      SUM(CASE WHEN i.reopened_count > 0 THEN 1 ELSE 0 END) AS reopened_total
               FROM wards w
               LEFT JOIN issues i ON i.ward_id = w.ward_id
               LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
               GROUP BY w.ward_id, w.ward_name
               ORDER BY last_7d DESC, avg_res_hrs DESC"""
        )
        ward_trends = cur.fetchall()
    return jsonify({"clusters": clusters, "ward_trends": ward_trends})


@geo_bp.patch("/api/geo/issues/<int:issue_id>/location")
@require_staff(roles=list(STAFF_SUPERVISOR_ROLES))
def correct_issue_location(issue_id):
    data = request.get_json(force=True, silent=True) or {}
    lat = parse_coord(data.get("latitude"), -90, 90)
    lng = parse_coord(data.get("longitude"), -180, 180)
    loc_text = (data.get("location_text") or "").strip()[:255]
    reason = (data.get("reason") or "Location refined by staff").strip()[:300]
    if lat is None or lng is None:
        return jsonify({"error": "Valid latitude and longitude required"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT issue_id, issue_code, ward_id, latitude, longitude FROM issues WHERE issue_id = %s FOR UPDATE", (issue_id,))
        iss = cur.fetchone()
        if not iss:
            return jsonify({"error": "Issue not found"}), 404
        jur = resolve_jurisdiction(cur, lat=lat, lng=lng, location_text=loc_text, fallback_ward_id=iss["ward_id"])
        cur.execute(
            """UPDATE issues SET latitude=%s, longitude=%s, ward_id=%s,
               location_text=COALESCE(NULLIF(%s,''), location_text),
               jurisdiction_source='staff_corrected' WHERE issue_id=%s""",
            (lat, lng, jur["ward_id"], loc_text, issue_id),
        )
        cur.execute(
            "UPDATE work_orders SET latitude=%s, longitude=%s, ward_id=%s WHERE primary_issue_id=%s",
            (lat, lng, jur["ward_id"], issue_id),
        )
        record_audit_event(
            cur,
            actor_type="staff",
            actor_id=g.staff["staff_id"],
            actor_name=g.staff["full_name"],
            action="issue.correct_location",
            entity_type="issue",
            entity_id=iss["issue_code"],
            prev_value={"lat": iss["latitude"], "lng": iss["longitude"], "ward_id": iss["ward_id"]},
            new_value={"lat": lat, "lng": lng, "ward_id": jur["ward_id"]},
            reason=reason,
        )
    return jsonify({"success": True, "jurisdiction": jur})
