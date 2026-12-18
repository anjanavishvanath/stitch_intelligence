-- 003_piece_idempotency: data integrity before Phase 4.
--
-- Firmware that sends `boot_id` (random per boot) gets idempotent ingest: the unique key is
-- (device_mac, boot_id, piece_seq), and the ingestor inserts with ON CONFLICT DO NOTHING, so a
-- QoS 1 redelivery or a firmware resend never makes a second row. The index is partial, so
-- existing rows and pieces from older firmware (boot_id NULL) are never part of it.
--
-- received_at keeps being the time axis every query uses. From now on it is the best estimate
-- of when the piece was completed (backdated by the piece's age when firmware sends
-- `sent_at_ms`); ingested_at is when the row was actually written.
--
-- Additive only, safe while the previous backend is live (it never reads the new columns).
-- ingested_at gets its default in a separate statement on purpose: ADD COLUMN ... DEFAULT now()
-- would stamp every existing row with the migration time. Old rows keep NULL.
-- The index build briefly blocks inserts (no CONCURRENTLY inside dbmate's transaction); on the
-- current pieces table that is well under a second and the ingestor just waits.

-- migrate:up
ALTER TABLE pieces
    ADD COLUMN boot_id     BIGINT,
    ADD COLUMN ingested_at TIMESTAMPTZ;
ALTER TABLE pieces ALTER COLUMN ingested_at SET DEFAULT now();
CREATE UNIQUE INDEX uq_pieces_device_boot_seq
    ON pieces (device_mac, boot_id, piece_seq)
    WHERE boot_id IS NOT NULL;


-- migrate:down
DROP INDEX uq_pieces_device_boot_seq;
ALTER TABLE pieces DROP COLUMN ingested_at, DROP COLUMN boot_id;
