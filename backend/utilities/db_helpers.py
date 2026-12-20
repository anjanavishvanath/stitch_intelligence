"""All database access for the API and the ingestor.

Tenancy rule: every function that touches org-owned data takes an `org_id` and filters on it.
The org_id always comes from the caller's verified JWT (see auth_helpers.org_required) or,
in the ingestor, from the device row - never from a request body.

"Today" is the calendar day in the organization's timezone (organizations.timezone).
Day filters are written as `received_at >= <day start>` so they can use the
(…, received_at DESC) indexes; never cast the column (`received_at::date`).
"""

import json
import os
from datetime import timedelta
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from .badge_uid import normalize_badge_uid

DATABASE_URL = str(os.getenv("DATABASE_URL"))

engine = create_engine(DATABASE_URL, echo=False, future=True, pool_pre_ping=True)

# Start of "today" in the org's local timezone, as a timestamptz. Uncorrelated scalar
# subquery: Postgres evaluates it once per statement, so the predicate stays index-friendly.
DAY_START_SQL = """(
    SELECT date_trunc('day', now() AT TIME ZONE timezone) AT TIME ZONE timezone
    FROM organizations WHERE id = :org_id
)"""

ORG_TZ_SQL = "(SELECT timezone FROM organizations WHERE id = :org_id)"

ROLES = ("admin", "supervisor", "viewer")

# A machine's "current operator" is the operator of its latest piece if that piece arrived
# within this many minutes (matches the firmware's idle auto-logout).
CURRENT_OPERATOR_WINDOW_MIN = 30


def _iso(ts):
    return ts.isoformat() if ts else None


def _f(v):
    return float(v) if v is not None else None


# ============================================================
# Organizations
# ============================================================
def create_organization(name: str, slug: str, timezone: str) -> dict | None:
    """Create an org. Returns None if the slug is taken."""
    try:
        with engine.begin() as conn:
            row = conn.execute(text('''
                INSERT INTO organizations (name, slug, timezone)
                VALUES (:name, :slug, :timezone)
                RETURNING id, name, slug, timezone, created_at
            '''), {"name": name, "slug": slug, "timezone": timezone}).fetchone()
    except IntegrityError:
        return None
    return {"id": row.id, "name": row.name, "slug": row.slug,
            "timezone": row.timezone, "created_at": _iso(row.created_at)}


def is_valid_timezone(tz: str) -> bool:
    """True if Postgres knows this IANA timezone name."""
    with engine.connect() as conn:
        return conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = :tz)"),
                            {"tz": tz}).scalar()


def get_organization(org_id: int) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, name, slug, timezone, created_at FROM organizations WHERE id = :id"
        ), {"id": org_id}).fetchone()
    if row is None:
        return None
    return {"id": row.id, "name": row.name, "slug": row.slug,
            "timezone": row.timezone, "created_at": _iso(row.created_at)}


def list_organizations() -> list:
    """Platform-admin view: every org with user + device counts."""
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT o.id, o.name, o.slug, o.timezone, o.created_at,
                   (SELECT COUNT(*) FROM users   u WHERE u.org_id = o.id AND u.active) AS user_count,
                   (SELECT COUNT(*) FROM devices d WHERE d.org_id = o.id)             AS device_count,
                   (SELECT COUNT(*) FROM invitations i
                     WHERE i.org_id = o.id AND i.accepted_at IS NULL
                       AND i.revoked_at IS NULL AND i.expires_at > now())            AS pending_invites
            FROM organizations o
            ORDER BY o.created_at DESC
        ''')).fetchall()
    return [{
        "id": r.id, "name": r.name, "slug": r.slug, "timezone": r.timezone,
        "created_at": _iso(r.created_at),
        "user_count": int(r.user_count), "device_count": int(r.device_count),
        "pending_invites": int(r.pending_invites),
    } for r in rows]


# ============================================================
# Users
# ============================================================
_USER_COLS = "id, username, email, password_hash, org_id, role, is_platform_admin, active"


def _user_row(r) -> dict:
    return {
        "id": r.id, "username": r.username, "email": r.email,
        "password_hash": r.password_hash, "org_id": r.org_id, "role": r.role,
        "is_platform_admin": r.is_platform_admin, "active": r.active,
    }


def get_user_by_email(email: str) -> dict | None:
    with engine.connect() as conn:
        r = conn.execute(text(f"SELECT {_USER_COLS} FROM users WHERE email = :email"),
                         {"email": email.strip().lower()}).fetchone()
    return _user_row(r) if r else None


def get_user_by_id(user_id: int) -> dict | None:
    with engine.connect() as conn:
        r = conn.execute(text(f"SELECT {_USER_COLS} FROM users WHERE id = :id"),
                         {"id": user_id}).fetchone()
    return _user_row(r) if r else None


def insert_platform_admin(username: str, email: str, password_hash: str) -> int:
    """Only called from scripts/create_platform_admin.py - never from an HTTP route."""
    with engine.begin() as conn:
        return conn.execute(text('''
            INSERT INTO users (username, email, password_hash, org_id, role, is_platform_admin)
            VALUES (:username, :email, :password_hash, NULL, 'admin', TRUE)
            RETURNING id
        '''), {"username": username, "email": email.strip().lower(),
               "password_hash": password_hash}).scalar()


def list_org_users(org_id: int) -> list:
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT id, username, email, role, active, created_at
            FROM users
            WHERE org_id = :org_id
            ORDER BY created_at ASC
        '''), {"org_id": org_id}).fetchall()
    return [{"id": r.id, "username": r.username, "email": r.email, "role": r.role,
             "active": r.active, "created_at": _iso(r.created_at)} for r in rows]


def update_org_user(org_id: int, user_id: int, role: str | None, active: bool | None) -> tuple[bool, str]:
    """Change a user's role and/or active flag inside one org.

    Refuses any change that would leave the org with no active admin. Deactivating a user
    also revokes all their refresh tokens so they are logged out within one access-token lifetime.
    """
    with engine.begin() as conn:
        # Lock the org's admin rows so two concurrent demotions can't both pass the check.
        conn.execute(text("SELECT id FROM users WHERE org_id = :org_id AND role = 'admin' FOR UPDATE"),
                     {"org_id": org_id})
        target = conn.execute(text(
            "SELECT id, role, active FROM users WHERE id = :uid AND org_id = :org_id"
        ), {"uid": user_id, "org_id": org_id}).fetchone()
        if target is None:
            return False, "User not found"

        new_role = role if role is not None else target.role
        new_active = active if active is not None else target.active

        if target.role == "admin" and target.active and (new_role != "admin" or not new_active):
            remaining = conn.execute(text('''
                SELECT COUNT(*) FROM users
                WHERE org_id = :org_id AND role = 'admin' AND active AND id <> :uid
            '''), {"org_id": org_id, "uid": user_id}).scalar()
            if remaining == 0:
                return False, "An organization needs at least one active admin"

        conn.execute(text(
            "UPDATE users SET role = :role, active = :active WHERE id = :uid AND org_id = :org_id"
        ), {"role": new_role, "active": new_active, "uid": user_id, "org_id": org_id})
        if not new_active:
            conn.execute(text("UPDATE refresh_tokens SET revoked = TRUE WHERE user_id = :uid"),
                         {"uid": user_id})
    return True, "updated"


# ============================================================
# Invitations
# ============================================================
def create_invitation(org_id: int, email: str, role: str, token_hash: str,
                      invited_by: int | None, expires_at) -> dict:
    with engine.begin() as conn:
        r = conn.execute(text('''
            INSERT INTO invitations (org_id, email, role, token_hash, invited_by, expires_at)
            VALUES (:org_id, :email, :role, :token_hash, :invited_by, :expires_at)
            RETURNING id, email, role, expires_at, created_at
        '''), {"org_id": org_id, "email": email.strip().lower(), "role": role,
               "token_hash": token_hash, "invited_by": invited_by,
               "expires_at": expires_at}).fetchone()
    return {"id": r.id, "email": r.email, "role": r.role,
            "expires_at": _iso(r.expires_at), "created_at": _iso(r.created_at)}


