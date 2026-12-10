"""
CivicSync — Platform Seeder & Demo Dataset Generator

Populates zones, wards (with synthetic GeoJSON boundaries), departments, all 12
civic categories, isolated demo accounts, staff/field workers/contractors,
citizens, infrastructure assets, preventive maintenance schedules, SLA policies,
resources, issues, work orders, AI decisions, escalations, broadcasts, and audit events.

Usage:
  python seed_data.py --reset
  python seed_data.py --reset --issues 60 --citizens 80 --staff 18
"""

import argparse
import json
import os
import random
import string
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import pymysql
import pymysql.cursors
from dotenv import load_dotenv

load_dotenv()

from civicsync.config import DEMONSTRATION_WARDS, DEPT_BY_CATEGORY  # noqa: E402

DB_CONFIG = dict(
    host=os.environ.get("DB_HOST", "localhost"),
    port=int(os.environ.get("DB_PORT", 3306)),
    user=os.environ.get("DB_USER", "terrasync_app"),
    password=os.environ.get("DB_PASSWORD", ""),
    database=os.environ.get("DB_NAME", "terrasync"),
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=False,
)

DEPARTMENTS = [
    ("SAN", "Sanitation", "Solid waste collection, street sweeping, and public sanitation"),
    ("RDS", "Roads", "Road resurfacing, pothole repair, and footpath maintenance"),
    ("ELC", "Electrical", "Streetlights, feeder pillars, and public electrical safety"),
    ("WTR", "Water", "Potable water pipelines, valves, and leak repair"),
    ("DRN", "Drainage & Stormwater", "Stormwater drains, desilting, and flood mitigation"),
    ("PRK", "Parks", "Horticulture, median greenery, and public parks"),
    ("HLT", "Health & Enforcement", "Air quality, construction dust, noise, and enforcement"),
    ("PWD", "Public Works", "Civic structures, signage, shelters, and municipal assets"),
]

CATEGORIES = [
    ("pothole", "Potholes", "Roads", 24),
    ("road", "Damaged roads", "Roads", 48),
    ("light", "Streetlight outages", "Electrical", 24),
    ("water", "Water leakage", "Water", 24),
    ("drain", "Drainage problems", "Drainage & Stormwater", 36),
    ("waste", "Waste accumulation", "Sanitation", 24),
    ("dump", "Illegal dumping", "Sanitation", 48),
    ("air", "Air pollution", "Health & Enforcement", 48),
    ("infra", "Damaged public infrastructure", "Public Works", 72),
    ("green", "Green space maintenance", "Parks", 72),
    ("flood", "Flooding", "Drainage & Stormwater", 12),
    ("sanitation", "Public sanitation", "Sanitation", 24),
]

ISSUE_TITLES = {
    "pothole": ["Deep pothole near {loc}", "Wheel-damaging crater outside {loc}"],
    "road": ["Road surface collapsing near {loc}", "Broken footpath pavement at {loc}"],
    "light": ["Streetlight out near {loc}", "Dark stretch with 3 dead poles at {loc}"],
    "water": ["Burst water main near {loc}", "Continuous pipeline leak outside {loc}"],
    "drain": ["Choked stormwater drain near {loc}", "Open manhole cover at {loc}"],
    "waste": ["Overflowing community bin at {loc}", "Uncollected garbage pileup near {loc}"],
    "dump": ["Illegal construction debris dumped near {loc}", "Unauthorized waste dumping behind {loc}"],
    "air": ["Open waste burning smoke near {loc}", "Uncontrolled construction dust at {loc}"],
    "infra": ["Damaged bus shelter railing at {loc}", "Collapsed boundary wall near {loc}"],
    "green": ["Fallen tree branch blocking lane at {loc}", "Overgrown median shrubs near {loc}"],
    "flood": ["Severe waterlogging blocking road at {loc}", "Stormwater flooding outside {loc}"],
    "sanitation": ["Public toilet maintenance failure at {loc}", "Sewerage overflow near {loc}"],
}

