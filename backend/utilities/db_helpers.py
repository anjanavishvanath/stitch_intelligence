import os
from sqlalchemy import create_engine, text

DATABASE_URL = str(os.getenv("DATABASE_URL"))

engine = create_engine(DATABASE_URL, echo=False, future=True, pool_pre_ping=True)

# --- User Related DB Operations ---
def insert_user(username, email, password_hash, role, organization):
    with engine.connect() as conn:
        stmt = text(
            '''
            INSERT INTO users (username, email, password_hash, role, organization)
            VALUES (:username, :email, :password_hash, :role, :organization)
            '''
        )
        conn.execute(stmt, {
            "username": username,
            "email": email,
            "password_hash": password_hash,
            "role": role,
            "organization": organization
        })
        conn.commit()

def get_user_by_email(email) -> dict | None:
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            SELECT id, username, email, password_hash, role, organization
            FROM users
            WHERE email = :email
            '''
        ), {"email": email}).fetchone()
        if result:
            return {
                "id": result.id,
                "username": result.username,
                "email": result.email,
                "password_hash": result.password_hash,
                "role": result.role,
                "organization": result.organization
            }
        return None

def get_user_by_id(user_id) -> dict | None:
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            SELECT id, username, email, password_hash, role, organization
            FROM users
            WHERE id = :user_id
            '''
        ), {"user_id": user_id}).fetchone()
        if result:
            return {
                "id": result.id,
                "username": result.username,
                "email": result.email,
                "password_hash": result.password_hash,
                "role": result.role,
                "organization": result.organization
            }
        return None    

# --- Token Related Operations ---
def insert_refresh_token(jti, user_id, expires_at):
    with engine.connect() as conn:
        stmt = text(
            '''
            INSERT INTO refresh_tokens (jti, user_id, expires_at)
            VALUES (:jti, :user_id, :expires_at)
            '''
        )
        conn.execute(stmt, {
            "jti": jti,
            "user_id": user_id,
            "expires_at": expires_at
        })
        conn.commit()

def revoke_refresh_token(jti):
    with engine.connect() as conn:
        stmt = text(
            '''
            UPDATE refresh_tokens
            SET revoked = TRUE
            WHERE jti = :jti
            '''
        )
        conn.execute(stmt, {"jti": jti})
        conn.commit()