def list_invitations(org_id: int) -> list:
    """Pending + recent invites for an org. Never returns token hashes."""
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT id, email, role, expires_at, accepted_at, revoked_at, created_at
            FROM invitations
            WHERE org_id = :org_id
            ORDER BY created_at DESC
            LIMIT 100
        '''), {"org_id": org_id}).fetchall()
    out = []
    for r in rows:
        if r.accepted_at:
            status = "accepted"
        elif r.revoked_at:
            status = "revoked"
        else:
            status = "pending"
        out.append({"id": r.id, "email": r.email, "role": r.role, "status": status,
                    "expires_at": _iso(r.expires_at), "created_at": _iso(r.created_at)})
    return out


def revoke_invitation(org_id: int, invite_id: int) -> bool:
    with engine.begin() as conn:
        r = conn.execute(text('''
            UPDATE invitations SET revoked_at = now()
            WHERE id = :id AND org_id = :org_id
              AND accepted_at IS NULL AND revoked_at IS NULL
        '''), {"id": invite_id, "org_id": org_id})
        return r.rowcount > 0


def get_open_invitation(token_hash: str) -> dict | None:
    """Look up a usable invite (for the accept page). None if unknown, used, revoked or expired."""
    with engine.connect() as conn:
        r = conn.execute(text('''
            SELECT i.email, i.role, o.name AS org_name
            FROM invitations i
            JOIN organizations o ON o.id = i.org_id
            WHERE i.token_hash = :h
              AND i.accepted_at IS NULL AND i.revoked_at IS NULL
              AND i.expires_at > now()
        '''), {"h": token_hash}).fetchone()
    return {"email": r.email, "role": r.role, "org_name": r.org_name} if r else None


def accept_invitation(token_hash: str, email: str, username: str, password_hash: str) -> tuple[str, int | None]:
    """Consume an invite and create the user, atomically.

    Returns (status, user_id). status is one of: "ok", "invalid", "email_taken".
    The UPDATE … WHERE accepted_at IS NULL … RETURNING is the single-use guard: of two
    concurrent accepts, only one gets a row back. The org and role come from the invite row.
    """
    email = email.strip().lower()
    try:
        with engine.begin() as conn:
            inv = conn.execute(text('''
                UPDATE invitations SET accepted_at = now()
                WHERE token_hash = :h
                  AND email = :email
                  AND accepted_at IS NULL AND revoked_at IS NULL
                  AND expires_at > now()
                RETURNING org_id, role
            '''), {"h": token_hash, "email": email}).fetchone()
            if inv is None:
                return "invalid", None
            user_id = conn.execute(text('''
                INSERT INTO users (username, email, password_hash, org_id, role)
                VALUES (:username, :email, :password_hash, :org_id, :role)
                RETURNING id
            '''), {"username": username, "email": email, "password_hash": password_hash,
                   "org_id": inv.org_id, "role": inv.role}).scalar()
            return "ok", user_id
    except IntegrityError:
        # users.email UNIQUE - the whole transaction (including the invite consume) rolled back.
        return "email_taken", None


# ============================================================
# Refresh tokens
# ============================================================
def insert_refresh_token(jti, user_id, expires_at):
    with engine.begin() as conn:
        conn.execute(text('''
            INSERT INTO refresh_tokens (jti, user_id, expires_at)
            VALUES (:jti, :user_id, :expires_at)
        '''), {"jti": jti, "user_id": user_id, "expires_at": expires_at})


def revoke_refresh_token(jti):
    with engine.begin() as conn:
        conn.execute(text("UPDATE refresh_tokens SET revoked = TRUE WHERE jti = :jti"), {"jti": jti})


def is_refresh_token_revoked(jti) -> bool:
    with engine.connect() as conn:
        result = conn.execute(text("SELECT revoked FROM refresh_tokens WHERE jti = :jti"),
                              {"jti": jti}).fetchone()
    if result is None:
        return True  # unknown token = revoked
    return result.revoked


# ============================================================
# Device provisioning + activation
# ============================================================
def get_device_org(mac: str) -> int | None:
    """org_id that owns this MAC, or None if the MAC has never been activated."""
    with engine.connect() as conn:
        return conn.execute(text("SELECT org_id FROM devices WHERE device_mac = :mac"),
                            {"mac": mac}).scalar()


def insert_provisioning_token(slpt_value, org_id, user_id, enrollment_id, expires_at):
    with engine.begin() as conn:
        conn.execute(text('''
            INSERT INTO provisioning_tokens (slpt_value, org_id, user_id, enrollment_id, expires_at)
            VALUES (:slpt_value, :org_id, :user_id, :enrollment_id, :expires_at)
        '''), {"slpt_value": slpt_value, "org_id": org_id, "user_id": user_id,
               "enrollment_id": enrollment_id, "expires_at": expires_at})


def activate_device_with_token(slpt: str, mac: str, os_version: str) -> tuple[str, int | None]:
    """Validate + consume an SLPT and create/refresh the device row, in one transaction.

    Returns (status, org_id). status: "ok", "invalid", "used", "mismatch", "expired", "owned_elsewhere".
    The token row is locked FOR UPDATE so a token can only be consumed once even under races.
    A MAC already owned by a different org is never moved or re-credentialed.
    """
    with engine.begin() as conn:
        tok = conn.execute(text('''
            SELECT id, org_id, user_id, enrollment_id, is_used, expires_at < now() AS expired
            FROM provisioning_tokens
            WHERE slpt_value = :slpt
            FOR UPDATE
        '''), {"slpt": slpt}).fetchone()
        if tok is None:
            return "invalid", None
        if tok.is_used:
            return "used", None
        if tok.enrollment_id != mac:
            return "mismatch", None
        if tok.expired:
            return "expired", None

        owner = conn.execute(text("SELECT org_id FROM devices WHERE device_mac = :mac FOR UPDATE"),
                             {"mac": mac}).scalar()
        if owner is not None and owner != tok.org_id:
            return "owned_elsewhere", None

        conn.execute(text("UPDATE provisioning_tokens SET is_used = TRUE WHERE id = :id"),
                     {"id": tok.id})
        conn.execute(text('''
            INSERT INTO devices (org_id, device_mac, os_version, created_by)
            VALUES (:org_id, :mac, :os_version, :user_id)
            ON CONFLICT (device_mac) DO UPDATE SET os_version = EXCLUDED.os_version
        '''), {"org_id": tok.org_id, "mac": mac, "os_version": os_version, "user_id": tok.user_id})
        return "ok", tok.org_id


# ============================================================
# Devices + pieces (dashboard reads)
# ============================================================
def get_devices_with_pieces_for_org(org_id: int) -> list:
    """Every device in the org, with paired machine, today's rollup and latest piece."""
    with engine.connect() as conn:
        result = conn.execute(text(f'''
            WITH piece_rollup AS (
                SELECT
                    device_mac,
                    COUNT(*)                       AS pieces_today,
                    AVG(total_cycle_time_ms)       AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    AVG(trim_and_wipe_time_ms)     AS avg_trim_wipe_ms,
                    SUM(adjustment_count)          AS total_adjustments_today,
                    MAX(received_at)               AS last_piece_at
                FROM pieces
                WHERE org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
                GROUP BY device_mac
            )
            SELECT
                d.id, d.device_mac, d.device_name, d.os_version, d.created_at,
                d.machine_id, m.name AS machine_name, m.model AS machine_model,
                pr.pieces_today, pr.avg_cycle_time_ms, pr.avg_stitching_ratio,
                pr.avg_trim_wipe_ms, pr.total_adjustments_today, pr.last_piece_at,
                lp.piece_seq              AS latest_piece_seq,
                lp.total_cycle_time_ms    AS latest_cycle_time_ms,
                lp.total_stitching_ms     AS latest_stitching_ms,
                lp.total_adjustment_ms    AS latest_adjustment_ms,
                lp.adjustment_count       AS latest_adjustment_count,
                lp.trim_and_wipe_time_ms  AS latest_trim_wipe_ms,
                lp.status                 AS latest_status,
                lp.received_at            AS latest_received_at,
                lp.operator_id            AS latest_operator_id,
                lpo.name                  AS latest_operator_name
            FROM devices d
            LEFT JOIN machines m ON m.id = d.machine_id
            LEFT JOIN piece_rollup pr ON pr.device_mac = d.device_mac
            LEFT JOIN LATERAL (
                SELECT piece_seq, total_cycle_time_ms, total_stitching_ms,
                       total_adjustment_ms, adjustment_count, trim_and_wipe_time_ms,
                       status, received_at, operator_id
                FROM pieces
                WHERE device_mac = d.device_mac AND org_id = :org_id
                ORDER BY received_at DESC
                LIMIT 1
            ) lp ON TRUE
            LEFT JOIN operators lpo ON lpo.id = lp.operator_id AND lpo.org_id = :org_id
            WHERE d.org_id = :org_id
            ORDER BY d.created_at DESC
        '''), {"org_id": org_id}).fetchall()

    devices = []
    for r in result:
        devices.append({
            "id":            r.id,
            "enrollment_id": r.device_mac,
            "device_name":   r.device_name,
            "os_version":    r.os_version,
            "created_at":    _iso(r.created_at),
            "machine": {
                "id":    r.machine_id,
                "name":  r.machine_name,
                "model": r.machine_model,
            } if r.machine_id else None,
            "rollup": {
                "pieces_today":            int(r.pieces_today or 0),
                "avg_cycle_time_ms":       _f(r.avg_cycle_time_ms),
                "avg_stitching_ratio":     _f(r.avg_stitching_ratio),
                "avg_trim_wipe_ms":        _f(r.avg_trim_wipe_ms),
                "total_adjustments_today": int(r.total_adjustments_today or 0),
                "last_piece_at":           _iso(r.last_piece_at),
            },
            "latest_piece": {
                "piece_seq":             r.latest_piece_seq,
                "total_cycle_time_ms":   r.latest_cycle_time_ms,
                "total_stitching_ms":    r.latest_stitching_ms,
                "total_adjustment_ms":   r.latest_adjustment_ms,
                "adjustment_count":      r.latest_adjustment_count,
                "trim_and_wipe_time_ms": r.latest_trim_wipe_ms,
                "status":                r.latest_status,
                "received_at":           _iso(r.latest_received_at),
                "operator_id":           r.latest_operator_id,
                "operator_name":         r.latest_operator_name,
            } if r.latest_received_at else None,
        })
    return devices


def get_device_in_org(device_id: int, org_id: int) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT id, device_mac, device_name FROM devices
            WHERE id = :device_id AND org_id = :org_id
        '''), {"device_id": device_id, "org_id": org_id}).fetchone()
    if row is None:
        return None
    return {"id": row.id, "device_mac": row.device_mac, "device_name": row.device_name}


def get_pieces_for_device(org_id: int, device_mac: str, limit: int = 20) -> list:
    """Last `limit` pieces for a device in this org, oldest-first (chart-friendly)."""
    with engine.connect() as conn:
        result = conn.execute(text('''
            SELECT p.piece_seq, p.piece_started_at_ms, p.piece_completed_at_ms,
                   p.idle_before_ms, p.total_cycle_time_ms, p.total_stitching_ms,
                   p.total_adjustment_ms, p.total_stitches, p.avg_stitch_hz,
                   p.adjustment_count, p.trim_and_wipe_time_ms, p.status,
                   p.segments, p.received_at,
                   p.operator_id, p.operator_badge_uid, o.name AS operator_name
            FROM pieces p
            LEFT JOIN operators o ON o.id = p.operator_id AND o.org_id = :org_id
            WHERE p.device_mac = :device_mac AND p.org_id = :org_id
            ORDER BY p.received_at DESC
            LIMIT :limit
        '''), {"device_mac": device_mac, "org_id": org_id, "limit": limit}).fetchall()
    rows = list(reversed(result))
    return [{
        "piece_seq":             r.piece_seq,
        "piece_started_at_ms":   r.piece_started_at_ms,
        "piece_completed_at_ms": r.piece_completed_at_ms,
        "idle_before_ms":        r.idle_before_ms,
        "total_cycle_time_ms":   r.total_cycle_time_ms,
        "total_stitching_ms":    r.total_stitching_ms,
        "total_adjustment_ms":   r.total_adjustment_ms,
        "total_stitches":        r.total_stitches,
        "avg_stitch_hz":         _f(r.avg_stitch_hz),
        "adjustment_count":      r.adjustment_count,
        "trim_and_wipe_time_ms": r.trim_and_wipe_time_ms,
        "status":                r.status,
        "segments":              r.segments,
        "received_at":           _iso(r.received_at),
        "operator_id":           r.operator_id,
        "operator_name":         r.operator_name,
        "operator_badge_uid":    r.operator_badge_uid,
    } for r in rows]


def get_org_summary(org_id: int) -> dict:
    """Org-wide roll-up for the dashboard header strip."""
    with engine.connect() as conn:
        row = conn.execute(text(f'''
            WITH today AS (
                SELECT total_stitching_ms, total_cycle_time_ms,
                       total_adjustment_ms, trim_and_wipe_time_ms
                FROM pieces
                WHERE org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
            )
            SELECT
                (SELECT COUNT(*) FROM devices WHERE org_id = :org_id)           AS total_devices,
                (SELECT COUNT(DISTINCT device_mac) FROM pieces
                  WHERE org_id = :org_id
                    AND received_at > now() - INTERVAL '5 minutes')            AS active_devices,
                (SELECT COUNT(*) FROM today)                                    AS pieces_today,
                (SELECT COALESCE(SUM(total_stitching_ms), 0) FROM today)        AS sum_stitching_ms,
                (SELECT COALESCE(SUM(total_cycle_time_ms), 0) FROM today)       AS sum_cycle_ms,
                (SELECT COALESCE(SUM(total_adjustment_ms), 0) FROM today)       AS sum_adjustment_ms,
                (SELECT COALESCE(AVG(trim_and_wipe_time_ms), 0) FROM today)     AS avg_trim_wipe_ms,
                (SELECT name FROM organizations WHERE id = :org_id)             AS organization
        '''), {"org_id": org_id}).fetchone()

    total  = int(row.total_devices or 0)
    active = int(row.active_devices or 0)
    cycle  = int(row.sum_cycle_ms or 0)
    stitch = int(row.sum_stitching_ms or 0)
    return {
        "organization":        row.organization,
        "total_devices":       total,
        "active_devices":      active,
        "idle_devices":        max(total - active, 0),
        "pieces_today":        int(row.pieces_today or 0),
        "stitching_ratio_pct": (stitch * 100.0 / cycle) if cycle > 0 else 0.0,
        "sum_stitching_ms":    stitch,
        "sum_cycle_ms":        cycle,
        "sum_adjustment_ms":   int(row.sum_adjustment_ms or 0),
        "avg_trim_wipe_ms":    _f(row.avg_trim_wipe_ms) or 0.0,
    }


