-- 005_standard_times: Phase 4.1, standard times per garment style and operation.
--
-- styles            a garment style (SKU / order), e.g. "PO-4471 polo"
-- style_operations  its operation bulletin: one row per operation with the standard time
--                   per piece (SMV, stored in ms). Deactivated, not deleted, once pieces use it.
-- line_style_runs   which style a line runs and since when; at most one open run per line
-- station_operations which operation a station does for a style (kept per style, so going
--                   back to a style restores the mapping)
--
-- pieces gets style_id, operation_id and standard_time_ms, SNAPSHOTTED at ingest from the run
-- covering the piece's time + the station's mapping. A later edit of a standard therefore
-- only affects new pieces. NULL = no standard (machine not on a line, no style, unmapped).
--
-- Expand-only: new tables + nullable columns without defaults (catalog-only in PG 16, no
-- rewrite of pieces). The running backend never reads them. Default privileges from 001
-- give stitch_app DML on the new tables and sequences.

-- migrate:up
CREATE TABLE styles (
    id          SERIAL      PRIMARY KEY,
    org_id      INTEGER     NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    code        TEXT        NOT NULL,
    name        TEXT,
    active      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_by  INTEGER     REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_styles_org_code UNIQUE (org_id, code)
);

CREATE TABLE style_operations (
    id               SERIAL      PRIMARY KEY,
    org_id           INTEGER     NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    style_id         INTEGER     NOT NULL REFERENCES styles(id) ON DELETE CASCADE,
    seq              INTEGER     NOT NULL,
    name             TEXT        NOT NULL,
    standard_time_ms INTEGER     NOT NULL,
    active           BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_style_operations_std CHECK (standard_time_ms BETWEEN 1 AND 3600000)
);
CREATE INDEX idx_style_operations_style ON style_operations (style_id, seq);

CREATE TABLE line_style_runs (
    id          BIGSERIAL   PRIMARY KEY,
    org_id      INTEGER     NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    line_id     INTEGER     NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    style_id    INTEGER     NOT NULL REFERENCES styles(id),
    started_at  TIMESTAMPTZ NOT NULL,
    ended_at    TIMESTAMPTZ,
    created_by  INTEGER     REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_line_style_runs_order CHECK (ended_at IS NULL OR ended_at >= started_at)
);
CREATE UNIQUE INDEX uq_line_style_runs_open ON line_style_runs (line_id) WHERE ended_at IS NULL;
CREATE INDEX idx_line_style_runs_line ON line_style_runs (line_id, started_at DESC);

CREATE TABLE station_operations (
    org_id          INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    line_station_id INTEGER NOT NULL REFERENCES line_stations(id) ON DELETE CASCADE,
    style_id        INTEGER NOT NULL REFERENCES styles(id) ON DELETE CASCADE,
    operation_id    INTEGER NOT NULL REFERENCES style_operations(id) ON DELETE CASCADE,
    PRIMARY KEY (line_station_id, style_id)
);

ALTER TABLE pieces
    ADD COLUMN style_id         INTEGER REFERENCES styles(id)           ON DELETE SET NULL,
    ADD COLUMN operation_id     INTEGER REFERENCES style_operations(id) ON DELETE SET NULL,
    ADD COLUMN standard_time_ms INTEGER;


-- migrate:down
ALTER TABLE pieces DROP COLUMN standard_time_ms, DROP COLUMN operation_id, DROP COLUMN style_id;
DROP TABLE station_operations;
DROP TABLE line_style_runs;
DROP TABLE style_operations;
DROP TABLE styles;
