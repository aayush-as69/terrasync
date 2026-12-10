-- Migration 005: CivicSync Flagship Municipal Operations Schema
-- Safely upgrades an existing TerraSync database without destroying existing data.
-- Tested against MySQL 8.0.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(64) PRIMARY KEY,
    description VARCHAR(255) NOT NULL,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 1. Zones & Ward Geospatial Metadata
CREATE TABLE IF NOT EXISTS zones (
    zone_id INT AUTO_INCREMENT PRIMARY KEY,
    zone_code VARCHAR(30) UNIQUE NOT NULL,
    zone_name VARCHAR(100) NOT NULL
);

-- Helper procedure to safely add columns/constraints if missing
DROP PROCEDURE IF EXISTS civicsync_add_col;
DELIMITER //
CREATE PROCEDURE civicsync_add_col(
    IN tbl VARCHAR(64),
    IN col VARCHAR(64),
    IN col_def TEXT
)
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = tbl
          AND COLUMN_NAME = col
    ) THEN
        SET @sql = CONCAT('ALTER TABLE `', tbl, '` ADD COLUMN `', col, '` ', col_def);
        PREPARE stmt FROM @sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END IF;
END //
DELIMITER ;

DROP PROCEDURE IF EXISTS civicsync_add_fk;
DELIMITER //
CREATE PROCEDURE civicsync_add_fk(
    IN tbl VARCHAR(64),
    IN fk_name VARCHAR(64),
    IN fk_def TEXT
)
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.TABLE_CONSTRAINTS
        WHERE CONSTRAINT_SCHEMA = DATABASE()
          AND TABLE_NAME = tbl
          AND CONSTRAINT_NAME = fk_name
    ) THEN
        SET @sql = CONCAT('ALTER TABLE `', tbl, '` ADD CONSTRAINT `', fk_name, '` ', fk_def);
        PREPARE stmt FROM @sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END IF;
END //
DELIMITER ;

DROP PROCEDURE IF EXISTS civicsync_add_idx;
DELIMITER //
CREATE PROCEDURE civicsync_add_idx(
    IN tbl VARCHAR(64),
    IN idx_name VARCHAR(64),
    IN idx_cols TEXT
)
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = tbl
          AND INDEX_NAME = idx_name
    ) THEN
        SET @sql = CONCAT('CREATE INDEX `', idx_name, '` ON `', tbl, '` (', idx_cols, ')');
        PREPARE stmt FROM @sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END IF;
END //
DELIMITER ;

-- Extend wards
CALL civicsync_add_col('wards', 'zone_id', 'INT NULL');
CALL civicsync_add_col('wards', 'ward_code', 'VARCHAR(30) NULL');
CALL civicsync_add_col('wards', 'center_lat', 'DECIMAL(10, 7) NULL');
CALL civicsync_add_col('wards', 'center_lng', 'DECIMAL(11, 7) NULL');
CALL civicsync_add_col('wards', 'boundary_geojson', 'LONGTEXT NULL');
CALL civicsync_add_col('wards', 'is_synthetic_boundary', 'BOOLEAN NOT NULL DEFAULT TRUE');
CALL civicsync_add_fk('wards', 'fk_wards_zone', 'FOREIGN KEY (zone_id) REFERENCES zones(zone_id) ON DELETE SET NULL');

-- Extend departments
CALL civicsync_add_col('departments', 'dept_code', 'VARCHAR(30) NULL');
CALL civicsync_add_col('departments', 'description', 'VARCHAR(255) NULL');

-- Extend issue_categories
CALL civicsync_add_col('issue_categories', 'default_dept_name', 'VARCHAR(100) NULL');
CALL civicsync_add_col('issue_categories', 'default_sla_hours', 'INT NOT NULL DEFAULT 48');

-- Extend staff
CALL civicsync_add_col('staff', 'skills_text', 'VARCHAR(255) NULL');
CALL civicsync_add_col('staff', 'is_contractor', 'BOOLEAN NOT NULL DEFAULT FALSE');
CALL civicsync_add_col('staff', 'contractor_org', 'VARCHAR(120) NULL');
CALL civicsync_add_col('staff', 'preferred_lang', 'VARCHAR(10) NOT NULL DEFAULT ''en''');

-- Extend citizens
CALL civicsync_add_col('citizens', 'preferred_lang', 'VARCHAR(10) NOT NULL DEFAULT ''en''');
CALL civicsync_add_fk('citizens', 'fk_citizens_home_ward', 'FOREIGN KEY (home_ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL');