def get_org_hourly_throughput(org_id: int) -> list:
    """Today's pieces per local hour (0..23) in the org's timezone. Only hours with pieces."""
    with engine.connect() as conn:
        rows = conn.execute(text(f'''
            SELECT EXTRACT(HOUR FROM received_at AT TIME ZONE {ORG_TZ_SQL})::int AS hour,
                   COUNT(*) AS piece_count
            FROM pieces
            WHERE org_id = :org_id
              AND received_at >= {DAY_START_SQL}
            GROUP BY hour
            ORDER BY hour
        '''), {"org_id": org_id}).fetchall()
    return [{"hour": int(r.hour), "piece_count": int(r.piece_count)} for r in rows]


# ============================================================
# Ingest (called by mqtt_ingestor.py)
# ============================================================
# insert_piece results
PIECE_INSERTED = "inserted"
PIECE_DUPLICATE = "duplicate"            # same (device_mac, boot_id, piece_seq) already stored
PIECE_UNKNOWN_DEVICE = "unknown_device"  # MAC has no devices row; piece dropped

# A piece's age (sent_at_ms - piece_completed_at_ms) is only trusted within this window.
# Outside it (clock oddities, a tampered device) the piece is timed at arrival, as before.
MAX_PIECE_AGE_MS = 24 * 60 * 60 * 1000


def _uint32_or_none(v):
    """JSON number that is a whole number in 0..2^32-1, else None (never raises)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, int) and 0 <= v <= 0xFFFFFFFF:
        return v
    return None


def piece_age_ms(p: dict):
    """How long ago the piece was completed, from the firmware's own uptime clock.

    Needs both `sent_at_ms` (uptime when this copy was sent) and `piece_completed_at_ms`
    (same boot, same clock). Older firmware never sends `sent_at_ms` -> None (= now).
    """
    sent = _uint32_or_none(p.get("sent_at_ms"))
    done = _uint32_or_none(p.get("piece_completed_at_ms"))
    if sent is None or done is None:
        return None
    age = sent - done
    return age if 0 <= age <= MAX_PIECE_AGE_MS else None


def insert_piece(device_mac: str, p: dict) -> str:
    """Insert one piece, snapshotting org_id, machine_id, line_id and operator_id at ingest.

    operator_id is the ACTIVE operator in the device's own org holding the piece's badge
    (`operator_uid`, optional - older firmware never sends it). The raw badge is kept in
    operator_badge_uid even when no operator holds it, so unknown badges can be registered later.

    Idempotent for firmware that sends `boot_id`: (device_mac, boot_id, piece_seq) is unique,
    so a QoS 1 redelivery or a firmware resend returns PIECE_DUPLICATE and changes nothing.
    Pieces without boot_id (older firmware) are inserted every time, as before.

    received_at is the estimated completion time: arrival minus the piece's age when the
    firmware sends `sent_at_ms`, else arrival. ingested_at (column default) is the arrival.

    Phase 4.1: style_id, operation_id and standard_time_ms come from the line's style run
    covering received_at and the station's operation for that style (NULL when any link is
    missing). Copied, so re-timing an operation later never changes past pieces.

    Returns PIECE_INSERTED, PIECE_DUPLICATE or PIECE_UNKNOWN_DEVICE (the MAC has no devices
    row - e.g. a device that was removed, or a client publishing under a MAC nobody activated).
    """
    with engine.begin() as conn:
        r = conn.execute(text('''
            INSERT INTO pieces (
                org_id, device_mac, machine_id, line_id, piece_seq,
                piece_started_at_ms, piece_completed_at_ms,
                idle_before_ms, total_cycle_time_ms,
                total_stitching_ms, total_adjustment_ms,
                total_stitches, avg_stitch_hz,
                adjustment_count, trim_and_wipe_time_ms,
                status, segments,
                operator_id, operator_badge_uid,
                boot_id, received_at,
                style_id, operation_id, standard_time_ms
            )
            SELECT
                d.org_id, d.device_mac, d.machine_id, ls.line_id, :piece_seq,
                :piece_started_at_ms, :piece_completed_at_ms,
                :idle_before_ms, :total_cycle_time_ms,
                :total_stitching_ms, :total_adjustment_ms,
                :total_stitches, :avg_stitch_hz,
                :adjustment_count, :trim_and_wipe_time_ms,
                :status, CAST(:segments AS JSONB),
                o.id, CAST(:badge_uid AS TEXT),
                CAST(:boot_id AS BIGINT),
                ts.t,
                r.style_id, op.id, op.standard_time_ms
            FROM (SELECT now() - COALESCE(CAST(:age_ms AS BIGINT), 0) * INTERVAL '1 millisecond' AS t) ts
            CROSS JOIN devices d
            LEFT JOIN line_stations ls ON ls.machine_id = d.machine_id
            LEFT JOIN operators o
                   ON o.org_id = d.org_id AND o.badge_uid = :badge_uid AND o.active
            -- Phase 4.1: the style run covering the piece's own time, then this station's operation.
            LEFT JOIN line_style_runs r
                   ON r.line_id = ls.line_id AND r.org_id = d.org_id
                  AND r.started_at <= ts.t AND (r.ended_at IS NULL OR r.ended_at > ts.t)
            LEFT JOIN station_operations so
                   ON so.line_station_id = ls.id AND so.style_id = r.style_id AND so.org_id = d.org_id
            LEFT JOIN style_operations op
                   ON op.id = so.operation_id AND op.active
            WHERE d.device_mac = :device_mac
            ON CONFLICT DO NOTHING
        '''), {
            "device_mac":            device_mac,
            "piece_seq":             p.get("piece_seq"),
            "piece_started_at_ms":   p.get("piece_started_at_ms"),
            "piece_completed_at_ms": p.get("piece_completed_at_ms"),
            "idle_before_ms":        p.get("idle_before_ms"),
            "total_cycle_time_ms":   p.get("total_cycle_time_ms"),
            "total_stitching_ms":    p.get("total_stitching_ms"),
            "total_adjustment_ms":   p.get("total_adjustment_ms"),
            "total_stitches":        p.get("total_stitches"),
            "avg_stitch_hz":         p.get("avg_stitch_hz"),
            "adjustment_count":      p.get("adjustment_count"),
            "trim_and_wipe_time_ms": p.get("trim_and_wipe_time_ms"),
            "status":                p.get("status"),
            "segments":              json.dumps(p.get("segments", [])),
            "badge_uid":             normalize_badge_uid(p.get("operator_uid")),
            "boot_id":               _uint32_or_none(p.get("boot_id")),
            "age_ms":                piece_age_ms(p),
        })
        if r.rowcount > 0:
            return PIECE_INSERTED
        # Nothing inserted: either the MAC is unknown or the unique key already exists.
        # Only this rare path pays for the second query.
        known = conn.execute(text("SELECT 1 FROM devices WHERE device_mac = :device_mac"),
                             {"device_mac": device_mac}).first()
        return PIECE_DUPLICATE if known else PIECE_UNKNOWN_DEVICE


# ============================================================
# Operator sessions (Phase 4.0, called by mqtt_ingestor.py)
# Firmware publishes boot / login / logout events on stitch/device/<MAC>/sessions.
# One operator_sessions row per login; logout (or a later login, or a reboot) closes it.
# ============================================================
SESSION_OK = "ok"
SESSION_DUPLICATE = "duplicate"              # login already stored (same device, boot, seq)
SESSION_UNKNOWN_DEVICE = "unknown_device"    # MAC has no devices row; event dropped
SESSION_INVALID = "invalid"                  # missing/bad type, boot_id, event_seq or badge
SESSION_NO_OPEN = "no_open_session"          # logout for a session that is already closed

SESSION_EVENT_TYPES = ("boot", "login", "logout")
LOGOUT_REASONS = ("button", "idle", "replaced")   # anything else is stored as "other"
# Same as the firmware's OPERATOR_IDLE_LOGOUT_MS. An open session with no activity for this
# long is treated as over at its last activity (the device died or the logout got lost).
SESSION_IDLE_LIMIT_MIN = 30
MAX_SESSION_DAYS = 30
_INT4_MAX = 2**31 - 1

# Last sign of life in session `s`: its newest piece from the same device and boot, or its
# start. Uses the (device_mac, boot_id, piece_seq) unique index.
_SESSION_LAST_ACTIVITY_SQL = """GREATEST(s.started_at, COALESCE((
        SELECT MAX(p.received_at) FROM pieces p
        WHERE p.device_mac = s.device_mac AND p.boot_id = s.boot_id
          AND p.received_at >= s.started_at), s.started_at))"""

# When session `s` counts as over: ended_at, or for an open session "now" while it is
# active, and its last activity once it has been quiet longer than the idle limit (the
# same end the firmware's idle logout would have given it).
_SESSION_EFFECTIVE_END_SQL = f"""COALESCE(s.ended_at, CASE
        WHEN {_SESSION_LAST_ACTIVITY_SQL} > now() - make_interval(mins => {SESSION_IDLE_LIMIT_MIN})
        THEN now() ELSE {_SESSION_LAST_ACTIVITY_SQL} END)"""


def _uptime_gap_ms(later, earlier):
    """later - earlier on the firmware's uint32 uptime clock, if both valid and 0..24 h apart."""
    a, b = _uint32_or_none(later), _uint32_or_none(earlier)
    if a is None or b is None:
        return None
    gap = a - b
    return gap if 0 <= gap <= MAX_PIECE_AGE_MS else None


def _close_sessions_of_older_boots(conn, device_mac: str, boot_id: int) -> int:
    """A device that rebooted logged everyone out: close its open sessions from other boots
    at their last activity (reason 'reboot')."""
    r = conn.execute(text(f'''
        UPDATE operator_sessions s
        SET ended_at = {_SESSION_LAST_ACTIVITY_SQL}, end_reason = 'reboot'
        WHERE s.device_mac = :device_mac AND s.ended_at IS NULL AND s.boot_id <> :boot_id
    '''), {"device_mac": device_mac, "boot_id": boot_id})
    return r.rowcount


