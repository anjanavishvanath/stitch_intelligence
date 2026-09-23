-- NOTE: TimescaleDB extension removed for Neon compatibility.
-- When telemetry ingestion needs hypertables, migrate to Timescale Cloud
-- or self-hosted TimescaleDB and re-add: CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;


-- ============================================================
-- Auth + accounts
-- ============================================================
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    organization TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id SERIAL PRIMARY KEY,
    jti TEXT UNIQUE NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    revoked BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- ============================================================
-- Device provisioning tokens (single-use, short-lived)
-- ============================================================
CREATE TABLE IF NOT EXISTS provisioning_tokens(
    id SERIAL PRIMARY KEY,
    slpt_value TEXT UNIQUE NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    enrollment_id TEXT NOT NULL,        -- MAC address
    expires_at TIMESTAMPTZ,
    is_used BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- Machines — the physical sewing machines. Persistent identity.
-- Sensor devices are attached to (paired with) machines and can be swapped;
-- machine records outlive any single device.
-- ============================================================
CREATE TABLE IF NOT EXISTS machines (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL,               -- e.g. "Station 3 Overlock"
    model         TEXT,                        -- e.g. "Juki DDL-8700"
    serial_number TEXT,                        -- factory serial, optional
    description   TEXT,                        -- notes
    max_rpm       INTEGER NOT NULL DEFAULT 0,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    organization  TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_machines_org ON machines (organization);


-- ============================================================
-- Devices — the ESP32 sensor hardware. Each optionally paired with one machine.
-- devices.machine_id is UNIQUE so a machine can have at most one active device.
-- ============================================================
CREATE TABLE IF NOT EXISTS devices (
    id             SERIAL PRIMARY KEY,
    device_mac     TEXT UNIQUE NOT NULL,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_name    TEXT,
    os_version     TEXT,
    mqtt_password  TEXT NOT NULL,
    machine_id     INTEGER UNIQUE REFERENCES machines(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_devices_machine ON devices (machine_id);


-- ============================================================
-- Lines — production lines. Machines are assembled into ordered stations.
-- ============================================================
CREATE TABLE IF NOT EXISTS lines (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT,
    organization  TEXT NOT NULL,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lines_org ON lines (organization);

-- ============================================================
-- Line stations — ordered slots on a line.
-- UNIQUE(machine_id) → a machine can only sit on one line at a time.
-- UNIQUE(line_id, station_index) → no two stations share the same index.
-- ============================================================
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
-- Pieces — one row per completed (or abandoned) sewing cycle.
-- machine_id AND line_id are SNAPSHOTTED at ingest time so historical rows
-- stay attributed to the machine + line they were produced on, even if the
-- device gets re-paired or the machine moves lines later.
-- ============================================================
CREATE TABLE IF NOT EXISTS pieces (
    id                    BIGSERIAL PRIMARY KEY,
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
CREATE INDEX IF NOT EXISTS idx_pieces_device_recv  ON pieces (device_mac, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_machine_recv ON pieces (machine_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_pieces_line_recv    ON pieces (line_id,    received_at DESC);
