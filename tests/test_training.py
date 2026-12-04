from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from coupon_demo.service import CouponService
from coupon_demo.training import (
    AttributionError,
    CommitmentError,
    EvidenceError,
    SlipReuseError,
    TrainingError,
    fingerprint_stub,
)
from coupon_demo.training_scenario import (
    STORE_A,
    STORE_B,
    VENUE_SHARED,
    WEEK,
    build_friday_pressure_case,
    build_legacy_joint_case,
    build_regular_two_store_case,
    build_stockout_backorder_case,
    build_stub_retry_case,
)


class TrainingCaseBase(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CouponService(":memory:")

    def tearDown(self) -> None:
        self.service.close()

    @property
    def t(self):
        return self.service.training


class EvidenceAndNullifierTests(TrainingCaseBase):
    def test_three_fact_bundle_is_required(self) -> None:
        build_regular_two_store_case(self.service)
        self.t.open_course(
            "COURSE-MISSING-FACT", age_category="junior", store_id=STORE_A
        )
        with self.assertRaises(EvidenceError):
            self.t.submit_completion(
                "COURSE-MISSING-FACT",
                settlement_ref="",  # missing the real settlement
                counter_receipt_ref="RCPT-X",
                teacher_signature_ref="SIG-X",
                stub_id="STUB-X",
                stub_secret="stub-x",
                counter_id="COUNTER-1",
            )

    def test_legacy_joint_cannot_be_attributed_to_one_store(self) -> None:
        with self.assertRaises(TrainingError):
            self.t.open_course(
                "COURSE-BAD-LEGACY",
                age_category="junior",
                store_id=STORE_A,
                legacy_joint=True,
            )

    def test_retry_with_new_course_number_but_same_slip_is_rejected(self) -> None:
        result = build_stub_retry_case(self.service)
        self.assertIsNotNone(result["reuse_rejection"])
        self.assertEqual(result["reuse_rejection"]["code"], "stub_already_spent")
        # Only the two distinct slips produced completions; the copy added none.
        self.assertEqual(result["nullifier_count"], 2)
        self.assertEqual(result["completion_count"], 2)
        self.assertEqual(
            result["reuse_rejection"]["details"]["first_course_id"], "COURSE-RETRY-1"
        )

    def test_slip_nullifier_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "training.db")
            first = CouponService(db)
            try:
                build_stub_retry_case(first)
            finally:
                first.close()
            reopened = CouponService(db)
            try:
                # A fresh course number after restart still cannot revive the
                # already-spent slip.
                reopened.training.open_course(
                    "COURSE-RETRY-3", age_category="junior", store_id=STORE_A
                )
                with self.assertRaises(SlipReuseError):
                    reopened.training.submit_completion(
                        "COURSE-RETRY-3",
                        settlement_ref="SETTLE-RETRY-3",
                        counter_receipt_ref="RCPT-RETRY-3",
                        teacher_signature_ref="TEACHER-SIG-RETRY-3",
                        stub_id="STUB-RETRY-1",
                        stub_secret="stub-secret-retry-1",
                        counter_id="COUNTER-1",
                    )
                n = reopened.conn.execute(
                    "SELECT COUNT(*) AS n FROM camp_completions"
                ).fetchone()["n"]
                self.assertEqual(n, 2)
            finally:
                reopened.close()

    def test_equal_coupon_pickup_counts_never_enter_the_decision(self) -> None:
        # The service has no coupon-quantity input at all on the training path.
        result = build_regular_two_store_case(self.service)
        state = self.service.get_state()["training"]
        # Completions are driven solely by evidenced courses.
        self.assertEqual(len(state["completions"]), 2)
        self.assertTrue(result["per_store"][0]["released"])


