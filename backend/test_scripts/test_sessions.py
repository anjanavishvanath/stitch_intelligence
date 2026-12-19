"""Operator sessions (Phase 4.0) test against a THROWAWAY local Postgres. Never point it at Neon.

    psql "$TEST_DATABASE_URL" -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
    TEST_DATABASE_URL=postgresql://stitch_user:stitch_pass@localhost:5432/stitch_db \
        python backend/test_scripts/test_sessions.py

Needs a fresh schema (creates its own platform admin, orgs and devices). Uses Flask's test
client; the broker call is stubbed, so no Mosquitto is needed. Session events go straight
to db_helpers.insert_session_event, as the ingestor would call it.
Prints PASS/FAIL per check and exits non-zero on any failure.
"""
import os, sys, subprocess
from datetime import timedelta

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ.update(DATABASE_URL=os.environ["TEST_DATABASE_URL"],
                  JWT_SECRET_KEY="x" * 40, PLATFORM_ADMIN_PASSWORD="platformpass1")
sys.path.insert(0, BACKEND)
subprocess.run([sys.executable, os.path.join(BACKEND, "scripts/create_platform_admin.py"),
                "--email", "pa@example.com", "--username", "platform"], capture_output=True, text=True)

import utilities.device_helpers as dh
dh.register_device_client = lambda mac, pw: None   # no broker in tests
from main import app
from utilities.db_helpers import (
    engine, insert_piece, insert_session_event, PIECE_INSERTED,
    SESSION_OK, SESSION_DUPLICATE, SESSION_UNKNOWN_DEVICE, SESSION_INVALID, SESSION_NO_OPEN,
)
from sqlalchemy import text

c = app.test_client()
fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
    if not cond: fails.append(name)
def H(tok): return {"Authorization": f"Bearer {tok}"}
def login(email, pw): return c.post("/api/auth/login", json={"email": email, "password": pw}).json["access"]
def q(sql, **kw):
    with engine.begin() as conn:
        return conn.execute(text(sql), kw).fetchall()

# --- setup: org A (2 devices on 2 machines, one on a line), org B (1 device) -------------
pa = login("pa@example.com", "platformpass1")
def make_org(name, email, user):
    r = c.post("/api/admin/orgs", headers=H(pa), json={"name": name, "timezone": "Asia/Colombo", "admin_email": email})
    c.post("/api/auth/accept-invite", json={"token": r.json["invite"]["token"], "email": email, "username": user, "password": "password1"})
    return login(email, "password1")
a = make_org("Acme Garments", "a@acme.com", "acme_admin")
b = make_org("Beta Apparel", "b@beta.com", "beta_admin")
iv = c.post("/api/org/invites", headers=H(a), json={"email": "v@acme.com", "role": "viewer"}).json
c.post("/api/auth/accept-invite", json={"token": iv["token"], "email": "v@acme.com", "username": "viewer1", "password": "password1"})
v = login("v@acme.com", "password1")

def add_device(tok, mac, machine_name):
    mid = c.post("/api/machines", headers=H(tok), json={"name": machine_name}).json["id"]
    slpt = c.post("/api/devices/provision", headers=H(tok), json={"enrollment_id": mac}).json["slpt"]
    assert c.post("/api/devices/activate", json={"slpt": slpt, "mac": mac}).status_code == 200
    did = next(d["id"] for d in c.get("/api/devices/by_user", headers=H(tok)).json["devices"] if d["enrollment_id"] == mac)
    assert c.post(f"/api/machines/{mid}/pair", headers=H(tok), json={"device_id": did}).status_code == 200
    return mid

MAC1, MAC2, MAC3, MACB = "AA:00:00:00:00:01", "AA:00:00:00:00:02", "AA:00:00:00:00:03", "BB:00:00:00:00:01"
m1 = add_device(a, MAC1, "M1")
m2 = add_device(a, MAC2, "M2")
m3 = add_device(a, MAC3, "M3 old firmware")
mb = add_device(b, MACB, "BM1")
line = c.post("/api/lines", headers=H(a), json={"name": "L1"}).json["id"]
c.post(f"/api/lines/{line}/stations", headers=H(a), json={"machine_id": m1})

