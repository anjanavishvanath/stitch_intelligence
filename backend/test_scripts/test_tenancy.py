"""Org-isolation smoke test against a THROWAWAY local Postgres. Never point it at Neon.

    psql "$TEST_DATABASE_URL" -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
    TEST_DATABASE_URL=postgresql://stitch_user:stitch_pass@localhost:5432/stitch_db \
        python backend/test_scripts/test_tenancy.py

Uses Flask's test client; the broker call is stubbed, so no Mosquitto is needed.
Prints PASS/FAIL per check and exits non-zero on any failure.
"""
import os, sys, subprocess
BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ.update(DATABASE_URL=os.environ["TEST_DATABASE_URL"],
                  JWT_SECRET_KEY="x"*40, PLATFORM_ADMIN_PASSWORD="platformpass1")
sys.path.insert(0, BACKEND)
r = subprocess.run([sys.executable, os.path.join(BACKEND, "scripts/create_platform_admin.py"),
                    "--email", "PA@Example.com", "--username", "anjana"], capture_output=True, text=True)
print("script:", r.stdout.strip(), r.stderr.strip()[-300:])

import utilities.device_helpers as dh
dh.register_device_client = lambda mac, pw: None   # no broker in tests
from main import app
from utilities.db_helpers import insert_piece, engine, PIECE_INSERTED, PIECE_DUPLICATE, PIECE_UNKNOWN_DEVICE
from sqlalchemy import text
c = app.test_client()
fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
    if not cond: fails.append(name)

def login(email, pw):
    r = c.post("/api/auth/login", json={"email": email, "password": pw})
    return r
def H(tok): return {"Authorization": f"Bearer {tok}"}

r = login("pa@example.com", "platformpass1"); check("PA login", r.status_code == 200, r.json)
pa = r.json["access"]
check("signup route gone", c.post("/api/auth/signup", json={}).status_code == 404)
check("PA blocked from org data", c.get("/api/machines", headers=H(pa)).status_code == 403)

ra = c.post("/api/admin/orgs", headers=H(pa), json={"name": "Acme Garments", "timezone": "Asia/Colombo", "admin_email": "a@acme.com"})
check("create org A", ra.status_code == 201, ra.json)
rb = c.post("/api/admin/orgs", headers=H(pa), json={"name": "Beta Apparel", "timezone": "Asia/Colombo", "admin_email": "b@beta.com"})
check("create org B", rb.status_code == 201, rb.json)
check("dup slug refused", c.post("/api/admin/orgs", headers=H(pa), json={"name": "Acme Garments", "admin_email": "z@z.com"}).status_code == 409)
check("bad tz refused", c.post("/api/admin/orgs", headers=H(pa), json={"name": "X", "timezone": "Mars/Base", "admin_email": "q@q.com"}).status_code == 400)

ta, tb = ra.json["invite"]["token"], rb.json["invite"]["token"]
check("preview", c.get(f"/api/auth/invite?token={ta}").json.get("org_name") == "Acme Garments")
check("accept wrong email", c.post("/api/auth/accept-invite", json={"token": ta, "email": "x@acme.com", "username": "aa", "password": "password1"}).status_code == 400)
check("accept ok", c.post("/api/auth/accept-invite", json={"token": ta, "email": "A@acme.com", "username": "acme_admin", "password": "password1"}).status_code == 201)
check("accept reuse", c.post("/api/auth/accept-invite", json={"token": ta, "email": "a@acme.com", "username": "acme_admin2", "password": "password1"}).status_code == 400)
check("preview used", c.get(f"/api/auth/invite?token={ta}").status_code == 404)
c.post("/api/auth/accept-invite", json={"token": tb, "email": "b@beta.com", "username": "beta_admin", "password": "password1"})

A = login("a@acme.com", "password1").json; B = login("b@beta.com", "password1").json
a, b = A["access"], B["access"]