def insert_session_event(device_mac: str, e: dict) -> str:
    """Apply one session event from a device. Returns one of the SESSION_* results.

    - boot:   closes the device's open sessions from earlier boots (power cut, crash).
    - login:  closes whatever is still open on the device (reason 'replaced'), then inserts a
              session snapshotting org, machine, line and the ACTIVE operator holding the badge
              in the device's own org (NULL if nobody holds it yet).
    - logout: closes the open session for that badge on this boot. For reason 'idle' the end
              is the last activity (`last_activity_ms`), so the 30 min wait before an
              auto-logout never counts as attended time.
    Every event also closes sessions left open by an earlier boot.

    Times are firmware uptime ms; the event time is arrival minus `sent_at_ms - event_at_ms`
    (0..24 h, else arrival), as for pieces. Idempotent: a repeated login is a duplicate, a
    repeated logout finds no open session.
    """
    etype = e.get("type")
    boot_id = _uint32_or_none(e.get("boot_id"))
    if etype not in SESSION_EVENT_TYPES or boot_id is None:
        return SESSION_INVALID
    with engine.begin() as conn:
        # Row lock on the device serialises events per device (the ingestor is one process,
        # but two would be safe too).
        dev = conn.execute(text('''
            SELECT d.org_id, d.machine_id, ls.line_id
            FROM devices d
            LEFT JOIN line_stations ls ON ls.machine_id = d.machine_id
            WHERE d.device_mac = :device_mac
            FOR UPDATE OF d
        '''), {"device_mac": device_mac}).fetchone()
        if dev is None:
            return SESSION_UNKNOWN_DEVICE
        at = conn.execute(text(
            "SELECT now() - COALESCE(CAST(:age_ms AS BIGINT), 0) * INTERVAL '1 millisecond'"
        ), {"age_ms": _uptime_gap_ms(e.get("sent_at_ms"), e.get("event_at_ms"))}).scalar()

        _close_sessions_of_older_boots(conn, device_mac, boot_id)
        if etype == "boot":
            return SESSION_OK

        badge = normalize_badge_uid(e.get("operator_uid"))
        if badge is None:
            return SESSION_INVALID

        if etype == "login":
            seq = _uint32_or_none(e.get("event_seq"))
            if seq is None or seq > _INT4_MAX:
                return SESSION_INVALID
            key = {"device_mac": device_mac, "boot_id": boot_id, "seq": seq}
            if conn.execute(text('''
                SELECT 1 FROM operator_sessions
                WHERE device_mac = :device_mac AND boot_id = :boot_id AND login_seq = :seq
            '''), key).first():
                return SESSION_DUPLICATE
            # Badge swap whose logout never arrived: the new login ends the old session.
            conn.execute(text('''
                UPDATE operator_sessions
                SET ended_at = GREATEST(started_at, :at), end_reason = 'replaced'
                WHERE device_mac = :device_mac AND ended_at IS NULL
            '''), {"device_mac": device_mac, "at": at})
            conn.execute(text('''
                INSERT INTO operator_sessions (
                    org_id, device_mac, boot_id, login_seq, machine_id, line_id,
                    operator_id, operator_badge_uid, started_at
                )
                SELECT :org_id, :device_mac, :boot_id, :seq, :machine_id, :line_id,
                       (SELECT id FROM operators
                        WHERE org_id = :org_id AND badge_uid = :badge AND active),
                       :badge, :at
            '''), {**key, "org_id": dev.org_id, "machine_id": dev.machine_id,
                   "line_id": dev.line_id, "badge": badge, "at": at})
            return SESSION_OK

        # logout
        reason = e.get("reason") if e.get("reason") in LOGOUT_REASONS else "other"
        idle_ms = (_uptime_gap_ms(e.get("event_at_ms"), e.get("last_activity_ms"))
                   if reason == "idle" else None)
        r = conn.execute(text('''
            UPDATE operator_sessions
            SET ended_at = GREATEST(started_at,
                                    CAST(:at AS TIMESTAMPTZ)
                                    - COALESCE(CAST(:idle_ms AS BIGINT), 0) * INTERVAL '1 millisecond'),
                end_reason = :reason
            WHERE device_mac = :device_mac AND boot_id = :boot_id
              AND operator_badge_uid = :badge AND ended_at IS NULL
        '''), {"device_mac": device_mac, "boot_id": boot_id, "badge": badge,
               "at": at, "idle_ms": idle_ms, "reason": reason})
        return SESSION_OK if r.rowcount > 0 else SESSION_NO_OPEN


# ============================================================
# Machines
# ============================================================
def create_machine(org_id: int, user_id: int, name: str, model: str | None = None,
                   serial_number: str | None = None, description: str | None = None,
                   max_rpm: int = 0) -> dict:
    with engine.begin() as conn:
        row = conn.execute(text('''
            INSERT INTO machines (org_id, name, model, serial_number, description, max_rpm, created_by)
            VALUES (:org_id, :name, :model, :serial_number, :description, :max_rpm, :user_id)
            RETURNING id, name, model, serial_number, description, max_rpm, created_at
        '''), {"org_id": org_id, "name": name, "model": model, "serial_number": serial_number,
               "description": description, "max_rpm": max_rpm, "user_id": user_id}).fetchone()
    return {
        "id": row.id, "name": row.name, "model": row.model,
        "serial_number": row.serial_number, "description": row.description,
        "max_rpm": row.max_rpm, "created_at": _iso(row.created_at),
    }


def get_machines_for_org(org_id: int) -> list:
    """Every machine in the org with paired device, today's rollup and latest piece."""
    with engine.connect() as conn:
        result = conn.execute(text(f'''
            WITH piece_rollup AS (
                SELECT
                    machine_id,
                    COUNT(*)                      AS pieces_today,
                    AVG(total_cycle_time_ms)      AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    AVG(trim_and_wipe_time_ms)    AS avg_trim_wipe_ms,
                    SUM(adjustment_count)         AS total_adjustments_today,
                    MAX(received_at)              AS last_piece_at
                FROM pieces
                WHERE org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
                  AND machine_id IS NOT NULL
                GROUP BY machine_id
            )
            SELECT
                m.id, m.name, m.model, m.serial_number, m.description,
                m.max_rpm, m.created_at,
                d.id           AS device_id,
                d.device_mac   AS device_mac,
                d.device_name  AS device_name,
                pr.pieces_today, pr.avg_cycle_time_ms, pr.avg_stitching_ratio,
                pr.avg_trim_wipe_ms, pr.total_adjustments_today, pr.last_piece_at,
                lp.piece_seq             AS latest_piece_seq,
                lp.total_cycle_time_ms   AS latest_cycle_time_ms,
                lp.total_stitching_ms    AS latest_stitching_ms,
                lp.total_adjustment_ms   AS latest_adjustment_ms,
                lp.adjustment_count      AS latest_adjustment_count,
                lp.status                AS latest_status,
                lp.received_at           AS latest_received_at,
                lp.operator_id           AS latest_operator_id,
                lpo.name                 AS latest_operator_name,
                (lp.received_at > now() - make_interval(mins => :current_operator_mins))
                                         AS latest_is_recent,
                os.operator_id           AS session_operator_id,
                oso.name                 AS session_operator_name,
                os.operator_badge_uid    AS session_badge_uid,
                os.started_at            AS session_started_at,
                (os.last_activity_at > now() - make_interval(mins => :current_operator_mins))
                                         AS session_is_live,
                EXISTS (SELECT 1 FROM operator_sessions s2
                        WHERE s2.device_mac = d.device_mac AND s2.org_id = :org_id)
                                         AS device_sends_sessions
            FROM machines m
            LEFT JOIN devices d ON d.machine_id = m.id
            LEFT JOIN LATERAL (
                SELECT s.operator_id, s.operator_badge_uid, s.started_at,
                       {_SESSION_LAST_ACTIVITY_SQL} AS last_activity_at
                FROM operator_sessions s
                WHERE s.device_mac = d.device_mac AND s.org_id = :org_id AND s.ended_at IS NULL
            ) os ON TRUE
            LEFT JOIN operators oso ON oso.id = os.operator_id AND oso.org_id = :org_id
            LEFT JOIN piece_rollup pr ON pr.machine_id = m.id
            LEFT JOIN LATERAL (
                SELECT piece_seq, total_cycle_time_ms, total_stitching_ms,
                       total_adjustment_ms, adjustment_count, status, received_at,
                       operator_id
                FROM pieces
                WHERE machine_id = m.id
                ORDER BY received_at DESC
                LIMIT 1
            ) lp ON TRUE
            LEFT JOIN operators lpo ON lpo.id = lp.operator_id AND lpo.org_id = :org_id
            WHERE m.org_id = :org_id
            ORDER BY m.created_at DESC
        '''), {"org_id": org_id, "current_operator_mins": CURRENT_OPERATOR_WINDOW_MIN}).fetchall()

    out = []
    for r in result:
        out.append({
            "id":            r.id,
            "name":          r.name,
            "model":         r.model,
            "serial_number": r.serial_number,
            "description":   r.description,
            "max_rpm":       r.max_rpm,
            "created_at":    _iso(r.created_at),
            "device": {
                "id":          r.device_id,
                "device_mac":  r.device_mac,
                "device_name": r.device_name,
            } if r.device_id else None,
            "rollup": {
                "pieces_today":            int(r.pieces_today or 0),
                "avg_cycle_time_ms":       _f(r.avg_cycle_time_ms),
                "avg_stitching_ratio":     _f(r.avg_stitching_ratio),
                "avg_trim_wipe_ms":        _f(r.avg_trim_wipe_ms),
                "total_adjustments_today": int(r.total_adjustments_today or 0),
                "last_piece_at":           _iso(r.last_piece_at),
            },
            "latest_piece": {
                "piece_seq":           r.latest_piece_seq,
                "total_cycle_time_ms": r.latest_cycle_time_ms,
                "total_stitching_ms":  r.latest_stitching_ms,
                "total_adjustment_ms": r.latest_adjustment_ms,
                "adjustment_count":    r.latest_adjustment_count,
                "status":              r.latest_status,
                "received_at":         _iso(r.latest_received_at),
                "operator_id":         r.latest_operator_id,
                "operator_name":       r.latest_operator_name,
            } if r.latest_received_at else None,
            "current_operator": _current_operator(r),
        })
    return out


def _current_operator(r) -> dict | None:
    """Who is at the machine now.

    Devices that send session events (Phase 4.0 firmware): the open session, while it shows
    activity within the idle limit (otherwise the device died without a logout). The badge
    may not be registered yet (id/name None). Older firmware: the operator of the latest
    piece if it arrived within CURRENT_OPERATOR_WINDOW_MIN.
    """
    if r.device_sends_sessions:
        if r.session_started_at is None or not r.session_is_live:
            return None
        return {"id": r.session_operator_id, "name": r.session_operator_name,
                "badge_uid": r.session_badge_uid, "since": _iso(r.session_started_at),
                "source": "session"}
    if r.latest_operator_id and r.latest_is_recent:
        return {"id": r.latest_operator_id, "name": r.latest_operator_name,
                "badge_uid": None, "since": None, "source": "piece"}
    return None


