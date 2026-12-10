-- Apply once to a database with migrations 001–004, before starting the new app.
SET time_zone = '+00:00';

ALTER TABLE issues
    ADD COLUMN ward_source VARCHAR(20) NOT NULL DEFAULT 'legacy_home',
    ADD COLUMN department_id INT NULL,
    ADD COLUMN sla_due_at DATETIME NULL,
    ADD COLUMN revision INT NOT NULL DEFAULT 1,
    ADD COLUMN submission_key VARCHAR(64) NULL,
    ADD COLUMN triage JSON NULL,
    ADD UNIQUE KEY uq_issue_submission (citizen_id, submission_key),
    ADD INDEX idx_issue_department (department_id, status),
    ADD CONSTRAINT fk_issue_department FOREIGN KEY (department_id) REFERENCES departments(dept_id) ON DELETE SET NULL;

UPDATE issues i
LEFT JOIN staff s ON s.staff_id = i.assigned_staff_id
LEFT JOIN wards w ON w.ward_id = i.ward_id
SET i.department_id = COALESCE(s.dept_id, (
        SELECT MIN(d.dept_id) FROM departments d
        WHERE d.dept_name = COALESCE(NULLIF(i.ai_department, ''), CASE
            WHEN i.category_id IN ('road', 'drain') THEN 'Roads'
            WHEN i.category_id IN ('waste', 'dump') THEN 'Sanitation'
            WHEN i.category_id = 'light' THEN 'Electrical'
            WHEN i.category_id = 'water' THEN 'Water'
            WHEN i.category_id = 'green' THEN 'Parks'
            WHEN i.category_id = 'air' THEN 'Health & Enforcement'
        END)
    )),
    i.sla_due_at = DATE_ADD(i.created_at, INTERVAL w.sla_hours HOUR);

ALTER TABLE issue_status_history
    ADD COLUMN action VARCHAR(24) NOT NULL DEFAULT 'status',
    ADD COLUMN actor_type VARCHAR(12) NULL,
    ADD COLUMN actor_id BIGINT NULL,
    ADD COLUMN reason VARCHAR(500) NULL,
    ADD INDEX idx_issue_timeline (issue_id, changed_at, id);

CREATE TABLE issue_evidence (
    evidence_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    issue_id BIGINT NOT NULL,
    staff_id BIGINT NULL,
    kind VARCHAR(12) NOT NULL,
    storage_key VARCHAR(500) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (staff_id) REFERENCES staff(staff_id) ON DELETE SET NULL
);

CREATE TABLE issue_followers (
    issue_id BIGINT NOT NULL,
    citizen_id BIGINT NOT NULL,
    PRIMARY KEY (issue_id, citizen_id),
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (citizen_id) REFERENCES citizens(citizen_id) ON DELETE CASCADE
);

CREATE OR REPLACE VIEW v_issue_resolved_at AS
SELECT issue_id, COALESCE(
    MAX(CASE WHEN status='Resolved' THEN changed_at END),
    MAX(CASE WHEN status='Verified' THEN changed_at END)
) AS resolved_at
FROM issue_status_history
WHERE status IN ('Resolved', 'Verified')
GROUP BY issue_id;