ALICE_BADGE, BOB_BADGE, NEW_BADGE = "04A1B2C3", "04B0B0B0", "04C0FFEE"
alice = c.post("/api/operators", headers=H(a), json={"name": "Alice", "badge_uid": ALICE_BADGE}).json["id"]
bob = c.post("/api/operators", headers=H(a), json={"name": "Bob", "badge_uid": BOB_BADGE}).json["id"]
bea = c.post("/api/operators", headers=H(b), json={"name": "Bea", "badge_uid": ALICE_BADGE}).json["id"]

UP = 10_000_000   # pretend uptime (ms) when events are "sent"
def ev(mac, etype, boot, seq=None, badge=None, ago_s=0, reason=None, idle_s=None):
    """Event that happened ago_s seconds before it was sent (sent = now)."""
    e = {"device_mac": mac, "type": etype, "boot_id": boot, "event_at_ms": UP - int(ago_s * 1000),
         "sent_at_ms": UP}
    if seq is not None: e["event_seq"] = seq
    if badge is not None: e["operator_uid"] = badge
    if reason is not None: e["reason"] = reason
    if idle_s is not None: e["last_activity_ms"] = e["event_at_ms"] - int(idle_s * 1000)
    return insert_session_event(mac, e)
def piece(mac, boot, seq, badge, ago_s=0):
    return insert_piece(mac, {"piece_seq": seq, "boot_id": boot, "operator_uid": badge,
                              "piece_completed_at_ms": UP - int(ago_s * 1000), "sent_at_ms": UP,
                              "total_cycle_time_ms": 10000, "total_stitching_ms": 8000,
                              "status": "COMPLETED", "segments": []})
def sessions(mac):
    return q("""SELECT id, boot_id, login_seq, machine_id, line_id, operator_id, operator_badge_uid,
                       started_at, ended_at, end_reason, org_id
                FROM operator_sessions WHERE device_mac = :m ORDER BY id""", m=mac)
def machine(tok, mid):
    return next(m for m in c.get("/api/machines", headers=H(tok)).json["machines"] if m["id"] == mid)

# --- validation ----------------------------------------------------------------------------
check("unknown device", ev("11:22:33:44:55:66", "login", 1, 1, ALICE_BADGE) == SESSION_UNKNOWN_DEVICE)
check("bad type invalid", ev(MAC1, "dance", 1, 1, ALICE_BADGE) == SESSION_INVALID)
check("missing boot_id invalid", insert_session_event(MAC1, {"type": "login", "event_seq": 1, "operator_uid": ALICE_BADGE}) == SESSION_INVALID)
check("bad badge invalid", ev(MAC1, "login", 1, 1, "zz") == SESSION_INVALID)
check("missing event_seq invalid", ev(MAC1, "login", 1, None, ALICE_BADGE) == SESSION_INVALID)
check("nothing stored for invalid events", sessions(MAC1) == [])

# --- login, snapshot, duplicate, current operator -----------------------------------------
BOOT1 = 111
check("boot ok", ev(MAC1, "boot", BOOT1, 1) == SESSION_OK)
check("login ok", ev(MAC1, "login", BOOT1, 2, "04:a1:b2:c3", ago_s=3600) == SESSION_OK)
s = sessions(MAC1)
check("one open session", len(s) == 1 and s[0].ended_at is None, s)
check("snapshot org/machine/line/operator", s[0].machine_id == m1 and s[0].line_id == line and s[0].operator_id == alice and s[0].operator_badge_uid == ALICE_BADGE, s)
check("login backdated ~1 h", abs((q("SELECT now() AS n")[0].n - s[0].started_at) - timedelta(hours=1)) < timedelta(seconds=30), s[0].started_at)
check("duplicate login ignored", ev(MAC1, "login", BOOT1, 2, ALICE_BADGE, ago_s=3600) == SESSION_DUPLICATE and len(sessions(MAC1)) == 1)
check("piece in session", piece(MAC1, BOOT1, 1, ALICE_BADGE, ago_s=600) == PIECE_INSERTED)
cur = machine(a, m1)["current_operator"]
check("current operator from session", cur and cur["id"] == alice and cur["source"] == "session" and cur["since"], cur)