def get_machine_for_org(machine_id: int, org_id: int) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT id, name, model, serial_number, description, max_rpm, created_at
            FROM machines
            WHERE id = :machine_id AND org_id = :org_id
        '''), {"machine_id": machine_id, "org_id": org_id}).fetchone()
    if row is None:
        return None
    return {
        "id": row.id, "name": row.name, "model": row.model,
        "serial_number": row.serial_number, "description": row.description,
        "max_rpm": row.max_rpm, "created_at": _iso(row.created_at),
    }


def update_machine(machine_id: int, org_id: int, fields: dict) -> bool:
    allowed = {"name", "model", "serial_number", "description", "max_rpm"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    # Column names come only from the `allowed` whitelist above; values are bound.
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    params = {**updates, "machine_id": machine_id, "org_id": org_id}
    with engine.begin() as conn:
        r = conn.execute(text(f"""
            UPDATE machines SET {set_clause}
            WHERE id = :machine_id AND org_id = :org_id
        """), params)
        return r.rowcount > 0


def delete_machine(machine_id: int, org_id: int) -> bool:
    with engine.begin() as conn:
        r = conn.execute(text("DELETE FROM machines WHERE id = :machine_id AND org_id = :org_id"),
                         {"machine_id": machine_id, "org_id": org_id})
        return r.rowcount > 0


def pair_device_to_machine(machine_id: int, device_id: int, org_id: int) -> tuple[bool, str]:
    """Bind a device to a machine. Both must be in the caller's org."""
    with engine.begin() as conn:
        r = conn.execute(text('''
            UPDATE devices SET machine_id = :machine_id
            WHERE id = :device_id AND org_id = :org_id
              AND EXISTS (SELECT 1 FROM machines WHERE id = :machine_id AND org_id = :org_id)
        '''), {"machine_id": machine_id, "device_id": device_id, "org_id": org_id})
        if r.rowcount == 0:
            return False, "device or machine not found in your organization"
        return True, "paired"


def unpair_device_from_machine(machine_id: int, org_id: int) -> bool:
    with engine.begin() as conn:
        r = conn.execute(text('''
            UPDATE devices SET machine_id = NULL
            WHERE machine_id = :machine_id AND org_id = :org_id
        '''), {"machine_id": machine_id, "org_id": org_id})
        return r.rowcount > 0


# ============================================================
# Lines
# ============================================================
def create_line(org_id: int, user_id: int, name: str, description: str | None = None) -> dict:
    with engine.begin() as conn:
        row = conn.execute(text('''
            INSERT INTO lines (org_id, name, description, created_by)
            VALUES (:org_id, :name, :description, :user_id)
            RETURNING id, name, description, created_at
        '''), {"org_id": org_id, "name": name, "description": description,
               "user_id": user_id}).fetchone()
    return {"id": row.id, "name": row.name, "description": row.description,
            "created_at": _iso(row.created_at), "stations": []}


def get_lines_for_org(org_id: int) -> list:
    """Every line in the org with station count + today's rollup."""
    with engine.connect() as conn:
        result = conn.execute(text(f'''
            WITH station_counts AS (
                SELECT ls.line_id, COUNT(*) AS station_count
                FROM line_stations ls
                JOIN lines l ON l.id = ls.line_id
                WHERE l.org_id = :org_id
                GROUP BY ls.line_id
            ),
            line_rollup AS (
                SELECT
                    line_id,
                    COUNT(*)                   AS pieces_today,
                    AVG(total_cycle_time_ms)   AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    MAX(received_at)           AS last_piece_at
                FROM pieces
                WHERE org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
                  AND line_id IS NOT NULL
                GROUP BY line_id
            )
            SELECT l.id, l.name, l.description, l.created_at,
                   COALESCE(sc.station_count, 0)  AS station_count,
                   lr.pieces_today, lr.avg_cycle_time_ms, lr.avg_stitching_ratio,
                   lr.last_piece_at,
                   st.id AS style_id, st.code AS style_code
            FROM lines l
            LEFT JOIN station_counts sc ON sc.line_id = l.id
            LEFT JOIN line_rollup    lr ON lr.line_id = l.id
            LEFT JOIN line_style_runs r ON r.line_id = l.id AND r.org_id = :org_id AND r.ended_at IS NULL
            LEFT JOIN styles st ON st.id = r.style_id AND st.org_id = :org_id
            WHERE l.org_id = :org_id
            ORDER BY l.created_at DESC
        '''), {"org_id": org_id}).fetchall()

    return [{
        "id":            r.id,
        "name":          r.name,
        "description":   r.description,
        "created_at":    _iso(r.created_at),
        "station_count": int(r.station_count or 0),
        "style":         {"id": r.style_id, "code": r.style_code} if r.style_id else None,
        "rollup": {
            "pieces_today":        int(r.pieces_today or 0),
            "avg_cycle_time_ms":   _f(r.avg_cycle_time_ms),
            "avg_stitching_ratio": _f(r.avg_stitching_ratio),
            "last_piece_at":       _iso(r.last_piece_at),
        },
    } for r in result]


def get_line_for_org(line_id: int, org_id: int) -> dict | None:
    """Line detail - stations left-to-right with per-machine rollups + is_bottleneck flag."""
    with engine.connect() as conn:
        line = conn.execute(text('''
            SELECT id, name, description, created_at FROM lines
            WHERE id = :line_id AND org_id = :org_id
        '''), {"line_id": line_id, "org_id": org_id}).fetchone()
        if line is None:
            return None
        # Phase 4.1: the style the line runs now, if any.
        run = conn.execute(text('''
            SELECT r.id, r.started_at, s.id AS style_id, s.code, s.name
            FROM line_style_runs r JOIN styles s ON s.id = r.style_id AND s.org_id = :org_id
            WHERE r.line_id = :line_id AND r.org_id = :org_id AND r.ended_at IS NULL
        '''), {"line_id": line_id, "org_id": org_id}).fetchone()

        stations = conn.execute(text(f'''
            WITH per_machine AS (
                SELECT machine_id,
                       COUNT(*)                       AS pieces_today,
                       AVG(total_cycle_time_ms)       AS avg_cycle_time_ms,
                       AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                       AVG(idle_before_ms)            AS avg_idle_before_ms,
                       MAX(received_at)               AS last_piece_at,
                       -- performance vs standard: completed pieces that carry a standard
                       SUM(standard_time_ms)    FILTER (WHERE status = 'COMPLETED' AND standard_time_ms IS NOT NULL) AS std_sum_ms,
                       SUM(total_cycle_time_ms) FILTER (WHERE status = 'COMPLETED' AND standard_time_ms IS NOT NULL) AS std_cycle_sum_ms
                FROM pieces
                WHERE line_id = :line_id
                  AND org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
                GROUP BY machine_id
            )
            SELECT ls.id AS station_id, ls.station_index,
                   m.id AS machine_id, m.name AS machine_name, m.model AS machine_model,
                   d.id AS device_id, d.device_mac,
                   pm.pieces_today, pm.avg_cycle_time_ms, pm.avg_stitching_ratio,
                   pm.avg_idle_before_ms, pm.last_piece_at,
                   pm.std_sum_ms, pm.std_cycle_sum_ms,
                   op.id AS op_id, op.seq AS op_seq, op.name AS op_name,
                   op.standard_time_ms AS op_standard_ms
            FROM line_stations ls
            JOIN machines m ON m.id = ls.machine_id
            LEFT JOIN devices d ON d.machine_id = m.id
            LEFT JOIN per_machine pm ON pm.machine_id = m.id
            LEFT JOIN station_operations so
                   ON so.line_station_id = ls.id AND so.style_id = :style_id AND so.org_id = :org_id
            LEFT JOIN style_operations op ON op.id = so.operation_id AND op.active
            WHERE ls.line_id = :line_id
            ORDER BY ls.station_index ASC
        '''), {"line_id": line_id, "org_id": org_id,
               "style_id": run.style_id if run else None}).fetchall()

    station_list = []
    max_cycle = None
    max_cycle_station_id = None
    for s in stations:
        station_list.append({
            "station_id":    s.station_id,
            "station_index": s.station_index,
            "machine": {"id": s.machine_id, "name": s.machine_name, "model": s.machine_model},
            "device": {"id": s.device_id, "device_mac": s.device_mac} if s.device_id else None,
            "rollup": {
                "pieces_today":        int(s.pieces_today or 0),
                "avg_cycle_time_ms":   _f(s.avg_cycle_time_ms),
                "avg_stitching_ratio": _f(s.avg_stitching_ratio),
                "avg_idle_before_ms":  _f(s.avg_idle_before_ms),
                "last_piece_at":       _iso(s.last_piece_at),
                # Standard time earned / cycle time spent, completed pieces with a standard today.
                "performance_pct":     (float(s.std_sum_ms) * 100.0 / float(s.std_cycle_sum_ms))
                                       if s.std_cycle_sum_ms else None,
            },
            # Operation this station does for the style the line runs now.
            "operation": {"id": s.op_id, "seq": s.op_seq, "name": s.op_name,
                          "standard_time_ms": s.op_standard_ms} if s.op_id else None,
            "is_bottleneck": False,
        })
        if s.avg_cycle_time_ms is not None and (max_cycle is None or s.avg_cycle_time_ms > max_cycle):
            max_cycle = s.avg_cycle_time_ms
            max_cycle_station_id = s.station_id

    # Bottleneck = longest average cycle time today (needs >= 2 stations with data)
    stations_with_data = sum(1 for e in station_list if e["rollup"]["avg_cycle_time_ms"] is not None)
    if max_cycle_station_id is not None and stations_with_data >= 2:
        for e in station_list:
            if e["station_id"] == max_cycle_station_id:
                e["is_bottleneck"] = True

    return {
        "id":          line.id,
        "name":        line.name,
        "description": line.description,
        "created_at":  _iso(line.created_at),
        "style_run":   {"id": run.id, "started_at": _iso(run.started_at),
                        "style": {"id": run.style_id, "code": run.code, "name": run.name}}
                       if run else None,
        "stations":    station_list,
    }


def update_line(line_id: int, org_id: int, fields: dict) -> bool:
    allowed = {"name", "description"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    params = {**updates, "line_id": line_id, "org_id": org_id}
    with engine.begin() as conn:
        r = conn.execute(text(f'''
            UPDATE lines SET {set_clause}
            WHERE id = :line_id AND org_id = :org_id
        '''), params)
        return r.rowcount > 0


def delete_line(line_id: int, org_id: int) -> bool:
    with engine.begin() as conn:
        r = conn.execute(text("DELETE FROM lines WHERE id = :line_id AND org_id = :org_id"),
                         {"line_id": line_id, "org_id": org_id})
        return r.rowcount > 0


def add_station_to_line(line_id: int, machine_id: int, org_id: int) -> tuple[bool, str]:
    """Append a machine to the end of the line. Line and machine must both be in the org."""
    with engine.begin() as conn:
        ok = conn.execute(text('''
            SELECT 1
            FROM lines l, machines m
            WHERE l.id = :line_id AND m.id = :machine_id
              AND l.org_id = :org_id AND m.org_id = :org_id
        '''), {"line_id": line_id, "machine_id": machine_id, "org_id": org_id}).fetchone()
        if not ok:
            return False, "line or machine not in your organization"

        on_line = conn.execute(text("SELECT 1 FROM line_stations WHERE machine_id = :machine_id"),
                               {"machine_id": machine_id}).fetchone()
        if on_line:
            return False, "machine is already on a line"

        next_idx = conn.execute(text('''
            SELECT COALESCE(MAX(station_index), 0) + 1
            FROM line_stations WHERE line_id = :line_id
        '''), {"line_id": line_id}).scalar()

        conn.execute(text('''
            INSERT INTO line_stations (line_id, machine_id, station_index)
            VALUES (:line_id, :machine_id, :station_index)
        '''), {"line_id": line_id, "machine_id": machine_id, "station_index": next_idx})
    return True, "added"


def remove_station(line_id: int, station_id: int, org_id: int) -> bool:
    """Remove one station and re-pack the remaining indices to keep them contiguous."""
    with engine.begin() as conn:
        r = conn.execute(text('''
            DELETE FROM line_stations
            WHERE id = :station_id AND line_id = :line_id
              AND line_id IN (SELECT id FROM lines WHERE org_id = :org_id)
        '''), {"station_id": station_id, "line_id": line_id, "org_id": org_id})
        if r.rowcount == 0:
            return False
        conn.execute(text('''
            WITH ordered AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY station_index) AS new_idx
                FROM line_stations
                WHERE line_id = :line_id
            )
            UPDATE line_stations ls
            SET station_index = o.new_idx
            FROM ordered o
            WHERE ls.id = o.id
        '''), {"line_id": line_id})
        return True


def move_station(line_id: int, station_id: int, direction: str, org_id: int) -> bool:
    """Swap this station with its neighbour in the given direction ("up" | "down")."""
    if direction not in ("up", "down"):
        return False
    with engine.begin() as conn:
        this_row = conn.execute(text('''
            SELECT ls.id, ls.station_index
            FROM line_stations ls
            JOIN lines l ON l.id = ls.line_id
            WHERE ls.id = :station_id AND ls.line_id = :line_id AND l.org_id = :org_id
        '''), {"station_id": station_id, "line_id": line_id, "org_id": org_id}).fetchone()
        if this_row is None:
            return False

        offset = -1 if direction == "up" else 1
        neighbour = conn.execute(text('''
            SELECT id, station_index FROM line_stations
            WHERE line_id = :line_id AND station_index = :idx
        '''), {"line_id": line_id, "idx": this_row.station_index + offset}).fetchone()
        if neighbour is None:
            return False

        # Swap via a temporary out-of-range index to sidestep UNIQUE(line_id, station_index).
        conn.execute(text('UPDATE line_stations SET station_index = -1 WHERE id = :id'),
                     {"id": this_row.id})
        conn.execute(text('UPDATE line_stations SET station_index = :idx WHERE id = :id'),
                     {"idx": this_row.station_index, "id": neighbour.id})
        conn.execute(text('UPDATE line_stations SET station_index = :idx WHERE id = :id'),
                     {"idx": this_row.station_index + offset, "id": this_row.id})
        return True


# ============================================================
# Standard times (Phase 4.1): styles, operation bulletins, line style runs, station mapping.
# Every function takes org_id; every id from a request is checked against that org, and so
# is every link between two ids (operation -> style, station -> line).
# Standards are SNAPSHOTTED onto pieces at ingest (insert_piece); the only rewrites are an
# explicit backdated changeover (MAX_STYLE_BACKDATE_H) and filling pieces that have no
# standard yet when a station gets mapped.
# ============================================================
MAX_STYLE_BACKDATE_H = 24
MAX_OPERATIONS_PER_STYLE = 200
STYLE_FIELDS = ("code", "name", "active")


def _style_row(r) -> dict:
    return {"id": r.id, "code": r.code, "name": r.name, "active": r.active,
            "created_at": _iso(r.created_at)}


def _operation_row(r) -> dict:
    return {"id": r.id, "seq": r.seq, "name": r.name, "standard_time_ms": r.standard_time_ms}


def get_styles_for_org(org_id: int) -> list:
    """Every style with its active operation count, total standard time and the lines running it."""
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT s.id, s.code, s.name, s.active, s.created_at,
                   (SELECT COUNT(*) FROM style_operations o
                    WHERE o.style_id = s.id AND o.active)                       AS operation_count,
                   (SELECT COALESCE(SUM(o.standard_time_ms), 0) FROM style_operations o
                    WHERE o.style_id = s.id AND o.active)                       AS total_standard_ms,
                   (SELECT COALESCE(json_agg(json_build_object('id', l.id, 'name', l.name)
                                             ORDER BY l.name), '[]'::json)
                    FROM line_style_runs r JOIN lines l ON l.id = r.line_id AND l.org_id = :org_id
                    WHERE r.style_id = s.id AND r.ended_at IS NULL)             AS running_on
            FROM styles s
            WHERE s.org_id = :org_id
            ORDER BY s.active DESC, s.code
        '''), {"org_id": org_id}).fetchall()
    out = []
    for r in rows:
        st = _style_row(r)
        st.update({"operation_count": int(r.operation_count),
                   "total_standard_ms": int(r.total_standard_ms),
                   "running_on": r.running_on})
        out.append(st)
    return out


