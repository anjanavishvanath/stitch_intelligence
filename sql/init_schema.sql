-- Stitch Intelligence schema (plain Postgres, Neon compatible).
--
-- Tenancy: every org-owned row carries an integer org_id FK to organizations.
-- Organizations are created by a platform admin; users join only through invitations.
-- See CLAUDE.md "Org scoping" for the rules.
--
-- NOTE: TimescaleDB extension removed for Neon compatibility.
--
-- SNAPSHOT, NOT THE SOURCE OF TRUTH FOR NEON. Neon is changed only by the dbmate
-- migrations in sql/migrations/, run by GitHub Actions (.github/workflows/db-migrations.yml).
-- This file is the full current schema, loaded by local Docker Compose on first start.
-- Update it in the same PR as every migration. CI rebuilds the schema both ways and fails
-- if they differ, so add new columns at the END of their CREATE TABLE here, where
-- ALTER TABLE ... ADD COLUMN puts them.


-- ============================================================
-- Organizations (tenants)
-- ============================================================
CREATE TABLE IF NOT EXISTS organizations (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    slug        TEXT NOT NULL UNIQUE,                 -- lowercase, url-safe; display/lookup only, never used for scoping
    timezone    TEXT NOT NULL DEFAULT 'Asia/Colombo', -- IANA name; used for "today" / hourly bucketing
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- Auth + accounts
-- ============================================================
-- org_id is NULL only for platform admins (is_platform_admin = TRUE), who sit outside every org.
CREATE TABLE IF NOT EXISTS users (
    id                SERIAL PRIMARY KEY,
    username          TEXT NOT NULL,
    email             TEXT NOT NULL UNIQUE,              -- stored lowercased
    password_hash     TEXT NOT NULL,
    org_id            INTEGER REFERENCES organizations(id) ON DELETE CASCADE,
    role              TEXT NOT NULL CHECK (role IN ('admin', 'supervisor', 'viewer')),
    is_platform_admin BOOLEAN NOT NULL DEFAULT FALSE,
    active            BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (is_platform_admin OR org_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_users_org ON users (org_id);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id         SERIAL PRIMARY KEY,
    jti        TEXT UNIQUE NOT NULL,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    revoked    BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Invitations: the only way into an org. The raw token is shown once (in the invite link);
-- only its SHA-256 hex digest is stored, so a DB leak does not yield usable invites.
CREATE TABLE IF NOT EXISTS invitations (
    id          SERIAL PRIMARY KEY,
    org_id      INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email       TEXT NOT NULL,                          -- stored lowercased; must match at accept time
    role        TEXT NOT NULL CHECK (role IN ('admin', 'supervisor', 'viewer')),
    token_hash  TEXT NOT NULL UNIQUE,
    invited_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    revoked_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_invitations_org ON invitations (org_id, created_at DESC);


-- ============================================================
-- Device provisioning tokens (single-use, short-lived)
-- ============================================================
CREATE TABLE IF NOT EXISTS provisioning_tokens (
    id            SERIAL PRIMARY KEY,
    slpt_value    TEXT UNIQUE NOT NULL,
    org_id        INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    enrollment_id TEXT NOT NULL,        -- MAC address
    expires_at    TIMESTAMPTZ NOT NULL,
    is_used       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- Machines — the physical sewing machines. Persistent identity.
-- ============================================================
CREATE TABLE IF NOT EXISTS machines (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,               -- e.g. "Station 3 Overlock"
    model         TEXT,                        -- e.g. "Juki DDL-8700"
    serial_number TEXT,
    description   TEXT,
    max_rpm       INTEGER NOT NULL DEFAULT 0,
    created_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_machines_org ON machines (org_id);


-- ============================================================
-- Devices — the ESP32 sensor hardware. A MAC belongs to exactly one org.
-- devices.machine_id is UNIQUE so a machine can have at most one active device.
-- MQTT passwords are NOT stored here: the broker (dynsec) is the only holder.
-- ============================================================
CREATE TABLE IF NOT EXISTS devices (
    id             SERIAL PRIMARY KEY,
    org_id         INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    device_mac     TEXT UNIQUE NOT NULL,
    device_name    TEXT,
    os_version     TEXT,
    machine_id     INTEGER UNIQUE REFERENCES machines(id) ON DELETE SET NULL,
    created_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_devices_org ON devices (org_id);


-- ============================================================
-- Lines — production lines. Machines are assembled into ordered stations.
-- ============================================================
CREATE TABLE IF NOT EXISTS lines (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT,
    created_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lines_org ON lines (org_id);

-- UNIQUE(machine_id) → a machine can only sit on one line at a time.
-- UNIQUE(line_id, station_index) → no two stations share the same index.
-- Org is implied by the line; add_station checks line and machine share an org.
CREATE TABLE IF NOT EXISTS line_stations (
    id            SERIAL PRIMARY KEY,
    line_id       INTEGER NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    machine_id    INTEGER NOT NULL UNIQUE REFERENCES machines(id) ON DELETE CASCADE,
    station_index INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(line_id, station_index)
);
CREATE INDEX IF NOT EXISTS idx_line_stations_line ON line_stations (line_id, station_index);


-- ============================================================
-- Operators (Phase 3.4) - people who sew, identified by an NFC badge.
-- badge_uid: uppercase hex, no separators. One ACTIVE holder per badge per org;
-- deactivate instead of deleting so past pieces keep their operator.
-- ============================================================
CREATE TABLE IF NOT EXISTS operators (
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
CREATE INDEX IF NOT EXISTS idx_operators_org ON operators (org_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_operators_org_badge_active
    ON operators (org_id, badge_uid) WHERE active AND badge_uid IS NOT NULL;


-- ============================================================
-- Standard times (Phase 4.1, migration 005). Must come before pieces (FKs).
-- styles = garment style; style_operations = its operation bulletin with the standard time
-- per piece; line_style_runs = which style a line runs since when (one open run per line);
-- station_operations = which operation a station does for a style.
-- ============================================================
CREATE TABLE IF NOT EXISTS styles (
    id          SERIAL      PRIMARY KEY,
    org_id      INTEGER     NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    code        TEXT        NOT NULL,
    name        TEXT,
    active      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_by  INTEGER     REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_styles_org_code UNIQUE (org_id, code)
);

CREATE TABLE IF NOT EXISTS style_operations (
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
CREATE INDEX IF NOT EXISTS idx_style_operations_style ON style_operations (style_id, seq);

CREATE TABLE IF NOT EXISTS line_style_runs (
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
CREATE UNIQUE INDEX IF NOT EXISTS uq_line_style_runs_open ON line_style_runs (line_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_line_style_runs_line ON line_style_runs (line_id, started_at DESC);

CREATE TABLE IF NOT EXISTS station_operations (
    org_id          INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    line_station_id INTEGER NOT NULL REFERENCES line_stations(id) ON DELETE CASCADE,
    style_id        INTEGER NOT NULL REFERENCES styles(id) ON DELETE CASCADE,
    operation_id    INTEGER NOT NULL REFERENCES style_operations(id) ON DELETE CASCADE,
    PRIMARY KEY (line_station_id, style_id)
);


-- ============================================================
-- Pieces — one row per completed (or abandoned) sewing cycle.
-- org_id, machine_id, line_id and operator_id are SNAPSHOTTED at ingest time from the device's
-- current state. Pieces from a MAC with no devices row are dropped by the ingestor.
-- ============================================================
CREATE TABLE IF NOT EXISTS pieces (
    id                    BIGSERIAL PRIMARY KEY,
    org_id                INTEGER   NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    device_mac            TEXT      NOT NULL,
    machine_id            INTEGER   REFERENCES machines(id) ON DELETE SET NULL,
    line_id               INTEGER   REFERENCES lines(id)    ON DELETE SET NULL,
    piece_seq             INTEGER,
    piece_started_at_ms   BIGINT,
    piece_completed_at_ms BIGINT,
    idle_before_ms        INTEGER,
    total_cycle_time_ms   INTEGER,
    total_stitching_ms    INTEGER,
    total_adjustment_ms   INTEGER,
    total_stitches        INTEGER,
    avg_stitch_hz         REAL,
    adjustment_count      INTEGER,
    trim_and_wipe_time_ms INTEGER,
    status                TEXT,
    segments              JSONB,
    received_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    operator_id           INTEGER   REFERENCES operators(id) ON DELETE SET NULL,  -- snapshot at ingest (Phase 3.4)
    operator_badge_uid    TEXT,                                                  -- raw badge from the piece JSON
    boot_id               BIGINT,                         -- random per device boot (003); NULL from older firmware
    ingested_at           TIMESTAMPTZ DEFAULT now(),      -- when the row was written; received_at = estimated completion time
    style_id              INTEGER REFERENCES styles(id)           ON DELETE SET NULL,  -- snapshot at ingest (005)
    operation_id          INTEGER REFERENCES style_operations(id) ON DELETE SET NULL,  -- snapshot at ingest (005)
    standard_time_ms      INTEGER                         -- standard of that operation when the piece was sewn; NULL = none
);
CREATE INDEX IF NOT EXISTS idx_pieces_org_recv     ON pieces (org_id,     received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_device_recv  ON pieces (device_mac, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_machine_recv ON pieces (machine_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_line_recv    ON pieces (line_id,    received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_operator_recv ON pieces (operator_id, received_at DESC);
-- Idempotent ingest (003): one row per (device, boot, seq). Partial, so older firmware is unaffected.
CREATE UNIQUE INDEX IF NOT EXISTS uq_pieces_device_boot_seq
    ON pieces (device_mac, boot_id, piece_seq) WHERE boot_id IS NOT NULL;

-- ============================================================
-- Operator sessions (Phase 4.0, migration 004) - one row per badge login on a device.
-- org_id, machine_id, line_id, operator_id SNAPSHOTTED at login. ended_at NULL = still
-- logged in; at most one open session per device. (device_mac, boot_id, login_seq) makes
-- ingest idempotent. Attended time = sum of sessions (denominator for efficiency).
-- ============================================================
CREATE TABLE IF NOT EXISTS operator_sessions (
    id                 BIGSERIAL   PRIMARY KEY,
    org_id             INTEGER     NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    device_mac         TEXT        NOT NULL,
    boot_id            BIGINT      NOT NULL,
    login_seq          INTEGER     NOT NULL,
    machine_id         INTEGER     REFERENCES machines(id)  ON DELETE SET NULL,
    line_id            INTEGER     REFERENCES lines(id)     ON DELETE SET NULL,
    operator_id        INTEGER     REFERENCES operators(id) ON DELETE SET NULL,
    operator_badge_uid TEXT        NOT NULL,
    started_at         TIMESTAMPTZ NOT NULL,
    ended_at           TIMESTAMPTZ,
    end_reason         TEXT,
    ingested_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_operator_sessions_login UNIQUE (device_mac, boot_id, login_seq),
    CONSTRAINT ck_operator_sessions_reason
        CHECK (end_reason IN ('button', 'idle', 'replaced', 'reboot', 'other')),
    CONSTRAINT ck_operator_sessions_ended
        CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
    CONSTRAINT ck_operator_sessions_order
        CHECK (ended_at IS NULL OR ended_at >= started_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_operator_sessions_open
    ON operator_sessions (device_mac) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_operator_sessions_operator
    ON operator_sessions (org_id, operator_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_operator_sessions_machine
    ON operator_sessions (org_id, machine_id, started_at DESC);