m = c.post("/api/machines", headers=H(a), json={"name": "M1"}); check("A create machine", m.status_code == 201, m.json)
mid = m.json["id"]
check("B cannot read A machine", c.get(f"/api/machines/{mid}", headers=H(b)).status_code == 404)
check("B cannot patch A machine", c.patch(f"/api/machines/{mid}", headers=H(b), json={"name": "pwn"}).status_code == 404)
r = c.patch(f"/api/machines/{mid}", headers=H(a), json={"name": "  M1 Overlock ", "model": "Juki DDL-8700", "serial_number": "  "})
check("A edit machine", r.status_code == 200 and r.json["name"] == "M1 Overlock" and r.json["model"] == "Juki DDL-8700" and r.json["serial_number"] is None, r.json)
check("edit blank name refused", c.patch(f"/api/machines/{mid}", headers=H(a), json={"name": "  "}).status_code == 400)
check("edit null name refused", c.patch(f"/api/machines/{mid}", headers=H(a), json={"name": None}).status_code == 400)
check("edit bad max_rpm refused", c.patch(f"/api/machines/{mid}", headers=H(a), json={"max_rpm": "fast"}).status_code == 400)
check("edit negative max_rpm refused", c.patch(f"/api/machines/{mid}", headers=H(a), json={"max_rpm": -5}).status_code == 400)
check("edit no fields refused", c.patch(f"/api/machines/{mid}", headers=H(a), json={"org_id": 999}).status_code == 400)
check("edit missing machine 404", c.patch("/api/machines/999999", headers=H(a), json={"name": "x"}).status_code == 404)
check("edit kept after bad input", c.get(f"/api/machines/{mid}", headers=H(a)).json["name"] == "M1 Overlock")
check("B cannot delete A machine", c.delete(f"/api/machines/{mid}", headers=H(b)).status_code == 404)
check("B machine list empty", c.get("/api/machines", headers=H(b)).json["machines"] == [])
l = c.post("/api/lines", headers=H(a), json={"name": "L1"}).json
check("B cannot add own-org-less station to A line", c.post(f"/api/lines/{l['id']}/stations", headers=H(b), json={"machine_id": mid}).status_code == 400)
check("A add station", c.post(f"/api/lines/{l['id']}/stations", headers=H(a), json={"machine_id": mid}).status_code == 200)

# invites + roles
iv = c.post("/api/org/invites", headers=H(a), json={"email": "v@acme.com", "role": "viewer"}); check("A invite viewer", iv.status_code == 201, iv.json)
c.post("/api/auth/accept-invite", json={"token": iv.json["token"], "email": "v@acme.com", "username": "viewer1", "password": "password1"})
v = login("v@acme.com", "password1").json["access"]
check("viewer can read", c.get("/api/machines", headers=H(v)).status_code == 200)
check("viewer cannot create", c.post("/api/machines", headers=H(v), json={"name": "x"}).status_code == 403)
check("viewer cannot edit machine", c.patch(f"/api/machines/{mid}", headers=H(v), json={"name": "x"}).status_code == 403)
check("viewer cannot invite", c.post("/api/org/invites", headers=H(v), json={"email": "q@acme.com", "role": "admin"}).status_code == 403)
check("viewer cannot provision", c.post("/api/devices/provision", headers=H(v), json={"enrollment_id": "AA:BB:CC:DD:EE:01"}).status_code == 403)
check("invite existing email refused", c.post("/api/org/invites", headers=H(a), json={"email": "b@beta.com", "role": "viewer"}).status_code == 409)
check("B cannot see A users", all(u["email"] != "a@acme.com" for u in c.get("/api/org/users", headers=H(b)).json["users"]))

# devices
MAC = "AA:BB:CC:DD:EE:01"
p = c.post("/api/devices/provision", headers=H(a), json={"enrollment_id": MAC}); check("A provision", p.status_code == 201)
bp = c.post("/api/devices/provision", headers=H(b), json={"enrollment_id": MAC}); check("B provision same MAC before activation (allowed)", bp.status_code == 201)
act = c.post("/api/devices/activate", json={"slpt": p.json["slpt"], "mac": MAC}); check("A activate", act.status_code == 200, act.json)
check("A token reuse", c.post("/api/devices/activate", json={"slpt": p.json["slpt"], "mac": MAC}).status_code == 403)
check("B stale token cannot steal", c.post("/api/devices/activate", json={"slpt": bp.json["slpt"], "mac": MAC}).status_code == 403)
check("B provision owned MAC refused", c.post("/api/devices/provision", headers=H(b), json={"enrollment_id": MAC}).status_code == 409)
p2 = c.post("/api/devices/provision", headers=H(a), json={"enrollment_id": MAC}); check("A re-provision own MAC", p2.status_code == 201)
dev = c.get("/api/devices/by_user", headers=H(a)).json["devices"]; check("A sees device", len(dev) == 1)
check("B sees no device", c.get("/api/devices/by_user", headers=H(b)).json["devices"] == [])
did = dev[0]["id"]
check("B cannot pair A device", c.post("/api/machines/{}/pair".format(c.post("/api/machines", headers=H(b), json={"name": "BM"}).json["id"]), headers=H(b), json={"device_id": did}).status_code == 404)
check("A pair", c.post(f"/api/machines/{mid}/pair", headers=H(a), json={"device_id": did}).status_code == 200)