# --- badge swap: explicit logout(replaced) + login ----------------------------------------
check("logout replaced", ev(MAC1, "logout", BOOT1, 3, ALICE_BADGE, ago_s=300, reason="replaced") == SESSION_OK)
check("bob login", ev(MAC1, "login", BOOT1, 4, BOB_BADGE, ago_s=300) == SESSION_OK)
s = sessions(MAC1)
check("alice closed as replaced, bob open", s[0].end_reason == "replaced" and s[0].ended_at is not None and s[1].ended_at is None and s[1].operator_id == bob, s)
check("repeat logout finds nothing open", ev(MAC1, "logout", BOOT1, 3, ALICE_BADGE, ago_s=300, reason="replaced") == SESSION_NO_OPEN)
check("org B cannot see A machine sessions", all(m["current_operator"] is None for m in c.get("/api/machines", headers=H(b)).json["machines"]))

# --- login whose predecessor's logout never arrived ---------------------------------------
check("alice login without bob logout", ev(MAC1, "login", BOOT1, 6, ALICE_BADGE, ago_s=200) == SESSION_OK)
s = sessions(MAC1)
check("bob closed by the new login", s[1].end_reason == "replaced" and s[1].ended_at == s[2].started_at and s[2].ended_at is None, s)

# --- idle logout ends at last activity ----------------------------------------------------
check("idle logout", ev(MAC1, "logout", BOOT1, 7, ALICE_BADGE, ago_s=0, reason="idle", idle_s=150) == SESSION_OK)
s = sessions(MAC1)
check("idle session ends 150 s before the logout", s[2].end_reason == "idle" and abs((s[2].ended_at - s[2].started_at) - timedelta(seconds=50)) < timedelta(seconds=5), (s[2].started_at, s[2].ended_at))
check("no current operator after logout", machine(a, m1)["current_operator"] is None)
check("unknown reason stored as other", ev(MAC1, "login", BOOT1, 8, BOB_BADGE) == SESSION_OK and ev(MAC1, "logout", BOOT1, 9, BOB_BADGE, reason="zzz") == SESSION_OK and sessions(MAC1)[-1].end_reason == "other")

# --- reboot closes the old boot's session at its last piece -------------------------------
BOOT2 = 222
ev(MAC2, "login", BOOT1, 1, BOB_BADGE, ago_s=1800)
piece(MAC2, BOOT1, 1, BOB_BADGE, ago_s=1200)
check("boot event of a new boot", ev(MAC2, "boot", BOOT2, 1) == SESSION_OK)
s = sessions(MAC2)
pt = q("SELECT received_at FROM pieces WHERE device_mac = :m AND boot_id = :b", m=MAC2, b=BOOT1)[0].received_at
check("reboot closes at last piece", s[0].end_reason == "reboot" and s[0].ended_at == pt, (s[0].ended_at, pt))
ev(MAC2, "login", BOOT2, 2, BOB_BADGE, ago_s=7200)   # open, 2 h old, no activity since
check("stale open session not current", machine(a, m2)["current_operator"] is None)
check("a later boot's login also closes it (no boot event)", ev(MAC2, "login", 333, 1, BOB_BADGE) == SESSION_OK and sessions(MAC2)[1].end_reason == "reboot" and sessions(MAC2)[1].ended_at == sessions(MAC2)[1].started_at)
ev(MAC2, "logout", 333, 2, BOB_BADGE)

# --- older firmware keeps the piece-based current operator --------------------------------
insert_piece(MAC3, {"piece_seq": 1, "operator_uid": ALICE_BADGE, "total_cycle_time_ms": 1000, "status": "COMPLETED", "segments": []})
cur = machine(a, m3)["current_operator"]
check("old firmware: current operator from latest piece", cur and cur["id"] == alice and cur["source"] == "piece", cur)

