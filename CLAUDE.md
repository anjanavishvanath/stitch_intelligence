# Stitch Intelligence — Project Instructions

## What this is

Industrial IoT platform for real-time sewing-machine efficiency monitoring in
garment production lines. **ESP32-S3 nodes** capture per-stitch telemetry from
Juki/Hoshin industrial sewing machines, run a **piece-level segmentation
state machine** locally, and publish completed-piece JSON over **MQTT** to a
Fly.io-hosted broker. A **Flask API** ingests those pieces into **Neon
Postgres**, and a **React dashboard** surfaces machines, production lines,
operators, and bottleneck detection to factory supervisors.

## Stack and deployment

Everything runs on **Fly.io** as three separate apps sharing a region:

| App | Image | Purpose |
|---|---|---|
| `stitch-backend` | python:3.11-slim | Flask REST API, JWT auth, MQTT ingestor |
| `stitch-frontend` | node:22-alpine → nginx:alpine | React + Vite SPA, Rolldown bundler |
| `stitch-mqtt` | eclipse-mosquitto:2.0 | MQTT broker with **Dynamic Security plugin** |

**Database:** Neon Postgres (managed). Tables (see `sql/init_schema.sql`):
`organizations`, `users`, `invitations`, `refresh_tokens`, `provisioning_tokens`,
`machines`, `devices`, `lines`, `line_stations`, `pieces`. No TimescaleDB — plain
Postgres. Every org-owned table carries `org_id` (FK to `organizations`). Pieces are
indexed on `(org_id | device_mac | machine_id | line_id, received_at DESC)`, with FK
`ON DELETE SET NULL` for the machine/line snapshots. No migrations folder yet: while in
R&D the schema is rebuilt with `sql/maintenance/reset_schema.sql` + `init_schema.sql`.

**MQTT auth:** per-device username (MAC) + password issued at activation,
stored in Mosquitto's `dynamic-security.json` on a persistent volume.
Topic namespace: `stitch/device/<MAC>/pieces`.

## Repository layout

```
Stitch_Intelligence/
├── backend/
│   ├── main.py                     # Flask entry, routes, CORS
│   ├── mqtt_ingestor.py            # Separate process; subscribes `#`, snapshots machine_id/line_id into pieces at ingest
│   ├── utilities/
│   │   ├── auth_helpers.py         # JWT (access 15min, refresh 7d), bcrypt, invite accept, org_required / platform_admin_required guards
│   │   ├── org_helpers.py          # Platform admin: orgs. Org admin: invites, users, roles
│   │   ├── db_helpers.py           # All SQL (API + ingestor), every query scoped by org_id
│   │   ├── device_helpers.py       # SLPT generation, activation, machine/line/station handlers
│   │   └── broker_admin.py         # Mosquitto dynsec control client (createClient / setClientPassword)
│   ├── scripts/
│   │   └── create_platform_admin.py # One-off: create the platform admin (no HTTP route for this)
│   └── fly.toml
├── frontend/
│   ├── src/
│   │   ├── api.js                  # Axios + JWT Bearer injection + silent refresh queue on 401
│   │   ├── utilities/AuthProvider.jsx  # user from JWT claims (orgId, role, isPlatformAdmin), logout revokes refresh token
│   │   ├── utilities/roles.js      # canEdit / isOrgAdmin UI helpers (server enforces the same)
│   │   ├── components/ProtectedRoute.jsx  # scope="org" | "platform", optional roles
│   │   ├── components/InviteLink.jsx
│   │   ├── pages/
│   │   │   ├── Login.jsx, AcceptInvite.jsx  # no public signup
│   │   │   ├── TeamPage.jsx        # Org admin: invite, roles, deactivate
│   │   │   ├── OrgsPage.jsx        # Platform admin: create orgs + first-admin invite
│   │   │   ├── Dashboard.jsx       # KPI strip + line tiles + inline-SVG hourly throughput chart
│   │   │   ├── LinesPage.jsx       # Line list
│   │   │   ├── LineDetail.jsx      # Station strip with bottleneck highlight, add/remove/reorder
│   │   │   ├── MachinesPage.jsx    # Machine CRUD + device pair/unpair with inline expand
│   │   │   └── SensorsPage.jsx     # Device list + provisioning (admin only)
│   │   ├── App.jsx                 # Top nav (Dashboard/Lines/Machines/Sensors)
│   │   └── App.css                 # Custom design system — no Tailwind
│   ├── vite.config.js              # Rolldown bundler
│   └── fly.toml
├── mosquitto/
│   ├── mosquitto.fly.conf          # Fly config (dynsec plugin); dynamic-security.json lives only on the Fly volume
│   ├── config/mosquitto.conf       # Local Docker Compose config (anonymous)
│   └── fly.toml
├── firmware/
│   ├── firmware_v0.4_esp_idf/      # Production firmware
│   │   └── main/hardware_config.h  # PCB pinout — single source of truth
│   └── pulse_test/                 # Isolated PCNT pulse-counter for bench debugging
└── sql/
    ├── init_schema.sql
    └── maintenance/reset_schema.sql  # DESTRUCTIVE: drop all tables (R&D only)
