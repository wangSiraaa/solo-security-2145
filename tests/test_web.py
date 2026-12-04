from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from coupon_demo.service import CouponService
from coupon_demo.web import create_server


class WebApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CouponService(":memory:")
        self.server: ThreadingHTTPServer = create_server(
            self.service, host="127.0.0.1", port=0
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.service.close()

    def _get(self, path: str):
        with urllib.request.urlopen(self.base + path, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def _post(self, path: str, body: dict):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())

    def test_ui_and_state_are_served(self) -> None:
        status, content_type, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn("刮刮券", body.decode("utf-8"))

        status, _, raw = self._get("/api/state")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertIn("decision", payload["state"])

    def test_seed_and_redeem_api_do_not_echo_submitted_secret(self) -> None:
        status, seeded = self._post("/api/demo/seed", {"reset": True})
        self.assertEqual(status, 200)
        self.assertTrue(seeded["ok"])
        codes = {
            item["ticket_no"]: item["secret"]
            for item in seeded["result"]["incident"]["replacement_manifest_once"]
        }
        self._post(
            "/api/coupons/N-002/claim",
            {"counter_id": "COUNTER-2", "holder_name": "网页测试"},
        )
        status, redeemed = self._post(
            "/api/redeem",
            {
                "ticket_no": "N-002",
                "secret": codes["N-002"],
                "counter_id": "COUNTER-2",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(redeemed["ok"])
        self.assertNotIn(codes["N-002"], json.dumps(redeemed, ensure_ascii=False))

    def test_training_api_enforces_single_use_slip_and_redacts_sponsor_view(self) -> None:
        for store in ("STORE-甲", "STORE-乙"):
            self._post("/api/training/stores", {"store_id": store, "name": store})
        self._post(
            "/api/training/materials",
            {"material_id": "MAT-J", "title": "低龄", "age_category": "junior", "on_hand": 3},
        )
        self._post(
            "/api/training/courses",
            {"course_id": "C1", "age_category": "junior", "store_id": "STORE-甲"},
        )
        status, created = self._post(
            "/api/training/courses/C1/completion",
            {
                "settlement_ref": "S1",
                "counter_receipt_ref": "R1",
                "teacher_signature_ref": "T1",
                "stub_id": "STUB-1",
                "stub_secret": "stub-secret-1",
                "counter_id": "COUNTER-1",
            },
        )
        self.assertEqual(status, 200)
        completion_id = created["result"]["completion_id"]

        # Reusing the same slip under a new course number is a 409 conflict.
        self._post(
            "/api/training/courses",
            {"course_id": "C2", "age_category": "junior", "store_id": "STORE-甲"},
        )
        import urllib.error

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post(
                "/api/training/courses/C2/completion",
                {
                    "settlement_ref": "S2",
                    "counter_receipt_ref": "R2",
                    "teacher_signature_ref": "T2",
                    "stub_id": "STUB-1",
                    "stub_secret": "stub-secret-1",
                    "counter_id": "COUNTER-1",
                },
            )
        self.assertEqual(ctx.exception.code, 409)
        error_body = json.loads(ctx.exception.read())
        self.assertEqual(error_body["error"], "stub_already_spent")

        # Per-store draw follows the attributable completion.
        status, draw = self._post(
            "/api/training/disburse/per-store",
            {
                "store_id": "STORE-甲",
                "age_category": "junior",
                "completion_id": completion_id,
                "signed_by": "甲店",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(draw["result"]["released"])

        # The sponsor projection never carries the slip secret or identifiers.
        status, _, raw = self._get("/api/training/sponsor-view")
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertTrue(body["ok"])
        serialized = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("stub-secret-1", serialized)
        self.assertNotIn("COUNTER-1", serialized)
        self.assertTrue(body["sponsor_view"]["privacy_check"]["clean"])

        # The broad state endpoint embeds the training domain and stays redacted.
        status, _, raw = self._get("/api/state")
        state = json.loads(raw)["state"]
        self.assertIn("training", state)
        self.assertNotIn("stub-secret-1", json.dumps(state, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
