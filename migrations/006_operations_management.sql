SET time_zone = '+00:00';

ALTER TABLE issues
    ADD COLUMN sla_warning_hours SMALLINT UNSIGNED NOT NULL DEFAULT 4,
    ADD COLUMN sla_escalation_hours SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    ADD COLUMN escalation_level TINYINT UNSIGNED NOT NULL DEFAULT 0,
    ADD INDEX idx_issue_escalation (escalation_level, sla_due_at, issue_id),
    ADD INDEX idx_issue_created (created_at, issue_id);

CREATE TABLE sla_policies (
    policy_id INT AUTO_INCREMENT PRIMARY KEY,
    category_id VARCHAR(50) NULL,
    department_id INT NULL,
    severity VARCHAR(20) NULL,
    resolution_hours SMALLINT UNSIGNED NOT NULL,
    warning_hours SMALLINT UNSIGNED NOT NULL,
    escalation_hours SMALLINT UNSIGNED NOT NULL,
    created_by BIGINT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (category_id) REFERENCES issue_categories(category_id) ON DELETE CASCADE,
    FOREIGN KEY (department_id) REFERENCES departments(dept_id) ON DELETE CASCADE,
    FOREIGN KEY (created_by) REFERENCES staff(staff_id) ON DELETE SET NULL
);

ALTER TABLE sms_log
    ADD COLUMN next_attempt_at DATETIME NULL,
    ADD COLUMN attempts TINYINT UNSIGNED NOT NULL DEFAULT 0,
    ADD COLUMN provider_reference VARCHAR(100) NULL,
    ADD COLUMN attempted_at DATETIME NULL,
    ADD INDEX idx_sms_dispatch (status, next_attempt_at, log_id);

-- Historical queued records have unknown provider state. Avoid replaying them.
UPDATE sms_log SET status = 'unknown' WHERE status = 'queued';

CREATE TABLE auth_request_counts (
    bucket INT UNSIGNED NOT NULL,
    key_hash BINARY(32) NOT NULL,
    attempts SMALLINT UNSIGNED NOT NULL DEFAULT 1,
    PRIMARY KEY (bucket,key_hash)
);
