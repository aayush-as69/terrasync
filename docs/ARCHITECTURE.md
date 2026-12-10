# CivicSync — System Architecture

## Overview
CivicSync is a modular municipal urban-operations platform built on **Python 3 / Flask**, **MySQL 8.0**, **Google Gemini**, **Leaflet**, and vanilla **HTML/CSS/JavaScript**.

```text
+-------------------------------------------------------------------+
|                        Browser Workspaces                         |
|  Landing (/)   Citizen (/citizen)   Command Center (/command)     |
|  Field (/field, offline cache)      Transparency (/transparency)  |
+-------------------------------+-----------------------------------+
                                | HTTPS / JSON + Multipart + CSRF
                                v
+-------------------------------------------------------------------+
|                   Flask Application Factory                       |
|                   civicsync/__init__.py                           |
|  - Request ID + Structured Logging + Security Headers + CSRF      |
|  - Blueprints: auth | citizen | operations | geospatial |         |
|                assets | intelligence                              |
+----+--------------------+--------------------+--------------------+
     |                    |                    |
     v                    v                    v
+-----------+    +-----------------+    +------------------+
|  MySQL 8  |    |  Services Layer |    |  Google Gemini   |
|  30+ tbls |<-->|  workflow / sla |<-->|  gemini_service  |
|  tx locks |    |  audit / notif  |    |  (advisory only) |
+-----------+    +-----------------+    +------------------+
```

## Core Architectural Principles
1. **Work Order Separation:** Citizen `issues` capture public intake, corroborations, and citizen verification; municipal `work_orders` manage department routing, worker assignment, SLA deadlines, resources, and a strict 13-state machine (`Reported → Under Review → Accepted → Assigned → In Progress → Awaiting Verification → Resolved`, plus `Reopened`, `Escalated`, `Rejected`, `Duplicate`, `Blocked`, `Cancelled`).
2. **Location-Derived Jurisdiction:** `resolve_jurisdiction()` determines `ward_id` from issue GPS coordinates against ward GeoJSON boundaries (or nearest ward centroid / explicit citizen confirmation), never silently from `citizen.home_ward_id`.
3. **Advisory AI Sandbox:** `gemini_service.py` enforces JSON schemas built from live database enums, XML-escaped citizen input, confidence gating, fallback models, deterministic fallback, and persistent logging to `ai_decisions`.
4. **Append-Oriented Operational Audit:** All significant mutations call `record_audit_event()` into `audit_events` inside the same database transaction (`tx_cursor`).
