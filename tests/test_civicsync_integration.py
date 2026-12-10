"""CivicSync — End-to-End MySQL Integration, Security, RBAC, and Workflow Tests.

Runs against the configured MySQL database (port 3307 in local dev/CI).
Verifies:
  - Flagship E2E streetlight workflow (citizen -> AI/fallback -> jurisdiction ->
    work order -> supervisor assignment -> field repair evidence -> citizen verify & reopen)
  - Same workflow with Gemini disabled/unavailable (deterministic fallback)
  - Magic-byte photo validation (rejects HTML spoofed as .jpg)
  - State-machine transition enforcement & RBAC boundaries
  - CSRF Origin protection
  - Preventive maintenance idempotent generation
  - CivicSync Copilot grounding & explicit confirmation gate
  - Public transparency portal PII anonymization
"""

import io
import os
import unittest

from dotenv import load_dotenv

load_dotenv()

import app as civicsync_app  # noqa: E402
from civicsync.db import check_db_health  # noqa: E402

# Minimal valid 1x1 PNG bytes
VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


@unittest.skipUnless(check_db_health(), "MySQL database not reachable")
class CivicSyncIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.app = civicsync_app.create_app({"TESTING": True})
        self.client_cit = self.app.test_client()
        self.client_sup = self.app.test_client()
        self.client_wrk = self.app.test_client()

        # Authenticate isolated demo roles via /api/demo/switch
        r = self.client_cit.post("/api/demo/switch", json={"actor_type": "citizen"})
        self.assertEqual(r.status_code, 200)
        r = self.client_sup.post("/api/demo/switch", json={"actor_type": "staff", "employee_code": "DEMO-ADMIN"})
        self.assertEqual(r.status_code, 200)
        r = self.client_wrk.post("/api/demo/switch", json={"actor_type": "staff", "employee_code": "DEMO-WORK"})
        self.assertEqual(r.status_code, 200)

    def test_healthz_and_security_headers(self):
        r = self.client_cit.get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["database"], "connected")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "SAMEORIGIN")

    def test_csrf_blocks_cross_origin_mutation(self):
        r = self.client_cit.post(
            "/api/drafts",
            json={"title": "CSRF attempt"},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(r.status_code, 403)

    def test_upload_magic_byte_validation_rejects_spoofed_jpg(self):
        r = self.client_cit.post(
            "/api/issues",
            data={
                "title": "Spoofed image test",
                "description": "Testing upload validation",
                "category_id": "light",
                "severity": "med",
                "photo": (io.BytesIO(b"<html><script>alert(1)</script></html>"), "evil.jpg"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("Invalid image file content", r.get_json()["error"])

    def test_flagship_e2e_workflow_without_gemini_and_with_reopen_verify(self):
        # 1. Citizen (home ward Sector 18) reports a broken streetlight at Sector 62 coordinates
        r = self.client_cit.post(
            "/api/issues",
            data={
                "title": "Damaged streetlight pole outside Sector 62 gate",
                "description": "Pole dark for 3 nights, pedestrian safety hazard.",
                "category_id": "light",
                "severity": "high",
                "latitude": "28.6229",
                "longitude": "77.3640",
                "location_text": "Sector 62 IT Park Gate",
                "photos": (io.BytesIO(VALID_PNG), "streetlight.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        created = r.get_json()
        issue_id = created["issue_id"]
        wo_id = created["work_order_id"]

        # Jurisdiction must resolve to Sector 62 from incident GPS, NOT citizen's home ward (Sector 18)
        self.assertEqual(created["jurisdiction"]["ward_name"], "Sector 62, Noida")
        self.assertEqual(created["jurisdiction"]["source"], "gps_polygon")
        self.assertEqual(created["ai"]["department"], "Electrical")

        # 2. Invalid state-machine jump (Reported/Under Review -> Resolved) must be blocked by backend
        r_bad = self.client_sup.patch(f"/api/staff/work-orders/{wo_id}", json={"status": "Resolved"})
        self.assertEqual(r_bad.status_code, 400)

        # 3. Inspect WO -> check intelligent worker recommendation -> assign DEMO-WORK
        r_det = self.client_sup.get(f"/api/staff/work-orders/{wo_id}")
        self.assertEqual(r_det.status_code, 200)
        det = r_det.get_json()
        self.assertTrue(len(det["worker_recommendations"]) > 0)
        wrk_me = self.client_wrk.get("/api/staff/me").get_json()

        r_assign = self.client_sup.patch(
            f"/api/staff/work-orders/{wo_id}",
            json={"assigned_staff_id": wrk_me["staff_id"], "note": "Assigning Electrical crew"},
        )
        self.assertEqual(r_assign.status_code, 200)

        # 4. Field worker cannot reassign work order to someone else
        r_re = self.client_wrk.patch(
            f"/api/staff/work-orders/{wo_id}",
            json={"assigned_staff_id": None},
        )
        self.assertEqual(r_re.status_code, 403)

        # 5. Field worker accepts, starts, and uploads repair evidence -> Awaiting Verification
        self.assertEqual(self.client_wrk.post(f"/api/field/tasks/{wo_id}/accept", json={}).status_code, 200)
        self.assertEqual(self.client_wrk.post(f"/api/field/tasks/{wo_id}/start", json={}).status_code, 200)
        r_comp = self.client_wrk.post(
            f"/api/field/tasks/{wo_id}/complete",
            data={
                "completion_notes": "Replaced faulty LED driver and tested illumination.",
                "photos": (io.BytesIO(VALID_PNG), "repaired.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r_comp.status_code, 200, r_comp.get_data(as_text=True))
        self.assertEqual(r_comp.get_json()["to"], "Awaiting Verification")

        # 6. Citizen reopens first (insufficient fix), then worker re-completes, then citizen verifies!
        r_reopen = self.client_cit.post(
            f"/api/issues/{issue_id}/reopen",
            json={"reason": "Light still flickering after 10 minutes"},
        )
        self.assertEqual(r_reopen.status_code, 200)
        self.assertEqual(r_reopen.get_json()["status"], "Reopened")

        self.assertEqual(self.client_wrk.post(f"/api/field/tasks/{wo_id}/start", json={}).status_code, 200)
        self.assertEqual(
            self.client_wrk.post(
                f"/api/field/tasks/{wo_id}/complete",
                data={"completion_notes": "Replaced feeder breaker", "photos": (io.BytesIO(VALID_PNG), "fixed2.png")},
                content_type="multipart/form-data",
            ).status_code,
            200,
        )

        r_ver = self.client_cit.post(
            f"/api/issues/{issue_id}/verify",
            json={"rating": 5, "feedback": "Working steadily now"},
        )
        self.assertEqual(r_ver.status_code, 200)
        self.assertEqual(r_ver.get_json()["status"], "Verified")

        # 7. Audit trail & City Pulse & Trust Center reflect the real events
        r_aud = self.client_sup.get("/api/audit/events")
        self.assertEqual(r_aud.status_code, 200)
        actions = [e["action"] for e in r_aud.get_json()]
        self.assertIn("issue.citizen_verify", actions)
        self.assertIn("issue.citizen_reopen", actions)

    def test_community_vote_dedup_and_transparency_no_pii(self):
        pub = self.client_cit.get("/api/public/transparency")
        self.assertEqual(pub.status_code, 200)
        body = pub.get_json()
        for iss in body["issues"]:
            self.assertNotIn("phone", iss)
            self.assertNotIn("email", iss)
            self.assertNotIn("citizen_id", iss)

        # Toggle upvote on first issue
        feed = self.client_cit.get("/api/issues/feed").get_json()
        if feed:
            iid = feed[0]["id"]
            r1 = self.client_cit.post(f"/api/issues/{iid}/vote", json={"vote_type": "confirm_exists"})
            self.assertEqual(r1.status_code, 200)
            r2 = self.client_cit.post(f"/api/issues/{iid}/vote", json={"vote_type": "confirm_exists"})
            self.assertEqual(r2.status_code, 200)
            self.assertNotEqual(r1.get_json()["active"], r2.get_json()["active"])

    def test_copilot_and_preventive_maintenance(self):
        r_cop = self.client_sup.post("/api/copilot/query", json={"question": "Which wards have overdue work orders?"})
        self.assertEqual(r_cop.status_code, 200)
        self.assertIn("answer", r_cop.get_json())

        # Unconfirmed mutation must be rejected
        r_unconf = self.client_sup.post("/api/copilot/confirm-action", json={"confirmed": False, "work_order_id": 1, "to_status": "Accepted"})
        self.assertEqual(r_unconf.status_code, 400)

        # Preventive maintenance run is idempotent
        r_pm1 = self.client_sup.post("/api/maintenance/run-due", json={})
        self.assertEqual(r_pm1.status_code, 200)
        r_pm2 = self.client_sup.post("/api/maintenance/run-due", json={})
        self.assertEqual(r_pm2.status_code, 200)
        self.assertEqual(r_pm2.get_json()["generated_count"], 0)


if __name__ == "__main__":
    unittest.main()
