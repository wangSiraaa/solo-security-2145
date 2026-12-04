"""Runnable scenarios for the training-camp evidence/material rules.

Each builder takes a fresh :class:`CouponService` and exercises one clause of
the brief, returning the identifiers/results a test or the CLI can assert on.
The helpers deliberately use the domain's own Chinese vocabulary.
"""
from __future__ import annotations

from typing import Any

from .service import CouponService
from .training import SlipReuseError, TrainingError

STORE_A = "STORE-甲"
STORE_B = "STORE-乙"
VENUE_SHARED = "VENUE-共用场地"
WEEK = "2026-W49"


def _seed_catalogue(service: CouponService) -> None:
    t = service.training
    t.register_store(STORE_A, name="甲店")
    t.register_store(STORE_B, name="乙店")
    t.register_material(
        "MAT-JUNIOR", title="低龄组课料", age_category="junior", on_hand=5
    )
    t.register_material(
        "MAT-SENIOR", title="高龄组课料", age_category="senior", on_hand=5
    )


def _evidenced_completion(
    service: CouponService,
    course_id: str,
    *,
    stub_id: str,
    stub_secret: str,
    store_id: str | None,
    age_category: str,
    legacy_joint: bool = False,
    counter_id: str = "COUNTER-1",
) -> dict[str, Any]:
    t = service.training
    t.open_course(
        course_id,
        age_category=age_category,
        store_id=store_id,
        legacy_joint=legacy_joint,
        note="旧联合教学结课联" if legacy_joint else "常规新课",
    )
    return t.submit_completion(
        course_id,
        settlement_ref=f"SETTLE-{course_id}",
        counter_receipt_ref=f"RCPT-{course_id}",
        teacher_signature_ref=f"TEACHER-SIG-{course_id}",
        stub_id=stub_id,
        stub_secret=stub_secret,
        counter_id=counter_id,
    )


def build_regular_two_store_case(service: CouponService) -> dict[str, Any]:
    """常规新课：两店结课清楚、各有库存；两种核拨形式都能开成承诺训练。"""
    _seed_catalogue(service)
    t = service.training

    cmp_a = _evidenced_completion(
        service,
        "COURSE-A-01",
        stub_id="STUB-A-01",
        stub_secret="stub-secret-A-01",
        store_id=STORE_A,
        age_category="junior",
    )
    cmp_b = _evidenced_completion(
        service,
        "COURSE-B-01",
        stub_id="STUB-B-01",
        stub_secret="stub-secret-B-01",
        store_id=STORE_B,
        age_category="senior",
    )

    # Per-store allocation follows attributable completions.
    per_store_a = t.disburse_per_store(
        STORE_A,
        "junior",
        completion_id=cmp_a["completion_id"],
        signed_by="甲店店长",
    )
    per_store_b = t.disburse_per_store(
        STORE_B,
        "senior",
        completion_id=cmp_b["completion_id"],
        signed_by="乙店店长",
    )

    # Joint mode requires both stores to commit to the same shared venue.
    t.sign_venue_commitment(
        STORE_A, VENUE_SHARED, WEEK, signed_by="甲店店长", commitment_id="COMMIT-A"
    )
    t.sign_venue_commitment(
        STORE_B, VENUE_SHARED, WEEK, signed_by="乙店店长", commitment_id="COMMIT-B"
    )
    joint = t.disburse_joint_camp(
        venue_id=VENUE_SHARED,
        week=WEEK,
        age_requests={STORE_A: "junior", STORE_B: "senior"},
        signed_by="两店共同受领",
    )
    return {
        "completion_a": cmp_a,
        "completion_b": cmp_b,
        "per_store": [per_store_a, per_store_b],
        "joint": joint,
    }


