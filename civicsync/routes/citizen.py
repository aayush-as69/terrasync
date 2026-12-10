"""CivicSync — Citizen Experience, Public Transparency, and Issue Lifecycle routes."""

from datetime import timedelta
import os
import uuid

from flask import Blueprint, current_app, g, jsonify, request

from civicsync.config import AI_AUTO_ASSIGN, GEMINI_ENABLED, MAX_PHOTOS_PER_SUBMISSION
from civicsync.db import get_db, tx_cursor
from civicsync.security import PhotoUploadError, require_citizen, save_uploaded_photo, utcnow
from civicsync.services.audit import record_audit_event
from civicsync.services.intelligence import (
    ai_over_hourly_limit,
    local_triage_fallback,
    record_ai_decision,
)
from civicsync.services.notifications import notify_citizen
from civicsync.services.sla import compute_sla_state, resolve_sla_policy
from civicsync.services.workflow import (
    find_duplicate_candidates,
    parse_coord,
    resolve_department_for_category,
    resolve_jurisdiction,
    transition_work_order,
)
import gemini_service

citizen_bp = Blueprint("citizen", __name__)


def _collect_uploaded_photos():
    """Collect single 'photo' or multi 'photos' files from multipart request."""
    files = []
    if request.files:
        for f in request.files.getlist("photos"):
            if f and f.filename:
                files.append(f)
        single = request.files.get("photo")
        if single and single.filename and single not in files:
            files.append(single)
    return files[:MAX_PHOTOS_PER_SUBMISSION]


def _get_categories_and_depts(cur):
    cur.execute("SELECT category_id, category_name, default_dept_name, default_sla_hours FROM issue_categories ORDER BY category_id")
    cats = cur.fetchall()
    cur.execute("SELECT dept_id, dept_name FROM departments ORDER BY dept_name")
    depts = cur.fetchall()
    return cats, depts


