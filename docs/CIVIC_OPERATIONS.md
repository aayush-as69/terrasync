# Civic operations release

## Baseline audit

Base checkout `main` at `0bd1a39735c02ed7f931286accb8ddc7531c7453`. All 24 offline Gemini tests passed. A disposable MySQL 8.0.46 smoke test passed citizen email login, staff password and OTP, a multipart photo report, assignment, resolution, and citizen verification.

| Baseline evidence | User impact | Release change | Verification |
|---|---|---|---|
| `app.py:create_issue` used the profile home ward throughout report intake | A report away from home was sent to the wrong ward | Independent incident ward, ward provenance, optional boundary lookup, and a review queue for unresolved locations | MySQL lifecycle and boundary fixtures |
| `app.py:staff_update_issue` accepted most status jumps and used separate autocommit writes | The queue and case history could disagree | Issue row lock, revision check, server transition rules, and atomic history events | MySQL stale-action, invalid-transition, transaction rollback, and retry checks |
| `app.py:staff_get_issues`, `issue_history`, and dashboard metrics did not share department scope | Users could encounter reports outside their work | City admin, department owner, and assigned worker scopes | MySQL lifecycle with distinct departments and separate sessions |
| `app.py:save_issue_photo` used extensions and public paths | Non-images could be accepted and photo URLs bypassed role checks | Decoded, normalized private images and authorized retrieval | Bad-file rejection, authorized and unauthorized retrieval |
| Console settings changed JavaScript state while KPI SQL used ward hours | The queue and the SLA metric could report different outcomes | Persisted policies, per-issue UTC deadline snapshots, and shared SLA classification | Policy persistence, exact-deadline tests and dashboard assertions |
| Gemini’s decisions and citizen inputs were combined in the stored ticket | Staff could not see which values were recommended, accepted, or sent to review | Submission, recommendation and decision snapshots plus safe fallback | English/Hindi fixtures and browser runs with simulated success and provider failure |

## Authority and workflow

| Role | Visibility | Actions |
|---|---|---|
| Citizen | Own full report and evidence. Community and followed reports expose status and category-level data. | Submit, follow, verify a resolved report, or reopen a resolved report with a reason. |
| Field officer | Assigned reports only. | Acknowledge, start or resume, record notes, block with a reason, attach repair evidence, and resolve. |
| Department supervisor | Reports owned by their department, including unassigned cases. | Assign or unassign an eligible field officer, record notes, update work states, and attach evidence. |
| City administrator | All reports. | Department supervisor actions, routing correction with a reason, and ward SLA configuration. |

The normal flow is Reported → Acknowledged → In progress → Resolved → Verified. Blocked work returns to In progress. Reopened cases need evidence added after reopening before they can resolve again. Staff use optimistic revisions and locking to serialize concurrent updates. Browser submissions keep the same submission key for a network retry. Staff mutation responses return a newer revision, and replays with stale revisions return a conflict. Citizen verification and reopening return success without adding history when the report is already in the requested state.

Ownership is a persisted department even while a report is unassigned. Staff can only assign an active field officer in that department whose ward matches the incident or whose assignment covers all wards. An administrator can correct routing when the ward or department is unknown.

## Location and policy

- The incident ward lives in `issues.ward_id`. New reports record confirmed, unresolved, or simulated provenance. The upgrade preserves historical ward IDs and marks them `legacy_home`. They can be corrected by an administrator.
- With no official data configured, the citizen selects a listed ward or routes the location to review. To use official boundaries, set `WARD_BOUNDARIES_FILE` to an operator-supplied WGS84 GeoJSON FeatureCollection. Each Polygon or MultiPolygon needs integer `properties.ward_id` matching the database. A single match supplies the ward. A shared edge or overlapping polygons requires a matching manual selection. An unmatched pin remains unresolved. The console draws report pins and currently omits municipal boundaries.
- A report inherits the ward’s current target at submission. A report that started without a deadline gets one from the time an administrator confirms its ward. Policy edits affect future deadlines. The SLA clock continues through blockers and reopening. A resolved report meets SLA when the most recent resolution is at or before the deadline. Unresolved reports become overdue after the deadline. A four-hour warning window applies to active reports.
- The SLA KPI is the fraction of scoped closed reports with a known resolution and deadline that met the target. Queue totals are scoped by role, and queue filters affect the visible list and map. Supervisor CSV exports use the visible, role-scoped rows and omit names, descriptions, coordinates, and evidence.

## Upgrade and restore