# ingest
check("insert piece", insert_piece(MAC, {"piece_seq": 1, "total_cycle_time_ms": 1000, "total_stitching_ms": 800, "status": "COMPLETED", "segments": []}) == PIECE_INSERTED)
check("unknown MAC dropped", insert_piece("11:22:33:44:55:66", {"piece_seq": 1}) == PIECE_UNKNOWN_DEVICE)
sa = c.get("/api/summary", headers=H(a)).json; sb = c.get("/api/summary", headers=H(b)).json
check("A summary 1 piece", sa["pieces_today"] == 1 and sa["organization"] == "Acme Garments", sa)
check("B summary 0", sb["pieces_today"] == 0, sb)
check("hourly A", sum(h["piece_count"] for h in c.get("/api/summary/hourly", headers=H(a)).json["hourly"]) == 1)
ld = c.get(f"/api/lines/{l['id']}", headers=H(a)).json; check("line rollup", ld["stations"][0]["rollup"]["pieces_today"] == 1, ld)
check("B cannot read A device pieces", c.get(f"/api/devices/{did}/pieces", headers=H(b)).status_code == 404)
check("A device pieces", len(c.get(f"/api/devices/{did}/pieces", headers=H(a)).json["pieces"]) == 1)
mach = c.get("/api/machines", headers=H(a)).json["machines"]; check("machine rollup", mach[0]["rollup"]["pieces_today"] == 1)

# operators + badges (Phase 3.4)
MAC_B = "AA:BB:CC:DD:EE:02"
pb = c.post("/api/devices/provision", headers=H(b), json={"enrollment_id": MAC_B})
check("B activate own device", c.post("/api/devices/activate", json={"slpt": pb.json["slpt"], "mac": MAC_B}).status_code == 200)
oa = c.post("/api/operators", headers=H(a), json={"name": "Alice", "employee_code": "E1", "badge_uid": "04:a1:b2:c3"})
check("A create operator (badge normalised)", oa.status_code == 201 and oa.json["badge_uid"] == "04A1B2C3", oa.json)
alice = oa.json["id"]
check("bad badge refused", c.post("/api/operators", headers=H(a), json={"name": "X", "badge_uid": "ZZ12"}).status_code == 400)
check("name required", c.post("/api/operators", headers=H(a), json={"badge_uid": "0411223344"}).status_code == 400)
check("dup active badge in org refused", c.post("/api/operators", headers=H(a), json={"name": "Dup", "badge_uid": "04A1B2C3"}).status_code == 409)
check("viewer can list operators", c.get("/api/operators", headers=H(v)).status_code == 200)
check("viewer cannot create operator", c.post("/api/operators", headers=H(v), json={"name": "V"}).status_code == 403)
check("viewer cannot list unknown badges", c.get("/api/operators/unknown-badges", headers=H(v)).status_code == 403)
ob = c.post("/api/operators", headers=H(b), json={"name": "Bob", "badge_uid": "04A1B2C3"})
check("same badge allowed in another org", ob.status_code == 201, ob.json)
bob = ob.json["id"]
check("B cannot read A operator", c.get(f"/api/operators/{alice}", headers=H(b)).status_code == 404)
check("B cannot patch A operator", c.patch(f"/api/operators/{alice}", headers=H(b), json={"name": "pwn"}).status_code == 404)
check("B list has only Bob", [o["name"] for o in c.get("/api/operators", headers=H(b)).json] == ["Bob"])

def piece(seq, uid=None):
    d = {"piece_seq": seq, "total_cycle_time_ms": 2000, "total_stitching_ms": 1500, "status": "COMPLETED", "segments": []}
    if uid is not None: d["operator_uid"] = uid
    return d