LOCATIONS = [
    "Sector 18 Metro Gate 2", "Atta Market Crossing", "Sector 62 IT Park Road",
    "Electronic City Junction", "Sector 137 Expressway Gate", "Pari Chowk Bus Terminal",
    "Alpha 1 Commercial Belt", "DPS Crossing", "Community Center Gate", "Water Tank Road",
]

DESCRIPTIONS = [
    "Reported by commuters; hazardous during evening rush hour.",
    "Persisting for several days and worsening after recent traffic.",
    "Poses safety risk to pedestrians, cyclists, and two-wheelers.",
    "Inspection requested; location confirmed on street map.",
]

FIRST_NAMES = ["Aarav", "Priya", "Rohan", "Fatima", "Karan", "Meera", "Ibrahim", "Sneha", "Vikram", "Ananya", "Rajesh", "Kavita"]
LAST_NAMES = ["Sharma", "Verma", "Singh", "Gupta", "Tiwari", "Khan", "Nair", "Joshi", "Kapoor", "Bansal"]


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_pw(plain):
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def rand_phone():
    return "+91" + random.choice("6789") + "".join(random.choices(string.digits, k=9))


def seed_reference_data(cur):
    zone_map = {}
    for dw in DEMONSTRATION_WARDS:
        cur.execute(
            "INSERT INTO zones (zone_code, zone_name) VALUES (%s, %s) ON DUPLICATE KEY UPDATE zone_name = VALUES(zone_name)",
            (dw["zone_code"], dw["zone_name"]),
        )
    cur.execute("SELECT zone_id, zone_code FROM zones")
    zone_map = {r["zone_code"]: r["zone_id"] for r in cur.fetchall()}

    for code, name, desc in DEPARTMENTS:
        cur.execute("SELECT dept_id FROM departments WHERE dept_name = %s", (name,))
        row = cur.fetchone()
        if row:
            cur.execute("UPDATE departments SET dept_code = %s, description = %s WHERE dept_id = %s", (code, desc, row["dept_id"]))
        else:
            cur.execute("INSERT INTO departments (dept_name, dept_code, description) VALUES (%s, %s, %s)", (name, code, desc))

    for dw in DEMONSTRATION_WARDS:
        ring = [[pt[1], pt[0]] for pt in dw["polygon"]]
        geojson = json.dumps({"type": "Polygon", "coordinates": [ring]})
        zid = zone_map[dw["zone_code"]]
        cur.execute("SELECT ward_id FROM wards WHERE ward_name = %s", (dw["ward_name"],))
        wrow = cur.fetchone()
        if wrow:
            cur.execute(
                """UPDATE wards SET zone_id=%s, ward_code=%s, sla_hours=%s,
                   center_lat=%s, center_lng=%s, boundary_geojson=%s, is_synthetic_boundary=TRUE
                   WHERE ward_id=%s""",
                (zid, dw["ward_code"], dw["sla_hours"], dw["center_lat"], dw["center_lng"], geojson, wrow["ward_id"]),
            )
        else:
            cur.execute(
                """INSERT INTO wards (ward_name, sla_hours, zone_id, ward_code, center_lat, center_lng, boundary_geojson, is_synthetic_boundary)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)""",
                (dw["ward_name"], dw["sla_hours"], zid, dw["ward_code"], dw["center_lat"], dw["center_lng"], geojson),
            )

    for cid, cname, dept_name, sla_hrs in CATEGORIES:
        cur.execute(
            """INSERT INTO issue_categories (category_id, category_name, default_dept_name, default_sla_hours)
               VALUES (%s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE category_name = VALUES(category_name),
                 default_dept_name = VALUES(default_dept_name), default_sla_hours = VALUES(default_sla_hours)""",
            (cid, cname, dept_name, sla_hrs),
        )


def fetch_maps(cur):
    cur.execute("SELECT dept_id, dept_name FROM departments")
    depts = {r["dept_name"]: r["dept_id"] for r in cur.fetchall()}
    cur.execute("SELECT ward_id, ward_name, center_lat, center_lng, sla_hours FROM wards")
    wards = cur.fetchall()
    return depts, {w["ward_name"]: w for w in wards}