def is_refresh_token_revoked(jti) -> bool:
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            SELECT revoked
            FROM refresh_tokens
            WHERE jti = :jti
            '''
        ), {"jti": jti}).fetchone()
        #  result is None or a row object with a 'revoked' attribute
        if result is None:
            return True  # treat non-existent token as revoked
        return result.revoked

# --- Device Provisioning Token (SLPT) Related Operations ---
def insert_provisioning_token(slpt_value, user_id, enrollment_id, expires_at):
    with engine.begin() as conn:
        conn.execute(text(
            '''
            INSERT INTO provisioning_tokens (slpt_value, user_id, enrollment_id, expires_at)
            VALUES (:slpt_value, :user_id, :enrollment_id, :expires_at)
            '''
        ), {
            "slpt_value": slpt_value,
            "user_id": user_id,
            "enrollment_id": enrollment_id,
            "expires_at": expires_at
        })

def get_provisioning_token(slpt_value) -> dict | None:
    with engine.connect() as conn:
        # fetch token, associated user, enrollment_id, and expiry
        r = conn.execute(text(
            "SELECT user_id, enrollment_id, expires_at, is_used FROM provisioning_tokens WHERE slpt_value = :slpt"
        ), {"slpt": slpt_value}).mappings().first()
        if r is None:
            return None
        return dict(r)

def activate_device_in_db(mac, user_id, mqtt_pass, os_version):
    with engine.begin() as conn:
        # Creating permanent device record
        conn.execute(text(
            '''
            INSERT INTO devices (device_mac, user_id, mqtt_password, os_version) 
            VALUES (:mac, :user_id, :mqtt_pass, :os_version)
            ON CONFLICT (device_mac) DO UPDATE SET mqtt_password = :pass
            '''
        ), {
            "mac": mac,
            "user_id": user_id,
            "mqtt_pass": mqtt_pass,
            "pass": mqtt_pass,
            "os_version": os_version
        })
        conn.execute(text(
            "UPDATE provisioning_tokens SET is_used = TRUE WHERE enrollment_id = :mac"
        ), {"mac": mac})

def get_devices_with_pieces_for_org(user_id: int) -> list:
    """
    List every device belonging to any user in the requesting user's organization.
    Each device row is enriched with:
      - `machine`:      paired machine (id + name) or None
      - `latest_piece`: the most recent piece row (or None)
      - `rollup`:       today's piece aggregates for that device
    """
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            WITH user_org AS (
                SELECT organization FROM users WHERE id = :user_id
            ),
            org_devices AS (
                SELECT
                    d.id, d.device_mac, d.device_name, d.os_version,
                    d.machine_id, d.created_at,
                    m.name  AS machine_name,
                    m.model AS machine_model
                FROM devices d
                JOIN users u   ON u.id = d.user_id
                JOIN user_org o ON o.organization = u.organization
                LEFT JOIN machines m ON m.id = d.machine_id
            ),
            piece_rollup AS (
                SELECT
                    device_mac,
                    COUNT(*)                       AS pieces_today,
                    AVG(total_cycle_time_ms)       AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    AVG(trim_and_wipe_time_ms)     AS avg_trim_wipe_ms,
                    SUM(adjustment_count)          AS total_adjustments_today,
                    MAX(received_at)               AS last_piece_at
                FROM pieces
                WHERE received_at::date = CURRENT_DATE
                GROUP BY device_mac
            )
            SELECT
                od.id, od.device_mac, od.device_name, od.os_version, od.created_at,
                od.machine_id, od.machine_name, od.machine_model,
                pr.pieces_today, pr.avg_cycle_time_ms, pr.avg_stitching_ratio,
                pr.avg_trim_wipe_ms, pr.total_adjustments_today, pr.last_piece_at,
                lp.piece_seq              AS latest_piece_seq,
                lp.total_cycle_time_ms    AS latest_cycle_time_ms,
                lp.total_stitching_ms     AS latest_stitching_ms,
                lp.total_adjustment_ms    AS latest_adjustment_ms,
                lp.adjustment_count       AS latest_adjustment_count,
                lp.trim_and_wipe_time_ms  AS latest_trim_wipe_ms,
                lp.status                 AS latest_status,
                lp.received_at            AS latest_received_at
            FROM org_devices od
            LEFT JOIN piece_rollup pr ON pr.device_mac = od.device_mac
            LEFT JOIN LATERAL (
                SELECT piece_seq, total_cycle_time_ms, total_stitching_ms,
                       total_adjustment_ms, adjustment_count, trim_and_wipe_time_ms,
                       status, received_at
                FROM pieces
                WHERE device_mac = od.device_mac
                ORDER BY received_at DESC
                LIMIT 1
            ) lp ON TRUE
            ORDER BY od.created_at DESC
            '''
        ), {"user_id": user_id}).fetchall()

        devices = []
        for r in result:
            devices.append({
                "id":            r.id,
                "enrollment_id": r.device_mac,
                "device_name":   r.device_name,
                "os_version":    r.os_version,
                "created_at":    r.created_at.isoformat() if r.created_at else None,
                "machine": {
                    "id":    r.machine_id,
                    "name":  r.machine_name,
                    "model": r.machine_model,
                } if r.machine_id else None,
                "rollup": {
                    "pieces_today":            int(r.pieces_today or 0),
                    "avg_cycle_time_ms":       float(r.avg_cycle_time_ms) if r.avg_cycle_time_ms is not None else None,
                    "avg_stitching_ratio":     float(r.avg_stitching_ratio) if r.avg_stitching_ratio is not None else None,
                    "avg_trim_wipe_ms":        float(r.avg_trim_wipe_ms) if r.avg_trim_wipe_ms is not None else None,
                    "total_adjustments_today": int(r.total_adjustments_today or 0),
                    "last_piece_at":           r.last_piece_at.isoformat() if r.last_piece_at else None,
                },
                "latest_piece": {
                    "piece_seq":             r.latest_piece_seq,
                    "total_cycle_time_ms":   r.latest_cycle_time_ms,
                    "total_stitching_ms":    r.latest_stitching_ms,
                    "total_adjustment_ms":   r.latest_adjustment_ms,
                    "adjustment_count":      r.latest_adjustment_count,
                    "trim_and_wipe_time_ms": r.latest_trim_wipe_ms,
                    "status":                r.latest_status,
                    "received_at":           r.latest_received_at.isoformat() if r.latest_received_at else None,
                } if r.latest_received_at else None,
            })
        return devices


