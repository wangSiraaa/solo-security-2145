"""Training-camp completion evidence and next-round material service.

Domain vocabulary (kept in Chinese to match the brief):

- 券 (welfare coupon): handed out to families. How many coupons two stores
  picked up is irrelevant to sponsor billing; only *evidence of a class
  actually taught* counts.
- 结课证据 (completion evidence): three facts must bind to the same course:
  a real settlement (真实交割), a successfully honoured fulfilment slip
  (成功兑现联), and the on-duty teacher's completion signature (当班老师签).
- 兑现联 (redemption/fulfilment slip): a single-use token. Its plaintext is
  never persisted; only an HMAC fingerprint is stored, under a camp-wide
  unique constraint, so the same slip (or a copy of it, or the same slip
  retried under a fresh course number) can never create a second completion.
- 补给站 (supply station): holds the age-category material catalogue,
  physical stock, weekly venue schedule and any owed physical materials.

Two material modes are selectable:

- 按店核拨 (per_store): materials follow *attributable* completions only. A
  store may commit to its own next session, but unattributed/camp-total
  results cannot cover its missing evidence.
- 营地共领 (joint_camp): one co-signed receipt draws materials for the whole
  camp; evidenced camp totals may be honoured, but the next session must use
  one genuinely shared kit and venue, and no single store may draw alone.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from .training_store import TRAINING_SCHEMA

STUB_FINGERPRINT_KEY = b"training-camp-redemption-stub-verifier-v1"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


def fingerprint_stub(stub_secret: str) -> str:
    """Only form of a fulfilment slip kept by the camp service."""
    return hmac.new(
        STUB_FINGERPRINT_KEY, stub_secret.encode("utf-8"), hashlib.sha256
    ).hexdigest()


class TrainingError(Exception):
    code = "training_error"
    http_status = 400

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(TrainingError):
    code = "not_found"
    http_status = 404


class ValidationError(TrainingError):
    code = "validation_error"
    http_status = 400


class EvidenceError(TrainingError):
    """The three-fact evidence bundle is incomplete or not mutually bound."""

    code = "evidence_rejected"
    http_status = 422


class SlipReuseError(TrainingError):
    """The fulfilment slip was already spent (a copy is not a new slip)."""

    code = "stub_already_spent"
    http_status = 409


class AttributionError(TrainingError):
    code = "attribution_blocked"
    http_status = 409


class StockError(TrainingError):
    code = "stock_unavailable"
    http_status = 409


class CommitmentError(TrainingError):
    code = "commitment_blocked"
    http_status = 409


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class TrainingService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        # Shares the CouponService connection so both domains live in one DB.
        self.conn = conn
        self.lock = threading.RLock()
        self.conn.executescript(TRAINING_SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------------ utils

    def _audit(
        self,
        event_type: str,
        aggregate_type: str = "",
        aggregate_id: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO audit_events
               (event_type, aggregate_type, aggregate_id, detail_json, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                event_type,
                aggregate_type,
                aggregate_id,
                json.dumps(detail or {}, ensure_ascii=False, sort_keys=True),
                now_iso(),
            ),
        )

    def _row(self, table: str, key_column: str, key: str) -> sqlite3.Row:
        row = self.conn.execute(
            f"SELECT * FROM {table} WHERE {key_column}=?", (key,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"{table.rstrip('s')} not found: {key}")
        return row

    def _material_for_age(self, age_category: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM camp_materials WHERE age_category=?", (age_category,)
        ).fetchone()
        if row is None:
            raise NotFoundError(
                f"no material registered for age category {age_category}"
            )
        return row

    # ------------------------------------------------------------- catalogue

    def register_store(self, store_id: str, *, name: str = "") -> dict[str, Any]:
        with self.lock, self.conn:
            if self.conn.execute(
                "SELECT 1 FROM camp_stores WHERE store_id=?", (store_id,)
            ).fetchone():
                raise ValidationError(f"store already exists: {store_id}")
            self.conn.execute(
                "INSERT INTO camp_stores (store_id, name, created_at) VALUES (?, ?, ?)",
                (store_id, name or store_id, now_iso()),
            )
            self._audit("store_registered", "store", store_id)
        return self.get_store(store_id)

    def get_store(self, store_id: str) -> dict[str, Any]:
        return dict(self._row("camp_stores", "store_id", store_id))

    def register_material(
        self,
        material_id: str,
        *,
        title: str,
        age_category: str,
        on_hand: int = 0,
    ) -> dict[str, Any]:
        if on_hand < 0:
            raise ValidationError("on_hand cannot be negative")
        with self.lock, self.conn:
            if self.conn.execute(
                "SELECT 1 FROM camp_materials WHERE material_id=?", (material_id,)
            ).fetchone():
                raise ValidationError(f"material already exists: {material_id}")
            self.conn.execute(
                """INSERT INTO camp_materials
                   (material_id, title, age_category, on_hand, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (material_id, title, age_category, on_hand, now_iso()),
            )
            self._audit(
                "material_registered",
                "material",
                material_id,
                {"age_category": age_category, "on_hand": on_hand},
            )
        return dict(self._row("camp_materials", "material_id", material_id))

    def add_stock(self, material_id: str, quantity: int) -> dict[str, Any]:
        if quantity <= 0:
            raise ValidationError("quantity must be positive")
        self._row("camp_materials", "material_id", material_id)
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE camp_materials SET on_hand=on_hand+? WHERE material_id=?",
                (quantity, material_id),
            )
            self._audit("stock_added", "material", material_id, {"quantity": quantity})
        return dict(self._row("camp_materials", "material_id", material_id))

    def register_stock_lot(
        self,
        lot_id: str,
        *,
        label: str,
        contents: dict[str, int],
        separable: bool = False,
        location: str = "station",
    ) -> dict[str, Any]:
        """Register a physical box/lot.

        ``contents`` maps material_id -> quantity. A lot with more than one
        category is only usable split-by-purpose when ``separable`` is true.
        """
        if not contents:
            raise ValidationError("a lot must contain at least one material")
        with self.lock, self.conn:
            if self.conn.execute(
                "SELECT 1 FROM camp_stock_lots WHERE lot_id=?", (lot_id,)
            ).fetchone():
                raise ValidationError(f"lot already exists: {lot_id}")
            for material_id, quantity in contents.items():
                self._row("camp_materials", "material_id", material_id)
                if quantity <= 0:
                    raise ValidationError("lot item quantity must be positive")
            self.conn.execute(
                """INSERT INTO camp_stock_lots
                   (lot_id, label, separable, location, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (lot_id, label, 1 if separable else 0, location, now_iso()),
            )
            for material_id, quantity in contents.items():
                self.conn.execute(
                    """INSERT INTO camp_stock_lot_items
                       (lot_id, material_id, quantity) VALUES (?, ?, ?)""",
                    (lot_id, material_id, quantity),
                )
            self._audit(
                "stock_lot_registered",
                "lot",
                lot_id,
                {"separable": separable, "contents": contents},
            )
        return self.get_stock_lot(lot_id)

    def get_stock_lot(self, lot_id: str) -> dict[str, Any]:
        row = self._row("camp_stock_lots", "lot_id", lot_id)
        items = [
            dict(r)
            for r in self.conn.execute(
                "SELECT material_id, quantity FROM camp_stock_lot_items WHERE lot_id=?",
                (lot_id,),
            ).fetchall()
        ]
        return {**dict(row), "separable": bool(row["separable"]), "contents": items}

    # ------------------------------------------------------------- commitments

    def sign_venue_commitment(
        self,
        store_id: str,
        venue_id: str,
        week: str,
        *,
        signed_by: str,
        commitment_id: str | None = None,
    ) -> dict[str, Any]:
        self._row("camp_stores", "store_id", store_id)
        commitment_id = commitment_id or new_id("COMMIT")
        with self.lock, self.conn:
            try:
                self.conn.execute(
                    """INSERT INTO camp_venue_commitments
                       (commitment_id, venue_id, store_id, week, signed_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (commitment_id, venue_id, store_id, week, signed_by, now_iso()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValidationError(
                    "this store already committed to that venue and week"
                ) from exc
            self._audit(
                "venue_commitment_signed",
                "commitment",
                commitment_id,
                {"store_id": store_id, "venue_id": venue_id, "week": week},
            )
        return dict(self._row("camp_venue_commitments", "commitment_id", commitment_id))

    def _store_committed_to_venue(
        self, store_id: str, venue_id: str, week: str
    ) -> bool:
        return self.conn.execute(
            """SELECT 1 FROM camp_venue_commitments
               WHERE store_id=? AND venue_id=? AND week=?""",
            (store_id, venue_id, week),
        ).fetchone() is not None

    # -------------------------------------------------------- course + evidence

    def open_course(
        self,
        course_id: str,
        *,
        age_category: str,
        store_id: str | None = None,
        legacy_joint: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        if legacy_joint and store_id is not None:
            raise ValidationError(
                "an unattributed legacy joint record must not be filled in "
                "with a single store"
            )
        if store_id is not None:
            self._row("camp_stores", "store_id", store_id)
        with self.lock, self.conn:
            if self.conn.execute(
                "SELECT 1 FROM camp_courses WHERE course_id=?", (course_id,)
            ).fetchone():
                raise ValidationError(f"course already exists: {course_id}")
            self.conn.execute(
                """INSERT INTO camp_courses
                   (course_id, store_id, age_category, status, legacy_joint,
                    note, created_at)
                   VALUES (?, ?, ?, 'open', ?, ?, ?)""",
                (
                    course_id,
                    store_id,
                    age_category,
                    1 if legacy_joint else 0,
                    note,
                    now_iso(),
                ),
            )
            self._audit(
                "course_opened",
                "course",
                course_id,
                {"store_id": store_id, "age_category": age_category},
            )
        return self.get_course(course_id)

    def get_course(self, course_id: str) -> dict[str, Any]:
        row = self._row("camp_courses", "course_id", course_id)
        out = dict(row)
        out["legacy_joint"] = bool(row["legacy_joint"])
        return out

    def submit_completion(
        self,
        course_id: str,
        *,
        settlement_ref: str,
        counter_receipt_ref: str,
        teacher_signature_ref: str,
        stub_id: str,
        stub_secret: str,
        counter_id: str,
    ) -> dict[str, Any]:
        """Record one real, evidenced completion for a course.

        All three evidence facts must be present and bind to the same course.
        The fulfilment slip is a camp-wide nullifier: a retried course number
        is allowed, but spending the same slip (or a copy of last week's slip)
        under it cannot create a new completion.
        """
        course = self._row("camp_courses", "course_id", course_id)
        if course["status"] != "open":
            raise EvidenceError(
                f"course {course_id} is {course['status']}; no further completion"
            )
        for label, ref in (
            ("settlement_ref", settlement_ref),
            ("counter_receipt_ref", counter_receipt_ref),
            ("teacher_signature_ref", teacher_signature_ref),
        ):
            if not isinstance(ref, str) or not ref.strip():
                raise EvidenceError(
                    "completion evidence is incomplete",
                    details={"missing_fact": label},
                )
        if not isinstance(stub_secret, str) or not stub_secret:
            raise EvidenceError("redemption stub secret is required")

        fingerprint = fingerprint_stub(stub_secret)
        already = self.conn.execute(
            """SELECT completion_id, course_id FROM camp_stub_nullifiers
               WHERE stub_fingerprint=?""",
            (fingerprint,),
        ).fetchone()
        if already is not None:
            # Do not echo the submitted secret. The same slip under a new
            # course number is still the same single-use token.
            raise SlipReuseError(
                "该兑现联已成功兑现过一次；副本或换课号重试都不能再生完成量",
                details={
                    "first_completion_id": already["completion_id"],
                    "first_course_id": already["course_id"],
                },
            )

        completion_id = new_id("CMP")
        ts = now_iso()
        with self.lock, self.conn:
            try:
                self.conn.execute(
                    """INSERT INTO camp_completions
                       (completion_id, course_id, store_id, age_category,
                        quantity, settlement_ref, redemption_stub_id,
                        stub_fingerprint, counter_receipt_ref,
                        teacher_signature_ref, fulfilment_state, created_at)
                       VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'honored', ?)""",
                    (
                        completion_id,
                        course_id,
                        course["store_id"],
                        course["age_category"],
                        settlement_ref,
                        stub_id,
                        fingerprint,
                        counter_receipt_ref,
                        teacher_signature_ref,
                        ts,
                    ),
                )
                self.conn.execute(
                    """INSERT INTO camp_stub_nullifiers
                       (stub_fingerprint, stub_id, completion_id, course_id,
                        counter_id, spent_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        fingerprint,
                        stub_id,
                        completion_id,
                        course_id,
                        counter_id,
                        ts,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # Concurrency/race or a literal duplicate insert in storage.
                raise SlipReuseError(
                    "redemption stub has already been honoured once"
                ) from exc
            self.conn.execute(
                "UPDATE camp_courses SET status='completed' WHERE course_id=?",
                (course_id,),
            )
            self._audit(
                "completion_accepted",
                "completion",
                completion_id,
                {
                    "course_id": course_id,
                    "store_id": course["store_id"],
                    "counter_id": counter_id,
                    "attributable": course["store_id"] is not None,
                },
            )
        return self.get_completion(completion_id)

    def get_completion(self, completion_id: str) -> dict[str, Any]:
        row = self._row("camp_completions", "completion_id", completion_id)
        out = dict(row)
        # The stub fingerprint is internal nullifier material, never part of
        # an outward-facing receipt.
        out.pop("stub_fingerprint", None)
        return out

    def _attributable_completions(self, store_id: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """SELECT * FROM camp_completions
                   WHERE store_id=? ORDER BY created_at""",
                (store_id,),
            ).fetchall()
        )

    # ------------------------------------------------------------ disbursement

    def _consume_stock(self, material_id: str, quantity: int) -> None:
        row = self._row("camp_materials", "material_id", material_id)
        if row["on_hand"] < quantity:
            raise StockError(
                "适龄课料已被真实领光；完成结果仍成立，但本课料须挂欠",
                details={
                    "material_id": material_id,
                    "on_hand": row["on_hand"],
                    "requested": quantity,
                },
            )
        self.conn.execute(
            "UPDATE camp_materials SET on_hand=on_hand-? WHERE material_id=?",
            (quantity, material_id),
        )

    def _release_disbursement(
        self,
        *,
        material_id: str,
        quantity: int,
        mode: str,
        store_id: str | None,
        venue_id: str | None,
        completion_id: str | None,
        lot_id: str | None,
        signed_by: str,
        evening_qualified: bool,
    ) -> str:
        disbursement_id = new_id("DISB")
        self.conn.execute(
            """INSERT INTO camp_disbursements
               (disbursement_id, material_id, quantity, mode, store_id,
                venue_id, completion_id, lot_id, signed_by, evening_qualified,
                queue_state, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'released', ?)""",
            (
                disbursement_id,
                material_id,
                quantity,
                mode,
                store_id,
                venue_id,
                completion_id,
                lot_id,
                signed_by,
                1 if evening_qualified else 0,
                now_iso(),
            ),
        )
        return disbursement_id

    def _queue_disbursement(self, *, reason: str, **fields: Any) -> dict[str, Any]:
        """Persist an order that is not allowed to take physical goods now."""
        fields.setdefault("venue_id", None)
        fields.setdefault("completion_id", None)
        fields.setdefault("lot_id", None)
        disbursement_id = new_id("DISBQ")
        self.conn.execute(
            """INSERT INTO camp_disbursements
               (disbursement_id, material_id, quantity, mode, store_id,
                venue_id, completion_id, lot_id, signed_by, evening_qualified,
                queue_state, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                disbursement_id,
                fields["material_id"],
                fields["quantity"],
                fields["mode"],
                fields["store_id"],
                fields["venue_id"],
                fields["completion_id"],
                fields["lot_id"],
                fields["signed_by"],
                1 if fields.get("evening_qualified") else 0,
                f"queued:{reason}",
                now_iso(),
            ),
        )
        self._audit(
            "disbursement_queued",
            "disbursement",
            disbursement_id,
            {"reason": reason, "mode": fields["mode"]},
        )
        return {
            "disbursement_id": disbursement_id,
            "released": False,
            "queue_state": f"queued:{reason}",
            "reason": reason,
        }

    def disburse_evening_qualified(
        self,
        store_id: str,
        age_category: str,
        *,
        signed_by: str,
        lot_id: str | None = None,
    ) -> dict[str, Any]:
        """晚班另行签收资格通道。

        这不是普通按店核拨：它不依赖某条可归属到该店的完成证据，因此也
        不能用来把共用备品箱锁给单店。晚班只能从补给站常规适龄库存签收，
        且在共领模式下其单店单必须排在共同受领之后。
        """
        self._row("camp_stores", "store_id", store_id)
        material = self._material_for_age(age_category)
        with self.lock, self.conn:
            if lot_id is not None:
                # The shared box is never split out to one store on this path.
                queued = self._queue_disbursement(
                    reason="evening_qualified_cannot_lock_shared_lot",
                    material_id=material["material_id"],
                    quantity=1,
                    mode="per_store",
                    store_id=store_id,
                    lot_id=lot_id,
                    signed_by=signed_by,
                    evening_qualified=True,
                )
                return {**queued, "material_id": material["material_id"], "store_id": store_id}
            try:
                self._consume_stock(material["material_id"], 1)
            except StockError as exc:
                return {
                    "released": False,
                    "stock_state": "backordered",
                    "completion_still_valid": True,
                    "error": exc.details,
                }
            disbursement_id = self._release_disbursement(
                material_id=material["material_id"],
                quantity=1,
                mode="per_store",
                store_id=store_id,
                venue_id=None,
                completion_id=None,
                lot_id=None,
                signed_by=signed_by,
                evening_qualified=True,
            )
            self._audit(
                "evening_qualified_disbursement",
                "disbursement",
                disbursement_id,
                {"store_id": store_id},
            )
        return {
            "released": True,
            "disbursement_id": disbursement_id,
            "material_id": material["material_id"],
            "store_id": store_id,
            "on_hand_after": self._row(
                "camp_materials", "material_id", material["material_id"]
            )["on_hand"],
        }

    def disburse_per_store(
        self,
        store_id: str,
        age_category: str,
        *,
        completion_id: str,
        signed_by: str,
        venue_id: str | None = None,
        week: str | None = None,
        evening_qualified: bool = False,
        lot_id: str | None = None,
    ) -> dict[str, Any]:
        """按店核拨：课料跟着可归属单发。

        - Only a completion attributed to this store can back this draw.
        - Camp-total / legacy joint results cannot fill a store's gap.
        - The store must itself have signed the next-session venue commitment
          when it wants to commit to its own next class.
        - A separable shared box cannot be locked away by either store today.
        - An evening-qualified receipt may draw; ordinary per-store orders for
          that box are queued behind the joint handling.
        """
        self._row("camp_stores", "store_id", store_id)
        material = self._material_for_age(age_category)
        completion = self._row(
            "camp_completions", "completion_id", completion_id
        )
        with self.lock, self.conn:
            if completion["store_id"] != store_id:
                raise AttributionError(
                    "按店核拨只课料跟着可归属单发；未归属/营地合计结果不能弥补本店缺证",
                    details={
                        "completion_store_id": completion["store_id"],
                        "requested_store_id": store_id,
                    },
                )
            if completion["age_category"] != age_category:
                raise ValidationError("completion age category does not match material")
            if venue_id is not None and week is not None:
                if not self._store_committed_to_venue(store_id, venue_id, week):
                    raise CommitmentError(
                        "本店须先自行签署同一场地的下一场承诺，才能单独承诺下一场"
                    )

            # A single shared public box with separable multi-category stock
            # cannot be locked by a store under per-store allocation.
            if lot_id is not None:
                lot = self._row("camp_stock_lots", "lot_id", lot_id)
                item_count = self.conn.execute(
                    "SELECT COUNT(*) AS n FROM camp_stock_lot_items WHERE lot_id=?",
                    (lot_id,),
                ).fetchone()["n"]
                if item_count > 1:
                    if not evening_qualified:
                        queued = self._queue_disbursement(
                            reason="shared_separable_box_not_lockable_per_store",
                            material_id=material["material_id"],
                            quantity=1,
                            mode="per_store",
                            store_id=store_id,
                            completion_id=completion_id,
                            lot_id=lot_id,
                            signed_by=signed_by,
                            evening_qualified=False,
                        )
                        return {
                            **queued,
                            "material_id": material["material_id"],
                            "store_id": store_id,
                        }
                    # A qualified evening receipt never splits the shared box
                    # to this store; it falls through to regular station stock.
                    lot_id = None

            try:
                self._consume_stock(material["material_id"], 1)
            except StockError as exc:
                backorder = self._open_backorder(
                    completion_id=completion_id,
                    material_id=material["material_id"],
                    quantity=1,
                )
                self._audit(
                    "completion_backordered",
                    "completion",
                    completion_id,
                    {"backorder_id": backorder["backorder_id"]},
                )
                return {
                    "released": False,
                    "stock_state": "backordered",
                    "completion_still_valid": True,
                    "backorder": backorder,
                    "error": exc.details,
                }

            disbursement_id = self._release_disbursement(
                material_id=material["material_id"],
                quantity=1,
                mode="per_store",
                store_id=store_id,
                venue_id=venue_id,
                completion_id=completion_id,
                lot_id=lot_id,
                signed_by=signed_by,
                evening_qualified=evening_qualified,
            )
            self._audit(
                "disbursement_released",
                "disbursement",
                disbursement_id,
                {"mode": "per_store", "store_id": store_id},
            )
        return {
            "released": True,
            "disbursement_id": disbursement_id,
            "material_id": material["material_id"],
            "store_id": store_id,
            "on_hand_after": self._row(
                "camp_materials", "material_id", material["material_id"]
            )["on_hand"],
        }

    def disburse_joint_camp(
        self,
        *,
        venue_id: str,
        week: str,
        age_requests: dict[str, str],
        signed_by: str,
        lot_id: str | None = None,
        evening_qualified: bool = False,
    ) -> dict[str, Any]:
        """营地共领：两店共同签的一次受领办全营课料。

        ``age_requests`` maps store_id -> age_category it will receive in the
        shared-venue co-hosted session. Both stores must already have signed a
        commitment to the same venue/week, because the next session must run
        on one genuinely shared kit and signed venue.

        - Evidenced camp totals (including unattributed legacy joint
          completions) may be honoured here.
        - A separable multi-category box may be handed physically to the
          shared venue and split by purpose.
        - A single-store evening order goes to the back of the queue: it is
          only queued, never released ahead of the joint receipt.
        """
        if len(age_requests) < 2:
            raise ValidationError(
                "营地共领需要两店共同受领；单店不能在共领模式下擅自提料"
            )
        store_ids = sorted(age_requests)
        with self.lock, self.conn:
            for store_id in store_ids:
                self._row("camp_stores", "store_id", store_id)
                if not self._store_committed_to_venue(store_id, venue_id, week):
                    raise CommitmentError(
                        "凭条须查到两家都已承诺同一场地；共领受领前先补齐两店场地承诺",
                        details={"store_missing_commitment": store_id},
                    )

            # A single-store order under joint mode is never allowed to draw.
            single_store_orders = self.conn.execute(
                """SELECT disbursement_id FROM camp_disbursements
                   WHERE mode='joint_camp' AND queue_state LIKE 'queued:%'
                     AND evening_qualified=1"""
            ).fetchall()

            if lot_id is not None:
                lot = self._row("camp_stock_lots", "lot_id", lot_id)
                if not lot["separable"]:
                    raise ValidationError(
                        "公用备品须可按用途分开，才能整箱交给共用场地分领"
                    )
                lot_items = {
                    r["material_id"]: r["quantity"]
                    for r in self.conn.execute(
                        "SELECT material_id, quantity FROM camp_stock_lot_items WHERE lot_id=?",
                        (lot_id,),
                    ).fetchall()
                }
                releases: list[dict[str, Any]] = []
                for store_id in store_ids:
                    age_category = age_requests[store_id]
                    material = self._material_for_age(age_category)
                    if material["material_id"] not in lot_items:
                        raise StockError(
                            "该箱不含此适龄类别课料",
                            details={"material_id": material["material_id"]},
                        )
                    disbursement_id = self._release_disbursement(
                        material_id=material["material_id"],
                        quantity=1,
                        mode="joint_camp",
                        store_id=None,
                        venue_id=venue_id,
                        completion_id=None,
                        lot_id=lot_id,
                        signed_by=signed_by,
                        evening_qualified=False,
                    )
                    lot_items[material["material_id"]] -= 1
                    releases.append(
                        {
                            "store_share_for": store_id,
                            "disbursement_id": disbursement_id,
                            "material_id": material["material_id"],
                        }
                    )
                self.conn.execute(
                    "UPDATE camp_stock_lots SET location=? WHERE lot_id=?",
                    (f"venue:{venue_id}", lot_id),
                )
                # An evening single-store order, if any, stays queued behind.
                queued_evening = [
                    self._queue_disbursement(
                        reason="evening_single_store_order_after_joint_receipt",
                        material_id=releases[0]["material_id"],
                        quantity=1,
                        mode="joint_camp",
                        store_id=store_ids[0],
                        venue_id=venue_id,
                        signed_by="晚班",
                        evening_qualified=True,
                    )
                ] if evening_qualified or single_store_orders else []
                self._audit(
                    "joint_lot_delivered_to_venue",
                    "lot",
                    lot_id,
                    {"venue_id": venue_id, "releases": releases},
                )
                return {
                    "released": True,
                    "lot_id": lot_id,
                    "venue_id": venue_id,
                    "location_after": f"venue:{venue_id}",
                    "releases": releases,
                    "queued_evening_orders": queued_evening,
                }

            # No box: draw each age-category material from station stock.
            releases = []
            backorders = []
            for store_id in store_ids:
                age_category = age_requests[store_id]
                material = self._material_for_age(age_category)
                # Camp-total evidence may back joint draws. Prefer an
                # unattributed completion for this age category when present.
                backing = self.conn.execute(
                    """SELECT * FROM camp_completions
                       WHERE age_category=? ORDER BY
                         (store_id IS NULL) DESC, created_at LIMIT 1""",
                    (age_category,),
                ).fetchone()
                if backing is None:
                    raise EvidenceError(
                        "营地共领只能用已证合计条兑现；该适龄类别没有完成证据",
                        details={"age_category": age_category},
                    )
                try:
                    self._consume_stock(material["material_id"], 1)
                except StockError as exc:
                    backorders.append(
                        self._open_backorder(
                            completion_id=backing["completion_id"],
                            material_id=material["material_id"],
                            quantity=1,
                        )
                    )
                    continue
                disbursement_id = self._release_disbursement(
                    material_id=material["material_id"],
                    quantity=1,
                    mode="joint_camp",
                    store_id=None,
                    venue_id=venue_id,
                    completion_id=backing["completion_id"],
                    lot_id=None,
                    signed_by=signed_by,
                    evening_qualified=False,
                )
                releases.append(
                    {
                        "store_share_for": store_id,
                        "disbursement_id": disbursement_id,
                        "material_id": material["material_id"],
                    }
                )
            self._audit(
                "joint_disbursement_released",
                "camp",
                venue_id,
                {"releases": releases, "backorders": len(backorders)},
            )
            return {
                "released": True,
                "venue_id": venue_id,
                "releases": releases,
                "backorders": backorders,
            }

    # --------------------------------------------------------------- backorder

    def _open_backorder(
        self, *, completion_id: str, material_id: str, quantity: int
    ) -> dict[str, Any]:
        # The completion fact itself is never revoked; only material is owed.
        self.conn.execute(
            "UPDATE camp_completions SET fulfilment_state='backordered' WHERE completion_id=?",
            (completion_id,),
        )
        backorder_id = new_id("BACK")
        self.conn.execute(
            """INSERT INTO camp_backorders
               (backorder_id, completion_id, material_id, quantity, state,
                created_at)
               VALUES (?, ?, ?, ?, 'owed', ?)""",
            (backorder_id, completion_id, material_id, quantity, now_iso()),
        )
        return dict(
            self._row("camp_backorders", "backorder_id", backorder_id)
        )

    def fill_backorder(
        self, backorder_id: str, *, signed_by: str, mode: str = "per_store"
    ) -> dict[str, Any]:
        backorder = self._row("camp_backorders", "backorder_id", backorder_id)
        if backorder["state"] == "filled":
            raise ValidationError("backorder already filled")
        with self.lock, self.conn:
            self._consume_stock(backorder["material_id"], backorder["quantity"])
            completion = self._row(
                "camp_completions", "completion_id", backorder["completion_id"]
            )
            disbursement_id = self._release_disbursement(
                material_id=backorder["material_id"],
                quantity=backorder["quantity"],
                mode=mode,
                store_id=completion["store_id"],
                venue_id=None,
                completion_id=completion["completion_id"],
                lot_id=None,
                signed_by=signed_by,
                evening_qualified=False,
            )
            self.conn.execute(
                """UPDATE camp_backorders SET state='filled', filled_at=?,
                   disbursement_id=? WHERE backorder_id=?""",
                (now_iso(), disbursement_id, backorder_id),
            )
            self.conn.execute(
                "UPDATE camp_completions SET fulfilment_state='honored' WHERE completion_id=?",
                (completion["completion_id"],),
            )
            self._audit(
                "backorder_filled",
                "backorder",
                backorder_id,
                {"disbursement_id": disbursement_id},
            )
        return dict(self._row("camp_backorders", "backorder_id", backorder_id))

    # ------------------------------------------------------------- projections

    def claimant_receipt(self, completion_id: str) -> dict[str, Any]:
        """Local receipt kept by the claimant side (申领方自己的凭条).

        Carries the claimant-facing identifiers but no child identity, no
        secret, and no individual timestamp beyond the course's day bucket.
        """
        completion = self._row(
            "camp_completions", "completion_id", completion_id
        )
        course = self._row("camp_courses", "course_id", completion["course_id"])
        return {
            "receipt_type": "claimant_local_receipt",
            "completion_id": completion_id,
            "course_id": completion["course_id"],
            "store_id": completion["store_id"],
            "age_category": completion["age_category"],
            "age_category_only_day": completion["created_at"][:10],
            "fulfilment_state": completion["fulfilment_state"],
            "legacy_joint_camp_total": bool(course["legacy_joint"]),
        }

    def sponsor_view(self) -> dict[str, Any]:
        """Everything the sponsor is allowed to see.

        Must never carry ticket numbers, secrets, stub fingerprints, name
        lists, counter ids or individual timestamps. Aggregate counts and
        coarse day buckets only.
        """
        rows = self.conn.execute(
            """SELECT age_category,
                      COALESCE(store_id, '__camp_total__') AS bucket,
                      fulfilment_state,
                      substr(created_at, 1, 10) AS day,
                      COUNT(*) AS n
               FROM camp_completions
               GROUP BY age_category, bucket, fulfilment_state, day
               ORDER BY day, age_category, bucket"""
        ).fetchall()
        aggregates: list[dict[str, Any]] = [dict(r) for r in rows]

        forbidden_tokens: list[str] = []
        # Defensive scan: no row in this projection may embed an identifier.
        serialized = json.dumps(aggregates, ensure_ascii=False)
        for marker in ("stub", "secret", "ticket", "counter_id", "holder"):
            if marker in serialized:
                forbidden_tokens.append(marker)
        backorders = self.conn.execute(
            """SELECT material_id, COUNT(*) AS open_backorders,
                      SUM(quantity) AS owed_quantity
               FROM camp_backorders WHERE state='owed'
               GROUP BY material_id"""
        ).fetchall()
        return {
            "view": "sponsor_minimal",
            "completion_aggregates": aggregates,
            "open_backorders": [dict(r) for r in backorders],
            "privacy_check": {
                "forbidden_fields_present": forbidden_tokens,
                "clean": not forbidden_tokens,
            },
        }

    def get_training_state(self) -> dict[str, Any]:
        def all_of(table: str) -> list[dict[str, Any]]:
            return [dict(r) for r in self.conn.execute(f"SELECT * FROM {table}").fetchall()]

        completions = []
        for r in self.conn.execute(
            "SELECT * FROM camp_completions ORDER BY created_at"
        ).fetchall():
            item = dict(r)
            item.pop("stub_fingerprint", None)
            completions.append(item)
        nullifiers = [
            {
                "stub_id": r["stub_id"],
                "completion_id": r["completion_id"],
                "course_id": r["course_id"],
                "counter_id": r["counter_id"],
                "spent_day": r["spent_at"][:10],
                # Deliberately no stub_fingerprint in the broad read model.
            }
            for r in self.conn.execute(
                "SELECT * FROM camp_stub_nullifiers ORDER BY spent_at"
            ).fetchall()
        ]
        return {
            "stores": all_of("camp_stores"),
            "materials": all_of("camp_materials"),
            "stock_lots": [
                self.get_stock_lot(r["lot_id"])
                for r in self.conn.execute(
                    "SELECT lot_id FROM camp_stock_lots ORDER BY created_at"
                ).fetchall()
            ],
            "courses": [
                self.get_course(r["course_id"])
                for r in self.conn.execute(
                    "SELECT course_id FROM camp_courses ORDER BY created_at"
                ).fetchall()
            ],
            "completions": completions,
            "stub_nullifiers": nullifiers,
            "venue_commitments": all_of("camp_venue_commitments"),
            "disbursements": all_of("camp_disbursements"),
            "backorders": all_of("camp_backorders"),
            "sponsor_view": self.sponsor_view(),
        }