check("A piece old spaced badge format", insert_piece(MAC, piece(10, "04 a1 b2 c3 ")) == PIECE_INSERTED)
check("B piece same badge", insert_piece(MAC_B, piece(11, "04A1B2C3")) == PIECE_INSERTED)
check("A piece unknown badge", insert_piece(MAC, piece(12, "0499AABB")) == PIECE_INSERTED)
check("A piece invalid badge still stored", insert_piece(MAC, piece(13, "not-a-badge")) == PIECE_INSERTED)
check("A piece no operator key", insert_piece(MAC, piece(14)) == PIECE_INSERTED)
ap = {pp["piece_seq"]: pp for pp in c.get(f"/api/devices/{did}/pieces", headers=H(a)).json["pieces"]}
check("A piece attributed to Alice", ap[10]["operator_id"] == alice and ap[10]["operator_name"] == "Alice", ap.get(10))
check("unknown badge kept raw, no operator", ap[12]["operator_id"] is None and ap[12]["operator_badge_uid"] == "0499AABB")
check("invalid badge stored as NULL", ap[13]["operator_badge_uid"] is None and ap[13]["operator_id"] is None)
bdid = c.get("/api/devices/by_user", headers=H(b)).json["devices"][0]["id"]
bpieces = c.get(f"/api/devices/{bdid}/pieces", headers=H(b)).json["pieces"]
check("B piece goes to Bob, never Alice", bpieces[-1]["operator_id"] == bob, bpieces)
detail = c.get(f"/api/operators/{alice}", headers=H(a)).json
check("Alice today 1 piece", detail["today"]["pieces_today"] == 1 and detail["today"]["machines"][0]["machine_id"] == mid, detail)
check("others excludes pieces with no operator", detail["today"]["machines"][0]["others_avg_cycle_time_ms"] is None, detail)
mach = c.get("/api/machines", headers=H(a)).json["machines"]
check("machine shows latest piece operator", mach[0]["latest_piece"]["piece_seq"] == 14 and mach[0]["current_operator"] is None, mach[0])
ub = c.get("/api/operators/unknown-badges", headers=H(a)).json
check("unknown badges lists 0499AABB", [u["badge_uid"] for u in ub] == ["0499AABB"] and ub[0]["piece_count"] == 1, ub)
check("B sees no A unknown badges", c.get("/api/operators/unknown-badges", headers=H(b)).json == [])
# B registers A's unknown badge with backfill: must not touch A's pieces
rb2 = c.post("/api/operators", headers=H(b), json={"name": "Bea", "badge_uid": "0499AABB", "backfill_days": 7})
check("B backfill cannot touch A pieces", rb2.status_code == 201 and rb2.json["backfilled_pieces"] == 0, rb2.json)
rc = c.post("/api/operators", headers=H(a), json={"name": "Chandra", "badge_uid": "0499AABB", "backfill_days": 7})
check("A register unknown badge with backfill", rc.status_code == 201 and rc.json["backfilled_pieces"] == 1, rc.json)
check("unknown badges now empty", c.get("/api/operators/unknown-badges", headers=H(a)).json == [])
check("moving a held badge refused", c.patch(f"/api/operators/{rc.json['id']}", headers=H(a), json={"badge_uid": "04A1B2C3", "backfill_days": 7}).status_code == 409)
# deactivate + reissue badge
check("deactivate Alice", c.patch(f"/api/operators/{alice}", headers=H(a), json={"active": False}).json["active"] is False)
od = c.post("/api/operators", headers=H(a), json={"name": "Dilan", "badge_uid": "04A1B2C3"})
check("reissue badge after deactivation", od.status_code == 201, od.json)
check("reactivating Alice conflicts", c.patch(f"/api/operators/{alice}", headers=H(a), json={"active": True}).status_code == 409)
insert_piece(MAC, piece(15, "04A1B2C3"))
ap = {pp["piece_seq"]: pp for pp in c.get(f"/api/devices/{did}/pieces", headers=H(a)).json["pieces"]}
check("reissued badge goes to Dilan, old piece keeps Alice", ap[15]["operator_id"] == od.json["id"] and ap[10]["operator_id"] == alice)
am = c.get(f"/api/operators/{alice}", headers=H(a)).json["today"]["machines"][0]
check("others = other logged-in operators only", am["others_avg_cycle_time_ms"] == 2000.0, am)
mach = c.get("/api/machines", headers=H(a)).json["machines"]
check("machine current operator", (mach[0]["current_operator"] or {}).get("name") == "Dilan", mach[0])
check("active must be bool", c.patch(f"/api/operators/{alice}", headers=H(a), json={"active": "yes"}).status_code == 400)
check("no DELETE route", c.delete(f"/api/operators/{alice}", headers=H(a)).status_code == 405)

# idempotent ingest + backdating (003)
def rows(sql, **kw):
    with engine.connect() as conn:
        return conn.execute(text(sql), kw).fetchall()