def get_device_in_org(device_id: int, user_id: int) -> dict | None:
    """Fetch one device by id, scoped to the requester's organization (not just owner)."""
    with engine.connect() as conn:
        row = conn.execute(text(
            '''
            SELECT d.id, d.device_mac, d.device_name
            FROM devices d
            JOIN users u ON u.id = d.user_id
            WHERE d.id = :device_id
              AND u.organization = (SELECT organization FROM users WHERE id = :user_id)
            '''
        ), {"device_id": device_id, "user_id": user_id}).fetchone()
        if row is None:
            return None
        return {"id": row.id, "device_mac": row.device_mac, "device_name": row.device_name}


def get_pieces_for_device(device_mac: str, limit: int = 20) -> list:
    """Return the last `limit` pieces for a device, oldest-first (chart-friendly)."""
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            SELECT piece_seq, piece_started_at_ms, piece_completed_at_ms,
                   idle_before_ms, total_cycle_time_ms, total_stitching_ms,
                   total_adjustment_ms, total_stitches, avg_stitch_hz,
                   adjustment_count, trim_and_wipe_time_ms, status,
                   segments, received_at
            FROM pieces
            WHERE device_mac = :device_mac
            ORDER BY received_at DESC
            LIMIT :limit
            '''
        ), {"device_mac": device_mac, "limit": limit}).fetchall()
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
            "avg_stitch_hz":         float(r.avg_stitch_hz) if r.avg_stitch_hz is not None else None,
            "adjustment_count":      r.adjustment_count,
            "trim_and_wipe_time_ms": r.trim_and_wipe_time_ms,
            "status":                r.status,
            "segments":              r.segments,   # JSONB → list of dicts already
            "received_at":           r.received_at.isoformat() if r.received_at else None,
        } for r in rows]


def get_org_summary(user_id: int) -> dict:
    """Org-wide roll-up for the header strip: devices, activity, throughput, stitching ratio."""
    with engine.connect() as conn:
        row = conn.execute(text(
            '''
            WITH user_org AS (
                SELECT organization FROM users WHERE id = :user_id
            ),
            org_devices AS (
                SELECT d.device_mac
                FROM devices d
                JOIN users u   ON u.id = d.user_id
                JOIN user_org o ON o.organization = u.organization
            ),
            today AS (
                SELECT device_mac, total_stitching_ms, total_cycle_time_ms,
                       total_adjustment_ms, trim_and_wipe_time_ms
                FROM pieces
                WHERE device_mac IN (SELECT device_mac FROM org_devices)
                  AND received_at::date = CURRENT_DATE
            ),
            active AS (
                SELECT DISTINCT device_mac
                FROM pieces
                WHERE device_mac IN (SELECT device_mac FROM org_devices)
                  AND received_at > NOW() - INTERVAL '5 minutes'
            )
            SELECT
                (SELECT COUNT(*) FROM org_devices)                              AS total_devices,
                (SELECT COUNT(*) FROM active)                                   AS active_devices,
                (SELECT COUNT(*) FROM today)                                    AS pieces_today,
                (SELECT COALESCE(SUM(total_stitching_ms), 0) FROM today)        AS sum_stitching_ms,
                (SELECT COALESCE(SUM(total_cycle_time_ms), 0) FROM today)       AS sum_cycle_ms,
                (SELECT COALESCE(SUM(total_adjustment_ms), 0) FROM today)       AS sum_adjustment_ms,
                (SELECT COALESCE(AVG(trim_and_wipe_time_ms), 0) FROM today)     AS avg_trim_wipe_ms,
                (SELECT organization FROM user_org)                             AS organization
            '''
        ), {"user_id": user_id}).fetchone()

        total   = int(row.total_devices or 0)
        active  = int(row.active_devices or 0)
        cycle   = int(row.sum_cycle_ms or 0)
        stitch  = int(row.sum_stitching_ms or 0)
        return {
            "organization":         row.organization,
            "total_devices":        total,
            "active_devices":       active,
            "idle_devices":         max(total - active, 0),
            "pieces_today":         int(row.pieces_today or 0),
            "stitching_ratio_pct":  (stitch * 100.0 / cycle) if cycle > 0 else 0.0,
            "sum_stitching_ms":     stitch,
            "sum_cycle_ms":         cycle,
            "sum_adjustment_ms":    int(row.sum_adjustment_ms or 0),
            "avg_trim_wipe_ms":     float(row.avg_trim_wipe_ms) if row.avg_trim_wipe_ms is not None else 0.0,
        }


# ============================================================
# Machines — first-class entities that persist across device swaps.
# ============================================================

def _get_user_org(user_id: int) -> str | None:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT organization FROM users WHERE id = :id"),
            {"id": user_id},
        ).fetchone()
        return row.organization if row else None


def create_machine(user_id: int, name: str, model: str | None = None,
                   serial_number: str | None = None, description: str | None = None,
                   max_rpm: int = 0) -> dict | None:
    """Create a machine owned by user_id, scoped to their organization."""
    org = _get_user_org(user_id)
    if org is None:
        return None
    with engine.begin() as conn:
        row = conn.execute(text(
            '''
            INSERT INTO machines (name, model, serial_number, description,
                                  max_rpm, user_id, organization)
            VALUES (:name, :model, :serial_number, :description,
                    :max_rpm, :user_id, :organization)
            RETURNING id, name, model, serial_number, description, max_rpm, created_at
            '''
        ), {
            "name": name, "model": model, "serial_number": serial_number,
            "description": description, "max_rpm": max_rpm,
            "user_id": user_id, "organization": org,
        }).fetchone()
    return {
        "id":            row.id,
        "name":          row.name,
        "model":         row.model,
        "serial_number": row.serial_number,
        "description":   row.description,
        "max_rpm":       row.max_rpm,
        "created_at":    row.created_at.isoformat(),
    }


def get_machines_for_org(user_id: int) -> list:
    """
    List every machine in the requester's organization, each enriched with:
      - `device`:       the paired device (mac + id) or None
      - `latest_piece`: most recent piece attributed to this machine
      - `rollup`:       today's aggregates
    """
    with engine.connect() as conn:
        result = conn.execute(text(
            '''
            WITH user_org AS (
                SELECT organization FROM users WHERE id = :user_id
            ),
            org_machines AS (
                SELECT m.id, m.name, m.model, m.serial_number, m.description,
                       m.max_rpm, m.created_at
                FROM machines m
                JOIN user_org o ON o.organization = m.organization
            ),
            piece_rollup AS (
                SELECT
                    machine_id,
                    COUNT(*)                      AS pieces_today,
                    AVG(total_cycle_time_ms)      AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    AVG(trim_and_wipe_time_ms)    AS avg_trim_wipe_ms,
                    SUM(adjustment_count)         AS total_adjustments_today,
                    MAX(received_at)              AS last_piece_at
                FROM pieces
                WHERE received_at::date = CURRENT_DATE
                  AND machine_id IS NOT NULL
                GROUP BY machine_id
            )
            SELECT
                om.id, om.name, om.model, om.serial_number, om.description,
                om.max_rpm, om.created_at,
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
                lp.received_at           AS latest_received_at
            FROM org_machines om
            LEFT JOIN devices d ON d.machine_id = om.id
            LEFT JOIN piece_rollup pr ON pr.machine_id = om.id
            LEFT JOIN LATERAL (
                SELECT piece_seq, total_cycle_time_ms, total_stitching_ms,
                       total_adjustment_ms, adjustment_count, status, received_at
                FROM pieces
                WHERE machine_id = om.id
                ORDER BY received_at DESC
                LIMIT 1
            ) lp ON TRUE
            ORDER BY om.created_at DESC
            '''
        ), {"user_id": user_id}).fetchall()

        out = []
        for r in result:
            out.append({
                "id":            r.id,
                "name":          r.name,
                "model":         r.model,
                "serial_number": r.serial_number,
                "description":   r.description,
                "max_rpm":       r.max_rpm,
                "created_at":    r.created_at.isoformat() if r.created_at else None,
                "device": {
                    "id":          r.device_id,
                    "device_mac":  r.device_mac,
                    "device_name": r.device_name,
                } if r.device_id else None,
                "rollup": {
                    "pieces_today":            int(r.pieces_today or 0),
                    "avg_cycle_time_ms":       float(r.avg_cycle_time_ms) if r.avg_cycle_time_ms is not None else None,
                    "avg_stitching_ratio":     float(r.avg_stitching_ratio) if r.avg_stitching_ratio is not None else None,
                    "avg_trim_wipe_ms":        float(r.avg_trim_wipe_ms) if r.avg_trim_wipe_ms is not None else None,
                    "total_adjustments_today": int(r.total_adjustments_today or 0),
                    "last_piece_at":           r.last_piece_at.isoformat() if r.last_piece_at else None,
                },
                "latest_piece": {
                    "piece_seq":           r.latest_piece_seq,
                    "total_cycle_time_ms": r.latest_cycle_time_ms,
                    "total_stitching_ms":  r.latest_stitching_ms,
                    "total_adjustment_ms": r.latest_adjustment_ms,
                    "adjustment_count":    r.latest_adjustment_count,
                    "status":              r.latest_status,
                    "received_at":         r.latest_received_at.isoformat() if r.latest_received_at else None,
                } if r.latest_received_at else None,
            })
        return out


def get_machine_for_org(machine_id: int, user_id: int) -> dict | None:
    """Fetch one machine, org-scoped. Returns None if not in the requester's org."""
    with engine.connect() as conn:
        row = conn.execute(text(
            '''
            SELECT m.id, m.name, m.model, m.serial_number, m.description,
                   m.max_rpm, m.created_at
            FROM machines m
            JOIN users u ON u.id = m.user_id
            WHERE m.id = :machine_id
              AND m.organization = (SELECT organization FROM users WHERE id = :user_id)
            '''
        ), {"machine_id": machine_id, "user_id": user_id}).fetchone()
        if row is None:
            return None
        return {
            "id":            row.id,
            "name":          row.name,
            "model":         row.model,
            "serial_number": row.serial_number,
            "description":   row.description,
            "max_rpm":       row.max_rpm,
            "created_at":    row.created_at.isoformat() if row.created_at else None,
        }


def update_machine(machine_id: int, user_id: int, fields: dict) -> bool:
    """Update selected columns on a machine, org-scoped. Returns True if a row was updated."""
    allowed = {"name", "model", "serial_number", "description", "max_rpm"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    params = {**updates, "machine_id": machine_id, "user_id": user_id}
    with engine.begin() as conn:
        r = conn.execute(text(f"""
            UPDATE machines
            SET {set_clause}
            WHERE id = :machine_id
              AND organization = (SELECT organization FROM users WHERE id = :user_id)
        """), params)
        return r.rowcount > 0


def delete_machine(machine_id: int, user_id: int) -> bool:
    """Delete a machine, org-scoped. Devices previously paired to it are unpaired."""
    with engine.begin() as conn:
        r = conn.execute(text("""
            DELETE FROM machines
            WHERE id = :machine_id
              AND organization = (SELECT organization FROM users WHERE id = :user_id)
        """), {"machine_id": machine_id, "user_id": user_id})
        return r.rowcount > 0


def pair_device_to_machine(machine_id: int, device_id: int, user_id: int) -> tuple[bool, str]:
    """Bind a device to a machine. Both must be in the requester's org."""
    with engine.begin() as conn:
        # Both org-scoped in one shot: verify + update
        r = conn.execute(text('''
            UPDATE devices
            SET machine_id = :machine_id
            WHERE id = :device_id
              AND user_id IN (
                  SELECT id FROM users
                  WHERE organization = (SELECT organization FROM users WHERE id = :user_id)
              )
              AND EXISTS (
                  SELECT 1 FROM machines
                  WHERE id = :machine_id
                    AND organization = (SELECT organization FROM users WHERE id = :user_id)
              )
        '''), {"machine_id": machine_id, "device_id": device_id, "user_id": user_id})
        if r.rowcount == 0:
            return False, "device or machine not found in your organization"
        return True, "paired"


def unpair_device_from_machine(machine_id: int, user_id: int) -> bool:
    """Unpair whichever device is currently attached to this machine, org-scoped."""
    with engine.begin() as conn:
        r = conn.execute(text('''
            UPDATE devices
            SET machine_id = NULL
            WHERE machine_id = :machine_id
              AND user_id IN (
                  SELECT id FROM users
                  WHERE organization = (SELECT organization FROM users WHERE id = :user_id)
              )
        '''), {"machine_id": machine_id, "user_id": user_id})
        return r.rowcount > 0


# ============================================================
# Lines — machines assembled into ordered stations for line balancing.
# ============================================================

def create_line(user_id: int, name: str, description: str | None = None) -> dict | None:
    org = _get_user_org(user_id)
    if org is None:
        return None
    with engine.begin() as conn:
        row = conn.execute(text('''
            INSERT INTO lines (name, description, organization, user_id)
            VALUES (:name, :description, :organization, :user_id)
            RETURNING id, name, description, created_at
        '''), {"name": name, "description": description, "organization": org, "user_id": user_id}).fetchone()
    return {
        "id":          row.id,
        "name":        row.name,
        "description": row.description,
        "created_at":  row.created_at.isoformat(),
        "stations":    [],
    }


def get_lines_for_org(user_id: int) -> list:
    """List every line in the org with station count + today's rollup + bottleneck hint."""
    with engine.connect() as conn:
        result = conn.execute(text('''
            WITH user_org AS (
                SELECT organization FROM users WHERE id = :user_id
            ),
            org_lines AS (
                SELECT l.id, l.name, l.description, l.created_at
                FROM lines l
                JOIN user_org uo ON uo.organization = l.organization
            ),
            station_counts AS (
                SELECT line_id, COUNT(*) AS station_count
                FROM line_stations
                GROUP BY line_id
            ),
            line_rollup AS (
                SELECT
                    line_id,
                    COUNT(*)                   AS pieces_today,
                    AVG(total_cycle_time_ms)   AS avg_cycle_time_ms,
                    AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                    MAX(received_at)           AS last_piece_at
                FROM pieces
                WHERE received_at::date = CURRENT_DATE
                  AND line_id IS NOT NULL
                GROUP BY line_id
            )
            SELECT ol.id, ol.name, ol.description, ol.created_at,
                   COALESCE(sc.station_count, 0)  AS station_count,
                   lr.pieces_today, lr.avg_cycle_time_ms, lr.avg_stitching_ratio,
                   lr.last_piece_at
            FROM org_lines ol
            LEFT JOIN station_counts sc ON sc.line_id = ol.id
            LEFT JOIN line_rollup    lr ON lr.line_id = ol.id
            ORDER BY ol.created_at DESC
        '''), {"user_id": user_id}).fetchall()

        return [{
            "id":            r.id,
            "name":          r.name,
            "description":   r.description,
            "created_at":    r.created_at.isoformat() if r.created_at else None,
            "station_count": int(r.station_count or 0),
            "rollup": {
                "pieces_today":        int(r.pieces_today or 0),
                "avg_cycle_time_ms":   float(r.avg_cycle_time_ms) if r.avg_cycle_time_ms is not None else None,
                "avg_stitching_ratio": float(r.avg_stitching_ratio) if r.avg_stitching_ratio is not None else None,
                "last_piece_at":       r.last_piece_at.isoformat() if r.last_piece_at else None,
            },
        } for r in result]


def get_line_for_org(line_id: int, user_id: int) -> dict | None:
    """Line detail — all stations left-to-right with per-machine rollups + is_bottleneck flag."""
    with engine.connect() as conn:
        # Line header
        line = conn.execute(text('''
            SELECT l.id, l.name, l.description, l.created_at
            FROM lines l
            WHERE l.id = :line_id
              AND l.organization = (SELECT organization FROM users WHERE id = :user_id)
        '''), {"line_id": line_id, "user_id": user_id}).fetchone()
        if line is None:
            return None

        # Stations with machine + device + today's rollup
        stations = conn.execute(text('''
            WITH per_machine AS (
                SELECT machine_id,
                       COUNT(*)                       AS pieces_today,
                       AVG(total_cycle_time_ms)       AS avg_cycle_time_ms,
                       AVG(total_stitching_ms::float / NULLIF(total_cycle_time_ms, 0)) AS avg_stitching_ratio,
                       AVG(idle_before_ms)            AS avg_idle_before_ms,
                       MAX(received_at)               AS last_piece_at
                FROM pieces
                WHERE line_id = :line_id
                  AND received_at::date = CURRENT_DATE
                GROUP BY machine_id
            )
            SELECT ls.id AS station_id, ls.station_index,
                   m.id AS machine_id, m.name AS machine_name, m.model AS machine_model,
                   d.id AS device_id, d.device_mac,
                   pm.pieces_today, pm.avg_cycle_time_ms, pm.avg_stitching_ratio,
                   pm.avg_idle_before_ms, pm.last_piece_at
            FROM line_stations ls
            JOIN machines m ON m.id = ls.machine_id
            LEFT JOIN devices d ON d.machine_id = m.id
            LEFT JOIN per_machine pm ON pm.machine_id = m.id
            WHERE ls.line_id = :line_id
            ORDER BY ls.station_index ASC
        '''), {"line_id": line_id}).fetchall()

        station_list = []
        max_cycle = None
        max_cycle_station_id = None
        for s in stations:
            entry = {
                "station_id":    s.station_id,
                "station_index": s.station_index,
                "machine": {
                    "id":    s.machine_id,
                    "name":  s.machine_name,
                    "model": s.machine_model,
                },
                "device": {
                    "id":         s.device_id,
                    "device_mac": s.device_mac,
                } if s.device_id else None,
                "rollup": {
                    "pieces_today":        int(s.pieces_today or 0),
                    "avg_cycle_time_ms":   float(s.avg_cycle_time_ms) if s.avg_cycle_time_ms is not None else None,
                    "avg_stitching_ratio": float(s.avg_stitching_ratio) if s.avg_stitching_ratio is not None else None,
                    "avg_idle_before_ms":  float(s.avg_idle_before_ms) if s.avg_idle_before_ms is not None else None,
                    "last_piece_at":       s.last_piece_at.isoformat() if s.last_piece_at else None,
                },
                "is_bottleneck": False,   # filled after loop
            }
            station_list.append(entry)
            if s.avg_cycle_time_ms is not None:
                if max_cycle is None or s.avg_cycle_time_ms > max_cycle:
                    max_cycle = s.avg_cycle_time_ms
                    max_cycle_station_id = s.station_id

        # Bottleneck = station with the longest average cycle time today (needs ≥2 stations with data)
        stations_with_data = sum(1 for e in station_list if e["rollup"]["avg_cycle_time_ms"] is not None)
        if max_cycle_station_id is not None and stations_with_data >= 2:
            for e in station_list:
                if e["station_id"] == max_cycle_station_id:
                    e["is_bottleneck"] = True

        return {
            "id":          line.id,
            "name":        line.name,
            "description": line.description,
            "created_at":  line.created_at.isoformat() if line.created_at else None,
            "stations":    station_list,
        }


def update_line(line_id: int, user_id: int, fields: dict) -> bool:
    allowed = {"name", "description"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    params = {**updates, "line_id": line_id, "user_id": user_id}
    with engine.begin() as conn:
        r = conn.execute(text(f'''
            UPDATE lines SET {set_clause}
            WHERE id = :line_id
              AND organization = (SELECT organization FROM users WHERE id = :user_id)
        '''), params)
        return r.rowcount > 0


def delete_line(line_id: int, user_id: int) -> bool:
    with engine.begin() as conn:
        r = conn.execute(text('''
            DELETE FROM lines
            WHERE id = :line_id
              AND organization = (SELECT organization FROM users WHERE id = :user_id)
        '''), {"line_id": line_id, "user_id": user_id})
        return r.rowcount > 0


def add_station_to_line(line_id: int, machine_id: int, user_id: int) -> tuple[bool, str]:
    """Append a machine to the end of the line. Both must be in the requester's org."""
    with engine.begin() as conn:
        # Verify both belong to this org
        ok = conn.execute(text('''
            SELECT 1
            FROM lines l, machines m
            WHERE l.id = :line_id AND m.id = :machine_id
              AND l.organization = (SELECT organization FROM users WHERE id = :user_id)
              AND m.organization = (SELECT organization FROM users WHERE id = :user_id)
        '''), {"line_id": line_id, "machine_id": machine_id, "user_id": user_id}).fetchone()
        if not ok:
            return False, "line or machine not in your organization"

        # Next available index
        next_idx = conn.execute(text('''
            SELECT COALESCE(MAX(station_index), 0) + 1 AS next_idx
            FROM line_stations WHERE line_id = :line_id
        '''), {"line_id": line_id}).fetchone().next_idx

        try:
            conn.execute(text('''
                INSERT INTO line_stations (line_id, machine_id, station_index)
                VALUES (:line_id, :machine_id, :station_index)
            '''), {"line_id": line_id, "machine_id": machine_id, "station_index": next_idx})
        except Exception as e:
            return False, f"machine may already be on another line: {e}"
    return True, "added"


def remove_station(line_id: int, station_id: int, user_id: int) -> bool:
    """Remove one station and re-pack the remaining indices to keep them contiguous."""
    with engine.begin() as conn:
        # Delete only if the line belongs to the requester's org
        r = conn.execute(text('''
            DELETE FROM line_stations
            WHERE id = :station_id AND line_id = :line_id
              AND line_id IN (
                  SELECT id FROM lines
                  WHERE organization = (SELECT organization FROM users WHERE id = :user_id)
              )
        '''), {"station_id": station_id, "line_id": line_id, "user_id": user_id})
        if r.rowcount == 0:
            return False
        # Re-pack indices so 1..N contiguous. Update via a subquery pattern that PG accepts.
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


def get_org_hourly_throughput(user_id: int) -> list:
    """
    Today's piece count grouped by hour (0..23) for the requester's organization.
    Returns [{"hour": 0..23, "piece_count": N}, ...] — one entry per hour that
    had at least one piece.
    """
    with engine.connect() as conn:
        rows = conn.execute(text('''
            WITH user_org AS (
                SELECT organization FROM users WHERE id = :user_id
            ),
            org_devices AS (
                SELECT d.device_mac
                FROM devices d
                JOIN users u   ON u.id = d.user_id
                JOIN user_org o ON o.organization = u.organization
            )
            SELECT EXTRACT(HOUR FROM received_at)::int AS hour, COUNT(*) AS piece_count
            FROM pieces
            WHERE device_mac IN (SELECT device_mac FROM org_devices)
              AND received_at::date = CURRENT_DATE
            GROUP BY hour
            ORDER BY hour
        '''), {"user_id": user_id}).fetchall()
        return [{"hour": int(r.hour), "piece_count": int(r.piece_count)} for r in rows]


def move_station(line_id: int, station_id: int, direction: str, user_id: int) -> bool:
    """Swap this station with its neighbour in the given direction ("up" | "down")."""
    if direction not in ("up", "down"):
        return False
    with engine.begin() as conn:
        # Verify org
        this_row = conn.execute(text('''
            SELECT ls.id, ls.station_index
            FROM line_stations ls
            JOIN lines l ON l.id = ls.line_id
            WHERE ls.id = :station_id AND ls.line_id = :line_id
              AND l.organization = (SELECT organization FROM users WHERE id = :user_id)
        '''), {"station_id": station_id, "line_id": line_id, "user_id": user_id}).fetchone()
        if this_row is None:
            return False

        offset = -1 if direction == "up" else 1
        neighbour = conn.execute(text('''
            SELECT id, station_index FROM line_stations
            WHERE line_id = :line_id AND station_index = :idx
        '''), {"line_id": line_id, "idx": this_row.station_index + offset}).fetchone()
        if neighbour is None:
            return False   # already at the end

        # Swap using a temporary out-of-range index to sidestep the UNIQUE constraint.
        conn.execute(text('UPDATE line_stations SET station_index = -1 WHERE id = :id'),
                     {"id": this_row.id})
        conn.execute(text('UPDATE line_stations SET station_index = :idx WHERE id = :id'),
                     {"idx": this_row.station_index, "id": neighbour.id})
        conn.execute(text('UPDATE line_stations SET station_index = :idx WHERE id = :id'),
                     {"idx": this_row.station_index + offset, "id": this_row.id})
        return True
