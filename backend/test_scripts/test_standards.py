"""Standard times (Phase 4.1) test against a THROWAWAY local Postgres. Never point it at Neon.

    psql "$TEST_DATABASE_URL" -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
    TEST_DATABASE_URL=postgresql://stitch_user:stitch_pass@localhost:5432/stitch_db \
        python backend/test_scripts/test_standards.py

Needs a fresh schema (creates its own platform admin, orgs and devices). Uses Flask's test
client; the broker call is stubbed. Pieces and sessions go straight to db_helpers, as the
ingestor would call it. Prints PASS/FAIL per check and exits non-zero on any failure.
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
from utilities.db_helpers import engine, insert_piece, insert_session_event, PIECE_INSERTED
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

# --- setup: org A with a 2-station line + a loose machine, org B with one line ---------------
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
m1, m2, m3 = add_device(a, MAC1, "M1"), add_device(a, MAC2, "M2"), add_device(a, MAC3, "Loose")
mb = add_device(b, MACB, "BM1")
line = c.post("/api/lines", headers=H(a), json={"name": "L1"}).json["id"]
c.post(f"/api/lines/{line}/stations", headers=H(a), json={"machine_id": m1})
c.post(f"/api/lines/{line}/stations", headers=H(a), json={"machine_id": m2})
st1, st2 = [s["station_id"] for s in c.get(f"/api/lines/{line}", headers=H(a)).json["stations"]]
lineb = c.post("/api/lines", headers=H(b), json={"name": "BL"}).json["id"]
c.post(f"/api/lines/{lineb}/stations", headers=H(b), json={"machine_id": mb})
stb = c.get(f"/api/lines/{lineb}", headers=H(b)).json["stations"][0]["station_id"]

UP = 10_000_000
seqs = {}
def piece(mac, ago_s=0, status="COMPLETED", cycle=20000, badge=None):
    seqs[mac] = seqs.get(mac, 0) + 1
    p = {"piece_seq": seqs[mac], "boot_id": 7, "piece_completed_at_ms": UP - int(ago_s * 1000),
         "sent_at_ms": UP, "total_cycle_time_ms": cycle, "total_stitching_ms": cycle // 2,
         "status": status, "segments": []}
    if badge: p["operator_uid"] = badge
    assert insert_piece(mac, p) == PIECE_INSERTED
    return q("SELECT id, style_id, operation_id, standard_time_ms FROM pieces WHERE device_mac = :m AND piece_seq = :s AND boot_id = 7",
             m=mac, s=seqs[mac])[0]

# --- styles CRUD + validation -----------------------------------------------------------------
r = c.post("/api/styles", headers=H(a), json={"code": " PO-4471 ", "name": "Polo"})
check("create style (trimmed)", r.status_code == 201 and r.json["code"] == "PO-4471", r.json)
polo = r.json["id"]
check("dup code refused", c.post("/api/styles", headers=H(a), json={"code": "PO-4471"}).status_code == 409)
check("code required", c.post("/api/styles", headers=H(a), json={"name": "x"}).status_code == 400)
check("viewer cannot create style", c.post("/api/styles", headers=H(v), json={"code": "V1"}).status_code == 403)
check("viewer can list styles", c.get("/api/styles", headers=H(v)).status_code == 200)
check("B same code allowed", c.post("/api/styles", headers=H(b), json={"code": "PO-4471"}).status_code == 201)
bstyle = c.get("/api/styles", headers=H(b)).json[0]["id"]
check("B cannot read A style", c.get(f"/api/styles/{polo}", headers=H(b)).status_code == 404)
check("B cannot patch A style", c.patch(f"/api/styles/{polo}", headers=H(b), json={"name": "pwn"}).status_code == 404)
check("B cannot edit A bulletin", c.put(f"/api/styles/{polo}/operations", headers=H(b), json={"operations": []}).status_code == 404)

ops = [{"name": "Attach collar", "standard_time_ms": 30000}, {"name": "Hem", "standard_time_ms": 15000}]
r = c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": ops})
check("bulletin set", r.status_code == 200 and [o["seq"] for o in r.json["operations"]] == [1, 2], r.json)
collar, hem = [o["id"] for o in r.json["operations"]]
check("bad standard refused", c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [{"name": "x", "standard_time_ms": 0}]}).status_code == 400)
check("float-but-whole standard ok, bad id refused",
      c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [{"id": 999999, "name": "x", "standard_time_ms": 1000.0}]}).status_code == 400)
check("list shows totals", next(s for s in c.get("/api/styles", headers=H(a)).json if s["id"] == polo)["total_standard_ms"] == 45000)

# --- mapping + changeover validation ---------------------------------------------------------
check("map before any run ok", c.put(f"/api/lines/{line}/stations/{st1}/operation", headers=H(a), json={"style_id": polo, "operation_id": collar}).status_code == 200)
check("op of other style refused", c.put(f"/api/lines/{line}/stations/{st2}/operation", headers=H(b), json={"style_id": bstyle, "operation_id": hem}).status_code == 404)
check("B cannot map A station", c.put(f"/api/lines/{line}/stations/{st1}/operation", headers=H(b), json={"style_id": bstyle, "operation_id": collar}).status_code == 404)
check("A cannot map B's style on A line", c.put(f"/api/lines/{line}/stations/{st1}/operation", headers=H(a), json={"style_id": bstyle, "operation_id": collar}).status_code == 400)
check("station of other line refused", c.put(f"/api/lines/{line}/stations/{stb}/operation", headers=H(a), json={"style_id": polo, "operation_id": collar}).status_code == 404)
check("B cannot set A line style", c.post(f"/api/lines/{line}/style", headers=H(b), json={"style_id": bstyle}).status_code == 404)
check("A cannot run B style", c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": bstyle}).status_code == 400)
check("viewer cannot change style", c.post(f"/api/lines/{line}/style", headers=H(v), json={"style_id": polo}).status_code == 403)
check("naive started_at refused", c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": polo, "started_at": "2026-01-01T08:00:00"}).status_code == 400)

before = piece(MAC1, ago_s=7200)      # 2 h ago, no style yet
check("piece without run has no standard", before.standard_time_ms is None and before.style_id is None)

now = q("SELECT now() AS n")[0].n
check("too-old backdate refused", c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": polo, "started_at": (now - timedelta(hours=30)).isoformat()}).status_code == 400)
r = c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": polo, "started_at": (now - timedelta(hours=1)).isoformat()})
check("backdated changeover 1 h", r.status_code == 200 and r.json["restamped_pieces"] == 0, r.json)
check("pre-run piece untouched", q("SELECT standard_time_ms FROM pieces WHERE id = :i", i=before.id)[0].standard_time_ms is None)

# --- ingest stamping --------------------------------------------------------------------------
p1 = piece(MAC1)
check("mapped station piece stamped", p1.style_id == polo and p1.operation_id == collar and p1.standard_time_ms == 30000, p1)
p2 = piece(MAC2)
check("unmapped station: style but no standard", p2.style_id == polo and p2.operation_id is None and p2.standard_time_ms is None, p2)
p3 = piece(MAC3)
check("machine not on a line: nothing", p3.style_id is None and p3.standard_time_ms is None)
old = piece(MAC1, ago_s=5400)    # outbox piece from 1.5 h ago, before the run started
check("outbox piece from before the run gets no standard", old.standard_time_ms is None, old)

r = c.put(f"/api/lines/{line}/stations/{st2}/operation", headers=H(a), json={"style_id": polo, "operation_id": hem})
check("mapping st2 fills its run pieces", r.status_code == 200 and r.json["filled_pieces"] == 1, r.json)
check("p2 now has hem standard", q("SELECT standard_time_ms FROM pieces WHERE id = :i", i=p2.id)[0].standard_time_ms == 15000)

d = c.get(f"/api/lines/{line}", headers=H(v)).json
check("line detail shows run + operations", d["style_run"]["style"]["id"] == polo and d["stations"][0]["operation"]["id"] == collar and d["stations"][1]["operation"]["name"] == "Hem", d)
check("performance = std / cycle", abs(d["stations"][0]["rollup"]["performance_pct"] - 150.0) < 0.01, d["stations"][0]["rollup"])
check("lines list shows style", next(l for l in c.get("/api/lines", headers=H(a)).json["lines"] if l["id"] == line)["style"]["code"] == "PO-4471")

# --- re-timing a standard only affects new pieces ---------------------------------------------
r = c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [
    {"id": hem, "name": "Hem", "standard_time_ms": 15000}, {"id": collar, "name": "Attach collar", "standard_time_ms": 36000},
    {"name": "Label", "standard_time_ms": 8000}]})
check("reorder + re-time keeps ids", r.status_code == 200 and [o["id"] for o in r.json["operations"]][:2] == [hem, collar], r.json)
label = r.json["operations"][2]["id"]
check("old piece keeps old standard", q("SELECT standard_time_ms FROM pieces WHERE id = :i", i=p1.id)[0].standard_time_ms == 30000)
check("new piece gets new standard", piece(MAC1).standard_time_ms == 36000)

# Removing an operation that pieces use deactivates it and drops its mapping.
r = c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [{"id": collar, "name": "Attach collar", "standard_time_ms": 36000}, {"id": label, "name": "Label", "standard_time_ms": 8000}]})
check("used op deactivated, not deleted", q("SELECT active FROM style_operations WHERE id = :i", i=hem)[0].active is False and q("SELECT operation_id FROM pieces WHERE id = :i", i=p2.id)[0].operation_id == hem)
check("its mapping is gone", c.get(f"/api/lines/{line}", headers=H(a)).json["stations"][1]["operation"] is None)
r = c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [{"id": collar, "name": "Attach collar", "standard_time_ms": 36000}]})
check("unused op deleted", q("SELECT COUNT(*) AS n FROM style_operations WHERE id = :i", i=label)[0].n == 0)
check("deactivated op id is not reusable", c.put(f"/api/styles/{polo}/operations", headers=H(a), json={"operations": [{"id": hem, "name": "Hem", "standard_time_ms": 1}]}).status_code == 400)

# --- changeover + backdated re-stamp ---------------------------------------------------------
tee = c.post("/api/styles", headers=H(a), json={"code": "TS-100", "name": "Tee"}).json["id"]
tee_ops = c.put(f"/api/styles/{tee}/operations", headers=H(a), json={"operations": [{"name": "Shoulder", "standard_time_ms": 12000}]}).json["operations"]
c.put(f"/api/lines/{line}/stations/{st1}/operation", headers=H(a), json={"style_id": tee, "operation_id": tee_ops[0]["id"]})
check("deactivating a running style refused", c.patch(f"/api/styles/{polo}", headers=H(a), json={"active": False}).status_code == 409)
run_start = q("SELECT started_at FROM line_style_runs WHERE line_id = :l AND ended_at IS NULL", l=line)[0].started_at
check("backdate before current run refused", c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": tee, "started_at": (run_start - timedelta(minutes=5)).isoformat()}).status_code == 400)
polo_30m = piece(MAC1, ago_s=1800)
recent = piece(MAC1, ago_s=60)
check("recent piece is polo", recent.style_id == polo and polo_30m.style_id == polo)
r = c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": tee, "started_at": (q("SELECT now() AS n")[0].n - timedelta(minutes=10)).isoformat()})
check("changeover backdated 10 min re-stamps", r.status_code == 200 and r.json["restamped_pieces"] >= 2, r.json)
rs = q("SELECT style_id, standard_time_ms FROM pieces WHERE id = :i", i=recent.id)[0]
check("recent piece now tee standard", rs.style_id == tee and rs.standard_time_ms == 12000, rs)
check("piece before the backdated start untouched", q("SELECT style_id, standard_time_ms FROM pieces WHERE id = :i", i=polo_30m.id)[0] == (polo, 36000))
check("B line untouched", q("SELECT COUNT(*) AS n FROM pieces WHERE device_mac = :m AND style_id IS NOT NULL", m=MACB)[0].n == 0)
runs = q("SELECT style_id, ended_at FROM line_style_runs WHERE line_id = :l ORDER BY started_at", l=line)
check("polo run closed, tee open", [x.style_id for x in runs] == [polo, tee] and runs[0].ended_at is not None and runs[1].ended_at is None, runs)
check("same style again is a no-op", c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": tee}).json.get("unchanged") is True)
check("end style", c.delete(f"/api/lines/{line}/style", headers=H(a)).status_code == 200 and c.get(f"/api/lines/{line}", headers=H(a)).json["style_run"] is None)
check("end again 409", c.delete(f"/api/lines/{line}/style", headers=H(a)).status_code == 409)
check("piece after end has no standard", piece(MAC1).standard_time_ms is None)

# --- operator efficiency ----------------------------------------------------------------------
c.post(f"/api/lines/{line}/style", headers=H(a), json={"style_id": tee})
ana = c.post("/api/operators", headers=H(a), json={"name": "Ana", "badge_uid": "04AAAA01"}).json["id"]
insert_session_event(MAC1, {"type": "login", "boot_id": 7, "event_seq": 1, "operator_uid": "04AAAA01",
                            "event_at_ms": UP - 600_000, "sent_at_ms": UP})          # logged in 10 min ago
for _ in range(3):
    piece(MAC1, ago_s=60, badge="04AAAA01")                                          # 3 x 12 s earned
piece(MAC1, ago_s=30, badge="04AAAA01", status="ABANDONED")                          # earns nothing
t = c.get(f"/api/operators/{ana}", headers=H(a)).json["today"]
check("earned = 3 completed x 12 s", t["earned_ms"] == 36000, t)
check("efficiency = earned / logged in", t["efficiency_pct"] is not None and abs(t["efficiency_pct"] - 36000 * 100 / t["attended_ms"]) < 0.01, t)
check("efficiency ~6% for 10 min", 5.5 < t["efficiency_pct"] < 6.5, t["efficiency_pct"])
check("no pieces without standard", t["pieces_without_standard"] == 0, t)
piece(MAC3, badge="04AAAA01")                                                         # loose machine
t = c.get(f"/api/operators/{ana}", headers=H(a)).json["today"]
check("loose-machine piece counted as without standard", t["pieces_without_standard"] == 1, t)
nob = c.post("/api/operators", headers=H(a), json={"name": "NoStd", "badge_uid": "04AAAA02"}).json["id"]
insert_session_event(MAC3, {"type": "login", "boot_id": 7, "event_seq": 1, "operator_uid": "04AAAA02",
                            "event_at_ms": UP - 600_000, "sent_at_ms": UP})
piece(MAC3, badge="04AAAA02")
t = c.get(f"/api/operators/{nob}", headers=H(a)).json["today"]
check("only non-standard pieces: efficiency unknown", t["efficiency_pct"] is None and t["pieces_without_standard"] == 1, t)

print("\nFAILED:", fails or "none")
sys.exit(1 if fails else 0)