```

## Firmware (ESP-IDF v6)

Target: **ESP32-S3**, 16 MB flash, single-app-large partition table. Built
with `idf.py`. `main.c` boot sequence:

1. NVS + WiFi STA; block until IP.
2. Load activation state from NVS (namespace `stitch_dev`).
   - Not activated → POST hardcoded 12-char SLPT + MAC to
     `/api/devices/activate`, store `mqtt_pass`, restart.
   - Activated → start MQTT with `(username=MAC, password=nvs.mqtt_pass)`.
3. Arm the **PCNT peripheral** for the stitch pulse (hardware edge counter
   with a 1 µs nanosecond glitch filter — no ISR, no software debounce).
4. Attach ISRs for foot / trim / wiper buttons (20 ms debounce in ISR).
5. Run the segmentation state machine; publish each piece.

**Peripherals on shared I²C bus:**

- **TSC2007** touch controller
- **TCA9534** GPIO expander (buttons + LEDs)
- **PN532** NFC reader (planned: operator badge → attaches `operator_uid` to each piece)

**Other peripherals:**

- **ST7789V LCD** (320×240) over i80 8-bit parallel, driven by **LVGL v9**
- **WS2812 NeoPixel** indicator via `led_strip` v3.x (device status: boot /
  wifi_wait / activating / idle / sewing / adjusting / finalizing / error)

**Segmentation state machine** (in `main.c`):

```
ST_IDLE ──stitch──► ST_SEWING ──300ms idle──► ST_ADJUSTING ──stitch──► ST_SEWING
                         │                          │
                         └──trim──► ST_FINALIZING ──wiper──► emit piece, back to ST_IDLE
                                                              │
                                                 60s silence ─┴► emit ABANDONED
```

Piece JSON schema (published QoS 1 on `stitch/device/<MAC>/pieces`):

```json
{
  "device_mac": "AA:BB:CC:DD:EE:FF",
  "piece_seq": 42,
  "piece_started_at_ms": 123456,
  "piece_completed_at_ms": 134567,
  "idle_before_ms": 2000,
  "total_cycle_time_ms": 11111,
  "total_stitching_ms": 8500,
  "total_adjustment_ms": 2000,
  "total_stitches": 540,
  "avg_stitch_hz": 63.5,
  "adjustment_count": 1,
  "trim_and_wipe_time_ms": 611,
  "status": "COMPLETED",
  "segments": [
    {"segment_index": 1, "type": "stitch", "stitch_count": 320, "duration_ms": 5000, "avg_hz": 64.0},
    {"segment_index": 2, "type": "adjust", "duration_ms": 2000},
    {"segment_index": 3, "type": "stitch", "stitch_count": 220, "duration_ms": 3500, "avg_hz": 62.9}
  ]
}
```

To force re-provisioning: set `DEBUG_FORCE_REACTIVATION 1`, flash once,
flip back to 0.

## Key backend flows

**Tenancy and accounts (invite-only).**
- A **platform admin** (`users.is_platform_admin`, `org_id` NULL) creates organizations.
  It is created only by `backend/scripts/create_platform_admin.py`; there is no HTTP route.
  Platform admins cannot read org data (`org_required` refuses them).
- `POST /api/admin/orgs` creates an org (name, slug, IANA timezone) **and** an invite for
  its first admin. There is no public signup.
- Org roles: `admin` (everything + device provisioning + team), `supervisor` (edit
  machines, lines, stations, pairing), `viewer` (read-only). Enforced per route in
  `main.py` with `@org_required(roles)`; the UI hides what a role can't do.
- **Invites:** `secrets.token_urlsafe(32)`, only the SHA-256 is stored, 72 h expiry,
  single use (atomic `UPDATE … WHERE accepted_at IS NULL … RETURNING`), email must match.
  Org and role come from the invite row, never from the request. The raw link is shown
  once to the inviter (no email service yet). An org can't lose its last active admin.

**Dual-JWT auth.** Access token 15 min, refresh 7 days. The access token carries
`org_id`, `org_name`, `role`, `is_platform_admin`; the refresh token carries no claims,
and `/auth/refresh` re-reads them from `users` (refusing inactive accounts), so role
changes and deactivation take effect within 15 min. Refresh JTIs are stored in
`refresh_tokens`; logout (called by the frontend) and deactivation revoke them. The
frontend refreshes silently, queues concurrent requests, and sends the user to /login
if refresh fails.

**Device provisioning (SLPT — single-use lightweight provisioning token):**
1. Org admin enters ESP32 MAC in dashboard → backend generates 12-char hex SLPT
   (10 min expiry, one-use, stored in `provisioning_tokens` with `org_id`).
   Refused (409) if the MAC already belongs to another org.
2. SLPT pasted into firmware source → firmware POSTs `{slpt, mac}` to
   `/api/devices/activate`.
3. Backend locks and consumes the token, creates the `devices` row for the token's
   org (refusing a MAC owned by another org), issues MQTT username/password via
   Mosquitto Dynamic Security, returns `mqtt_pass`. The MQTT password is not stored
   in Postgres. Re-provisioning a MAC is only possible from the org that owns it.

**Machine ↔ device pairing.** Devices can be paired to one machine
(`devices.machine_id` FK, unique). The ingestor (`db_helpers.insert_piece`)
snapshots `org_id`, `machine_id` and `line_id` into each piece from `devices` →
`line_stations`, so historical data survives later pairing changes. Pieces from a
MAC with no `devices` row are dropped.

**Lines and stations.** A `line` has an ordered list of `line_stations`,
each referencing one machine. `line_stations` has `UNIQUE(machine_id)` so a
machine belongs to at most one line. Bottleneck detection: the station with
the highest avg cycle time gets `is_bottleneck: true` in the line detail
response.

**Org scoping.** Every query filters by `org_id` taken from the verified JWT
(`current_org_id()`), never from the request body. Machines, lines, devices,
provisioning tokens, invitations and pieces all carry `org_id`. "Today" is the
calendar day in `organizations.timezone`, written as `received_at >= <day start>`
(index-friendly; never `received_at::date`).

## Common commands

**Full stack (Docker Compose, for local dev):**
```bash
docker compose up -d
docker compose logs -f
```

**Frontend** (from `frontend/`):
```bash
npm install
npm run dev        # Vite dev server on :3000 with HMR
npm run build
npm run lint
npm run test
```

**Backend** (from `backend/`):
```bash
pip install -r requirements.txt
python main.py     # Flask dev :5000
python mqtt_ingestor.py
python scripts/create_platform_admin.py --email you@example.com --username you   # once per DB
```

**Database reset (R&D only, destroys all data):**
```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
```

**Firmware** (from `firmware/firmware_v0.4_esp_idf/`):
```powershell
idf.py set-target esp32s3
idf.py menuconfig
idf.py build flash monitor
```

**Fly deploys:**
```bash
fly deploy -c backend/fly.toml
fly deploy -c frontend/fly.toml
fly deploy -c mosquitto/fly.toml