@citizen_bp.get("/api/wards")
def list_wards():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT w.ward_id, w.ward_name, w.ward_code, w.sla_hours,
                      w.center_lat, w.center_lng, w.is_synthetic_boundary,
                      z.zone_name
               FROM wards w
               LEFT JOIN zones z ON z.zone_id = w.zone_id
               ORDER BY w.ward_name"""
        )
        return jsonify(cur.fetchall())


@citizen_bp.get("/api/categories")
def list_categories():
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT category_id, category_name, default_dept_name, default_sla_hours FROM issue_categories ORDER BY category_name")
        return jsonify(cur.fetchall())


@citizen_bp.get("/api/departments")
def list_departments():
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT dept_id, dept_name, dept_code, description FROM departments ORDER BY dept_name")
        return jsonify(cur.fetchall())


@citizen_bp.post("/api/issues/preview")
@require_citizen
def preview_issue_triage():
    """Pre-submission AI + deterministic jurisdiction + duplicate check so citizens can review & correct."""
    is_multipart = (request.content_type or "").startswith("multipart/form-data")
    data = request.form if is_multipart else (request.get_json(force=True, silent=True) or {})
    title = (data.get("title") or "").strip()
    description = (data.get("description") or "").strip()
    location_text = (data.get("location_text") or "").strip()
    selected_category = (data.get("category_id") or "").strip()
    selected_severity = (data.get("severity") or "").strip()
    lat = parse_coord(data.get("latitude"), -90, 90)
    lng = parse_coord(data.get("longitude"), -180, 180)
    confirmed_ward_id = data.get("ward_id") or None

    photo_files = _collect_uploaded_photos() if is_multipart else []
    photo_inputs = []
    for pf in photo_files:
        pf.stream.seek(0)
        raw = pf.stream.read(4 * 1024 * 1024 + 1)
        pf.stream.seek(0)
        ext = pf.filename.rsplit(".", 1)[-1].lower() if "." in (pf.filename or "") else "jpg"
        if raw and len(raw) <= 4 * 1024 * 1024:
            photo_inputs.append((raw, ext))

    db = get_db()
    with db.cursor() as cur:
        cats, depts = _get_categories_and_depts(cur)
        cat_map = {r["category_id"]: r["category_name"] for r in cats}
        dept_names = [d["dept_name"] for d in depts]
        jurisdiction = resolve_jurisdiction(
            cur,
            lat=lat,
            lng=lng,
            confirmed_ward_id=confirmed_ward_id,
            location_text=location_text,
            fallback_ward_id=g.citizen.get("home_ward_id"),
        )
        candidates = find_duplicate_candidates(
            cur,
            ward_id=jurisdiction["ward_id"],
            category_id=selected_category or None,
            lat=lat,
            lng=lng,
            title=title,
            description=description,
        )
        over_limit = ai_over_hourly_limit(cur, g.citizen["citizen_id"])

    if not GEMINI_ENABLED:
        res = gemini_service.AnalysisResult(status="skipped", error="GEMINI_ENABLED=false")
    elif over_limit:
        res = gemini_service.AnalysisResult(status="skipped", error="AI hourly limit reached")
    else:
        res = gemini_service.analyze_report(
            title=title,
            description=description,
            location_text=location_text,
            ward_name=jurisdiction["ward_name"],
            lat=lat,
            lng=lng,
            categories=cat_map,
            departments=dept_names,
            images=photo_inputs,
            candidates=candidates,
        )

    cat_tuples = [(r["category_id"], r["category_name"]) for r in cats]
    local = local_triage_fallback(title, description, selected_category, selected_severity, cat_tuples, dept_names)
    policy = gemini_service.decide(
        res,
        category_ids=set(cat_map),
        citizen_category=selected_category,
        citizen_severity=selected_severity,
    )
    done = policy["done"]
    rec_cat = policy["category"] or local["category_id"]
    rec_sev = policy["severity"] or local["severity"]
    rec_dept = (res.department if policy["civic"] and res.department in dept_names else None) or local["department"]

    return jsonify(
        {
            "ai_status": "ok" if done else res.status,
            "model": res.model if done else "deterministic-fallback",
            "recommended_category": rec_cat,
            "recommended_category_label": cat_map.get(rec_cat, rec_cat),
            "recommended_severity": rec_sev,
            "recommended_department": rec_dept,
            "suggested_title": (res.title if done and res.title else local["suggested_title"]),
            "summary": (res.summary if done and res.summary else local["summary"]),
            "risk": (res.risk if done and res.risk else local["risk"]),
            "confidence": res.confidence if done else 0.0,
            "photo_relevant": res.photo_relevant if done else True,
            "missing_info": res.missing_info if done else local["missing_info"],
            "needs_review": policy["needs_review"],
            "jurisdiction": jurisdiction,
            "duplicate_candidates": candidates,
            "ai_duplicate_code": res.duplicate_code if done else None,
            "ai_duplicate_reason": res.duplicate_reason if done else "",
            "error": res.error,
        }
    )


@citizen_bp.post("/api/issues")
@require_citizen
def create_issue():
    is_multipart = (request.content_type or "").startswith("multipart/form-data")
    data = request.form if is_multipart else (request.get_json(force=True, silent=True) or {})
    photo_files = _collect_uploaded_photos() if is_multipart else []

    title = (data.get("title") or "").strip()[:255]
    description = (data.get("description") or "").strip()
    selected_category = (data.get("category_id") or "").strip()
    selected_severity = (data.get("severity") or "med").strip().lower()
    if selected_severity not in ("high", "med", "low"):
        selected_severity = "med"

    latitude = parse_coord(data.get("latitude"), -90, 90)
    longitude = parse_coord(data.get("longitude"), -180, 180)
    if latitude is None or longitude is None:
        latitude = longitude = None
    location_text = (data.get("location_text") or "").strip()[:255]
    confirmed_ward_id = data.get("ward_id") or None
    asset_id = data.get("asset_id") or None
    citizen_accepted_ai = str(data.get("citizen_override", "")).lower() != "true"

    saved_photos = []
    photo_inputs = []
    try:
        for pf in photo_files:
            url, raw_bytes, ext = save_uploaded_photo(pf, current_app.static_folder)
            if url:
                saved_photos.append(url)
                photo_inputs.append((raw_bytes, ext))
    except PhotoUploadError as e:
        return jsonify({"error": str(e)}), 400

    primary_photo_url = saved_photos[0] if saved_photos else None
    if not primary_photo_url and not (title or description):
        return jsonify({"error": "Attach at least one photo or describe the problem"}), 400

    db = get_db()
    with db.cursor() as cur:
        cats, depts = _get_categories_and_depts(cur)
        cat_map = {r["category_id"]: r["category_name"] for r in cats}
        cat_tuples = [(r["category_id"], r["category_name"]) for r in cats]
        dept_names = [d["dept_name"] for d in depts]

        # Location determines jurisdiction (NOT citizen home_ward_id unless no location provided)
        jurisdiction = resolve_jurisdiction(
            cur,
            lat=latitude,
            lng=longitude,
            confirmed_ward_id=confirmed_ward_id,
            location_text=location_text,
            fallback_ward_id=g.citizen.get("home_ward_id"),
        )
        candidates = find_duplicate_candidates(
            cur,
            ward_id=jurisdiction["ward_id"],
            category_id=selected_category or None,
            lat=latitude,
            lng=longitude,
            title=title,
            description=description,
        )
        over_limit = ai_over_hourly_limit(cur, g.citizen["citizen_id"])

    if not GEMINI_ENABLED:
        res = gemini_service.AnalysisResult(status="skipped", error="GEMINI_ENABLED=false")
    elif over_limit:
        res = gemini_service.AnalysisResult(status="skipped", error="AI hourly limit reached for this account")
    else:
        res = gemini_service.analyze_report(
            title=title,
            description=description,
            location_text=location_text,
            ward_name=jurisdiction["ward_name"],
            lat=latitude,
            lng=longitude,
            categories=cat_map,
            departments=dept_names,
            images=photo_inputs,
            candidates=candidates,
        )

    policy = gemini_service.decide(
        res,
        category_ids=set(cat_map),
        citizen_category=selected_category,
        citizen_severity=selected_severity,
    )
    local = local_triage_fallback(title, description, selected_category, selected_severity, cat_tuples, dept_names)

    if not title:
        title = (res.title if policy["civic"] and res.title else "") or "Civic issue reported with photo"
    if not description:
        description = (
            res.summary if policy["civic"] and res.summary
            else "Photo report submitted without a description. Needs staff review."
        )

    # Respect citizen explicit choice when they corrected AI recommendation
    if not citizen_accepted_ai and selected_category in cat_map:
        category_id = selected_category
        severity = selected_severity
    else:
        category_id = policy["category"] or local["category_id"]
        severity = policy["severity"] or local["severity"]

    ai_dept_name = (res.department if policy["civic"] and res.department in dept_names else None) or local["department"]
    dept_row = resolve_department_for_category(cur if False else get_db().cursor(), category_id, ai_dept_name)
    # Use clean db query inside transaction below
    done = policy["done"]
    confident = policy["confident"]
    needs_review = policy["needs_review"]
    ai_summary = (res.summary if policy["civic"] and res.summary else local["summary"])[:1000]
    ai_title = (res.title if confident and res.title and citizen_accepted_ai else title)[:255]
    risk = ((res.risk if policy["civic"] else "") or local["risk"])[:64]
    language = ((res.detected_language if done else "") or "unknown")[:80]
    confidence = res.confidence if done and res.confidence is not None else 0.0

    dup_code = res.duplicate_code if done else None
    dup_confidence = res.duplicate_confidence if dup_code else None
    dup_reason = (res.duplicate_reason if dup_code else "") or ""
    if dup_code:
        duplicate_signal = "likely" if (dup_confidence or 0) >= 0.75 else "possible"
    else:
        duplicate_signal = "none"

    ai_status = res.status
    ai_model = res.model if done else "fallback"

    with tx_cursor() as cur:
        dept_row = resolve_department_for_category(cur, category_id, ai_dept_name)
        dept_id = dept_row["dept_id"]
        dept_name = dept_row["dept_name"]

        # Validate asset_id if provided
        valid_asset_id = None
        if asset_id:
            cur.execute("SELECT asset_id FROM infrastructure_assets WHERE asset_id = %s", (asset_id,))
            if cur.fetchone():
                valid_asset_id = int(asset_id)

        # Auto-assign only when confident, civic, non-duplicate, and policy enabled
        routed_staff_id = None
        if AI_AUTO_ASSIGN and confident and not dup_code:
            cur.execute(
                """SELECT s.staff_id FROM staff s
                   WHERE s.dept_id = %s AND s.ward_id = %s AND s.is_active = TRUE
                     AND s.role IN ('field_worker', 'field_officer')
                   ORDER BY CASE s.duty_status WHEN 'available' THEN 0 WHEN 'onsite' THEN 1 ELSE 2 END, s.staff_id
                   LIMIT 1""",
                (dept_id, jurisdiction["ward_id"]),
            )
            rr = cur.fetchone()
            routed_staff_id = rr["staff_id"] if rr else None

        placeholder_code = f"TS-PENDING-{uuid.uuid4().hex[:12]}"
        cur.execute(
            """INSERT INTO issues
               (issue_code, title, description, category_id, ward_id, dept_id, severity,
                status, citizen_id, latitude, longitude, location_text, photo_url,
                jurisdiction_source, asset_id,
                ai_category_id, ai_severity, ai_summary, ai_department, ai_risk,
                ai_detected_language, ai_duplicate_signal, ai_similar_issue_code,
                ai_duplicate_reason, ai_confidence, ai_model, ai_processed_at,
                ai_status, ai_needs_review, ai_duplicate_confidence, assigned_staff_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s,
                       %s, %s, %s, %s, %s, %s,
                       %s, %s,
                       %s, %s, %s, %s, %s,
                       %s, %s, %s,
                       %s, %s, %s, NOW(),
                       %s, %s, %s, %s)""",
            (
                placeholder_code, ai_title, description, category_id, jurisdiction["ward_id"], dept_id, severity,
                "Acknowledged" if routed_staff_id else "Reported",
                g.citizen["citizen_id"], latitude, longitude, location_text, primary_photo_url,
                jurisdiction["source"], valid_asset_id,
                res.category_id if done else None, res.severity if done else None,
                ai_summary, dept_name, risk,
                language, duplicate_signal, dup_code or "",
                dup_reason, confidence, ai_model,
                ai_status, needs_review, dup_confidence, routed_staff_id,
            ),
        )
        issue_id = cur.lastrowid
        issue_code = f"TS-{2500 + issue_id}"
        cur.execute("UPDATE issues SET issue_code = %s WHERE issue_id = %s", (issue_code, issue_id))
        cur.execute("INSERT INTO issue_status_history (issue_id, status) VALUES (%s, 'Reported')", (issue_id,))
        if routed_staff_id:
            cur.execute("INSERT INTO issue_status_history (issue_id, status) VALUES (%s, 'Acknowledged')", (issue_id,))

        # Create corresponding Work Order
        sla_pol = resolve_sla_policy(cur, dept_id=dept_id, category_id=category_id, severity=severity, ward_id=jurisdiction["ward_id"])
        wo_due = utcnow() + timedelta(hours=sla_pol["target_hours"])
        wo_status = "Assigned" if routed_staff_id else ("Under Review" if needs_review else "Reported")
        wo_code = f"WO-{2500 + issue_id}"
        cur.execute(
            """INSERT INTO work_orders
               (work_order_code, primary_issue_id, dept_id, ward_id, assigned_staff_id, asset_id,
                title, description, priority, status, latitude, longitude, location_text, sla_due_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                wo_code, issue_id, dept_id, jurisdiction["ward_id"], routed_staff_id, valid_asset_id,
                ai_title, description, severity, wo_status, latitude, longitude, location_text, wo_due,
            ),
        )
        work_order_id = cur.lastrowid
        cur.execute(
            "INSERT INTO work_order_issues (work_order_id, issue_id, link_type) VALUES (%s, %s, 'primary')",
            (work_order_id, issue_id),
        )
        cur.execute(
            """INSERT INTO work_order_history (work_order_id, from_status, to_status, actor_type, actor_id, actor_name, note)
               VALUES (%s, NULL, %s, 'citizen', %s, %s, %s)""",
            (work_order_id, wo_status, g.citizen["citizen_id"], g.citizen["display_name"], f"Created from report {issue_code}"),
        )

        # Save all uploaded intake photos
        for idx, purl in enumerate(saved_photos):
            cur.execute(
                """INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, caption, uploaded_by_type, uploaded_by_id)
                   VALUES (%s, %s, 'intake', %s, %s, 'citizen', %s)""",
                (issue_id, work_order_id, purl, f"Intake photo {idx + 1}", g.citizen["citizen_id"]),
            )

        # Award citizen civic engagement points
        cur.execute("UPDATE citizens SET points = points + 10 WHERE citizen_id = %s", (g.citizen["citizen_id"],))

        # Log AI decision in Trust Center
        rec_uuid = record_ai_decision(
            cur,
            issue_id=issue_id,
            work_order_id=work_order_id,
            task_type="intake_triage",
            model_used=ai_model,
            fallback_used=(not done),
            input_summary={
                "has_photo": bool(photo_inputs),
                "photo_count": len(photo_inputs),
                "ward": jurisdiction["ward_name"],
                "citizen_category": selected_category,
                "citizen_severity": selected_severity,
            },
            output_obj={
                "category": res.category_id if done else local["category_id"],
                "severity": res.severity if done else local["severity"],
                "department": dept_name,
                "summary": ai_summary,
                "risk": risk,
                "duplicate_code": dup_code,
                "missing_info": res.missing_info if done else local["missing_info"],
            },
            confidence_indicator=confidence if done else None,
            validation_passed=done,
            accepted_decision={"category": category_id, "severity": severity, "department": dept_name, "work_order_status": wo_status},
            latency_ms=res.latency_ms,
            status=ai_status,
            error_message=res.error,
        )

        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=g.citizen["citizen_id"],
            actor_name=g.citizen["display_name"],
            action="issue.create",
            entity_type="issue",
            entity_id=issue_code,
            new_value={
                "ward": jurisdiction["ward_name"],
                "jurisdiction_source": jurisdiction["source"],
                "department": dept_name,
                "work_order_code": wo_code,
                "ai_decision": rec_uuid,
            },
        )

        routed_name = None
        if routed_staff_id:
            cur.execute("SELECT full_name FROM staff WHERE staff_id = %s", (routed_staff_id,))
            rn = cur.fetchone()
            routed_name = rn["full_name"] if rn else None

        notify_citizen(cur, issue_id, "received", dept_name, work_order_id=work_order_id, dedup_suffix=issue_code)

    return jsonify(
        {
            "issue_id": issue_id,
            "issue_code": issue_code,
            "work_order_id": work_order_id,
            "work_order_code": wo_code,
            "jurisdiction": jurisdiction,
            "sla_target_hours": sla_pol["target_hours"],
            "sla_due_at": wo_due.isoformat(),
            "photos": saved_photos,
            "ai": {
                "recommendation_id": rec_uuid,
                "enabled": bool(GEMINI_ENABLED and gemini_service.is_configured()),
                "status": "ok" if done else ai_status,
                "model": ai_model,
                "category": category_id,
                "severity": severity,
                "title": ai_title,
                "summary": ai_summary,
                "department": dept_name,
                "risk": risk,
                "language": language,
                "duplicate_signal": duplicate_signal,
                "similar_issue_code": dup_code or "",
                "confidence": confidence,
                "needs_review": needs_review,
                "routed_to": routed_name,
            },
        }
    ), 201