def _style_operations(conn, style_id: int) -> list:
    rows = conn.execute(text('''
        SELECT id, seq, name, standard_time_ms FROM style_operations
        WHERE style_id = :style_id AND active
        ORDER BY seq, id
    '''), {"style_id": style_id}).fetchall()
    return [_operation_row(r) for r in rows]


def get_style_for_org(style_id: int, org_id: int) -> dict | None:
    with engine.connect() as conn:
        r = conn.execute(text('''
            SELECT id, code, name, active, created_at FROM styles
            WHERE id = :id AND org_id = :org_id
        '''), {"id": style_id, "org_id": org_id}).fetchone()
        if r is None:
            return None
        st = _style_row(r)
        st["operations"] = _style_operations(conn, style_id)
    return st


def create_style(org_id: int, user_id: int, code: str, name: str | None) -> tuple[str, dict | None]:
    """("ok", style) or ("code_taken", None)."""
    try:
        with engine.begin() as conn:
            r = conn.execute(text('''
                INSERT INTO styles (org_id, code, name, created_by)
                VALUES (:org_id, :code, :name, :user_id)
                RETURNING id, code, name, active, created_at
            '''), {"org_id": org_id, "code": code, "name": name, "user_id": user_id}).fetchone()
        st = _style_row(r)
        st["operations"] = []
        return "ok", st
    except IntegrityError:
        return "code_taken", None


def update_style(org_id: int, style_id: int, fields: dict) -> tuple[str, dict | None]:
    """PATCH code / name / active. Statuses: ok / not_found / no_fields / code_taken / running."""
    updates = {k: v for k, v in fields.items() if k in STYLE_FIELDS}
    if not updates:
        return "no_fields", None
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)   # keys from the whitelist only
    try:
        with engine.begin() as conn:
            if updates.get("active") is False and conn.execute(text('''
                SELECT 1 FROM line_style_runs
                WHERE style_id = :id AND org_id = :org_id AND ended_at IS NULL
            '''), {"id": style_id, "org_id": org_id}).first():
                return "running", None
            r = conn.execute(text(f'''
                UPDATE styles SET {set_clause}
                WHERE id = :id AND org_id = :org_id
                RETURNING id, code, name, active, created_at
            '''), {**updates, "id": style_id, "org_id": org_id}).fetchone()
            if r is None:
                return "not_found", None
            st = _style_row(r)
            st["operations"] = _style_operations(conn, style_id)
            return "ok", st
    except IntegrityError:
        return "code_taken", None


def replace_style_operations(org_id: int, style_id: int, ops: list) -> tuple[str, list | None]:
    """Replace a style's operation bulletin in one transaction.

    `ops` is the full ordered list of {"id"?, "name", "standard_time_ms"}. A row with the id of
    one of this style's operations updates it (station mappings keep pointing at it); a row
    without id is a new operation. Operations left out are deleted, or deactivated if pieces
    already reference them (so those pieces keep their operation); their station mappings go.
    Changing a standard only affects pieces ingested from now on.
    Statuses: ok / not_found / bad_id (an id that isn't one of this style's operations).
    """
    with engine.begin() as conn:
        if conn.execute(text('''
            SELECT 1 FROM styles WHERE id = :id AND org_id = :org_id FOR UPDATE
        '''), {"id": style_id, "org_id": org_id}).first() is None:
            return "not_found", None
        existing = {r.id for r in conn.execute(text('''
            SELECT id FROM style_operations WHERE style_id = :style_id AND active
        '''), {"style_id": style_id}).fetchall()}
        keep = set()
        for op in ops:
            if op.get("id") is not None:
                if op["id"] not in existing or op["id"] in keep:
                    return "bad_id", None
                keep.add(op["id"])
        for seq, op in enumerate(ops, start=1):
            params = {"style_id": style_id, "org_id": org_id, "seq": seq,
                      "name": op["name"], "std": op["standard_time_ms"]}
            if op.get("id") is not None:
                conn.execute(text('''
                    UPDATE style_operations SET seq = :seq, name = :name, standard_time_ms = :std
                    WHERE id = :id AND style_id = :style_id
                '''), {**params, "id": op["id"]})
            else:
                conn.execute(text('''
                    INSERT INTO style_operations (org_id, style_id, seq, name, standard_time_ms)
                    VALUES (:org_id, :style_id, :seq, :name, :std)
                '''), params)
        gone = list(existing - keep)
        if gone:
            conn.execute(text('''
                DELETE FROM station_operations WHERE operation_id = ANY(:ids)
            '''), {"ids": gone})
            used = {r.operation_id for r in conn.execute(text('''
                SELECT DISTINCT operation_id FROM pieces
                WHERE org_id = :org_id AND operation_id = ANY(:ids)
            '''), {"org_id": org_id, "ids": gone}).fetchall()}
            if used:
                conn.execute(text('''
                    UPDATE style_operations SET active = FALSE WHERE id = ANY(:ids)
                '''), {"ids": list(used)})
            unused = [i for i in gone if i not in used]
            if unused:
                conn.execute(text("DELETE FROM style_operations WHERE id = ANY(:ids)"), {"ids": unused})
        return "ok", _style_operations(conn, style_id)


def _restamp_line_pieces(conn, org_id: int, line_id: int, style_id: int, since) -> int:
    """Give this line's pieces since `since` the standards of `style_id` (backdated changeover)."""
    r = conn.execute(text('''
        UPDATE pieces p
        SET style_id = :style_id, operation_id = m.operation_id, standard_time_ms = m.std
        FROM (
            SELECT ls.machine_id, op.id AS operation_id, op.standard_time_ms AS std
            FROM line_stations ls
            LEFT JOIN station_operations so
                   ON so.line_station_id = ls.id AND so.style_id = :style_id AND so.org_id = :org_id
            LEFT JOIN style_operations op ON op.id = so.operation_id AND op.active
            WHERE ls.line_id = :line_id
        ) m
        WHERE p.org_id = :org_id AND p.line_id = :line_id
          AND p.received_at >= :since AND p.machine_id = m.machine_id
    '''), {"org_id": org_id, "line_id": line_id, "style_id": style_id, "since": since})
    return r.rowcount


def _open_run(conn, line_id: int):
    return conn.execute(text('''
        SELECT id, style_id, started_at FROM line_style_runs
        WHERE line_id = :line_id AND ended_at IS NULL
    '''), {"line_id": line_id}).fetchone()