def build_legacy_joint_case(service: CouponService) -> dict[str, Any]:
    """旧联合结课：只能认定营地合计，不得填给一家。"""
    _seed_catalogue(service)
    t = service.training
    joint = _evidenced_completion(
        service,
        "COURSE-LEGACY-JOINT",
        stub_id="STUB-LEGACY-1",
        stub_secret="stub-secret-legacy-1",
        store_id=None,
        age_category="junior",
        legacy_joint=True,
    )
    attribution_error: dict[str, Any] | None = None
    try:
        t.disburse_per_store(
            STORE_A,
            "junior",
            completion_id=joint["completion_id"],
            signed_by="甲店店长",
        )
    except TrainingError as exc:
        attribution_error = {"code": exc.code, "message": exc.message, "details": exc.details}

    # Joint camp may honour the evidenced camp total, once both commit.
    t.sign_venue_commitment(STORE_A, VENUE_SHARED, WEEK, signed_by="甲店店长")
    t.sign_venue_commitment(STORE_B, VENUE_SHARED, WEEK, signed_by="乙店店长")
    # Need a second evidenced category so joint mode has two stores' shares.
    senior = _evidenced_completion(
        service,
        "COURSE-B-SENIOR",
        stub_id="STUB-B-SENIOR",
        stub_secret="stub-secret-b-senior",
        store_id=STORE_B,
        age_category="senior",
    )
    joint_disburse = t.disburse_joint_camp(
        venue_id=VENUE_SHARED,
        week=WEEK,
        age_requests={STORE_A: "junior", STORE_B: "senior"},
        signed_by="两店共同受领",
    )
    return {
        "legacy_completion": joint,
        "per_store_rejection": attribution_error,
        "senior_completion": senior,
        "joint_disburse": joint_disburse,
    }


def build_friday_pressure_case(service: CouponService) -> dict[str, Any]:
    """周五压力例：一箱含两类可分备品；两种模式分别处理。

    今天只有旧联合结课联（无店别归属），次日才能补店别归属。
    """
    _seed_catalogue(service)
    t = service.training
    # One box holding both age categories, separable by purpose.
    t.register_stock_lot(
        "LOT-SHARED-BOX",
        label="仅剩一箱公用备品（两类可分）",
        contents={"MAT-JUNIOR": 1, "MAT-SENIOR": 1},
        separable=True,
    )
    legacy = _evidenced_completion(
        service,
        "COURSE-FRIDAY-LEGACY",
        stub_id="STUB-FRIDAY-1",
        stub_secret="stub-secret-friday-1",
        store_id=None,
        age_category="junior",
        legacy_joint=True,
    )

    # ---- per-store mode: neither store can lock the box today ----
    per_store_results: list[dict[str, Any]] = []
    for store_id, age in ((STORE_A, "junior"), (STORE_B, "senior")):
        # No attributable completion exists today; a store that tries to use
        # the camp-total result against itself is rejected on attribution.
        try:
            result = t.disburse_per_store(
                store_id,
                age,
                completion_id=legacy["completion_id"],
                signed_by=f"{store_id}值班",
                lot_id="LOT-SHARED-BOX",
            )
        except TrainingError as exc:
            result = {"released": False, "code": exc.code, "message": exc.message}
        per_store_results.append(result)

    # The evening shift holds a separate signing qualification and may draw
    # from regular station stock through its own channel (no store evidence).
    evening = t.disburse_evening_qualified(
        STORE_A,
        "junior",
        signed_by="晚班签收员",
    )

    # ---- joint camp mode: hand the physical box to the shared venue ----
    lot_location_before_joint = t.get_stock_lot("LOT-SHARED-BOX")["location"]
    t.sign_venue_commitment(STORE_A, VENUE_SHARED, WEEK, signed_by="甲店店长")
    t.sign_venue_commitment(STORE_B, VENUE_SHARED, WEEK, signed_by="乙店店长")
    joint = t.disburse_joint_camp(
        venue_id=VENUE_SHARED,
        week=WEEK,
        age_requests={STORE_A: "junior", STORE_B: "senior"},
        signed_by="两店共同受领",
        lot_id="LOT-SHARED-BOX",
        evening_qualified=True,
    )

    # Next-day store attribution can then be added as a fresh evidenced course.
    next_day = _evidenced_completion(
        service,
        "COURSE-NEXT-DAY-A",
        stub_id="STUB-NEXT-1",
        stub_secret="stub-secret-next-1",
        store_id=STORE_A,
        age_category="junior",
        counter_id="COUNTER-2",
    )
    return {
        "legacy_completion": legacy,
        "per_store_results": per_store_results,
        "lot_location_after_per_store_attempts": lot_location_before_joint,
        "evening_shift": evening,
        "joint_box_delivery": joint,
        "next_day_attribution": next_day,
    }