@citizen_bp.get("/api/issues")
@require_citizen
def citizen_list_issues():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                      i.severity AS sev, i.status, i.latitude AS lat, i.longitude AS lng,
                      i.location_text, i.photo_url, i.created_at, i.reopened_count,
                      i.citizen_rating, i.citizen_feedback,
                      w.ward_name AS ward, w.sla_hours, cat.category_id AS cat, cat.category_name AS cat_label,
                      ast.full_name AS officer_name, d.dept_name AS officer_dept,
                      wo.work_order_id, wo.work_order_code, wo.status AS work_order_status,
                      wo.sla_due_at, wo.completion_notes, wo.completed_at,
                      i.ai_summary, i.ai_department, i.ai_risk, i.ai_detected_language,
                      i.ai_duplicate_signal, i.ai_similar_issue_code, i.ai_confidence, i.ai_model, i.ai_needs_review,
                      r.resolved_at
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
               LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
               LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
               LEFT JOIN staff ast ON COALESCE(wo.assigned_staff_id, i.assigned_staff_id) = ast.staff_id
               LEFT JOIN departments d ON COALESCE(wo.dept_id, i.dept_id, ast.dept_id) = d.dept_id
               LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
               WHERE i.citizen_id = %s
               ORDER BY i.created_at DESC""",
            (g.citizen["citizen_id"],),
        )
        rows = cur.fetchall()
        if rows:
            ids = [r["id"] for r in rows]
            fmt = ",".join(["%s"] * len(ids))
            cur.execute(
                f"SELECT issue_id, evidence_stage, media_url, caption, created_at FROM issue_evidence WHERE issue_id IN ({fmt}) ORDER BY created_at ASC",
                ids,
            )
            ev_map = {}
            for ev in cur.fetchall():
                ev_map.setdefault(ev["issue_id"], []).append(ev)
            for r in rows:
                r["evidence"] = ev_map.get(r["id"], [])
    return jsonify(rows)


@citizen_bp.get("/api/issues/feed")
@require_citizen
def citizen_feed_issues():
    """Community issue feed — anonymizes reporter PII & supports votes, confirmations, following."""
    db = get_db()
    cid = g.citizen["citizen_id"]
    with db.cursor() as cur:
        cur.execute(
            """SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                      i.severity AS sev, i.status,
                      ROUND(i.latitude, 4) AS lat, ROUND(i.longitude, 4) AS lng,
                      i.location_text, i.photo_url, i.created_at, i.citizen_id,
                      i.corroboration_count, i.reopened_count,
                      w.ward_name AS ward, cat.category_id AS cat, cat.category_name AS cat_label,
                      CASE WHEN i.citizen_id = %s THEN 'You' ELSE 'Verified Resident' END AS reporter_name,
                      i.ai_summary, i.ai_department, i.ai_risk, i.ai_model,
                      (SELECT COUNT(*) FROM issue_votes v WHERE v.issue_id = i.issue_id AND v.vote_type = 'up') AS upvotes,
                      (SELECT COUNT(*) FROM issue_votes v WHERE v.issue_id = i.issue_id AND v.vote_type = 'confirm_exists') AS confirmations,
                      (SELECT COUNT(*) FROM issue_comments cm WHERE cm.issue_id = i.issue_id AND cm.is_internal = FALSE) AS comment_count,
                      EXISTS(SELECT 1 FROM issue_votes v WHERE v.issue_id = i.issue_id AND v.citizen_id = %s AND v.vote_type = 'up') AS user_upvoted,
                      EXISTS(SELECT 1 FROM issue_votes v WHERE v.issue_id = i.issue_id AND v.citizen_id = %s AND v.vote_type = 'confirm_exists') AS user_confirmed,
                      EXISTS(SELECT 1 FROM issue_followers f WHERE f.issue_id = i.issue_id AND f.citizen_id = %s) AS user_following,
                      wo.work_order_code, wo.status AS work_order_status, wo.sla_due_at
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
               LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
               LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
               ORDER BY i.created_at DESC
               LIMIT 300""",
            (cid, cid, cid, cid),
        )
        rows = cur.fetchall()
        for r in rows:
            # Do not expose exact reporter citizen_id for other users in public community feed
            r["is_mine"] = (r["citizen_id"] == cid)
            r.pop("citizen_id", None)
    return jsonify(rows)


@citizen_bp.get("/api/issues/<int:issue_id>")
@require_citizen
def citizen_get_issue_detail(issue_id):
    db = get_db()
    cid = g.citizen["citizen_id"]
    with db.cursor() as cur:
        cur.execute(
            """SELECT i.issue_id AS id, i.issue_code, i.title, i.description AS desc_text,
                      i.severity AS sev, i.status, i.latitude AS lat, i.longitude AS lng,
                      i.location_text, i.photo_url, i.created_at, i.citizen_id,
                      i.reopened_count, i.citizen_rating, i.citizen_feedback,
                      w.ward_name AS ward, cat.category_id AS cat, cat.category_name AS cat_label,
                      wo.work_order_id, wo.work_order_code, wo.status AS work_order_status,
                      wo.sla_due_at, wo.completion_notes, wo.completed_at,
                      d.dept_name AS department
               FROM issues i
               LEFT JOIN wards w ON i.ward_id = w.ward_id
               LEFT JOIN issue_categories cat ON i.category_id = cat.category_id
               LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
               LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
               LEFT JOIN departments d ON COALESCE(wo.dept_id, i.dept_id) = d.dept_id
               WHERE i.issue_id = %s""",
            (issue_id,),
        )
        issue = cur.fetchone()
        if not issue:
            return jsonify({"error": "Issue not found"}), 404
        is_mine = issue["citizen_id"] == cid
        issue["is_mine"] = is_mine
        issue.pop("citizen_id", None)

        cur.execute(
            "SELECT evidence_id, evidence_stage, media_url, caption, uploaded_by_type, created_at FROM issue_evidence WHERE issue_id = %s ORDER BY created_at ASC",
            (issue_id,),
        )
        issue["evidence"] = cur.fetchall()

        cur.execute(
            "SELECT comment_id, author_type, author_label, body, created_at FROM issue_comments WHERE issue_id = %s AND is_internal = FALSE ORDER BY created_at ASC",
            (issue_id,),
        )
        issue["comments"] = cur.fetchall()

        cur.execute(
            "SELECT status, changed_at FROM issue_status_history WHERE issue_id = %s ORDER BY changed_at ASC, id ASC",
            (issue_id,),
        )
        issue["history"] = cur.fetchall()
    return jsonify(issue)


@citizen_bp.post("/api/issues/<int:issue_id>/vote")
@require_citizen
def citizen_vote_issue(issue_id):
    data = request.get_json(force=True, silent=True) or {}
    vote_type = data.get("vote_type", "up")
    if vote_type not in ("up", "confirm_exists", "down"):
        return jsonify({"error": "Invalid vote_type"}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT issue_id FROM issues WHERE issue_id = %s", (issue_id,))
        if not cur.fetchone():
            return jsonify({"error": "Issue not found"}), 404

        cur.execute(
            "SELECT vote_id FROM issue_votes WHERE issue_id = %s AND citizen_id = %s AND vote_type = %s",
            (issue_id, g.citizen["citizen_id"], vote_type),
        )
        existing = cur.fetchone()
        if existing:
            cur.execute("DELETE FROM issue_votes WHERE vote_id = %s", (existing["vote_id"],))
            active = False
        else:
            cur.execute(
                "INSERT INTO issue_votes (issue_id, citizen_id, vote_type) VALUES (%s, %s, %s)",
                (issue_id, g.citizen["citizen_id"], vote_type),
            )
            active = True

        cur.execute(
            """SELECT
                 SUM(CASE WHEN vote_type = 'up' THEN 1 ELSE 0 END) AS upvotes,
                 SUM(CASE WHEN vote_type = 'confirm_exists' THEN 1 ELSE 0 END) AS confirmations
               FROM issue_votes WHERE issue_id = %s""",
            (issue_id,),
        )
        counts = cur.fetchone()
        corr = 1 + int(counts["upvotes"] or 0) + int(counts["confirmations"] or 0)
        cur.execute("UPDATE issues SET corroboration_count = %s WHERE issue_id = %s", (corr, issue_id))

    return jsonify(
        {
            "active": active,
            "vote_type": vote_type,
            "upvotes": int(counts["upvotes"] or 0),
            "confirmations": int(counts["confirmations"] or 0),
        }
    )


@citizen_bp.post("/api/issues/<int:issue_id>/follow")
@require_citizen
def citizen_follow_issue(issue_id):
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT issue_id FROM issues WHERE issue_id = %s", (issue_id,))
        if not cur.fetchone():
            return jsonify({"error": "Issue not found"}), 404
        cur.execute(
            "SELECT 1 FROM issue_followers WHERE issue_id = %s AND citizen_id = %s",
            (issue_id, g.citizen["citizen_id"]),
        )
        if cur.fetchone():
            cur.execute("DELETE FROM issue_followers WHERE issue_id = %s AND citizen_id = %s", (issue_id, g.citizen["citizen_id"]))
            following = False
        else:
            cur.execute("INSERT INTO issue_followers (issue_id, citizen_id) VALUES (%s, %s)", (issue_id, g.citizen["citizen_id"]))
            following = True
    return jsonify({"following": following})


@citizen_bp.post("/api/issues/<int:issue_id>/evidence")
@require_citizen
def citizen_add_evidence(issue_id):
    files = _collect_uploaded_photos()
    if not files:
        return jsonify({"error": "Attach an image file"}), 400
    caption = (request.form.get("caption") or "Additional citizen evidence").strip()[:255]
    try:
        url, _, _ = save_uploaded_photo(files[0], current_app.static_folder)
    except PhotoUploadError as e:
        return jsonify({"error": str(e)}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT issue_id, issue_code FROM issues WHERE issue_id = %s", (issue_id,))
        iss = cur.fetchone()
        if not iss:
            return jsonify({"error": "Issue not found"}), 404
        cur.execute("SELECT work_order_id FROM work_order_issues WHERE issue_id = %s LIMIT 1", (issue_id,))
        wo = cur.fetchone()
        cur.execute(
            """INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, caption, uploaded_by_type, uploaded_by_id)
               VALUES (%s, %s, 'intake', %s, %s, 'citizen', %s)""",
            (issue_id, wo["work_order_id"] if wo else None, url, caption, g.citizen["citizen_id"]),
        )
        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=g.citizen["citizen_id"],
            actor_name=g.citizen["display_name"],
            action="issue.add_evidence",
            entity_type="issue",
            entity_id=iss["issue_code"],
            new_value={"media_url": url},
        )
    return jsonify({"ok": True, "media_url": url}), 201


@citizen_bp.get("/api/issues/<int:issue_id>/comments")
@require_citizen
def citizen_get_comments(issue_id):
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            "SELECT comment_id, author_type, author_label, body, created_at FROM issue_comments WHERE issue_id = %s AND is_internal = FALSE ORDER BY created_at ASC",
            (issue_id,),
        )
        return jsonify(cur.fetchall())


@citizen_bp.post("/api/issues/<int:issue_id>/comments")
@require_citizen
def citizen_add_comment(issue_id):
    data = request.get_json(force=True, silent=True) or {}
    body = (data.get("body") or "").strip()[:1000]
    if not body:
        return jsonify({"error": "Comment cannot be empty"}), 400

    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT issue_id, citizen_id FROM issues WHERE issue_id = %s", (issue_id,))
        iss = cur.fetchone()
        if not iss:
            return jsonify({"error": "Issue not found"}), 404
        label = "Original Reporter" if iss["citizen_id"] == g.citizen["citizen_id"] else "Verified Resident"
        cur.execute(
            """INSERT INTO issue_comments (issue_id, author_type, author_id, author_label, body, is_internal)
               VALUES (%s, 'citizen', %s, %s, %s, FALSE)""",
            (issue_id, g.citizen["citizen_id"], label, body),
        )
        cid = cur.lastrowid
    return jsonify({"comment_id": cid, "author_label": label, "body": body}), 201


@citizen_bp.post("/api/issues/<int:issue_id>/verify")
@require_citizen
def citizen_verify_issue(issue_id):
    data = request.get_json(force=True, silent=True) or {}
    rating = data.get("rating")
    feedback = (data.get("feedback") or "").strip()[:1000] or None
    if rating is not None:
        try:
            rating = max(1, min(5, int(rating)))
        except (TypeError, ValueError):
            rating = None

    with tx_cursor() as cur:
        cur.execute("SELECT issue_id, issue_code, citizen_id, status FROM issues WHERE issue_id = %s FOR UPDATE", (issue_id,))
        issue = cur.fetchone()
        if not issue:
            return jsonify({"error": "Issue not found"}), 404
        if issue["citizen_id"] != g.citizen["citizen_id"]:
            return jsonify({"error": "Only the reporting citizen can verify this resolution"}), 403
        if issue["status"] == "Verified":
            return jsonify({"success": True, "status": "Verified"})
        if issue["status"] != "Resolved":
            return jsonify({"error": "Only an issue marked Resolved (Awaiting Verification) can be verified"}), 400

        cur.execute(
            "UPDATE issues SET citizen_rating = %s, citizen_feedback = %s WHERE issue_id = %s",
            (rating, feedback, issue_id),
        )
        cur.execute("SELECT work_order_id FROM work_order_issues WHERE issue_id = %s AND link_type = 'primary' LIMIT 1", (issue_id,))
        wo = cur.fetchone()
        if wo:
            transition_work_order(
                cur,
                work_order_id=wo["work_order_id"],
                to_status="Resolved",
                actor_type="citizen",
                actor_id=g.citizen["citizen_id"],
                actor_name=g.citizen["display_name"],
                note=feedback or "Citizen confirmed repair resolution",
            )
        else:
            cur.execute("UPDATE issues SET status = 'Verified' WHERE issue_id = %s", (issue_id,))
            cur.execute("INSERT INTO issue_status_history (issue_id, status) VALUES (%s, 'Verified')", (issue_id,))

        cur.execute("UPDATE citizens SET points = points + 15 WHERE citizen_id = %s", (g.citizen["citizen_id"],))
        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=g.citizen["citizen_id"],
            actor_name=g.citizen["display_name"],
            action="issue.citizen_verify",
            entity_type="issue",
            entity_id=issue["issue_code"],
            new_value={"status": "Verified", "rating": rating},
            reason=feedback,
        )
    return jsonify({"success": True, "status": "Verified"})


@citizen_bp.post("/api/issues/<int:issue_id>/reopen")
@require_citizen
def citizen_reopen_issue(issue_id):
    is_multipart = (request.content_type or "").startswith("multipart/form-data")
    data = request.form if is_multipart else (request.get_json(force=True, silent=True) or {})
    reason = (data.get("reason") or "").strip()[:1000]
    if not reason:
        return jsonify({"error": "Please explain why the resolution is insufficient"}), 400

    evidence_url = None
    if is_multipart and request.files.get("photo"):
        try:
            evidence_url, _, _ = save_uploaded_photo(request.files.get("photo"), current_app.static_folder)
        except PhotoUploadError as e:
            return jsonify({"error": str(e)}), 400

    with tx_cursor() as cur:
        cur.execute("SELECT issue_id, issue_code, citizen_id, status, reopened_count FROM issues WHERE issue_id = %s FOR UPDATE", (issue_id,))
        issue = cur.fetchone()
        if not issue:
            return jsonify({"error": "Issue not found"}), 404
        if issue["citizen_id"] != g.citizen["citizen_id"]:
            return jsonify({"error": "Only the reporting citizen can reopen this report"}), 403
        if issue["status"] not in ("Resolved", "Verified"):
            return jsonify({"error": "Only Resolved or Verified issues can be reopened"}), 400

        cur.execute("SELECT work_order_id FROM work_order_issues WHERE issue_id = %s AND link_type = 'primary' LIMIT 1", (issue_id,))
        wo = cur.fetchone()
        wo_id = wo["work_order_id"] if wo else None

        cur.execute(
            "INSERT INTO issue_reopenings (issue_id, work_order_id, citizen_id, reason, evidence_url) VALUES (%s, %s, %s, %s, %s)",
            (issue_id, wo_id, g.citizen["citizen_id"], reason, evidence_url),
        )
        cur.execute(
            "UPDATE issues SET reopened_count = reopened_count + 1 WHERE issue_id = %s",
            (issue_id,),
        )
        if evidence_url:
            cur.execute(
                """INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, caption, uploaded_by_type, uploaded_by_id)
                   VALUES (%s, %s, 'reopen', %s, %s, 'citizen', %s)""",
                (issue_id, wo_id, evidence_url, "Citizen reopen evidence", g.citizen["citizen_id"]),
            )

        if wo_id:
            transition_work_order(
                cur,
                work_order_id=wo_id,
                to_status="Reopened",
                actor_type="citizen",
                actor_id=g.citizen["citizen_id"],
                actor_name=g.citizen["display_name"],
                note=reason,
            )
        else:
            cur.execute("UPDATE issues SET status = 'Reopened' WHERE issue_id = %s", (issue_id,))
            cur.execute("INSERT INTO issue_status_history (issue_id, status) VALUES (%s, 'Reopened')", (issue_id,))

        record_audit_event(
            cur,
            actor_type="citizen",
            actor_id=g.citizen["citizen_id"],
            actor_name=g.citizen["display_name"],
            action="issue.citizen_reopen",
            entity_type="issue",
            entity_id=issue["issue_code"],
            prev_value={"status": issue["status"]},
            new_value={"status": "Reopened"},
            reason=reason,
        )
    return jsonify({"success": True, "status": "Reopened"})


@citizen_bp.get("/api/issues/<int:issue_id>/history")
def issue_history(issue_id):
    db = get_db()
    from civicsync.security import load_citizen_from_cookie, load_staff_from_cookie

    with db.cursor() as cur:
        cur.execute("SELECT issue_id, citizen_id FROM issues WHERE issue_id = %s", (issue_id,))
        issue = cur.fetchone()
        if not issue:
            return jsonify({"error": "Issue not found"}), 404

        staff = load_staff_from_cookie(cur)
        citizen = load_citizen_from_cookie(cur) if not staff else None
        if not staff and (not citizen or citizen["citizen_id"] != issue["citizen_id"]):
            return jsonify({"error": "Not authorized to view this issue"}), 403

        cur.execute(
            "SELECT id, status, changed_at FROM issue_status_history WHERE issue_id = %s ORDER BY changed_at ASC, id ASC",
            (issue_id,),
        )
        return jsonify(cur.fetchall())


# ---------------------------------------------------------------------------
# Saved citizen drafts
# ---------------------------------------------------------------------------
@citizen_bp.get("/api/drafts")
@require_citizen
def list_drafts():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT draft_id, title, description, category_id, severity, latitude, longitude,
                      location_text, ward_id, updated_at
               FROM citizen_drafts WHERE citizen_id = %s ORDER BY updated_at DESC LIMIT 20""",
            (g.citizen["citizen_id"],),
        )
        return jsonify(cur.fetchall())


