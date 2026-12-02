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
from utilities.db_helpers import insert_piece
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
check("insert piece", insert_piece(MAC, {"piece_seq": 1, "total_cycle_time_ms": 1000, "total_stitching_ms": 800, "status": "COMPLETED", "segments": []}))
check("unknown MAC dropped", insert_piece("11:22:33:44:55:66", {"piece_seq": 1}) is False)
sa = c.get("/api/summary", headers=H(a)).json; sb = c.get("/api/summary", headers=H(b)).json
check("A summary 1 piece", sa["pieces_today"] == 1 and sa["organization"] == "Acme Garments", sa)
check("B summary 0", sb["pieces_today"] == 0, sb)
check("hourly A", sum(h["piece_count"] for h in c.get("/api/summary/hourly", headers=H(a)).json["hourly"]) == 1)
ld = c.get(f"/api/lines/{l['id']}", headers=H(a)).json; check("line rollup", ld["stations"][0]["rollup"]["pieces_today"] == 1, ld)
check("B cannot read A device pieces", c.get(f"/api/devices/{did}/pieces", headers=H(b)).status_code == 404)
check("A device pieces", len(c.get(f"/api/devices/{did}/pieces", headers=H(a)).json["pieces"]) == 1)
mach = c.get("/api/machines", headers=H(a)).json["machines"]; check("machine rollup", mach[0]["rollup"]["pieces_today"] == 1)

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
