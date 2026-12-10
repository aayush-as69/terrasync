# CivicSync — Database Schema & Migrations

## Engine & Timezone
- **Database:** MySQL 8.0 (`PyMySQL`, `DictCursor`)
- **Timezone:** Every connection forces `SET time_zone = '+00:00'` so timestamps, OTP expirations, and SLA windows are evaluated consistently in UTC.

## Core Entities
- **Geography & Org:** `zones`, `wards` (including `center_lat`, `center_lng`, `boundary_geojson`, `is_synthetic_boundary`), `departments`, `issue_categories`.
- **Actors & Auth:** `citizens`, `citizen_notification_prefs`, `staff` (`field_worker`, `supervisor`, `dept_head`, `municipal_admin`, `auditor`, `contractor`), `sessions`, `citizen_otp_codes`, `staff_otp_codes`, `auth_rate_limits`.
- **Civic Intake & Community:** `issues`, `issue_evidence`, `issue_status_history`, `issue_votes`, `issue_followers`, `issue_comments`, `issue_reopenings`, `citizen_drafts`.
- **Work Order Execution:** `work_orders`, `work_order_issues`, `work_order_history`, `work_order_resources`, `saved_filters`.
- **Infrastructure & SLA:** `infrastructure_assets` (with `qr_token`), `maintenance_schedules`, `sla_policies`, `escalations`, `resources`, `contractors`.
- **AI, Audit & Comms:** `ai_decisions`, `audit_events`, `notifications`, `broadcasts`, `sms_log`, `schema_migrations`.

## Migrations
Apply baseline `schema.sql` for fresh databases, or apply `migrations/001` through `migrations/005_civicsync_core.sql` in order on existing TerraSync databases. Migration `005` is idempotent and backfills existing issues into `work_orders`, `work_order_issues`, and `issue_evidence`.