# --- org scoping of badges ----------------------------------------------------------------
ev(MACB, "login", BOOT1, 1, ALICE_BADGE, ago_s=60)
sb = sessions(MACB)
check("B device resolves badge to B operator", sb[0].operator_id == bea and sb[0].org_id != s[0].org_id, sb)
check("B cannot list Alice's sessions", c.get(f"/api/operators/{alice}/sessions", headers=H(b)).status_code == 404)
check("A cannot list Bea's sessions", c.get(f"/api/operators/{bea}/sessions", headers=H(a)).status_code == 404)

# --- unregistered badge + back-fill -------------------------------------------------------
ev(MAC2, "login", 444, 1, NEW_BADGE, ago_s=900)
cur = machine(a, m2)["current_operator"]
check("unregistered badge is current, no name", cur and cur["id"] is None and cur["badge_uid"] == NEW_BADGE, cur)
check("unregistered badge session has no operator", sessions(MAC2)[-1].operator_id is None)
r = c.post("/api/operators", headers=H(a), json={"name": "Chandra", "badge_uid": NEW_BADGE, "backfill_days": 7}).json
check("registration back-fills the session", r["backfilled_sessions"] == 1 and sessions(MAC2)[-1].operator_id == r["id"], r)
ev(MAC2, "logout", 444, 2, NEW_BADGE)

# --- sessions endpoint + attended time ----------------------------------------------------
rs = c.get(f"/api/operators/{alice}/sessions", headers=H(v))
check("viewer can list sessions", rs.status_code == 200, rs.json)
al = rs.json
check("alice has 2 sessions, newest first", len(al) == 2 and al[0]["started_at"] > al[-1]["started_at"], al)
first = al[-1]
check("first session: 1 piece, M1, ~55 min", first["pieces"] == 1 and first["machine"]["id"] == m1 and abs(first["duration_ms"] - 3300_000) < 30_000 and first["end_reason"] == "replaced", first)
check("missing operator 404", c.get("/api/operators/999999/sessions", headers=H(a)).status_code == 404)

day_start, now = (lambda r: (r.d, r.n))(q("""SELECT date_trunc('day', now() AT TIME ZONE 'Asia/Colombo') AT TIME ZONE 'Asia/Colombo' AS d, now() AS n""")[0])
def overlap(lo, hi):
    lo, hi = max(lo, day_start), min(hi, now)
    return max(0.0, (hi - lo).total_seconds())
expect = sum(overlap(x.started_at, x.ended_at) for x in sessions(MAC1) if x.operator_id == alice)
today = c.get(f"/api/operators/{alice}", headers=H(a)).json["today"]
check("attended_ms = clipped sum of Alice's sessions", today["attended_ms"] is not None and abs(today["attended_ms"] / 1000 - expect) < 2, (today["attended_ms"], expect))
check("sessions_today counted", today["sessions_today"] == sum(1 for x in sessions(MAC1) if x.operator_id == alice and x.ended_at > day_start))

# Overlapping sessions (same badge on two machines) are merged, not double counted.
before = c.get(f"/api/operators/{bob}", headers=H(a)).json["today"]["attended_ms"] or 0
ev(MAC1, "login", 555, 1, BOB_BADGE, ago_s=100); ev(MAC2, "login", 555, 1, BOB_BADGE, ago_s=100)
ev(MAC1, "logout", 555, 2, BOB_BADGE, ago_s=40); ev(MAC2, "logout", 555, 2, BOB_BADGE, ago_s=40)
after = c.get(f"/api/operators/{bob}", headers=H(a)).json["today"]["attended_ms"]
check("overlapping sessions merged (60 s, not 120 s)", abs((after - before) / 1000 - min(60, overlap(now - timedelta(seconds=100), now - timedelta(seconds=40)))) < 2, (before, after))

nobody = c.post("/api/operators", headers=H(a), json={"name": "Nobody"}).json["id"]
t = c.get(f"/api/operators/{nobody}", headers=H(a)).json["today"]
check("operator with no sessions: attended unknown", t["attended_ms"] is None and t["pieces_per_attended_hour"] is None and t["sessions_today"] == 0, t)

print("\nFAILED:", fails or "none")
sys.exit(1 if fails else 0)