# Debugging a suspended frontend:
fly scale count 1 --app stitch-frontend
fly machine start <id>
```

## Environment variables

**Backend `.env`:**
- `JWT_SECRET_KEY` (min 32 bytes)
- `JWT_ACCESS_EXPIRES_SEC`, `JWT_REFRESH_EXPIRES_SEC`
- `DATABASE_URL` (Neon Postgres connection string, `sslmode=require`)
- `SLPT_EXPIRY_MINUTES` (default 10)
- `MQTT_BROKER_URL` (public broker address handed to devices at activation)
- `MQTT_BROKER`, `MQTT_PORT`, `MQTT_TOPIC`, `MQTT_USER`, `MQTT_PASSWORD` (ingestor)
- `DYNSEC_ADMIN_USER`, `DYNSEC_ADMIN_PASSWORD`, `DYNSEC_DEVICE_ROLE` (provisioning)
- `CORS_ALLOWED_ORIGINS` (comma-separated; defaults to `*` if unset)
- `INVITE_EXPIRY_HOURS` (default 72)

**Frontend `.env`:**
- `VITE_API_BASE_URL` (e.g. `https://stitch-backend.fly.dev`)

**Firmware (compile-time in `main.c`):**
- `WIFI_SSID`, `WIFI_PASS`
- `ACTIVATION_URL`, `MQTT_BROKER_URI`
- `SLPT` (fresh token from dashboard, single-use)

## Current phase

**Living progress ledger lives in `scope/progress.md`** — check there for
phase status, what's in flight, and the backlog. `scope/project_scope.md`
is the frozen original proposal and should not be edited.

Headline: Phase 3 complete (machines, dashboard, lines + bottleneck
detection). PCNT-based stitch counting shipped. **Phase 3.4 Operators +
NFC is next**, feeding the Phase 4 efficiency-analytics core (standard
times, operator/line efficiency, bottleneck trends). A maintenance module
(Phase 5) is explicitly held until the analytics core is trusted in
production.

## Conventions and preferences

- Custom design system in `App.css` — **no Tailwind, no component library**.
  Styles use BEM-ish class names (`.line-tile`, `.station-card--bottleneck`,
  `.app-nav__link`).
- Charts are **inline SVG** when possible (hourly throughput on the
  dashboard), not a charting library.
- All DB queries go through `db_helpers.py` (API and ingestor). No raw SQL in route
  handlers. Every function on org data takes `org_id`.
- Backend route handlers in `device_helpers.py` / `auth_helpers.py`; thin
  wrappers in `main.py` just register them.
- Firmware uses **ESP-IDF directly, not Arduino**. FreeRTOS tasks pinned
  where it matters (LVGL on core 1). ISRs are `IRAM_ATTR` and strictly
  deferred to tasks via queues.
- Snapshot pattern: anything that could change later (pairing, line
  assignment) is snapshotted onto the `pieces` row at ingest time, not
  joined live.
- All times in firmware are **ms since boot** (`esp_timer_get_time()/1000`),
  not wall-clock. Backend converts to UTC on ingest using `NOW() AT TIME ZONE
  'UTC'` as the piece-received baseline.