def seed_staff(cur, count, dept_map, ward_map, credentials_out):
    pw_hash = hash_pw("password123")
    ward_names = list(ward_map.keys())
    dept_names = list(dept_map.keys())
    staff_ids = []

    # Fixed isolated Demo staff roles for safe Demo Role Switcher
    demo_accounts = [
        ("DEMO-ADMIN", "Arjun Mehta (Demo Admin)", "municipal_admin", "Roads", ward_names[0], "available", "governance,sla,escalation"),
        ("DEMO-SUP", "Priya Nair (Demo Supervisor)", "supervisor", "Electrical", ward_names[1 % len(ward_names)], "available", "streetlight,electrical,triage"),
        ("DEMO-HEAD", "Vikram Kapoor (Demo Dept Head)", "dept_head", "Roads", ward_names[0], "available", "pothole,road,resurfacing"),
        ("DEMO-WORK", "Rohan Tiwari (Demo Field Worker)", "field_worker", "Electrical", ward_names[1 % len(ward_names)], "available", "streetlight,pole,wiring"),
        ("DEMO-WORK2", "Suresh Yadav (Demo Road Crew)", "field_worker", "Roads", ward_names[0], "onsite", "pothole,asphalt,drain"),
        ("DEMO-AUDIT", "Kavita Joshi (Demo Auditor)", "auditor", "Public Works", ward_names[0], "available", "audit,compliance"),
        ("DEMO-CONTR", "Metro Infra Contractor", "contractor", "Drainage & Stormwater", ward_names[2 % len(ward_names)], "available", "drain,flood,desilting"),
    ]
    for code, name, role, dname, wname, duty, skills in demo_accounts:
        is_contr = role == "contractor"
        cur.execute(
            """INSERT INTO staff
               (full_name, employee_code, password_hash, role, phone, dept_id, ward_id, duty_status, skills_text, is_contractor, contractor_org, is_active)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)""",
            (name, code, pw_hash, role, rand_phone(), dept_map[dname], ward_map[wname]["ward_id"], duty, skills, is_contr, "Metro Civic Works Pvt Ltd" if is_contr else None),
        )
        sid = cur.lastrowid
        staff_ids.append(sid)
        credentials_out["staff"].append({"employee_code": code, "password": "password123", "role": role, "department": dname, "ward": wname, "full_name": name})

    for idx in range(count):
        name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        code = f"EMP-{1001 + idx}"
        role = random.choices(["field_worker", "supervisor", "dept_head"], weights=[0.7, 0.2, 0.1], k=1)[0]
        dname = dept_names[idx % len(dept_names)]
        wname = ward_names[idx % len(ward_names)]
        duty = random.choice(["available", "available", "onsite", "offduty"])
        skills = "pothole,road,drain" if dname in ("Roads", "Drainage & Stormwater") else ("streetlight,electrical" if dname == "Electrical" else "repair,inspection")
        cur.execute(
            """INSERT INTO staff
               (full_name, employee_code, password_hash, role, phone, dept_id, ward_id, duty_status, skills_text, is_active)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)""",
            (name, code, pw_hash, role, rand_phone(), dept_map[dname], ward_map[wname]["ward_id"], duty, skills),
        )
        sid = cur.lastrowid
        staff_ids.append(sid)
        credentials_out["staff"].append({"employee_code": code, "password": "password123", "role": role, "department": dname, "ward": wname, "full_name": name})

    return staff_ids


