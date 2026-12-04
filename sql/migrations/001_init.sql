-- 001_init: the full Stitch Intelligence schema as of Phase 3.5 (tenancy hardening).
--
-- Plain CREATE (no IF NOT EXISTS) on purpose: if an older, hand-built schema is still in
-- the database, this fails loudly instead of skipping tables and leaving them stale.
-- Reset first with sql/maintenance/reset_schema.sql.
--
-- dbmate runs each section in one transaction. Never edit this file once it has run on
-- Neon production: add a new numbered migration instead.

-- migrate:up

-- Least-privilege app role (Neon only). The backend connects as stitch_app, which may only
-- read and write rows; stitch_migrator (who runs these migrations) owns every table.
-- ALTER DEFAULT PRIVILEGES applies to tables/sequences this role creates from now on, so
-- later migrations need no GRANTs. Skipped where stitch_app doesn't exist (local Docker, CI).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stitch_app') THEN
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO stitch_app;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT USAGE, SELECT ON SEQUENCES TO stitch_app;
    END IF;
END
$$;

-- ============================================================
-- Organizations (tenants)
-- ============================================================
CREATE TABLE organizations (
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
CREATE TABLE users (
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
CREATE INDEX idx_users_org ON users (org_id);

CREATE TABLE refresh_tokens (
    id         SERIAL PRIMARY KEY,
    jti        TEXT UNIQUE NOT NULL,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    revoked    BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Invitations: the only way into an org. The raw token is shown once (in the invite link);
-- only its SHA-256 hex digest is stored, so a DB leak does not yield usable invites.
CREATE TABLE invitations (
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
CREATE INDEX idx_invitations_org ON invitations (org_id, created_at DESC);


-- ============================================================
-- Device provisioning tokens (single-use, short-lived)
-- ============================================================
CREATE TABLE provisioning_tokens (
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
CREATE TABLE machines (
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
CREATE INDEX idx_machines_org ON machines (org_id);


-- ============================================================
-- Devices — the ESP32 sensor hardware. A MAC belongs to exactly one org.
-- devices.machine_id is UNIQUE so a machine can have at most one active device.
-- MQTT passwords are NOT stored here: the broker (dynsec) is the only holder.
-- ============================================================
CREATE TABLE devices (
    id             SERIAL PRIMARY KEY,
    org_id         INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    device_mac     TEXT UNIQUE NOT NULL,
    device_name    TEXT,
    os_version     TEXT,
    machine_id     INTEGER UNIQUE REFERENCES machines(id) ON DELETE SET NULL,
    created_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_devices_org ON devices (org_id);


-- ============================================================
-- Lines — production lines. Machines are assembled into ordered stations.
-- ============================================================
CREATE TABLE lines (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT,
    created_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_lines_org ON lines (org_id);

-- UNIQUE(machine_id) → a machine can only sit on one line at a time.
-- UNIQUE(line_id, station_index) → no two stations share the same index.
-- Org is implied by the line; add_station checks line and machine share an org.
CREATE TABLE line_stations (
    id            SERIAL PRIMARY KEY,
    line_id       INTEGER NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    machine_id    INTEGER NOT NULL UNIQUE REFERENCES machines(id) ON DELETE CASCADE,
    station_index INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(line_id, station_index)
);
CREATE INDEX idx_line_stations_line ON line_stations (line_id, station_index);


-- ============================================================
-- Pieces — one row per completed (or abandoned) sewing cycle.
-- org_id, machine_id and line_id are SNAPSHOTTED at ingest time from the device's
-- current state. Pieces from a MAC with no devices row are dropped by the ingestor.
-- ============================================================
CREATE TABLE pieces (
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
    received_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_pieces_org_recv     ON pieces (org_id,     received_at DESC);
CREATE INDEX idx_pieces_device_recv  ON pieces (device_mac, received_at DESC);
CREATE INDEX idx_pieces_machine_recv ON pieces (machine_id, received_at DESC);
CREATE INDEX idx_pieces_line_recv    ON pieces (line_id,    received_at DESC);


-- migrate:down
-- DESTRUCTIVE: drops every table and all data. Only for CI's rollback test or a dev DB.
DROP TABLE pieces;
DROP TABLE line_stations;
DROP TABLE lines;
DROP TABLE devices;
DROP TABLE machines;
DROP TABLE provisioning_tokens;
DROP TABLE invitations;
DROP TABLE refresh_tokens;
DROP TABLE users;
DROP TABLE organizations;