@citizen_bp.post("/api/drafts")
@require_citizen
def save_draft():
    data = request.get_json(force=True, silent=True) or {}
    draft_id = data.get("draft_id")
    title = (data.get("title") or "").strip()[:255] or None
    description = (data.get("description") or "").strip() or None
    category_id = (data.get("category_id") or "").strip() or None
    severity = (data.get("severity") or "").strip() or None
    lat = parse_coord(data.get("latitude"), -90, 90)
    lng = parse_coord(data.get("longitude"), -180, 180)
    loc = (data.get("location_text") or "").strip()[:255] or None
    ward_id = data.get("ward_id") or None

    db = get_db()
    with db.cursor() as cur:
        if draft_id:
            cur.execute(
                """UPDATE citizen_drafts
                   SET title=%s, description=%s, category_id=%s, severity=%s,
                       latitude=%s, longitude=%s, location_text=%s, ward_id=%s
                   WHERE draft_id=%s AND citizen_id=%s""",
                (title, description, category_id, severity, lat, lng, loc, ward_id, draft_id, g.citizen["citizen_id"]),
            )
            return jsonify({"draft_id": draft_id, "saved": True})
        cur.execute(
            """INSERT INTO citizen_drafts
               (citizen_id, title, description, category_id, severity, latitude, longitude, location_text, ward_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (g.citizen["citizen_id"], title, description, category_id, severity, lat, lng, loc, ward_id),
        )
        return jsonify({"draft_id": cur.lastrowid, "saved": True}), 201


@citizen_bp.delete("/api/drafts/<int:draft_id>")
@require_citizen
def delete_draft(draft_id):
    db = get_db()
    with db.cursor() as cur:
        cur.execute("DELETE FROM citizen_drafts WHERE draft_id = %s AND citizen_id = %s", (draft_id, g.citizen["citizen_id"]))
    return jsonify({"deleted": True})


# ---------------------------------------------------------------------------
# Public Transparency Portal & Landing Page Live Stats (PII-free)
# ---------------------------------------------------------------------------
@citizen_bp.get("/api/public/landing-stats")
def public_landing_stats():
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            """SELECT
                 (SELECT COUNT(*) FROM issues) AS total_issues,
                 (SELECT COUNT(*) FROM issues WHERE status IN ('Resolved', 'Verified')) AS resolved_issues,
                 (SELECT COUNT(*) FROM wards) AS wards_covered,
                 (SELECT COUNT(*) FROM infrastructure_assets) AS tracked_assets,
                 (SELECT ROUND(AVG(TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at)), 1)
                  FROM issues i JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id) AS avg_resolution_hours"""
        )
        stats = cur.fetchone()
    return jsonify(stats)


@citizen_bp.get("/api/public/transparency")
def public_transparency_portal():
    """Public accountability dashboard — strictly anonymized, no PII or internal notes."""
    db = get_db()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM v_ward_stats ORDER BY total_issues DESC")
        wards = cur.fetchall()
        cur.execute("SELECT * FROM v_department_stats ORDER BY total_issues DESC")
        departments = cur.fetchall()
        cur.execute(
            """SELECT i.issue_code, i.title, cat.category_name, i.severity, i.status,
                      w.ward_name, ROUND(i.latitude, 3) AS approx_lat, ROUND(i.longitude, 3) AS approx_lng,
                      i.created_at, r.resolved_at, i.corroboration_count
               FROM issues i
               LEFT JOIN wards w ON w.ward_id = i.ward_id
               LEFT JOIN issue_categories cat ON cat.category_id = i.category_id
               LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
               ORDER BY i.created_at DESC
               LIMIT 100"""
        )
        public_issues = cur.fetchall()
        cur.execute(
            """SELECT b.broadcast_id, b.alert_type, b.title, b.message, b.created_at,
                      COALESCE(w.ward_name, 'City-wide') AS scope
               FROM broadcasts b
               LEFT JOIN wards w ON w.ward_id = b.ward_id
               ORDER BY b.created_at DESC LIMIT 10"""
        )
        announcements = cur.fetchall()

    return jsonify(
        {
            "wards": wards,
            "departments": departments,
            "issues": public_issues,
            "announcements": announcements,
            "privacy_notice": "Reporter identities, exact residential coordinates, and internal operational notes are omitted.",
        }
    )