class PerStoreModeTests(TrainingCaseBase):
    def test_regular_attributable_completions_disburse(self) -> None:
        result = build_regular_two_store_case(self.service)
        for draw in result["per_store"]:
            self.assertTrue(draw["released"])
        junior = self.t._row("camp_materials", "material_id", "MAT-JUNIOR")
        senior = self.t._row("camp_materials", "material_id", "MAT-SENIOR")
        # One per-store junior + one joint junior consumed; same for senior.
        self.assertEqual(junior["on_hand"], 3)
        self.assertEqual(senior["on_hand"], 3)

    def test_unattributed_camp_total_cannot_cover_store_gap(self) -> None:
        result = build_legacy_joint_case(self.service)
        rejection = result["per_store_rejection"]
        self.assertIsNotNone(rejection)
        self.assertEqual(rejection["code"], "attribution_blocked")
        self.assertIsNone(rejection["details"]["completion_store_id"])

    def test_store_must_sign_its_own_next_venue_commitment(self) -> None:
        build_regular_two_store_case(self.service)
        completion = self.service.conn.execute(
            "SELECT completion_id FROM camp_completions WHERE store_id=? LIMIT 1",
            (STORE_A,),
        ).fetchone()
        with self.assertRaises(CommitmentError):
            self.t.disburse_per_store(
                STORE_A,
                "junior",
                completion_id=completion["completion_id"],
                signed_by="甲店店长",
                venue_id="VENUE-NEW",
                week="2026-W50",
            )

    def test_shared_separable_box_cannot_be_locked_by_either_store(self) -> None:
        result = build_friday_pressure_case(self.service)
        for draw in result["per_store_results"]:
            self.assertFalse(draw["released"])
        # The box stays at the station after per-store attempts; it only moves
        # later, under the joint-camp receipt.
        self.assertEqual(
            result["lot_location_after_per_store_attempts"], "station"
        )

    def test_evening_qualified_receipt_may_draw_attributable_stock(self) -> None:
        result = build_friday_pressure_case(self.service)
        # Evening shift has a separate signing qualification and is released.
        self.assertTrue(result["evening_shift"]["released"])


class JointCampModeTests(TrainingCaseBase):
    def test_joint_mode_honours_evidenced_camp_total(self) -> None:
        result = build_legacy_joint_case(self.service)
        self.assertTrue(result["joint_disburse"]["released"])
        # Joint releases are camp-level (store_id NULL), co-signed once.
        rows = self.service.conn.execute(
            "SELECT DISTINCT mode FROM camp_disbursements WHERE mode='joint_camp'"
        ).fetchall()
        self.assertEqual(len(rows), 1)

    def test_joint_mode_requires_both_stores_commit_same_venue(self) -> None:
        service2 = CouponService(":memory:")
        try:
            from coupon_demo.training_scenario import _seed_catalogue

            _seed_catalogue(service2)
            service2.training.sign_venue_commitment(
                STORE_A, VENUE_SHARED, WEEK, signed_by="甲店店长"
            )
            # Only store A committed; B has not.
            with self.assertRaises(CommitmentError):
                service2.training.disburse_joint_camp(
                    venue_id=VENUE_SHARED,
                    week=WEEK,
                    age_requests={STORE_A: "junior", STORE_B: "senior"},
                    signed_by="两店共同受领",
                )
        finally:
            service2.close()

    def test_single_store_cannot_draw_alone_in_joint_mode(self) -> None:
        with self.assertRaises(TrainingError):
            self.t.disburse_joint_camp(
                venue_id=VENUE_SHARED,
                week=WEEK,
                age_requests={STORE_A: "junior"},
                signed_by="甲店单店",
            )

    def test_friday_box_goes_physically_to_shared_venue(self) -> None:
        result = build_friday_pressure_case(self.service)
        delivery = result["joint_box_delivery"]
        self.assertTrue(delivery["released"])
        self.assertEqual(delivery["location_after"], f"venue:{VENUE_SHARED}")
        lot = self.t.get_stock_lot("LOT-SHARED-BOX")
        self.assertTrue(lot["location"].startswith("venue:"))
        # Two shares released, one per age category, both camp-level.
        self.assertEqual(len(delivery["releases"]), 2)
        stores = {r["store_share_for"] for r in delivery["releases"]}
        self.assertEqual(stores, {STORE_A, STORE_B})
        # The evening single-store order is queued behind the joint receipt.
        self.assertTrue(delivery["queued_evening_orders"])
        queued = self.service.conn.execute(
            "SELECT COUNT(*) AS n FROM camp_disbursements WHERE queue_state LIKE 'queued:%'"
        ).fetchone()["n"]
        self.assertGreaterEqual(queued, 1)

    def test_non_separable_lot_cannot_be_split_to_venue(self) -> None:
        build_friday_pressure_case(self.service)
        self.t.register_stock_lot(
            "LOT-LOCKED",
            label="不可拆箱",
            contents={"MAT-JUNIOR": 1, "MAT-SENIOR": 1},
            separable=False,
        )
        with self.assertRaises(TrainingError):
            self.t.disburse_joint_camp(
                venue_id=VENUE_SHARED,
                week=WEEK,
                age_requests={STORE_A: "junior", STORE_B: "senior"},
                signed_by="两店共同受领",
                lot_id="LOT-LOCKED",
            )