-- Extend issues
CALL civicsync_add_col('issues', 'dept_id', 'INT NULL');
CALL civicsync_add_col('issues', 'updated_at', 'TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP');
CALL civicsync_add_col('issues', 'jurisdiction_source', 'VARCHAR(40) NOT NULL DEFAULT ''gps_boundary''');
CALL civicsync_add_col('issues', 'duplicate_of_issue_id', 'BIGINT NULL');
CALL civicsync_add_col('issues', 'corroboration_count', 'INT NOT NULL DEFAULT 1');
CALL civicsync_add_col('issues', 'reopened_count', 'INT NOT NULL DEFAULT 0');
CALL civicsync_add_col('issues', 'asset_id', 'BIGINT NULL');
CALL civicsync_add_col('issues', 'citizen_rating', 'TINYINT NULL');
CALL civicsync_add_col('issues', 'citizen_feedback', 'TEXT NULL');
CALL civicsync_add_col('issues', 'is_demo', 'BOOLEAN NOT NULL DEFAULT FALSE');
CALL civicsync_add_fk('issues', 'fk_issues_ward', 'FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL');
CALL civicsync_add_fk('issues', 'fk_issues_dept', 'FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL');
CALL civicsync_add_idx('issues', 'idx_issues_status_created', 'status, created_at');
CALL civicsync_add_idx('issues', 'idx_issues_ward_status', 'ward_id, status');
CALL civicsync_add_idx('issues', 'idx_issues_geo', 'latitude, longitude');

-- 2. Infrastructure Assets & Preventive Maintenance (created before work_orders so FK resolves)
CREATE TABLE IF NOT EXISTS infrastructure_assets (
    asset_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    asset_code VARCHAR(50) UNIQUE NOT NULL,
    qr_token VARCHAR(64) UNIQUE NOT NULL,
    asset_name VARCHAR(180) NOT NULL,
    asset_type VARCHAR(60) NOT NULL, -- streetlight | road | drain | bin | park | water | facility
    dept_id INT NULL,
    ward_id INT NULL,
    latitude DECIMAL(10, 7) NOT NULL,
    longitude DECIMAL(11, 7) NOT NULL,
    location_text VARCHAR(255) NULL,
    condition_status ENUM('good', 'fair', 'poor', 'critical', 'decommissioned') NOT NULL DEFAULT 'good',
    installed_on DATE NULL,
    last_inspected_at DATETIME NULL,
    metadata_json TEXT NULL,
    is_demo BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL,
    INDEX idx_assets_ward_type (ward_id, asset_type)
);

CALL civicsync_add_fk('issues', 'fk_issues_asset', 'FOREIGN KEY (asset_id) REFERENCES infrastructure_assets(asset_id) ON DELETE SET NULL');

