"""CivicSync — Work Order state machine, jurisdiction routing, and duplicate detection."""

import json
import math
import re

from civicsync.config import DEMONSTRATION_WARDS, DEPT_BY_CATEGORY, DEPT_FALLBACK_MAP, DUPLICATE_RADIUS_METERS
from civicsync.services.audit import record_audit_event
from civicsync.services.notifications import create_in_app_notification, notify_citizen

# Primary + exception state machine for Work Orders
WORK_ORDER_STATUSES = {
    "Reported",
    "Under Review",
    "Accepted",
    "Assigned",
    "In Progress",
    "Awaiting Verification",
    "Resolved",
    "Reopened",
    "Escalated",
    "Rejected",
    "Duplicate",
    "Blocked",
    "Cancelled",
}

WORK_ORDER_TRANSITIONS = {
    "Reported": {"Under Review", "Accepted", "Assigned", "Duplicate", "Rejected", "Cancelled"},
    "Under Review": {"Accepted", "Assigned", "Duplicate", "Rejected", "Escalated", "Cancelled"},
    "Accepted": {"Assigned", "In Progress", "Escalated", "Duplicate", "Rejected", "Cancelled"},
    "Assigned": {"In Progress", "Blocked", "Escalated", "Accepted", "Cancelled"},
    "In Progress": {"Awaiting Verification", "Blocked", "Escalated", "Assigned", "Cancelled"},
    "Blocked": {"Assigned", "In Progress", "Escalated", "Cancelled"},
    "Escalated": {"Under Review", "Accepted", "Assigned", "In Progress", "Awaiting Verification", "Cancelled"},
    "Awaiting Verification": {"Resolved", "Reopened"},
    "Reopened": {"Under Review", "Accepted", "Assigned", "In Progress", "Escalated"},
    "Resolved": {"Reopened"},
    "Duplicate": {"Under Review"},
    "Rejected": {"Under Review"},
    "Cancelled": set(),
}

CLOSED_WO_STATUSES = {"Resolved", "Duplicate", "Rejected", "Cancelled"}

# Map work-order state to citizen-facing issue status
WO_TO_ISSUE_STATUS = {
    "Reported": "Reported",
    "Under Review": "Under Review",
    "Accepted": "Acknowledged",
    "Assigned": "Acknowledged",
    "In Progress": "InProgress",
    "Blocked": "InProgress",
    "Escalated": "InProgress",
    "Awaiting Verification": "Resolved",
    "Resolved": "Verified",
    "Reopened": "Reopened",
    "Duplicate": "Duplicate",
    "Rejected": "Rejected",
    "Cancelled": "Rejected",
}

# Legacy status aliases for backwards-compatible admin requests
LEGACY_STATUS_ALIAS = {
    "Acknowledged": "Accepted",
    "InProgress": "In Progress",
    "Verified": "Resolved",
}


def normalize_wo_status(status):
    if not status:
        return None
    return LEGACY_STATUS_ALIAS.get(status, status)


def can_transition(from_status, to_status):
    if from_status == to_status:
        return True
    allowed = WORK_ORDER_TRANSITIONS.get(from_status, set())
    return to_status in allowed


def haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def parse_coord(value, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v if lo <= v <= hi else None


def _point_in_polygon(lat, lng, ring):
    """Ray-casting point-in-polygon over [[lat, lng], ...] ring."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        yi, xi = ring[i][0], ring[i][1]
        yj, xj = ring[j][0], ring[j][1]
        intersect = ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersect:
            inside = not inside
        j = i
    return inside


def resolve_jurisdiction(cur, *, lat=None, lng=None, confirmed_ward_id=None, location_text="", fallback_ward_id=None):
    """Determine responsible ward from issue location — never silently from citizen home ward
    when coordinates or explicit issue location are available.

    Returns dict(ward_id, ward_name, sla_hours, source, is_synthetic_boundary).
    """
    cur.execute(
        "SELECT ward_id, ward_name, sla_hours, center_lat, center_lng, boundary_geojson, is_synthetic_boundary FROM wards"
    )
    wards = cur.fetchall()
    by_id = {w["ward_id"]: w for w in wards}

    # 1. Explicit ward confirmed by citizen for this issue
    if confirmed_ward_id and int(confirmed_ward_id) in by_id:
        w = by_id[int(confirmed_ward_id)]
        return {
            "ward_id": w["ward_id"],
            "ward_name": w["ward_name"],
            "sla_hours": w["sla_hours"] or 48,
            "source": "citizen_confirmed",
            "is_synthetic_boundary": bool(w.get("is_synthetic_boundary", True)),
        }

    # 2. Coordinate point-in-polygon check against DB boundaries or demonstration polygons
    if lat is not None and lng is not None:
        # Check GeoJSON polygons stored in DB first
        for w in wards:
            raw_poly = w.get("boundary_geojson")
            if raw_poly:
                try:
                    geom = json.loads(raw_poly)
                    coords = geom.get("coordinates", [])
                    if geom.get("type") == "Polygon" and coords:
                        # GeoJSON uses [lng, lat]
                        ring = [[pt[1], pt[0]] for pt in coords[0]]
                        if _point_in_polygon(lat, lng, ring):
                            return {
                                "ward_id": w["ward_id"],
                                "ward_name": w["ward_name"],
                                "sla_hours": w["sla_hours"] or 48,
                                "source": "gps_polygon",
                                "is_synthetic_boundary": bool(w.get("is_synthetic_boundary", True)),
                            }
                except Exception:
                    pass

        # Fallback: check demonstration ward polygons by name
        by_name = {w["ward_name"]: w for w in wards}
        for dw in DEMONSTRATION_WARDS:
            if dw["ward_name"] in by_name and _point_in_polygon(lat, lng, dw["polygon"]):
                w = by_name[dw["ward_name"]]
                return {
                    "ward_id": w["ward_id"],
                    "ward_name": w["ward_name"],
                    "sla_hours": w["sla_hours"] or 48,
                    "source": "gps_polygon",
                    "is_synthetic_boundary": True,
                }

        # Nearest ward center within 15 km
        best_w = None
        best_d = float("inf")
        demo_centers = {d["ward_name"]: (d["center_lat"], d["center_lng"]) for d in DEMONSTRATION_WARDS}
        for w in wards:
            clat = parse_coord(w.get("center_lat"), -90, 90)
            clng = parse_coord(w.get("center_lng"), -180, 180)
            if clat is None or clng is None:
                clat, clng = demo_centers.get(w["ward_name"], (None, None))
            if clat is not None and clng is not None:
                d = haversine_m(lat, lng, clat, clng)
                if d < best_d:
                    best_d = d
                    best_w = w
        if best_w is not None and best_d <= 15000:
            return {
                "ward_id": best_w["ward_id"],
                "ward_name": best_w["ward_name"],
                "sla_hours": best_w["sla_hours"] or 48,
                "source": "gps_nearest_ward",
                "is_synthetic_boundary": bool(best_w.get("is_synthetic_boundary", True)),
            }

    # 3. Text match against ward names (e.g. "Sector 18", "Pari Chowk")
    loc_lower = (location_text or "").lower()
    if loc_lower:
        for w in wards:
            short = w["ward_name"].split(",")[0].strip().lower()
            if short and short in loc_lower:
                return {
                    "ward_id": w["ward_id"],
                    "ward_name": w["ward_name"],
                    "sla_hours": w["sla_hours"] or 48,
                    "source": "location_text_match",
                    "is_synthetic_boundary": bool(w.get("is_synthetic_boundary", True)),
                }

    # 4. Last resort fallback (home ward or first ward)
    if fallback_ward_id and int(fallback_ward_id) in by_id:
        w = by_id[int(fallback_ward_id)]
        return {
            "ward_id": w["ward_id"],
            "ward_name": w["ward_name"],
            "sla_hours": w["sla_hours"] or 48,
            "source": "fallback_ward",
            "is_synthetic_boundary": bool(w.get("is_synthetic_boundary", True)),
        }

    w = wards[0] if wards else {"ward_id": None, "ward_name": "Unassigned Ward", "sla_hours": 48}
    return {
        "ward_id": w["ward_id"],
        "ward_name": w["ward_name"],
        "sla_hours": w["sla_hours"] or 48,
        "source": "default_ward",
        "is_synthetic_boundary": True,
    }


def resolve_department_for_category(cur, category_id, ai_dept_name=None):
    cur.execute("SELECT dept_id, dept_name FROM departments")
    depts = cur.fetchall()
    by_name = {d["dept_name"]: d for d in depts}

    if ai_dept_name and ai_dept_name in by_name:
        return by_name[ai_dept_name]

    target = DEPT_BY_CATEGORY.get(category_id, "Roads")
    if target in by_name:
        return by_name[target]
    fb = DEPT_FALLBACK_MAP.get(target)
    if fb and fb in by_name:
        return by_name[fb]
    return depts[0] if depts else {"dept_id": None, "dept_name": "Roads"}


def _tokenize(text):
    return set(re.findall(r"[a-z0-9]{3,}", (text or "").lower()))


def find_duplicate_candidates(cur, *, ward_id, category_id=None, lat=None, lng=None, title="", description="", limit=5):
    """Score nearby open issues using GPS proximity + text similarity + category match."""
    cur.execute(
        """SELECT i.issue_id, i.issue_code, i.category_id, i.severity, i.status, i.title,
                  i.description, i.location_text, i.latitude, i.longitude, i.created_at,
                  i.corroboration_count, w.ward_name
           FROM issues i
           LEFT JOIN wards w ON w.ward_id = i.ward_id
           WHERE i.status NOT IN ('Verified', 'Duplicate', 'Rejected')
             AND (%s IS NULL OR i.ward_id = %s OR i.latitude IS NOT NULL)
           ORDER BY i.created_at DESC
           LIMIT 80""",
        (ward_id, ward_id),
    )
    rows = cur.fetchall()
    q_tokens = _tokenize(f"{title} {description}")
    scored = []
    for r in rows:
        dist = None
        if lat is not None and lng is not None:
            rlat = parse_coord(r.get("latitude"), -90, 90)
            rlng = parse_coord(r.get("longitude"), -180, 180)
            if rlat is not None and rlng is not None:
                dist = int(haversine_m(lat, lng, rlat, rlng))
                if dist > DUPLICATE_RADIUS_METERS:
                    continue
        elif ward_id and r.get("ward_id") != ward_id:
            continue

        r_tokens = _tokenize(f"{r['title']} {r['description']}")
        jaccard = (len(q_tokens & r_tokens) / len(q_tokens | r_tokens)) if (q_tokens and r_tokens) else 0.0
        cat_match = 1.0 if (category_id and r["category_id"] == category_id) else 0.0
        prox_score = (1.0 - min(dist, DUPLICATE_RADIUS_METERS) / DUPLICATE_RADIUS_METERS) if dist is not None else 0.3
        score = round(0.50 * prox_score + 0.30 * jaccard + 0.20 * cat_match, 3)

        if dist is not None or jaccard >= 0.2 or cat_match > 0:
            scored.append(
                {
                    "issue_id": r["issue_id"],
                    "code": r["issue_code"],
                    "title": r["title"],
                    "description": (r["description"] or "")[:200],
                    "category": r["category_id"],
                    "status": r["status"],
                    "ward": r["ward_name"],
                    "distance_m": dist,
                    "similarity_score": score,
                    "corroboration_count": r["corroboration_count"] or 1,
                }
            )
    scored.sort(key=lambda c: (c["distance_m"] if c["distance_m"] is not None else 99999, -c["similarity_score"]))
    return scored[:limit]


def transition_work_order(
    cur,
    *,
    work_order_id,
    to_status,
    actor_type,
    actor_id,
    actor_name,
    note=None,
    assigned_staff_id="UNCHANGED",
    completion_notes=None,
    blocker_reason=None,
):
    """Validate and apply a work order transition atomically with audit + issue sync."""
    to_status = normalize_wo_status(to_status)
    if to_status not in WORK_ORDER_STATUSES:
        raise ValueError(f"Invalid work order status: {to_status}")

    cur.execute(
        """SELECT work_order_id, work_order_code, primary_issue_id, status, assigned_staff_id,
                  dept_id, ward_id, started_at, completed_at
           FROM work_orders WHERE work_order_id = %s FOR UPDATE""",
        (work_order_id,),
    )
    wo = cur.fetchone()
    if not wo:
        raise LookupError("Work order not found")

    from_status = wo["status"]
    if not can_transition(from_status, to_status):
        raise ValueError(f"Transition from '{from_status}' to '{to_status}' is not allowed")

    updates = ["status = %s"]
    params = [to_status]

    if to_status == "In Progress" and not wo["started_at"]:
        updates.append("started_at = NOW()")
    if to_status == "Awaiting Verification":
        updates.append("completed_at = NOW()")
    if to_status == "Resolved":
        updates.append("verified_at = NOW()")
    if completion_notes is not None:
        updates.append("completion_notes = %s")
        params.append(completion_notes)
    if blocker_reason is not None:
        updates.append("blocker_reason = %s")
        params.append(blocker_reason)
    if assigned_staff_id != "UNCHANGED":
        updates.append("assigned_staff_id = %s")
        params.append(assigned_staff_id)

    params.append(work_order_id)
    cur.execute(f"UPDATE work_orders SET {', '.join(updates)} WHERE work_order_id = %s", params)

    cur.execute(
        """INSERT INTO work_order_history
           (work_order_id, from_status, to_status, actor_type, actor_id, actor_name, note)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (work_order_id, from_status, to_status, actor_type, actor_id, actor_name, note),
    )

    # Sync all linked issues
    cur.execute("SELECT issue_id FROM work_order_issues WHERE work_order_id = %s", (work_order_id,))
    linked = [r["issue_id"] for r in cur.fetchall()]
    if wo["primary_issue_id"] and wo["primary_issue_id"] not in linked:
        linked.append(wo["primary_issue_id"])

    mapped_issue_status = WO_TO_ISSUE_STATUS.get(to_status)
    for iid in linked:
        if mapped_issue_status:
            cur.execute("SELECT status FROM issues WHERE issue_id = %s", (iid,))
            ir = cur.fetchone()
            if ir and ir["status"] != mapped_issue_status:
                if assigned_staff_id != "UNCHANGED":
                    cur.execute(
                        "UPDATE issues SET status = %s, assigned_staff_id = %s WHERE issue_id = %s",
                        (mapped_issue_status, assigned_staff_id, iid),
                    )
                else:
                    cur.execute("UPDATE issues SET status = %s WHERE issue_id = %s", (mapped_issue_status, iid))
                cur.execute(
                    "INSERT INTO issue_status_history (issue_id, status) VALUES (%s, %s)",
                    (iid, mapped_issue_status),
                )
                if mapped_issue_status != "Reported":
                    notify_citizen(
                        cur,
                        iid,
                        "status",
                        to_status,
                        work_order_id=work_order_id,
                        dedup_suffix=f"{to_status}:{cur.lastrowid}",
                    )
        elif assigned_staff_id != "UNCHANGED":
            cur.execute("UPDATE issues SET assigned_staff_id = %s WHERE issue_id = %s", (assigned_staff_id, iid))

    if assigned_staff_id != "UNCHANGED" and assigned_staff_id is not None and assigned_staff_id != wo["assigned_staff_id"]:
        create_in_app_notification(
            cur,
            recipient_type="staff",
            recipient_id=assigned_staff_id,
            issue_id=wo["primary_issue_id"],
            work_order_id=work_order_id,
            event_type="wo_assigned",
            title=f"Assigned {wo['work_order_code']}",
            body=f"You have been assigned work order {wo['work_order_code']}.",
        )

    record_audit_event(
        cur,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name,
        action="work_order.transition",
        entity_type="work_order",
        entity_id=wo["work_order_code"],
        prev_value={"status": from_status, "assigned_staff_id": wo["assigned_staff_id"]},
        new_value={"status": to_status, "assigned_staff_id": wo["assigned_staff_id"] if assigned_staff_id == "UNCHANGED" else assigned_staff_id},
        reason=note or blocker_reason,
    )
    return {"work_order_id": work_order_id, "work_order_code": wo["work_order_code"], "from": from_status, "to": to_status}