def build_stub_retry_case(service: CouponService) -> dict[str, Any]:
    """可另编课号重试；副本兑现联不能生出当前完成量。"""
    _seed_catalogue(service)
    t = service.training
    first = _evidenced_completion(
        service,
        "COURSE-RETRY-1",
        stub_id="STUB-RETRY-1",
        stub_secret="stub-secret-retry-1",
        store_id=STORE_A,
        age_category="junior",
    )

    # A genuinely new course number is allowed, but spending the *same* slip
    # (the only fulfilment slip, swapped in as last week's copy) is rejected.
    t.open_course(
        "COURSE-RETRY-2",
        age_category="junior",
        store_id=STORE_A,
        note="用可另编的课号重试",
    )
    reuse_error: dict[str, Any] | None = None
    try:
        t.submit_completion(
            "COURSE-RETRY-2",
            settlement_ref="SETTLE-RETRY-2",
            counter_receipt_ref="RCPT-RETRY-2",
            teacher_signature_ref="TEACHER-SIG-RETRY-2",
            stub_id="STUB-RETRY-1",  # the same single slip, now a reused copy
            stub_secret="stub-secret-retry-1",
            counter_id="COUNTER-1",
        )
    except SlipReuseError as exc:
        reuse_error = {
            "code": exc.code,
            "message": exc.message,
            "details": exc.details,
        }

    # A fresh slip under the retried course succeeds.
    second = t.submit_completion(
        "COURSE-RETRY-2",
        settlement_ref="SETTLE-RETRY-2",
        counter_receipt_ref="RCPT-RETRY-2",
        teacher_signature_ref="TEACHER-SIG-RETRY-2",
        stub_id="STUB-RETRY-2",
        stub_secret="stub-secret-retry-2",
        counter_id="COUNTER-1",
    )
    nullifier_count = service.conn.execute(
        "SELECT COUNT(*) AS n FROM camp_stub_nullifiers"
    ).fetchone()["n"]
    completion_count = service.conn.execute(
        "SELECT COUNT(*) AS n FROM camp_completions"
    ).fetchone()["n"]
    return {
        "first_completion": first,
        "reuse_rejection": reuse_error,
        "retried_completion": second,
        "nullifier_count": nullifier_count,
        "completion_count": completion_count,
    }


def build_stockout_backorder_case(service: CouponService) -> dict[str, Any]:
    """适龄课料被真实领光：完成结果仍成立，但要挂欠。"""
    _seed_catalogue(service)
    t = service.training
    # Drain the junior material honestly first.
    service.conn.execute(
        "UPDATE camp_materials SET on_hand=0 WHERE material_id='MAT-JUNIOR'"
    )
    completion = _evidenced_completion(
        service,
        "COURSE-STOCKOUT",
        stub_id="STUB-STOCKOUT-1",
        stub_secret="stub-secret-stockout-1",
        store_id=STORE_A,
        age_category="junior",
    )
    draw = t.disburse_per_store(
        STORE_A,
        "junior",
        completion_id=completion["completion_id"],
        signed_by="甲店店长",
    )
    backorder_id = draw["backorder"]["backorder_id"]
    state_while_owed = t.get_completion(completion["completion_id"])[
        "fulfilment_state"
    ]

    # Restock and settle the owed physical material.
    t.add_stock("MAT-JUNIOR", 2)
    filled = t.fill_backorder(backorder_id, signed_by="补给站值班")

    completion_after = t.get_completion(completion["completion_id"])
    return {
        "completion": completion,
        "stockout_draw": draw,
        "backorder_id": backorder_id,
        "state_while_owed": state_while_owed,
        "filled_backorder": filled,
        "completion_state_after": completion_after["fulfilment_state"],
    }