def ipiece(seq, boot=None, sent=None, done=100000):
    d = {"piece_seq": seq, "piece_completed_at_ms": done, "total_cycle_time_ms": 2000, "status": "COMPLETED", "segments": []}
    if boot is not None: d["boot_id"] = boot
    if sent is not None: d["sent_at_ms"] = sent
    return d
check("new piece with boot_id", insert_piece(MAC, ipiece(100, boot=0xDEADBEEF)) == PIECE_INSERTED)
check("same boot+seq is duplicate", insert_piece(MAC, ipiece(100, boot=0xDEADBEEF)) == PIECE_DUPLICATE)
check("same seq, new boot inserted", insert_piece(MAC, ipiece(100, boot=1)) == PIECE_INSERTED)
check("same boot+seq on another device inserted", insert_piece(MAC_B, ipiece(100, boot=0xDEADBEEF)) == PIECE_INSERTED)
n = rows("SELECT count(*) FROM pieces WHERE device_mac = :m AND piece_seq = 100", m=MAC)[0][0]
check("one row per (device, boot, seq)", n == 2, n)
insert_piece(MAC, ipiece(101)); insert_piece(MAC, ipiece(101))
n = rows("SELECT count(*) FROM pieces WHERE device_mac = :m AND piece_seq = 101", m=MAC)[0][0]
check("old firmware (no boot_id) unchanged: 2 rows", n == 2, n)
for seq, boot in ((102, -1), (103, 2**32), (104, "abc"), (105, True), (106, 12.5)):
    check(f"bad boot_id {boot!r} stored as NULL", insert_piece(MAC, ipiece(seq, boot=boot)) == PIECE_INSERTED
          and rows("SELECT boot_id FROM pieces WHERE device_mac = :m AND piece_seq = :s", m=MAC, s=seq)[0][0] is None)
def age_sec(seq):
    return rows("SELECT EXTRACT(EPOCH FROM ingested_at - received_at) FROM pieces WHERE device_mac = :m AND piece_seq = :s",
                m=MAC, s=seq)[0][0]
insert_piece(MAC, ipiece(110, boot=7, sent=100000 + 600000))
check("600 s old piece backdated ~10 min", abs(float(age_sec(110)) - 600) < 5, age_sec(110))
insert_piece(MAC, ipiece(111, boot=7, sent=100000))
check("fresh piece at arrival", abs(float(age_sec(111))) < 5, age_sec(111))
insert_piece(MAC, ipiece(112, boot=7, sent=50000))
check("negative age falls back to now", abs(float(age_sec(112))) < 5, age_sec(112))
insert_piece(MAC, ipiece(113, boot=7, sent=100000 + 25 * 3600 * 1000))
check(">24 h age falls back to now", abs(float(age_sec(113))) < 5, age_sec(113))
insert_piece(MAC, ipiece(114))
check("old firmware: received_at = ingested_at", abs(float(age_sec(114))) < 5, age_sec(114))

# users
users = c.get("/api/org/users", headers=H(a)).json["users"]
aid = [u for u in users if u["email"] == "a@acme.com"][0]["id"]
vid = [u for u in users if u["email"] == "v@acme.com"][0]["id"]
check("last admin cannot demote self", c.patch(f"/api/org/users/{aid}", headers=H(a), json={"role": "viewer"}).status_code == 409)
check("B cannot touch A user", c.patch(f"/api/org/users/{vid}", headers=H(b), json={"active": False}).status_code == 404)
check("deactivate viewer", c.patch(f"/api/org/users/{vid}", headers=H(a), json={"active": False}).status_code == 200)
check("deactivated login refused", login("v@acme.com", "password1").status_code == 403)

# refresh + logout
check("refresh ok", c.post("/api/auth/refresh", headers=H(A["refresh"])).status_code == 200)
check("logout", c.post("/api/auth/logout", headers=H(A["refresh"])).status_code == 200)
check("refresh after logout", c.post("/api/auth/refresh", headers=H(A["refresh"])).status_code == 401)
check("unknown login", login("nobody@x.com", "password1").status_code == 401)
check("orgs list", len(c.get("/api/admin/orgs", headers=H(pa)).json["organizations"]) == 2)
check("org admin cannot list orgs", c.get("/api/admin/orgs", headers=H(b)).status_code == 403)
print("FAILED:", fails if fails else "none")
sys.exit(1 if fails else 0)