1. Pause writes. Snapshot the database and both the legacy and private evidence stores. Test the restore on an isolated database and evidence directory before changing production.
2. Apply only missing numbered migrations. A database using the pre-release full schema already contains changes through 004, so apply `mysql -u YOUR_MIGRATION_USER -p YOUR_DB < migrations/005_civic_operations.sql` and then `mysql -u YOUR_MIGRATION_USER -p YOUR_DB < migrations/006_operations_management.sql`. A database already at 005 needs only 006. For a fresh install use `schema.sql`, which already includes the new schema.
3. Start the updated app. Check `/healthz`, `/readyz`, and run the walkthrough below against fixtures. Keep the old app and database snapshot together for rollback.
4. To restore, import the database dump into an empty isolated database, restore media under its original keys, and use separate credentials and storage paths. Confirm that an authorized citizen and scoped staff user can open a historical attachment and its history. Reopen the service after validating the restored database and media together.

Typical database backup is `mysqldump --single-transaction --no-tablespaces -u YOUR_BACKUP_USER -p YOUR_DB > terrasync.sql`. Use a storage snapshot or object versioning for evidence. Backups require private access and a retention policy appropriate to the deployment.

New uploads use a local directory outside `public/` or a private S3-compatible bucket. Give the app only the required permissions on its evidence prefix. Local legacy files remain readable through the authorization endpoint if the old uploads directory is retained. Existing public object URLs stay in database records for migration. Operators must copy any such objects into private evidence storage and replace their stored references with the new keys before those photos can be shown by the app. Remove public access at the origin after confirming the private copies.

## Try Demo

Deploy the demo separately from the production app. Use a different host, signing key, MySQL user and database, and evidence volume. The app checks that the demo database name starts with `terrasync_demo` and uses separate session cookie names. It rejects object storage configuration in demo mode and sends no external SMS. Shared synthetic data is visible to demo staff. The browser asks visitors to use synthetic reports and photos.

~~~bash
mysql -u root -p -e 'CREATE DATABASE terrasync_demo'
sed '1,2d' schema.sql | mysql -u root -p terrasync_demo
export DB_NAME=terrasync_demo TERRASYNC_DEMO=true
python -m flask --app app seed-demo
python -m flask --app app run
~~~

Grant the demo application user access to that database only. Run the same isolated setup with a non-root runtime account under Gunicorn for a hosted demo. Set `TERRASYNC_DEMO_URL` on the main deployment to show Try Demo in the landing page. Point it at the separate demo host’s `/demo` URL.

Open `/demo`, choose Citizen, report a streetlight under **Alpha 1, Greater Noida**, and confirm. Switch to Supervisor and assign Dev Mehta. Switch to Field worker, acknowledge, start work, attach a synthetic repair photo, and resolve. Return as Citizen, open My Reports, and verify. Repeat with **Provider outage** selected in the citizen banner. The report still reaches the Electrical review queue. The simulated recommendation is labeled.

`flask --app app seed-demo --reset` clears demo reports and sessions and reseeds fixture reports. Only run it on the isolated demo instance. Old evidence blobs can be cleared independently while that instance is offline using its dedicated evidence directory.

## Test commands

- Offline: `python -m unittest discover -s tests -v`.
- MySQL, using a disposable database initialized from the fresh schema or upgraded from the baseline: `TERRASYNC_TEST_MYSQL=1 python -m unittest discover -s tests -v` with the local development environment and console SMS configured.
- Browser: install Playwright and Chromium, seed a disposable demo, then run `PYTHONPATH=. python scripts/demo_smoke.py --screenshots /tmp/terrasync-previews`. Use `--chromium /path/to/chromium` for a compatible system browser.
- CI runs fresh-schema, migration, and browser scenarios. Live providers, cloud deployment and externally hosted map tiles require separate environment checks.

## Remaining roadmap

Later work includes per-department escalation schedules, provider delivery callbacks, fixed-layout PDFs, and offline field synchronization. The release records provider acceptance, failure, and simulated console outcomes. It has no provider delivery callback. The Gemini fixture suite checks policy and fallback; it is not a live model accuracy benchmark. Real municipal data requires sourced ward boundaries and a separate privacy review.

## Local verification record

| Check | Result |
|---|---|
| Baseline and original lifecycle | 24 offline tests passed. Email login, staff password and OTP, report photo, assignment, resolution, and verification passed against disposable MySQL 8.0.46. |
| Upgraded MySQL schema | 28 tests passed. The original verified report retained its ward and history, and its legacy local photo was served through the authorized route. |
| Fresh MySQL schema | 28 tests passed. |
| Scripted Chromium | Simulated recommendation and provider outage both passed from intake through citizen verification. The script exercises keyboard selection, a network-loss retry, filtered CSV, role switching, photos, and map behavior with and without coordinates. |
| Live providers | Gemini, SMS, S3-compatible storage, and external map-tile delivery were outside local verification. |
