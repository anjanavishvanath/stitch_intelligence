-- 004_operator_sessions: Phase 4.0, operator login/logout history per device.
--
-- One row per badge login on a device. Firmware sends boot/login/logout events on
-- stitch/device/<MAC>/sessions; the ingestor inserts a row on login and sets ended_at on
-- logout (or when a later login / a reboot shows the session is over). Attended time =
-- sum of sessions, the denominator for operator efficiency.
--
-- Snapshot pattern: org_id, machine_id, line_id and operator_id are copied from the device's
-- state at login, never joined live. operator_id is NULL when nobody held the badge then;
-- registering the badge later back-fills it (same rule as pieces).
--
-- Idempotent: a login is identified by (device_mac, boot_id, login_seq); a logout only
-- touches a session that is still open. At most one open session per device.
--
-- New table only, so it is safe while the previous backend is running. Default privileges
-- from 001 already give stitch_app DML on it and its sequence.

-- migrate:up
CREATE TABLE operator_sessions (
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
CREATE UNIQUE INDEX uq_operator_sessions_open
    ON operator_sessions (device_mac) WHERE ended_at IS NULL;
CREATE INDEX idx_operator_sessions_operator
    ON operator_sessions (org_id, operator_id, started_at DESC);
CREATE INDEX idx_operator_sessions_machine
    ON operator_sessions (org_id, machine_id, started_at DESC);


-- migrate:down
DROP TABLE operator_sessions;
