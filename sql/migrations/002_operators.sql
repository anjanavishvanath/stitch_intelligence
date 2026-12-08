-- 002_operators: Phase 3.4, operators + NFC badge attribution.
--
-- Additive only (new table, two nullable columns, indexes), so it is safe to run while the
-- previous backend is live: that backend never reads the new columns.
-- stitch_app gets DML on the new table through the default privileges set in 001_init.

-- migrate:up

-- Operators belong to one org. badge_uid is the NFC card UID as uppercase hex with no
-- separators (4, 7 or 10 byte UIDs = 8, 14 or 20 chars). An operator is never hard-deleted
-- once they have pieces; deactivate instead (active = false).
CREATE TABLE operators (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL,
    employee_code TEXT,
    badge_uid     TEXT,
    active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT operators_badge_uid_format CHECK (badge_uid ~ '^[0-9A-F]{8,20}$')
);
CREATE INDEX idx_operators_org ON operators (org_id);
-- One ACTIVE holder per badge per org. A deactivated operator's badge can be reissued, and
-- the same physical badge may exist in two orgs. The ingestor's lookup uses the same predicate.
CREATE UNIQUE INDEX uq_operators_org_badge_active
    ON operators (org_id, badge_uid) WHERE active AND badge_uid IS NOT NULL;

-- Snapshot at ingest: operator_id is resolved from the badge when the piece arrives and is
-- never re-joined later. operator_badge_uid keeps the raw badge (also for unknown badges).
ALTER TABLE pieces
    ADD COLUMN operator_id        INTEGER REFERENCES operators(id) ON DELETE SET NULL,
    ADD COLUMN operator_badge_uid TEXT;
CREATE INDEX idx_pieces_operator_recv ON pieces (operator_id, received_at DESC);


-- migrate:down
DROP INDEX idx_pieces_operator_recv;
ALTER TABLE pieces DROP COLUMN operator_badge_uid, DROP COLUMN operator_id;
DROP TABLE operators;
