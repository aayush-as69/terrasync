"""Integration coverage. Opt in only with a disposable MySQL database."""

import io
import os
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch


@unittest.skipUnless(os.getenv("TERRASYNC_TEST_MYSQL") == "1", "requires disposable MySQL")
class CivicOperationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import bcrypt
        import app

        cls.app = app
        cls.password = "fixture-only-password"
        cls.key = uuid.uuid4().hex[:7]
        cls.email = f"{cls.key}@example.test"
        cls.citizen = app.app.test_client()
        cls.other = app.app.test_client()
        cls.supervisor = app.app.test_client()
        cls.worker = app.app.test_client()
        cls.foreign = app.app.test_client()
        cls.manager = app.app.test_client()
        with app.app.app_context(), app.get_db().cursor() as cur:
            cur.execute("INSERT INTO wards (ward_name,sla_hours) VALUES (%s,48)", (f"Home {cls.key}",))
            cls.home_id = cur.lastrowid
            cur.execute("INSERT INTO wards (ward_name,sla_hours) VALUES (%s,72)", (f"Incident {cls.key}",))
            cls.ward_id = cur.lastrowid
            cur.execute("INSERT IGNORE INTO issue_categories VALUES ('light','Streetlights'),('road','Roads')")
            for department in ("Electrical", "Roads"):
                cur.execute("SELECT MIN(dept_id) AS id FROM departments WHERE dept_name=%s", (department,))
                identifier = cur.fetchone()["id"]
                if identifier is None:
                    cur.execute("INSERT INTO departments (dept_name) VALUES (%s)", (department,))
                    identifier = cur.lastrowid
                if department == "Electrical":
                    cls.department_id = identifier
                else:
                    cls.foreign_department = identifier
            hashed = bcrypt.hashpw(cls.password.encode(), bcrypt.gensalt(4)).decode()
            for name, role, department, phone in [
                ("Dispatch", "dept_head", cls.department_id, "+919000000001"),
                ("Repair", "field_officer", cls.department_id, "+919000000002"),
                ("Other", "dept_head", cls.foreign_department, "+919000000003"),
                ("Manager", "super_admin", None, "+919000000004"),
            ]:
                cur.execute(
                    """INSERT INTO staff (full_name,employee_code,password_hash,role,dept_id,ward_id,phone)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (name, cls.key + name, hashed, role, department, cls.ward_id, phone),
                )
                if name == "Repair":
                    cls.worker_id = cur.lastrowid

    def setUp(self):
        self.notifications = patch.object(self.app, "SMS_NOTIFICATIONS_ENABLED", False)
        self.notifications.start()
        self.addCleanup(self.notifications.stop)

    def request(self, client, method, url, expected=200, **kwargs):
        response = client.open(url, method=method, **kwargs)
        self.assertEqual(response.status_code, expected, response.get_data(as_text=True)[:1000] if response.status_code >= 400 else "")
        return response

    def staff_login(self, client, staff):
        login = self.request(client, "POST", "/api/staff/login",
                             json={"employee_code": self.key + staff, "password": self.password}).get_json()
        self.request(client, "POST", "/api/staff/verify-otp",
                     json={"staff_id": login["staff_id"], "otp": login["dev_otp"]})

    def photo(self):
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (30, 30), "#4c6a70").save(image, "PNG")
        image.seek(0)
        return image, "fixture.png"

    def test_lifecycle_provider_outage_scope_and_sla(self):
        for client, email in ((self.citizen, self.email), (self.other, f"other-{self.email}")):
            self.request(client, "POST", "/api/citizen/register", 201,
                         json={"name": "Synthetic citizen", "email": email, "password": self.password})
            self.request(client, "POST", "/api/citizen/login-email", json={"email": email, "password": self.password})
        self.request(self.citizen, "PATCH", "/api/citizen/me", json={"home_ward_id": self.home_id})
        for client, role in [(self.supervisor,"Dispatch"),(self.worker,"Repair"),(self.foreign,"Other"),(self.manager,"Manager")]:
            self.staff_login(client, role)

        from gemini_service import AnalysisResult
        with patch.object(self.app, "GEMINI_ENABLED", True), patch.object(
            self.app.gemini_service, "analyze_report", return_value=AnalysisResult(status="failed")
        ):
            report = self.request(self.citizen, "POST", "/api/issues", 201, data={
                "title": "Streetlight out", "description": "The crossing is dark.",
                "ward_id": self.ward_id, "category_id": "light", "submission_key": self.key + "-report",
                "latitude": 28.61, "longitude": 77.41, "photo": self.photo(),
            }).get_json()
        issue_id = report["issue_id"]
        self.assertEqual(report["ai"]["status"], "failed")
        self.assertTrue(report["ai"]["needs_review"])
        self.assertEqual(report["ai"]["department"], "Electrical")
        replay = self.request(self.citizen,"POST","/api/issues",json={"submission_key": self.key + "-report"}).get_json()
        self.assertEqual(replay["issue_id"], issue_id)
        issue_path = f"/api/issues/{issue_id}"
        staff_path = f"/api/staff/issues/{issue_id}"
        original = next(row for row in self.supervisor.get("/api/staff/issues").get_json() if row["id"] == issue_id)
        self.assertEqual(original["ward"], f"Incident {self.key}")
        self.assertEqual(original["ward_source"], "confirmed")
        self.assertEqual(original["department_id"], self.department_id)
        self.assertIsNone(original["assigned_staff_id"])
        self.assertEqual(
            datetime.fromisoformat(original["sla_due_at"]) - datetime.fromisoformat(original["created_at"]),
            timedelta(hours=72),
        )
        preview = self.request(self.other, "POST", "/api/issues/duplicate-check",
                               json={"ward_id": self.ward_id, "category_id": "light", "latitude": 28.61, "longitude": 77.41})
        self.assertEqual(preview.get_json(), [{"issue_code": report["issue_code"]}])
        self.request(self.other, "PUT", f'/api/issues/follow/{report["issue_code"]}')
        self.assertEqual(self.other.get("/api/issues/following").get_json()[0]["status"], "Reported")
        self.assertNotIn("photo_url", self.other.get("/api/issues/feed").get_json()[0])
        for suffix in ("photo", "history", "evidence"):
            self.request(self.other, "GET", f"{issue_path}/{suffix}", 404)
            self.request(self.foreign, "GET", f"{issue_path}/{suffix}", 404)
        self.request(self.citizen, "GET", f"{issue_path}/photo").close()
        self.request(self.foreign, "PATCH", staff_path, 404, json={"revision": 1, "assigned_staff_id": self.worker_id})
        self.request(self.supervisor, "PATCH", staff_path, 409, json={"revision": 1, "status": "Resolved"})
        self.request(self.supervisor, "PATCH", f"/api/staff/wards/{self.ward_id}/sla", 403, json={"hours": 12})
        self.request(self.manager, "PATCH", f"/api/staff/wards/{self.ward_id}/sla", json={"hours": 12})
        settings = self.manager.get("/api/staff/config").get_json()["wards"]
        self.assertEqual(next(ward["sla_hours"] for ward in settings if ward["ward_id"] == self.ward_id), 12)

        def update(client, revision, **changes):
            return self.request(client, "PATCH", staff_path, json={"revision": revision, **changes}).get_json()["revision"]

        with self.assertLogs(self.app.app.logger, level="ERROR"), patch.object(
            self.app, "record_event", side_effect=RuntimeError("test rollback")
        ):
            self.request(self.supervisor, "PATCH", staff_path, 500,
                         json={"revision":1, "assigned_staff_id":self.worker_id})
        self.assertFalse(any(row["id"] == issue_id for row in self.worker.get("/api/staff/issues").get_json()))
        revision = update(self.supervisor, 1, assigned_staff_id=self.worker_id)
        self.request(self.worker, "PATCH", staff_path, 409, json={"revision": 1, "status": "Acknowledged"})
        revision = update(self.worker, revision, status="Acknowledged")
        revision = update(self.worker, revision, status="InProgress", reason="Inspected lamp.")
        self.request(self.worker, "PATCH", staff_path, 400, json={"revision": revision, "status": "Resolved"})
        invalid = self.request(self.worker, "POST", f"{staff_path}/evidence", 400,
                               data={"revision": str(revision), "photo": (io.BytesIO(b"not a photo"), "image.png")})
        self.assertIn("valid JPEG", invalid.get_json()["error"])
        uploaded = self.request(self.worker, "POST", f"{staff_path}/evidence", 201,
                                data={"revision": str(revision), "photo": self.photo()}).get_json()
        self.request(self.citizen, "GET", uploaded["url"]).close()
        self.request(self.other, "GET", uploaded["url"], 404)
        revision = update(self.worker, uploaded["revision"], status="Resolved")
        self.request(self.worker, "PATCH", staff_path, 409, json={"revision": revision, "status": "Verified"})
        self.request(self.other, "POST", f"{issue_path}/verify", 404, json={"revision": revision})
        revision = self.request(self.citizen, "POST", f"{issue_path}/reopen",
                                json={"revision": revision, "reason": "The light is still dark."}).get_json()["revision"]
        revision = update(self.worker, revision, status="InProgress")
        self.request(self.worker,"PATCH",staff_path,400,json={"revision":revision,"status":"Resolved"})
        uploaded = self.request(self.worker,"POST",f"{staff_path}/evidence",201,
                                data={"revision":str(revision),"photo":self.photo()}).get_json()
        revision = update(self.worker, uploaded["revision"], status="Resolved")
        self.request(self.citizen,"POST",f"{issue_path}/verify",json={"revision": revision})
        self.request(self.citizen,"POST",f"{issue_path}/verify",json={"revision": revision})
        history = self.citizen.get(f"{issue_path}/history").get_json()
        self.assertEqual([row["action"] for row in history].count("verified"), 1)
        self.assertEqual(history[-1]["status"], "Verified")
        final = next(row for row in self.supervisor.get("/api/staff/issues").get_json() if row["id"] == issue_id)
        self.assertEqual(final["sla_due_at"], original["sla_due_at"])
        self.assertEqual(final["sla_state"], "met")
        with self.app.app.app_context(), self.app.get_db().cursor() as cur:
            cur.execute("""UPDATE issues i JOIN v_issue_resolved_at r ON r.issue_id=i.issue_id
                           SET i.sla_due_at=r.resolved_at WHERE i.issue_id=%s""", (issue_id,))
        exact = next(row for row in self.supervisor.get("/api/staff/issues").get_json() if row["id"] == issue_id)
        self.assertEqual(exact["sla_state"], "met")
        with self.app.app.app_context(), self.app.get_db().cursor() as cur:
            cur.execute("UPDATE issues SET sla_due_at=DATE_SUB(sla_due_at, INTERVAL 1 SECOND) WHERE issue_id=%s", (issue_id,))
        updated = next(row for row in self.supervisor.get("/api/staff/issues").get_json() if row["id"] == issue_id)
        self.assertEqual(updated["sla_state"], "breached")
        self.request(self.citizen, "GET", "/readyz")
        unresolved = self.request(self.citizen, "POST", "/api/issues", 201,
                                  json={"title":"Unknown location","category_id":"light"}).get_json()
        self.assertEqual(unresolved["ai"]["reason"], "Incident ward needs confirmation")
        rows = self.manager.get("/api/staff/issues").get_json()
        unconfirmed = next(row for row in rows if row["id"] == unresolved["issue_id"])
        self.assertIsNone(unconfirmed["ward"])
        self.assertIsNone(unconfirmed["sla_due_at"])
        self.assertIsNone(unconfirmed["assigned_staff_id"])
        self.request(self.citizen, "GET", "/demo", 404)
        self.request(self.citizen, "POST", "/api/demo/session", 404, json={"role":"worker"})
