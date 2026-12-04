"""SQLite persistence for the children training-camp evidence/material domain.

This schema is deliberately separate from the scratch-coupon tables in
``store.py``: the coupon side tracks provenance and one-time secret
redemption, while the training side tracks *verifiable course completion* and
the next round of teaching materials.

The persistence guarantee that matters is the same as for coupon redemption:
a redemption stub (the unique "fulfilment slip") can produce at most one unit
of completion, across every counter, and that survives a process restart.
"""
from __future__ import annotations

TRAINING_SCHEMA = """
CREATE TABLE IF NOT EXISTS camp_stores (
  store_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_materials (
  material_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  age_category TEXT NOT NULL,
  -- Physical units currently held at the supply station for this material.
  on_hand INTEGER NOT NULL DEFAULT 0 CHECK(on_hand >= 0),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_stock_lots (
  lot_id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  -- A single public box may hold several separable categories; lot contents
  -- are rows in camp_stock_lot_items below.
  separable INTEGER NOT NULL DEFAULT 0,
  location TEXT NOT NULL DEFAULT 'station',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_stock_lot_items (
  lot_id TEXT NOT NULL REFERENCES camp_stock_lots(lot_id),
  material_id TEXT NOT NULL REFERENCES camp_materials(material_id),
  quantity INTEGER NOT NULL CHECK(quantity > 0),
  PRIMARY KEY (lot_id, material_id)
);

CREATE TABLE IF NOT EXISTS camp_courses (
  course_id TEXT PRIMARY KEY,
  -- NULL means an old joint-teaching record whose actual provider cannot be
  -- determined. Such a course may only ever contribute the camp total.
  store_id TEXT REFERENCES camp_stores(store_id),
  age_category TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  legacy_joint INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_completions (
  completion_id TEXT PRIMARY KEY,
  course_id TEXT NOT NULL REFERENCES camp_courses(course_id),
  -- Denormalized attribution copied from the course; NULL for camp-only totals.
  store_id TEXT,
  age_category TEXT NOT NULL,
  -- One real settlement per course: a retried course number is a different
  -- course, but a reused slip inside the same course cannot add a second row.
  quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity >= 1),
  -- Evidence bundle links. A completion requires all three facts.
  settlement_ref TEXT NOT NULL,
  redemption_stub_id TEXT NOT NULL,
  stub_fingerprint TEXT NOT NULL,
  counter_receipt_ref TEXT NOT NULL,
  teacher_signature_ref TEXT NOT NULL,
  -- 'honored' materials were physically handed over; 'backordered' completion
  -- still stands as a fact but the material is owed (现物欠领).
  fulfilment_state TEXT NOT NULL DEFAULT 'honored',
  created_at TEXT NOT NULL,
  UNIQUE(course_id)
);

-- The nullifier: one fulfilment slip may be spent at most once camp-wide.
CREATE TABLE IF NOT EXISTS camp_stub_nullifiers (
  stub_fingerprint TEXT PRIMARY KEY,
  stub_id TEXT NOT NULL,
  completion_id TEXT NOT NULL REFERENCES camp_completions(completion_id),
  course_id TEXT NOT NULL,
  counter_id TEXT NOT NULL,
  spent_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_venue_commitments (
  commitment_id TEXT PRIMARY KEY,
  venue_id TEXT NOT NULL,
  store_id TEXT NOT NULL REFERENCES camp_stores(store_id),
  week TEXT NOT NULL,
  -- A commitment is a promise to run the next session at this shared venue.
  signed_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(venue_id, store_id, week)
);

CREATE TABLE IF NOT EXISTS camp_disbursements (
  disbursement_id TEXT PRIMARY KEY,
  material_id TEXT NOT NULL REFERENCES camp_materials(material_id),
  quantity INTEGER NOT NULL CHECK(quantity > 0),
  mode TEXT NOT NULL CHECK(mode IN ('per_store', 'joint_camp')),
  -- Per-store: the single attributable store. Joint: NULL, materials go to the
  -- shared venue and are co-signed.
  store_id TEXT REFERENCES camp_stores(store_id),
  venue_id TEXT,
  completion_id TEXT REFERENCES camp_completions(completion_id),
  lot_id TEXT REFERENCES camp_stock_lots(lot_id),
  signed_by TEXT NOT NULL,
  -- Evening-shift receipts carry a separate signing qualification; a normal
  -- per-store order and a qualified evening order are different queues.
  evening_qualified INTEGER NOT NULL DEFAULT 0,
  queue_state TEXT NOT NULL DEFAULT 'released',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS camp_backorders (
  backorder_id TEXT PRIMARY KEY,
  completion_id TEXT NOT NULL REFERENCES camp_completions(completion_id),
  material_id TEXT NOT NULL REFERENCES camp_materials(material_id),
  quantity INTEGER NOT NULL CHECK(quantity > 0),
  state TEXT NOT NULL DEFAULT 'owed' CHECK(state IN ('owed', 'filled')),
  created_at TEXT NOT NULL,
  filled_at TEXT,
  disbursement_id TEXT REFERENCES camp_disbursements(disbursement_id)
);

CREATE INDEX IF NOT EXISTS idx_camp_completions_store
  ON camp_completions(store_id);
CREATE INDEX IF NOT EXISTS idx_camp_completions_state
  ON camp_completions(fulfilment_state);
CREATE INDEX IF NOT EXISTS idx_camp_disbursements_mode
  ON camp_disbursements(mode);
"""