-- 3. Contractors & Operational Resources
CREATE TABLE IF NOT EXISTS contractors (
    contractor_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    company_name VARCHAR(180) NOT NULL,
    contact_name VARCHAR(150) NOT NULL,
    phone VARCHAR(20) NULL,
    dept_id INT NULL,
    staff_id BIGINT NULL,
    license_no VARCHAR(80) NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS resources (
    resource_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    resource_name VARCHAR(150) NOT NULL,
    resource_type ENUM('team', 'equipment', 'vehicle', 'material') NOT NULL,
    dept_id INT NULL,
    ward_id INT NULL,
    unit_label VARCHAR(40) NOT NULL DEFAULT 'unit',
    total_qty INT NOT NULL DEFAULT 1,
    available_qty INT NOT NULL DEFAULT 1,
    unit_cost DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    status ENUM('available', 'allocated', 'maintenance') NOT NULL DEFAULT 'available',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL
);

-- 4. Work Order Management System
CREATE TABLE IF NOT EXISTS work_orders (
    work_order_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    work_order_code VARCHAR(50) UNIQUE NOT NULL,
    primary_issue_id BIGINT NULL,
    dept_id INT NULL,
    ward_id INT NULL,
    supervisor_id BIGINT NULL,
    assigned_staff_id BIGINT NULL,
    contractor_id BIGINT NULL,
    asset_id BIGINT NULL,
    title VARCHAR(255) NOT NULL,
    description TEXT NOT NULL,
    priority ENUM('critical', 'high', 'med', 'low') NOT NULL DEFAULT 'med',
    status VARCHAR(40) NOT NULL DEFAULT 'Reported',
    latitude DECIMAL(10, 7) NULL,
    longitude DECIMAL(11, 7) NULL,
    location_text VARCHAR(255) NULL,
    required_resources TEXT NULL,
    estimated_cost DECIMAL(12, 2) NULL,
    actual_cost DECIMAL(12, 2) NULL,
    sla_due_at DATETIME NULL,
    sla_paused_at DATETIME NULL,
    sla_pause_reason VARCHAR(255) NULL,
    escalated_level INT NOT NULL DEFAULT 0,
    blocker_reason TEXT NULL,
    completion_notes TEXT NULL,
    started_at DATETIME NULL,
    completed_at DATETIME NULL,
    verified_at DATETIME NULL,
    is_preventive BOOLEAN NOT NULL DEFAULT FALSE,
    is_demo BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    FOREIGN KEY (primary_issue_id) REFERENCES issues(issue_id) ON DELETE SET NULL,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL,
    FOREIGN KEY (supervisor_id) REFERENCES staff(staff_id) ON DELETE SET NULL,
    FOREIGN KEY (assigned_staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL,
    FOREIGN KEY (contractor_id) REFERENCES contractors(contractor_id) ON DELETE SET NULL,
    FOREIGN KEY (asset_id) REFERENCES infrastructure_assets(asset_id) ON DELETE SET NULL,
    INDEX idx_wo_status_priority (status, priority),
    INDEX idx_wo_staff (assigned_staff_id, status),
    INDEX idx_wo_ward_dept (ward_id, dept_id)
);

CREATE TABLE IF NOT EXISTS work_order_issues (
    work_order_id BIGINT NOT NULL,
    issue_id BIGINT NOT NULL,
    link_type ENUM('primary', 'merged', 'related') NOT NULL DEFAULT 'primary',
    linked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (work_order_id, issue_id),
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS work_order_history (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    work_order_id BIGINT NOT NULL,
    from_status VARCHAR(40) NULL,
    to_status VARCHAR(40) NOT NULL,
    actor_type VARCHAR(20) NOT NULL,
    actor_id BIGINT NULL,
    actor_name VARCHAR(150) NULL,
    note TEXT NULL,
    changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    INDEX idx_woh_wo (work_order_id, changed_at)
);

CREATE TABLE IF NOT EXISTS work_order_resources (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    work_order_id BIGINT NOT NULL,
    resource_id BIGINT NOT NULL,
    qty INT NOT NULL DEFAULT 1,
    estimated_cost DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    actual_cost DECIMAL(12, 2) NULL,
    notes VARCHAR(255) NULL,
    allocated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    FOREIGN KEY (resource_id) REFERENCES resources(resource_id) ON DELETE CASCADE
);

-- 5. Evidence (Multi-photo intake, progress, before/after repair, verification)
CREATE TABLE IF NOT EXISTS issue_evidence (
    evidence_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    issue_id BIGINT NULL,
    work_order_id BIGINT NULL,
    evidence_stage ENUM('intake', 'progress', 'repair_after', 'verification', 'reopen') NOT NULL DEFAULT 'intake',
    media_url VARCHAR(500) NOT NULL,
    caption VARCHAR(255) NULL,
    uploaded_by_type ENUM('citizen', 'staff', 'system') NOT NULL,
    uploaded_by_id BIGINT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    INDEX idx_ev_issue (issue_id),
    INDEX idx_ev_wo (work_order_id)
);

-- 6. Citizen Community Interactions, Drafts & Reopenings
CREATE TABLE IF NOT EXISTS issue_votes (
    vote_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    issue_id BIGINT NOT NULL,
    citizen_id BIGINT NOT NULL,
    vote_type ENUM('up', 'confirm_exists', 'down') NOT NULL DEFAULT 'up',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_issue_citizen_vote (issue_id, citizen_id, vote_type),
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (citizen_id) REFERENCES citizens(citizen_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS issue_followers (
    issue_id BIGINT NOT NULL,
    citizen_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (issue_id, citizen_id),
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (citizen_id) REFERENCES citizens(citizen_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS issue_comments (
    comment_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    issue_id BIGINT NOT NULL,
    work_order_id BIGINT NULL,
    author_type ENUM('citizen', 'staff') NOT NULL,
    author_id BIGINT NOT NULL,
    author_label VARCHAR(150) NOT NULL,
    body TEXT NOT NULL,
    is_internal BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    INDEX idx_comments_issue (issue_id, created_at)
);

CREATE TABLE IF NOT EXISTS issue_reopenings (
    reopen_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    issue_id BIGINT NOT NULL,
    work_order_id BIGINT NULL,
    citizen_id BIGINT NOT NULL,
    reason TEXT NOT NULL,
    evidence_url VARCHAR(500) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE SET NULL,
    FOREIGN KEY (citizen_id) REFERENCES citizens(citizen_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS citizen_drafts (
    draft_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    citizen_id BIGINT NOT NULL,
    title VARCHAR(255) NULL,
    description TEXT NULL,
    category_id VARCHAR(50) NULL,
    severity VARCHAR(20) NULL,
    latitude DECIMAL(10, 7) NULL,
    longitude DECIMAL(11, 7) NULL,
    location_text VARCHAR(255) NULL,
    ward_id INT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    FOREIGN KEY (citizen_id) REFERENCES citizens(citizen_id) ON DELETE CASCADE
);

-- 7. Preventive Maintenance Schedules
CREATE TABLE IF NOT EXISTS maintenance_schedules (
    schedule_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    asset_id BIGINT NULL,
    dept_id INT NULL,
    ward_id INT NULL,
    title VARCHAR(200) NOT NULL,
    task_description TEXT NOT NULL,
    interval_days INT NOT NULL DEFAULT 30,
    next_due_at DATETIME NOT NULL,
    last_generated_at DATETIME NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by BIGINT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (asset_id) REFERENCES infrastructure_assets(asset_id) ON DELETE CASCADE,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL
);

-- 8. SLA Policies & Escalations
CREATE TABLE IF NOT EXISTS sla_policies (
    policy_id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    dept_id INT NULL,
    category_id VARCHAR(50) NULL,
    severity VARCHAR(20) NULL,
    ward_id INT NULL,
    target_hours INT NOT NULL DEFAULT 48,
    warning_pct INT NOT NULL DEFAULT 75,
    escalation_role VARCHAR(50) NOT NULL DEFAULT 'supervisor',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id) ON DELETE SET NULL,
    FOREIGN KEY (category_id) REFERENCES issue_categories(category_id) ON DELETE SET NULL,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    work_order_id BIGINT NULL,
    issue_id BIGINT NOT NULL,
    level INT NOT NULL DEFAULT 1,
    escalated_to_role VARCHAR(50) NOT NULL,
    escalated_to_staff_id BIGINT NULL,
    reason VARCHAR(255) NOT NULL,
    status ENUM('open', 'acknowledged', 'resolved') NOT NULL DEFAULT 'open',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME NULL,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (escalated_to_staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL
);

-- 9. Explainable AI Trust Center
CREATE TABLE IF NOT EXISTS ai_decisions (
    decision_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    recommendation_uuid CHAR(36) UNIQUE NOT NULL,
    issue_id BIGINT NULL,
    work_order_id BIGINT NULL,
    task_type VARCHAR(50) NOT NULL, -- intake_triage | pre_submit | repair_check | assignment | copilot
    model_used VARCHAR(100) NULL,
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    input_summary_json LONGTEXT NULL,
    output_json LONGTEXT NULL,
    confidence_indicator DECIMAL(5, 4) NULL,
    validation_passed BOOLEAN NOT NULL DEFAULT FALSE,
    validation_errors TEXT NULL,
    accepted_decision_json LONGTEXT NULL,
    human_override BOOLEAN NOT NULL DEFAULT FALSE,
    override_by_staff_id BIGINT NULL,
    override_reason TEXT NULL,
    latency_ms INT NULL,
    status ENUM('done', 'failed', 'skipped') NOT NULL DEFAULT 'done',
    error_message TEXT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (work_order_id) REFERENCES work_orders(work_order_id) ON DELETE CASCADE,
    FOREIGN KEY (override_by_staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL,
    INDEX idx_ai_created (created_at),
    INDEX idx_ai_issue (issue_id)
);

-- 10. Append-Oriented Audit Log
CREATE TABLE IF NOT EXISTS audit_events (
    audit_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    request_id VARCHAR(64) NULL,
    actor_type ENUM('citizen', 'staff', 'system', 'demo') NOT NULL,
    actor_id BIGINT NULL,
    actor_name VARCHAR(150) NULL,
    action VARCHAR(80) NOT NULL,
    entity_type VARCHAR(50) NOT NULL,
    entity_id VARCHAR(64) NOT NULL,
    prev_value_json LONGTEXT NULL,
    new_value_json LONGTEXT NULL,
    reason TEXT NULL,
    ip_address VARCHAR(45) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_audit_entity (entity_type, entity_id),
    INDEX idx_audit_created (created_at)
);

-- 11. Notifications, Broadcasts, Saved Filters, Rate Limiting
CREATE TABLE IF NOT EXISTS notifications (
    notification_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    recipient_type ENUM('citizen', 'staff') NOT NULL,
    recipient_id BIGINT NOT NULL,
    issue_id BIGINT NULL,
    work_order_id BIGINT NULL,
    event_type VARCHAR(50) NOT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    channel ENUM('in_app', 'sms', 'email') NOT NULL DEFAULT 'in_app',
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    dedup_key VARCHAR(120) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_notif_dedup (dedup_key),
    INDEX idx_notif_recip (recipient_type, recipient_id, is_read, created_at)
);

CREATE TABLE IF NOT EXISTS broadcasts (
    broadcast_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    scope_type ENUM('city', 'ward') NOT NULL DEFAULT 'city',
    ward_id INT NULL,
    alert_type ENUM('Advisory', 'Alert', 'Update') NOT NULL DEFAULT 'Advisory',
    title VARCHAR(200) NOT NULL,
    message TEXT NOT NULL,
    created_by_staff_id BIGINT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (ward_id) REFERENCES wards(ward_id) ON DELETE SET NULL,
    FOREIGN KEY (created_by_staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS saved_filters (
    filter_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    staff_id BIGINT NOT NULL,
    name VARCHAR(120) NOT NULL,
    filter_json TEXT NOT NULL,
    is_shared BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (staff_id) REFERENCES staff(staff_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS auth_rate_limits (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    bucket_key VARCHAR(120) NOT NULL,
    ip_address VARCHAR(45) NULL,
    attempted_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_rl_bucket (bucket_key, attempted_at)
);

-- Backfill issues.dept_id for existing issues
UPDATE issues i
LEFT JOIN staff s ON s.staff_id = i.assigned_staff_id
SET i.dept_id = COALESCE(
    i.dept_id,
    s.dept_id,
    (SELECT d.dept_id FROM departments d
     WHERE d.dept_name = CASE i.category_id
         WHEN 'road' THEN 'Roads'
         WHEN 'drain' THEN 'Roads'
         WHEN 'waste' THEN 'Sanitation'
         WHEN 'dump' THEN 'Sanitation'
         WHEN 'water' THEN 'Water'
         WHEN 'light' THEN 'Electrical'
         WHEN 'green' THEN 'Parks'
         WHEN 'air' THEN 'Health & Enforcement'
         ELSE 'Roads'
     END LIMIT 1)
)
WHERE i.dept_id IS NULL;

-- Backfill existing TerraSync issues into work_orders & issue_evidence if none exist yet
INSERT INTO work_orders (
    work_order_code, primary_issue_id, dept_id, ward_id, assigned_staff_id,
    title, description, priority, status, latitude, longitude, location_text,
    sla_due_at, created_at
)
SELECT
    CONCAT('WO-', SUBSTRING(i.issue_code, 4)),
    i.issue_id,
    COALESCE(
        i.dept_id,
        (SELECT s.dept_id FROM staff s WHERE s.staff_id = i.assigned_staff_id),
        (SELECT d.dept_id FROM departments d
         JOIN issue_categories ic ON ic.default_dept_name = d.dept_name
         WHERE ic.category_id = i.category_id LIMIT 1)
    ),
    i.ward_id,
    i.assigned_staff_id,
    i.title,
    i.description,
    CASE i.severity WHEN 'high' THEN 'high' WHEN 'low' THEN 'low' ELSE 'med' END,
    CASE i.status
        WHEN 'Acknowledged' THEN 'Accepted'
        WHEN 'InProgress' THEN 'In Progress'
        WHEN 'Resolved' THEN 'Awaiting Verification'
        WHEN 'Verified' THEN 'Resolved'
        ELSE 'Reported'
    END,
    i.latitude,
    i.longitude,
    i.location_text,
    DATE_ADD(i.created_at, INTERVAL COALESCE((SELECT w.sla_hours FROM wards w WHERE w.ward_id = i.ward_id), 48) HOUR),
    i.created_at
FROM issues i
WHERE NOT EXISTS (
    SELECT 1 FROM work_order_issues woi WHERE woi.issue_id = i.issue_id
);

INSERT IGNORE INTO work_order_issues (work_order_id, issue_id, link_type)
SELECT wo.work_order_id, wo.primary_issue_id, 'primary'
FROM work_orders wo
WHERE wo.primary_issue_id IS NOT NULL;

INSERT INTO issue_evidence (issue_id, work_order_id, evidence_stage, media_url, uploaded_by_type, uploaded_by_id, created_at)
SELECT i.issue_id, wo.work_order_id, 'intake', i.photo_url, 'citizen', i.citizen_id, i.created_at
FROM issues i
LEFT JOIN work_order_issues woi ON woi.issue_id = i.issue_id AND woi.link_type = 'primary'
LEFT JOIN work_orders wo ON wo.work_order_id = woi.work_order_id
WHERE i.photo_url IS NOT NULL AND i.photo_url <> ''
  AND NOT EXISTS (
      SELECT 1 FROM issue_evidence ie WHERE ie.issue_id = i.issue_id AND ie.media_url = i.photo_url
  );

-- Refresh views so department stats include unassigned issues via issues.dept_id
CREATE OR REPLACE VIEW v_issue_resolved_at AS
SELECT issue_id, MAX(changed_at) AS resolved_at
FROM issue_status_history
WHERE status IN ('Resolved', 'Verified')
GROUP BY issue_id;

CREATE OR REPLACE VIEW v_ward_stats AS
SELECT
    w.ward_id,
    w.ward_name,
    w.sla_hours,
    COUNT(i.issue_id) AS total_issues,
    SUM(CASE WHEN i.status = 'Reported' THEN 1 ELSE 0 END) AS reported,
    SUM(CASE WHEN i.status IN ('Acknowledged', 'Under Review', 'Accepted') THEN 1 ELSE 0 END) AS acknowledged,
    SUM(CASE WHEN i.status IN ('InProgress', 'In Progress', 'Assigned') THEN 1 ELSE 0 END) AS in_progress,
    SUM(CASE WHEN i.status IN ('Resolved', 'Verified', 'Awaiting Verification') THEN 1 ELSE 0 END) AS resolved,
    SUM(CASE WHEN i.status = 'Verified' THEN 1 ELSE 0 END) AS verified,
    ROUND(
        100 * SUM(CASE WHEN i.status IN ('Resolved', 'Verified') AND r.resolved_at IS NOT NULL
                             AND TIMESTAMPDIFF(HOUR, i.created_at, r.resolved_at) <= w.sla_hours
                        THEN 1 ELSE 0 END)
        / NULLIF(SUM(CASE WHEN i.status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END), 0),
    1) AS sla_performance_pct
FROM wards w
LEFT JOIN issues i ON i.ward_id = w.ward_id
LEFT JOIN v_issue_resolved_at r ON r.issue_id = i.issue_id
GROUP BY w.ward_id, w.ward_name, w.sla_hours;

CREATE OR REPLACE VIEW v_department_stats AS
SELECT
    d.dept_id,
    d.dept_name,
    COUNT(i.issue_id) AS total_issues,
    SUM(CASE WHEN i.status = 'Reported' THEN 1 ELSE 0 END) AS reported,
    SUM(CASE WHEN i.status IN ('Acknowledged', 'Under Review', 'Accepted') THEN 1 ELSE 0 END) AS acknowledged,
    SUM(CASE WHEN i.status IN ('InProgress', 'In Progress', 'Assigned') THEN 1 ELSE 0 END) AS in_progress,
    SUM(CASE WHEN i.status IN ('Resolved', 'Verified') THEN 1 ELSE 0 END) AS resolved,
    SUM(CASE WHEN i.status = 'Verified' THEN 1 ELSE 0 END) AS verified
FROM departments d
LEFT JOIN issues i ON i.dept_id = d.dept_id
GROUP BY d.dept_id, d.dept_name;

DROP PROCEDURE IF EXISTS civicsync_add_col;
DROP PROCEDURE IF EXISTS civicsync_add_fk;
DROP PROCEDURE IF EXISTS civicsync_add_idx;

INSERT IGNORE INTO schema_migrations (version, description)
VALUES ('005_civicsync_core', 'CivicSync work orders, assets, SLA, AI trust center, audit, notifications, and geospatial schema');