def set_line_style(org_id: int, user_id: int, line_id: int, style_id: int,
                   started_at=None) -> tuple[str, dict | None]:
    """Changeover: the line runs `style_id` from `started_at` (default now).

    started_at may be up to MAX_STYLE_BACKDATE_H in the past but not before the start of the
    run it replaces; the line's pieces since then are re-stamped with the new style's standards.
    Statuses: ok / not_found (line) / bad_style / bad_time.
    """
    with engine.begin() as conn:
        if conn.execute(text('''
            SELECT 1 FROM lines WHERE id = :line_id AND org_id = :org_id FOR UPDATE
        '''), {"line_id": line_id, "org_id": org_id}).first() is None:
            return "not_found", None
        if conn.execute(text('''
            SELECT 1 FROM styles WHERE id = :style_id AND org_id = :org_id AND active
        '''), {"style_id": style_id, "org_id": org_id}).first() is None:
            return "bad_style", None
        now = conn.execute(text("SELECT now()")).scalar()
        start = started_at or now
        if start > now + timedelta(minutes=1) or start < now - timedelta(hours=MAX_STYLE_BACKDATE_H):
            return "bad_time", None
        start = min(start, now)
        cur = _open_run(conn, line_id)
        if cur is not None:
            if start < cur.started_at:
                return "bad_time", None
            if cur.style_id == style_id and started_at is None:
                return "ok", {"run_id": cur.id, "restamped_pieces": 0, "unchanged": True}
            if start == cur.started_at:
                # Replacing the open run from its very start: it never really ran.
                conn.execute(text("DELETE FROM line_style_runs WHERE id = :id"), {"id": cur.id})
            else:
                conn.execute(text("UPDATE line_style_runs SET ended_at = :t WHERE id = :id"),
                             {"t": start, "id": cur.id})
        run_id = conn.execute(text('''
            INSERT INTO line_style_runs (org_id, line_id, style_id, started_at, created_by)
            VALUES (:org_id, :line_id, :style_id, :start, :user_id)
            RETURNING id
        '''), {"org_id": org_id, "line_id": line_id, "style_id": style_id,
               "start": start, "user_id": user_id}).scalar()
        restamped = _restamp_line_pieces(conn, org_id, line_id, style_id, start) if start < now else 0
        return "ok", {"run_id": run_id, "restamped_pieces": restamped, "unchanged": False}


def end_line_style(org_id: int, line_id: int) -> str:
    """Stop the line's current style (no style from now). Statuses: ok / not_found / no_run."""
    with engine.begin() as conn:
        if conn.execute(text('''
            SELECT 1 FROM lines WHERE id = :line_id AND org_id = :org_id FOR UPDATE
        '''), {"line_id": line_id, "org_id": org_id}).first() is None:
            return "not_found"
        r = conn.execute(text('''
            UPDATE line_style_runs SET ended_at = now()
            WHERE line_id = :line_id AND org_id = :org_id AND ended_at IS NULL
        '''), {"line_id": line_id, "org_id": org_id})
        return "ok" if r.rowcount else "no_run"


def set_station_operation(org_id: int, line_id: int, station_id: int, style_id: int,
                          operation_id: int | None) -> tuple[str, dict | None]:
    """Map (or with operation_id None, unmap) the operation a station does for a style.

    If the line is running that style now, this station's pieces in the current run (at most
    MAX_STYLE_BACKDATE_H back) that have no standard yet get it, so mapping stations a few
    minutes after a changeover loses nothing. Pieces that already have a standard are kept.
    Statuses: ok / not_found (line or station) / bad_style / bad_operation.
    """
    with engine.begin() as conn:
        st = conn.execute(text('''
            SELECT ls.id, ls.machine_id FROM line_stations ls
            JOIN lines l ON l.id = ls.line_id
            WHERE ls.id = :station_id AND ls.line_id = :line_id AND l.org_id = :org_id
        '''), {"station_id": station_id, "line_id": line_id, "org_id": org_id}).fetchone()
        if st is None:
            return "not_found", None
        if conn.execute(text('''
            SELECT 1 FROM styles WHERE id = :style_id AND org_id = :org_id
        '''), {"style_id": style_id, "org_id": org_id}).first() is None:
            return "bad_style", None
        if operation_id is None:
            conn.execute(text('''
                DELETE FROM station_operations WHERE line_station_id = :sid AND style_id = :style_id
            '''), {"sid": station_id, "style_id": style_id})
            return "ok", {"operation": None, "filled_pieces": 0}
        op = conn.execute(text('''
            SELECT id, seq, name, standard_time_ms FROM style_operations
            WHERE id = :op_id AND style_id = :style_id AND org_id = :org_id AND active
        '''), {"op_id": operation_id, "style_id": style_id, "org_id": org_id}).fetchone()
        if op is None:
            return "bad_operation", None
        conn.execute(text('''
            INSERT INTO station_operations (org_id, line_station_id, style_id, operation_id)
            VALUES (:org_id, :sid, :style_id, :op_id)
            ON CONFLICT (line_station_id, style_id) DO UPDATE SET operation_id = EXCLUDED.operation_id
        '''), {"org_id": org_id, "sid": station_id, "style_id": style_id, "op_id": operation_id})
        filled = 0
        run = _open_run(conn, line_id)
        if run is not None and run.style_id == style_id:
            filled = conn.execute(text('''
                UPDATE pieces
                SET style_id = :style_id, operation_id = :op_id, standard_time_ms = :std
                WHERE org_id = :org_id AND line_id = :line_id AND machine_id = :machine_id
                  AND standard_time_ms IS NULL
                  AND received_at >= GREATEST(CAST(:since AS TIMESTAMPTZ),
                                              now() - make_interval(hours => :max_h))
            '''), {"style_id": style_id, "op_id": op.id, "std": op.standard_time_ms,
                   "org_id": org_id, "line_id": line_id, "machine_id": st.machine_id,
                   "since": run.started_at, "max_h": MAX_STYLE_BACKDATE_H}).rowcount
        return "ok", {"operation": _operation_row(op), "filled_pieces": filled}


# ============================================================
# Operators (Phase 3.4)
# Badge lookups always happen inside one org: the same physical badge may exist in two orgs.
# Operators are deactivated, never deleted, so past pieces keep their operator_id.
# ============================================================
OPERATOR_FIELDS = ("name", "employee_code", "badge_uid", "active")
MAX_BACKFILL_DAYS = 30


def _operator_row(r) -> dict:
    return {
        "id":            r.id,
        "name":          r.name,
        "employee_code": r.employee_code,
        "badge_uid":     r.badge_uid,
        "active":        r.active,
        "created_at":    _iso(r.created_at),
    }


def get_active_badge_holder(conn, org_id: int, badge_uid: str, exclude_id: int | None = None):
    """The active operator in this org holding `badge_uid`, or None."""
    return conn.execute(text('''
        SELECT id, name FROM operators
        WHERE org_id = :org_id AND badge_uid = :badge_uid AND active
          AND (CAST(:exclude_id AS INTEGER) IS NULL OR id <> :exclude_id)
    '''), {"org_id": org_id, "badge_uid": badge_uid, "exclude_id": exclude_id}).fetchone()


def _backfill_badge_pieces(conn, org_id: int, operator_id: int, badge_uid: str, days: int) -> int:
    """Attribute this org's recent pieces from `badge_uid` that have no operator yet.

    Only fills NULLs: a piece that already has an operator is never changed.
    """
    days = max(0, min(int(days), MAX_BACKFILL_DAYS))
    if days == 0:
        return 0
    r = conn.execute(text('''
        UPDATE pieces SET operator_id = :operator_id
        WHERE org_id = :org_id
          AND operator_id IS NULL
          AND operator_badge_uid = :badge_uid
          AND received_at >= now() - make_interval(days => :days)
    '''), {"operator_id": operator_id, "org_id": org_id, "badge_uid": badge_uid, "days": days})
    return r.rowcount


def _backfill_badge_sessions(conn, org_id: int, operator_id: int, badge_uid: str, days: int) -> int:
    """Same rule as _backfill_badge_pieces, for operator sessions: only NULL operator_id."""
    days = max(0, min(int(days), MAX_BACKFILL_DAYS))
    if days == 0:
        return 0
    r = conn.execute(text('''
        UPDATE operator_sessions SET operator_id = :operator_id
        WHERE org_id = :org_id
          AND operator_id IS NULL
          AND operator_badge_uid = :badge_uid
          AND started_at >= now() - make_interval(days => :days)
    '''), {"operator_id": operator_id, "org_id": org_id, "badge_uid": badge_uid, "days": days})
    return r.rowcount


def create_operator(org_id: int, user_id: int, name: str, employee_code: str | None,
                    badge_uid: str | None, backfill_days: int = 0) -> tuple[str, dict]:
    """Create an operator. Returns ("ok", operator) or ("badge_taken", {"holder": name})."""
    try:
        with engine.begin() as conn:
            if badge_uid:
                holder = get_active_badge_holder(conn, org_id, badge_uid)
                if holder:
                    return "badge_taken", {"holder": holder.name}
            row = conn.execute(text('''
                INSERT INTO operators (org_id, name, employee_code, badge_uid, created_by)
                VALUES (:org_id, :name, :employee_code, :badge_uid, :user_id)
                RETURNING id, name, employee_code, badge_uid, active, created_at
            '''), {"org_id": org_id, "name": name, "employee_code": employee_code,
                   "badge_uid": badge_uid, "user_id": user_id}).fetchone()
            op = _operator_row(row)
            op["backfilled_pieces"] = (
                _backfill_badge_pieces(conn, org_id, row.id, badge_uid, backfill_days) if badge_uid else 0
            )
            op["backfilled_sessions"] = (
                _backfill_badge_sessions(conn, org_id, row.id, badge_uid, backfill_days) if badge_uid else 0
            )
            return "ok", op
    except IntegrityError:
        # Lost a race with another request registering the same badge.
        return "badge_taken", {"holder": None}


def update_operator(org_id: int, operator_id: int, fields: dict,
                    backfill_days: int = 0) -> tuple[str, dict | None]:
    """PATCH an operator. Statuses: ok / not_found / no_fields / badge_taken."""
    updates = {k: v for k, v in fields.items() if k in OPERATOR_FIELDS}
    if not updates:
        return "no_fields", None
    # Column names come only from the OPERATOR_FIELDS whitelist; values are bound.
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    try:
        with engine.begin() as conn:
            cur = conn.execute(text('''
                SELECT badge_uid, active FROM operators
                WHERE id = :id AND org_id = :org_id FOR UPDATE
            '''), {"id": operator_id, "org_id": org_id}).fetchone()
            if cur is None:
                return "not_found", None
            new_badge = updates.get("badge_uid", cur.badge_uid)
            new_active = updates.get("active", cur.active)
            if new_badge and new_active:
                holder = get_active_badge_holder(conn, org_id, new_badge, exclude_id=operator_id)
                if holder:
                    return "badge_taken", {"holder": holder.name}
            row = conn.execute(text(f'''
                UPDATE operators SET {set_clause}
                WHERE id = :id AND org_id = :org_id
                RETURNING id, name, employee_code, badge_uid, active, created_at
            '''), {**updates, "id": operator_id, "org_id": org_id}).fetchone()
            op = _operator_row(row)
            op["backfilled_pieces"] = (
                _backfill_badge_pieces(conn, org_id, row.id, row.badge_uid, backfill_days)
                if (row.badge_uid and row.active) else 0
            )
            op["backfilled_sessions"] = (
                _backfill_badge_sessions(conn, org_id, row.id, row.badge_uid, backfill_days)
                if (row.badge_uid and row.active) else 0
            )
            return "ok", op
    except IntegrityError:
        return "badge_taken", {"holder": None}