def seed_citizens(cur, count, ward_map, credentials_out):
    pw_hash = hash_pw("password123")
    ward_names = list(ward_map.keys())
    citizen_ids = []

    # Fixed demo citizen
    cur.execute(
        """INSERT INTO citizens (display_name, phone, email, password_hash, is_verified, home_ward_id, points)
           VALUES (%s, %s, %s, %s, TRUE, %s, 85)""",
        ("Ananya Sharma (Demo Citizen)", "+919876543210", "demo.citizen@civicsync.demo", pw_hash, ward_map[ward_names[0]]["ward_id"]),
    )
    demo_cid = cur.lastrowid
    cur.execute("INSERT INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (demo_cid,))
    citizen_ids.append(demo_cid)
    credentials_out["citizens"].append({"email": "demo.citizen@civicsync.demo", "phone": "+919876543210", "password": "password123", "home_ward": ward_names[0]})

    for i in range(count):
        name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        phone = rand_phone()
        email = f"citizen.{i+1}@example.com"
        wname = random.choice(ward_names)
        cur.execute(
            """INSERT INTO citizens (display_name, phone, email, password_hash, is_verified, home_ward_id, points)
               VALUES (%s, %s, %s, %s, TRUE, %s, %s)""",
            (name, phone, email, pw_hash, ward_map[wname]["ward_id"], random.randint(10, 220)),
        )
        cid = cur.lastrowid
        cur.execute("INSERT INTO citizen_notification_prefs (citizen_id) VALUES (%s)", (cid,))
        citizen_ids.append(cid)
    return citizen_ids


def seed_assets_and_ops(cur, dept_map, ward_map, staff_ids):
    asset_ids = []
    asset_defs = [
        ("AST-SL-101", "LED Streetlight Pole #101", "streetlight", "Electrical", "Sector 62, Noida", "poor"),
        ("AST-SL-102", "High-Mast Light #102", "streetlight", "Electrical", "Pari Chowk, Greater Noida", "good"),
        ("AST-RD-201", "Sector 18 Main Arterial Segment A", "road", "Roads", "Sector 18, Noida", "critical"),
        ("AST-DR-301", "Sector 137 Stormwater Culvert", "drain", "Drainage & Stormwater", "Sector 137, Noida", "poor"),
        ("AST-WT-401", "Alpha 1 Feeder Water Valve", "water", "Water", "Alpha 1, Greater Noida", "fair"),
        ("AST-BN-501", "Sector 18 Market Compactor Bin", "bin", "Sanitation", "Sector 18, Noida", "fair"),
        ("AST-PK-601", "Sector 62 Central Park Perimeter", "park", "Parks", "Sector 62, Noida", "good"),
        ("AST-FC-701", "Pari Chowk Bus Shelter", "facility", "Public Works", "Pari Chowk, Greater Noida", "poor"),
    ]
    for code, name, atype, dname, wname, cond in asset_defs:
        w = ward_map[wname]
        lat = round(float(w["center_lat"]) + random.uniform(-0.005, 0.005), 6)
        lng = round(float(w["center_lng"]) + random.uniform(-0.005, 0.005), 6)
        cur.execute(
            """INSERT INTO infrastructure_assets
               (asset_code, qr_token, asset_name, asset_type, dept_id, ward_id, latitude, longitude, location_text, condition_status, installed_on, is_demo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '2023-06-15', TRUE)""",
            (code, f"CS-QR-{code}", name, atype, dept_map[dname], w["ward_id"], lat, lng, f"{wname} — {name}", cond),
        )
        asset_ids.append((cur.lastrowid, w["ward_id"], dept_map[dname], lat, lng))

    # Preventive maintenance schedules (one overdue so "Run due maintenance" generates a WO immediately!)
    now = utcnow()
    for idx, (aid, wid, did, _, _) in enumerate(asset_ids[:4]):
        due = now - timedelta(hours=6) if idx == 0 else now + timedelta(days=idx * 5)
        cur.execute(
            """INSERT INTO maintenance_schedules (asset_id, dept_id, ward_id, title, task_description, interval_days, next_due_at, created_by)
               VALUES (%s, %s, %s, %s, %s, 30, %s, %s)""",
            (aid, did, wid, f"Scheduled Inspection — Asset #{aid}", "Routine safety, structural, and preventive checklist inspection.", due, staff_ids[0]),
        )

    # SLA Policies
    for sev, hrs in [("high", 24), ("med", 48), ("low", 72)]:
        cur.execute(
            "INSERT INTO sla_policies (name, severity, target_hours, warning_pct, escalation_role) VALUES (%s, %s, %s, 75, 'supervisor')",
            (f"City Standard ({sev.upper()})", sev, hrs),
        )

    # Resources & Contractors
    res_defs = [
        ("Pothole Patch Crew Alpha", "team", "Roads", "Sector 18, Noida", "crew", 4, 3, 2500.00),
        ("Hydraulic Aerial Ladder Truck", "vehicle", "Electrical", "Sector 62, Noida", "vehicle", 2, 2, 1800.00),
        ("High-Pressure Drain Jetter", "equipment", "Drainage & Stormwater", "Sector 137, Noida", "unit", 3, 2, 2200.00),
        ("Cold-Mix Asphalt Bags (50kg)", "material", "Roads", "Sector 18, Noida", "bag", 120, 95, 450.00),
        ("LED Luminaire Fixtures 90W", "material", "Electrical", "Sector 62, Noida", "unit", 45, 38, 1650.00),
    ]
    for rname, rtype, dname, wname, ulabel, tot, avail, cost in res_defs:
        cur.execute(
            """INSERT INTO resources (resource_name, resource_type, dept_id, ward_id, unit_label, total_qty, available_qty, unit_cost)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (rname, rtype, dept_map[dname], ward_map[wname]["ward_id"], ulabel, tot, avail, cost),
        )

    cur.execute(
        """INSERT INTO contractors (company_name, contact_name, phone, dept_id, staff_id, license_no)
           VALUES ('Metro Civic Works Pvt Ltd', 'Rakesh Verma', '+919811223344', %s, %s, 'UP-GN-CTR-2025-88')""",
        (dept_map["Drainage & Stormwater"], staff_ids[6] if len(staff_ids) > 6 else staff_ids[0]),
    )
    return asset_ids


def seed_issues_and_work_orders(cur, count, citizen_ids, staff_ids, dept_map, ward_map, asset_ids):
    cur.execute("SELECT staff_id, dept_id, full_name FROM staff WHERE role IN ('field_worker', 'field_officer', 'contractor')")
    workers = cur.fetchall()
    workers_by_dept = {}
    for w in workers:
        workers_by_dept.setdefault(w["dept_id"], []).append(w)

    cat_keys = [c[0] for c in CATEGORIES]
    ward_names = list(ward_map.keys())
    wo_states = [
        "Reported", "Under Review", "Accepted", "Assigned",
        "In Progress", "Awaiting Verification", "Resolved", "Reopened", "Blocked",
    ]
    now = utcnow()

    for i in range(count):
        cat_id = cat_keys[i % len(cat_keys)]
        dept_name = DEPT_BY_CATEGORY[cat_id]
        dept_id = dept_map[dept_name]
        wname = ward_names[i % len(ward_names)]
        ward = ward_map[wname]
        sev = random.choices(["high", "med", "low"], weights=[0.28, 0.47, 0.25], k=1)[0]
        wo_status = wo_states[i % len(wo_states)]
        # Ensure at least a couple of overdue open WOs for realistic SLA breach dashboard
        hours_ago = random.randint(55, 110) if i % 7 == 0 else random.randint(2, 60)
        created_at = now - timedelta(hours=hours_ago)
        sla_hours = 24 if sev == "high" else (ward["sla_hours"] or 48)
        sla_due = created_at + timedelta(hours=sla_hours)

        lat = round(float(ward["center_lat"]) + random.uniform(-0.007, 0.007), 6)
        lng = round(float(ward["center_lng"]) + random.uniform(-0.007, 0.007), 6)
        loc = random.choice(LOCATIONS)
        title = random.choice(ISSUE_TITLES[cat_id]).format(loc=loc)
        desc = random.choice(DESCRIPTIONS)
        cid = citizen_ids[0] if i < 6 else random.choice(citizen_ids)

        dept_workers = workers_by_dept.get(dept_id) or workers
        assigned_staff = None
        if wo_status not in ("Reported", "Under Review", "Accepted") and dept_workers:
            # Ensure demo field workers always receive realistic assigned tasks
            if i < 12:
                demo_match = [w for w in dept_workers if "Demo" in w["full_name"]]
                assigned_staff = demo_match[0] if demo_match else dept_workers[0]
            else:
                assigned_staff = random.choice(dept_workers)

        issue_status = {
            "Reported": "Reported",
            "Under Review": "Under Review",
            "Accepted": "Acknowledged",
            "Assigned": "Acknowledged",
            "In Progress": "InProgress",
            "Blocked": "InProgress",
            "Awaiting Verification": "Resolved",
            "Resolved": "Verified",
            "Reopened": "Reopened",
        }[wo_status]

        linked_asset = asset_ids[i % len(asset_ids)][0] if i % 3 == 0 else None
        reopened_cnt = 1 if wo_status == "Reopened" else 0
        needs_review = (i % 6 == 0)
        conf = round(random.uniform(0.35, 0.96), 2)
        ai_model = "fallback" if i % 8 == 0 else "gemini-2.5-flash"

        issue_code = f"TS-{2501 + i}"
        cur.execute(
            """INSERT INTO issues
               (issue_code, title, description, category_id, ward_id, dept_id, severity,
                status, assigned_staff_id, citizen_id, latitude, longitude, location_text,
                jurisdiction_source, asset_id, reopened_count, corroboration_count,
                ai_category_id, ai_severity, ai_summary, ai_department, ai_risk,
                ai_detected_language, ai_confidence, ai_model, ai_processed_at,
                ai_status, ai_needs_review, is_demo, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s,
                       %s, %s, %s, %s, %s, %s,
                       'gps_polygon', %s, %s, %s,
                       %s, %s, %s, %s, %s,
                       'English', %s, %s, %s,
                       %s, %s, TRUE, %s)""",
            (
                issue_code, title, desc, cat_id, ward["ward_id"], dept_id, sev,
                issue_status, assigned_staff["staff_id"] if assigned_staff else None,
                cid, lat, lng, loc, linked_asset, reopened_cnt, random.randint(1, 5),
                cat_id, sev, f"AI triage summary: {title} in {wname}.", dept_name,
                "Traffic safety" if sev == "high" else "Public service disruption",
                conf, ai_model, created_at, "failed" if ai_model == "fallback" else "done",
                needs_review, created_at,
            ),
        )
        issue_id = cur.lastrowid

        # Status history
        stages = ["Reported"]
        if issue_status != "Reported":
            stages.append("Acknowledged")
        if issue_status in ("InProgress", "Resolved", "Verified", "Reopened"):
            stages.append("InProgress")
        if issue_status in ("Resolved", "Verified", "Reopened"):
            stages.append("Resolved")
        if issue_status == "Verified":
            stages.append("Verified")
        if issue_status == "Reopened":
            stages.append("Reopened")

        ts = created_at
        for st in stages:
            ts = min(now, ts + timedelta(hours=random.randint(1, 8)))
            cur.execute("INSERT INTO issue_status_history (issue_id, status, changed_at) VALUES (%s, %s, %s)", (issue_id, st, ts))

        wo_code = f"WO-{2501 + i}"
        cur.execute(
            """INSERT INTO work_orders
               (work_order_code, primary_issue_id, dept_id, ward_id, assigned_staff_id, asset_id,
                title, description, priority, status, latitude, longitude, location_text,
                sla_due_at, blocker_reason, completion_notes, started_at, completed_at, verified_at, is_demo, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)""",
            (
                wo_code, issue_id, dept_id, ward["ward_id"],
                assigned_staff["staff_id"] if assigned_staff else None, linked_asset,
                title, desc, sev, wo_status, lat, lng, loc, sla_due,
                "Waiting for utility clearance" if wo_status == "Blocked" else None,
                "Site repaired and tested by field crew." if wo_status in ("Awaiting Verification", "Resolved") else None,
                created_at + timedelta(hours=3) if wo_status in ("In Progress", "Awaiting Verification", "Resolved") else None,
                created_at + timedelta(hours=14) if wo_status in ("Awaiting Verification", "Resolved") else None,
                created_at + timedelta(hours=20) if wo_status == "Resolved" else None,
                created_at,
            ),
        )
        wo_id = cur.lastrowid
        cur.execute("INSERT INTO work_order_issues (work_order_id, issue_id, link_type) VALUES (%s, %s, 'primary')", (wo_id, issue_id))
        cur.execute(
            """INSERT INTO work_order_history (work_order_id, from_status, to_status, actor_type, actor_name, note, changed_at)
               VALUES (%s, NULL, %s, 'system', 'CivicSync Seeder', %s, %s)""",
            (wo_id, wo_status, f"Seeded in state {wo_status}", created_at),
        )

        # AI decision log row
        cur.execute(
            """INSERT INTO ai_decisions
               (recommendation_uuid, issue_id, work_order_id, task_type, model_used, fallback_used,
                input_summary_json, output_json, confidence_indicator, validation_passed,
                accepted_decision_json, human_override, latency_ms, status, created_at)
               VALUES (%s, %s, %s, 'intake_triage', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                str(uuid.uuid4()), issue_id, wo_id, ai_model, ai_model == "fallback",
                json.dumps({"ward": wname, "has_photo": False}),
                json.dumps({"category": cat_id, "severity": sev, "department": dept_name}),
                conf, ai_model != "fallback",
                json.dumps({"category": cat_id, "severity": sev}),
                (i % 9 == 0), random.randint(280, 1400),
                "failed" if ai_model == "fallback" else "done", created_at,
            ),
        )

        # Votes & comments for community realism
        if i % 2 == 0 and len(citizen_ids) > 2:
            cur.execute("INSERT IGNORE INTO issue_votes (issue_id, citizen_id, vote_type) VALUES (%s, %s, 'up')", (issue_id, citizen_ids[1]))
            cur.execute("INSERT IGNORE INTO issue_votes (issue_id, citizen_id, vote_type) VALUES (%s, %s, 'confirm_exists')", (issue_id, citizen_ids[2]))

    # Broadcasts
    cur.execute(
        """INSERT INTO broadcasts (scope_type, ward_id, alert_type, title, message, created_by_staff_id)
           VALUES ('city', NULL, 'Advisory', 'Pre-Monsoon Stormwater Drain Inspection',
                   'Field crews are inspecting primary stormwater drains across Noida and Greater Noida wards this week.', %s)""",
        (staff_ids[0],),
    )


def reset_tables(cur):
    cur.execute("SET FOREIGN_KEY_CHECKS = 0")
    for tbl in [
        "audit_events", "ai_decisions", "notifications", "broadcasts", "saved_filters",
        "escalations", "sla_policies", "maintenance_schedules", "work_order_resources",
        "resources", "contractors", "issue_evidence", "work_order_history", "work_order_issues",
        "work_orders", "issue_reopenings", "issue_comments", "issue_followers", "issue_votes",
        "citizen_drafts", "sms_log", "issue_status_history", "issues", "infrastructure_assets",
        "citizen_notification_prefs", "citizens", "staff_otp_codes", "citizen_otp_codes",
        "sessions", "auth_rate_limits", "staff",
    ]:
        cur.execute(f"TRUNCATE TABLE {tbl}")
    cur.execute("SET FOREIGN_KEY_CHECKS = 1")


def main():
    parser = argparse.ArgumentParser(description="Seed CivicSync database.")
    parser.add_argument("--staff", type=int, default=14)
    parser.add_argument("--citizens", type=int, default=40)
    parser.add_argument("--issues", type=int, default=48)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    conn = pymysql.connect(**DB_CONFIG)
    creds = {"staff": [], "citizens": []}
    try:
        with conn.cursor() as cur:
            if args.reset:
                print("Resetting tables...")
                reset_tables(cur)
            print("Seeding zones, wards, departments, and categories...")
            seed_reference_data(cur)
            dept_map, ward_map = fetch_maps(cur)

            print(f"Seeding demo roles + {args.staff} staff...")
            staff_ids = seed_staff(cur, args.staff, dept_map, ward_map, creds)

            print(f"Seeding demo citizen + {args.citizens} citizens...")
            citizen_ids = seed_citizens(cur, args.citizens, ward_map, creds)

            print("Seeding infrastructure assets, maintenance schedules, SLA policies, and resources...")
            asset_ids = seed_assets_and_ops(cur, dept_map, ward_map, staff_ids)

            print(f"Seeding {args.issues} issues, work orders, AI decisions, and community activity...")
            seed_issues_and_work_orders(cur, args.issues, citizen_ids, staff_ids, dept_map, ward_map, asset_ids)

        conn.commit()
        print("Done! Demo accounts created:")
        for s in creds["staff"][:7]:
            print(f"  Staff {s['employee_code']} ({s['role']}) / password123")
        print("  Citizen demo.citizen@civicsync.demo (+919876543210) / password123")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