class BackorderTests(TrainingCaseBase):
    def test_stockout_keeps_completion_valid_and_opens_backorder(self) -> None:
        result = build_stockout_backorder_case(self.service)
        draw = result["stockout_draw"]
        self.assertFalse(draw["released"])
        self.assertTrue(draw["completion_still_valid"])
        self.assertEqual(draw["stock_state"], "backordered")
        self.assertEqual(result["state_while_owed"], "backordered")
        row = self.service.conn.execute(
            "SELECT fulfilment_state FROM camp_completions WHERE completion_id=?",
            (result["completion"]["completion_id"],),
        ).fetchone()
        # The row is back to honored only after the owed material is filled.
        self.assertEqual(row["fulfilment_state"], "honored")
        open_backorders = self.service.conn.execute(
            "SELECT COUNT(*) AS n FROM camp_backorders WHERE state='owed'"
        ).fetchone()["n"]
        self.assertEqual(open_backorders, 0)

    def test_backorder_is_filled_after_restock(self) -> None:
        result = build_stockout_backorder_case(self.service)
        self.assertEqual(result["filled_backorder"]["state"], "filled")
        self.assertEqual(result["completion_state_after"], "honored")
        material = self.t._row("camp_materials", "material_id", "MAT-JUNIOR")
        self.assertEqual(material["on_hand"], 1)


class PrivacyProjectionTests(TrainingCaseBase):
    def test_sponsor_view_has_no_ticket_secret_list_or_individual_time(self) -> None:
        build_friday_pressure_case(self.service)
        view = self.t.sponsor_view()
        serialized = json.dumps(view, ensure_ascii=False)
        for forbidden in (
            "stub-secret",
            "secret_hash",
            fingerprint_stub("stub-secret-friday-1"),
            "STUB-",
            "holder",
            "COUNTER-",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertTrue(view["privacy_check"]["clean"])
        # Aggregates only use coarse day buckets, never full timestamps.
        for agg in view["completion_aggregates"]:
            self.assertNotIn(":", agg["day"])
            self.assertIn("n", agg)

    def test_full_state_never_contains_stub_secret_or_fingerprint(self) -> None:
        build_stub_retry_case(self.service)
        state = self.service.get_state()
        serialized = json.dumps(state, ensure_ascii=False)
        self.assertNotIn("stub-secret-retry-1", serialized)
        self.assertNotIn(fingerprint_stub("stub-secret-retry-1"), serialized)
        # Claimant-local receipt is coarse and carries no child identity.
        completion_id = state["training"]["completions"][0]["completion_id"]
        receipt = self.t.claimant_receipt(completion_id)
        self.assertNotIn("holder_name", receipt)
        self.assertNotIn("stub", receipt)


if __name__ == "__main__":
    unittest.main()