def get_operators_for_org(org_id: int) -> list:
    """Every operator in the org with today's roll-up and where they last sewed."""
    with engine.connect() as conn:
        rows = conn.execute(text(f'''
            WITH today AS (
                SELECT operator_id,
                       COUNT(*)                 AS pieces_today,
                       AVG(total_cycle_time_ms) AS avg_cycle_time_ms,
                       AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio
                FROM pieces
                WHERE org_id = :org_id
                  AND received_at >= {DAY_START_SQL}
                  AND operator_id IS NOT NULL
                GROUP BY operator_id
            )
            SELECT o.id, o.name, o.employee_code, o.badge_uid, o.active, o.created_at,
                   t.pieces_today, t.avg_cycle_time_ms, t.avg_stitching_ratio,
                   lp.received_at AS last_seen_at, lp.machine_id AS last_machine_id,
                   m.name AS last_machine_name
            FROM operators o
            LEFT JOIN today t ON t.operator_id = o.id
            LEFT JOIN LATERAL (
                SELECT received_at, machine_id FROM pieces
                WHERE operator_id = o.id AND org_id = :org_id
                ORDER BY received_at DESC
                LIMIT 1
            ) lp ON TRUE
            LEFT JOIN machines m ON m.id = lp.machine_id AND m.org_id = :org_id
            WHERE o.org_id = :org_id
            ORDER BY o.active DESC, o.name
        '''), {"org_id": org_id}).fetchall()
    out = []
    for r in rows:
        op = _operator_row(r)
        op.update({
            "pieces_today":        int(r.pieces_today or 0),
            "avg_cycle_time_ms":   _f(r.avg_cycle_time_ms),
            "avg_stitching_ratio": _f(r.avg_stitching_ratio),
            "last_seen_at":        _iso(r.last_seen_at),
            "last_machine":        {"id": r.last_machine_id, "name": r.last_machine_name}
                                   if r.last_machine_id else None,
        })
        out.append(op)
    return out


def get_operator_for_org(operator_id: int, org_id: int) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT id, name, employee_code, badge_uid, active, created_at
            FROM operators WHERE id = :id AND org_id = :org_id
        '''), {"id": operator_id, "org_id": org_id}).fetchone()
    return _operator_row(row) if row else None


def get_operator_today(operator_id: int, org_id: int) -> dict:
    """Today's numbers for one operator (org timezone): KPIs, hourly pieces, per-machine split.

    Per machine, `others_avg_cycle_time_ms` is the average of pieces by OTHER logged-in
    operators on the same machine today (None if there are none; pieces sewn with nobody
    logged in are left out, since they say nothing about another operator) - the fairest raw comparison until Phase 4 brings standard times.
    """
    params = {"operator_id": operator_id, "org_id": org_id}
    with engine.connect() as conn:
        k = conn.execute(text(f'''
            SELECT COUNT(*)                        AS pieces,
                   AVG(total_cycle_time_ms)        AS avg_cycle_time_ms,
                   SUM(total_stitching_ms)         AS sum_stitching_ms,
                   SUM(total_cycle_time_ms)        AS sum_cycle_ms,
                   SUM(adjustment_count)           AS adjustments,
                   MIN(received_at)                AS first_piece_at,
                   MAX(received_at)                AS last_piece_at,
                   SUM(standard_time_ms) FILTER (WHERE status = 'COMPLETED') AS earned_ms,
                   COUNT(*) FILTER (WHERE standard_time_ms IS NULL)          AS without_standard
            FROM pieces
            WHERE org_id = :org_id AND operator_id = :operator_id
              AND received_at >= {DAY_START_SQL}
        '''), params).fetchone()
        hourly = conn.execute(text(f'''
            SELECT EXTRACT(HOUR FROM received_at AT TIME ZONE {ORG_TZ_SQL})::int AS hour,
                   COUNT(*) AS piece_count
            FROM pieces
            WHERE org_id = :org_id AND operator_id = :operator_id
              AND received_at >= {DAY_START_SQL}
            GROUP BY hour ORDER BY hour
        '''), params).fetchall()
        # Attended time today (Phase 4.0): this operator's sessions clipped to the org day.
        # range_agg merges overlapping sessions (same badge on two machines) so time is
        # never counted twice. started_at bound keeps the operator index usable.
        att = conn.execute(text(f'''
            WITH day AS (SELECT {DAY_START_SQL} AS start),
            clipped AS (
                SELECT GREATEST(s.started_at, day.start)           AS lo,
                       LEAST({_SESSION_EFFECTIVE_END_SQL}, now())  AS hi
                FROM operator_sessions s, day
                WHERE s.org_id = :org_id AND s.operator_id = :operator_id
                  AND s.started_at >= day.start - INTERVAL '1 day'
                  AND (s.ended_at IS NULL OR s.ended_at > day.start)
            ),
            agg AS (
                SELECT COUNT(*) AS sessions,
                       range_agg(tstzrange(lo, hi)) FILTER (WHERE hi > lo) AS spans
                FROM clipped
            )
            SELECT sessions,
                   COALESCE((SELECT SUM(EXTRACT(EPOCH FROM upper(x) - lower(x)))
                             FROM unnest(spans) x), 0) AS attended_sec
            FROM agg
        '''), params).fetchone()
        machines = conn.execute(text(f'''
            WITH today AS (
                SELECT machine_id, operator_id, total_cycle_time_ms
                FROM pieces
                WHERE org_id = :org_id AND received_at >= {DAY_START_SQL}
                  AND machine_id IS NOT NULL
            )
            SELECT t.machine_id, m.name AS machine_name,
                   COUNT(*) FILTER (WHERE t.operator_id = :operator_id)                      AS pieces,
                   AVG(t.total_cycle_time_ms) FILTER (WHERE t.operator_id = :operator_id)    AS avg_cycle_time_ms,
                   AVG(t.total_cycle_time_ms) FILTER (WHERE t.operator_id IS NOT NULL AND t.operator_id <> :operator_id)
                                                                                            AS others_avg_cycle_time_ms
            FROM today t
            JOIN machines m ON m.id = t.machine_id AND m.org_id = :org_id
            GROUP BY t.machine_id, m.name
            HAVING COUNT(*) FILTER (WHERE t.operator_id = :operator_id) > 0
            ORDER BY pieces DESC
        '''), params).fetchall()

    pieces = int(k.pieces or 0)
    cycle = int(k.sum_cycle_ms or 0)
    span_h = ((k.last_piece_at - k.first_piece_at).total_seconds() / 3600.0
              if pieces > 1 else None)
    sessions_today = int(att.sessions or 0)
    attended_ms = int(float(att.attended_sec) * 1000) if sessions_today else None
    attended_h = attended_ms / 3_600_000 if attended_ms else None
    return {
        "pieces_today":        pieces,
        "avg_cycle_time_ms":   _f(k.avg_cycle_time_ms),
        "stitching_ratio_pct": (int(k.sum_stitching_ms or 0) * 100.0 / cycle) if cycle > 0 else None,
        "adjustments_today":   int(k.adjustments or 0),
        "first_piece_at":      _iso(k.first_piece_at),
        "last_piece_at":       _iso(k.last_piece_at),
        # Between first and last piece today; None until there are 2 pieces or a few minutes of work.
        "pieces_per_hour":     (pieces / span_h) if span_h and span_h >= 0.1 else None,
        # Phase 4.0: logged-in time from operator sessions. None when the operator has no
        # session today (e.g. only machines on firmware without session events).
        "sessions_today":      sessions_today,
        "attended_ms":         attended_ms,
        "pieces_per_attended_hour": (pieces / attended_h) if attended_h and attended_h >= 0.1 else None,
        # Phase 4.1: standard minutes earned (completed pieces) / logged-in time.
        "earned_ms":           int(k.earned_ms or 0),
        # None until some piece today carried a standard and there is >= 6 min logged in.
        "efficiency_pct":      (int(k.earned_ms or 0) * 100.0 / attended_ms)
                               if (attended_h and attended_h >= 0.1
                                   and pieces > int(k.without_standard or 0)) else None,
        "pieces_without_standard": int(k.without_standard or 0),
        "hourly":   [{"hour": int(r.hour), "piece_count": int(r.piece_count)} for r in hourly],
        "machines": [{
            "machine_id":               r.machine_id,
            "machine_name":             r.machine_name,
            "pieces":                   int(r.pieces or 0),
            "avg_cycle_time_ms":        _f(r.avg_cycle_time_ms),
            "others_avg_cycle_time_ms": _f(r.others_avg_cycle_time_ms),
        } for r in machines],
    }


def get_operator_sessions(operator_id: int, org_id: int, days: int = 7) -> list:
    """This operator's sessions started in the last `days` (newest first, max 200).

    `effective_end` is when the session counts as over (see _SESSION_EFFECTIVE_END_SQL);
    `pieces` counts the pieces this badge sewed on that device during the session.
    """
    days = max(1, min(int(days), MAX_SESSION_DAYS))
    with engine.connect() as conn:
        rows = conn.execute(text(f'''
            WITH sess AS (
                SELECT s.id, s.device_mac, s.boot_id, s.operator_badge_uid, s.machine_id,
                       s.started_at, s.ended_at, s.end_reason,
                       {_SESSION_EFFECTIVE_END_SQL} AS effective_end
                FROM operator_sessions s
                WHERE s.org_id = :org_id AND s.operator_id = :operator_id
                  AND s.started_at >= now() - make_interval(days => :days)
                ORDER BY s.started_at DESC
                LIMIT 200
            )
            SELECT sess.*, m.name AS machine_name,
                   (SELECT COUNT(*) FROM pieces p
                    WHERE p.device_mac = sess.device_mac AND p.boot_id = sess.boot_id
                      AND p.operator_badge_uid = sess.operator_badge_uid
                      AND p.received_at >= sess.started_at
                      AND p.received_at <= sess.effective_end) AS pieces
            FROM sess
            LEFT JOIN machines m ON m.id = sess.machine_id AND m.org_id = :org_id
            ORDER BY sess.started_at DESC
        '''), {"operator_id": operator_id, "org_id": org_id, "days": days}).fetchall()
    return [{
        "id":            r.id,
        "machine":       {"id": r.machine_id, "name": r.machine_name} if r.machine_id else None,
        "started_at":    _iso(r.started_at),
        "ended_at":      _iso(r.ended_at),
        "end_reason":    r.end_reason,
        "open":          r.ended_at is None,
        "effective_end": _iso(r.effective_end),
        "duration_ms":   int((r.effective_end - r.started_at).total_seconds() * 1000),
        "pieces":        int(r.pieces or 0),
    } for r in rows]


def get_unknown_badges(org_id: int, days: int = 7) -> list:
    """Badges seen on this org's pieces in the last `days` that no active operator holds."""
    days = max(1, min(int(days), MAX_BACKFILL_DAYS))
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT p.operator_badge_uid                                    AS badge_uid,
                   COUNT(*)                                                AS piece_count,
                   MAX(p.received_at)                                      AS last_seen_at,
                   (ARRAY_AGG(m.name ORDER BY p.received_at DESC))[1]      AS last_machine_name
            FROM pieces p
            LEFT JOIN machines m ON m.id = p.machine_id AND m.org_id = :org_id
            WHERE p.org_id = :org_id
              AND p.received_at >= now() - make_interval(days => :days)
              AND p.operator_id IS NULL
              AND p.operator_badge_uid IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM operators o
                  WHERE o.org_id = :org_id AND o.badge_uid = p.operator_badge_uid AND o.active
              )
            GROUP BY p.operator_badge_uid
            ORDER BY last_seen_at DESC
            LIMIT 100
        '''), {"org_id": org_id, "days": days}).fetchall()
    return [{
        "badge_uid":         r.badge_uid,
        "piece_count":       int(r.piece_count),
        "last_seen_at":      _iso(r.last_seen_at),
        "last_machine_name": r.last_machine_name,
    } for r in rows]
