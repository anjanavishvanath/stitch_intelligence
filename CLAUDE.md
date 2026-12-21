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
`machines`, `devices`, `lines`, `line_stations`, `operators`, `pieces`, `operator_sessions`,
`styles`, `style_operations`, `line_style_runs`, `station_operations`. No TimescaleDB — plain
Postgres. Every org-owned table carries `org_id` (FK to `organizations`). Pieces are
indexed on `(org_id | device_mac | machine_id | line_id | operator_id, received_at DESC)`,
with FK `ON DELETE SET NULL` for the machine/line/operator snapshots. `pieces.received_at` is
the time axis for every query and means "when the piece was completed" (backdated at ingest
when the firmware held it back, see "Piece ingest"); `pieces.ingested_at` is the real arrival
time. Pieces have a partial unique key `(device_mac, boot_id, piece_seq) WHERE boot_id IS NOT NULL`. Neon is changed **only** by dbmate
migrations in `sql/migrations/`, applied by GitHub Actions (see "Database migrations").
`sql/init_schema.sql` is the full-schema snapshot for local Docker, kept equal to the
migrations by CI. Roles: `stitch_migrator` owns the tables and runs migrations;
`stitch_app` (backend + ingestor) may only SELECT/INSERT/UPDATE/DELETE.

**MQTT auth:** per-device username (MAC) + password issued at activation,
stored in Mosquitto's `dynamic-security.json` on a persistent volume.
Topic namespace: `stitch/device/<MAC>/pieces` and `stitch/device/<MAC>/sessions` (Phase 4.0).
Each device has its own dynsec role `device-<MAC>` whose only ACLs are
`publishClientSend allow` on those two topics, so a device can't publish as another
MAC (the ingestor trusts the MAC in the topic). `broker_admin.py` creates and assigns the
role at activation and deletes it on revoke. Note: the dynsec plugin does **not** expand
`%u`/`%c` in ACL topics (only the acl_file plugin does), hence one role per device.
The ingestor client uses role `subscriber-all`. Existing devices were moved off the old
shared `device` role with `backend/scripts/migrate_device_roles.py` (dry run, then `--apply`),
and given the sessions ACL with `backend/scripts/add_sessions_acl.py` (dry run, then `--apply`).
Mosquitto 2.0 PUBACKs and silently drops a denied QoS 1 publish from an MQTT 3.1.1 client, so
a missing ACL loses messages without any error on the device: ACLs go in before firmware.

## Repository layout

```
Stitch_Intelligence/
├── .github/workflows/
│   ├── db-migrations.yml           # check (throwaway PG) → preview (Neon branch per PR) / migrate (Neon prod on main)
│   └── db-preview-cleanup.yml      # deletes the PR's Neon branch on close
├── backend/
│   ├── main.py                     # Flask entry, routes, CORS
│   ├── mqtt_ingestor.py            # Separate process; persistent session (fixed client id, QoS 1), subscribes `#`, snapshots machine_id/line_id into pieces
│   ├── utilities/
│   │   ├── auth_helpers.py         # JWT (access 15min, refresh 7d), bcrypt, invite accept, org_required / platform_admin_required guards
│   │   ├── org_helpers.py          # Platform admin: orgs. Org admin: invites, users, roles
│   │   ├── db_helpers.py           # All SQL (API + ingestor), every query scoped by org_id
│   │   ├── device_helpers.py       # SLPT generation, activation, machine/line/station handlers
│   │   ├── operator_helpers.py     # /api/operators handlers (CRUD, unknown badges, today's numbers)
│   │   ├── style_helpers.py        # /api/styles + line changeover + station operation handlers (Phase 4.1)
│   │   ├── badge_uid.py            # NFC badge UID normalising (shared by API + ingestor)
│   │   └── broker_admin.py         # Mosquitto dynsec control client (per-device client + role device-<MAC>)
│   ├── scripts/
│   │   ├── create_platform_admin.py # One-off: create the platform admin (no HTTP route for this)
│   │   ├── migrate_device_roles.py  # One-off: shared `device` role -> per-device roles
│   │   └── add_sessions_acl.py      # One-off (Phase 4.0): add the sessions ACL to every device role
│   ├── test_scripts/
│   │   ├── test_tenancy.py          # org isolation, auth, devices, pieces, operators
│   │   ├── test_sessions.py         # operator sessions (Phase 4.0); needs a fresh schema
│   │   └── test_standards.py        # styles, standards, changeovers, efficiency (Phase 4.1); fresh schema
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
│   │   │   ├── LineDetail.jsx      # Running style + changeover, station strip with operation/standard, bottleneck, add/remove/reorder
│   │   │   ├── StylesPage.jsx      # Style list + create (Phase 4.1)
│   │   │   ├── StyleDetail.jsx     # Operation bulletin editor + paste from spreadsheet
│   │   │   ├── MachinesPage.jsx    # Machine CRUD + device pair/unpair, current operator
│   │   │   ├── OperatorsPage.jsx   # Operator roster, badge registration, unknown badges
│   │   │   ├── OperatorDetail.jsx  # One operator: today's KPIs, logged-in time, per-machine comparison, hourly chart, logins
│   │   │   └── SensorsPage.jsx     # Device list + provisioning (admin only)
│   │   ├── App.jsx                 # Top nav (Dashboard/Lines/Styles/Machines/Operators/Sensors)
│   │   └── App.css                 # Custom design system — no Tailwind
│   ├── vite.config.js              # Rolldown bundler
│   └── fly.toml
├── mosquitto/
│   ├── mosquitto.fly.conf          # Fly config (dynsec plugin); dynamic-security.json lives only on the Fly volume
│   ├── config/mosquitto.conf       # Local Docker Compose config (anonymous)
│   └── fly.toml
├── firmware/
│   ├── firmware_v0.4_esp_idf/      # Production firmware
│   │   ├── main/hardware_config.h  # PCB pinout — single source of truth
│   │   ├── main/piece_outbox.c     # RAM queue of pieces + session events awaiting the broker's PUBACK
│   │   └── main/state.c            # mutex-protected runtime state; operator login/logout + session event queue
│   └── pulse_test/                 # Isolated PCNT pulse-counter for bench debugging
├── tools/
│   └── device_simulator.py         # Publishes piece + session JSON like the firmware (--operator-uid, --duplicate, --age-sec, --legacy, --no-sessions, --event)
└── sql/
    ├── migrations/                 # dbmate migrations, NNN_name.sql — the only way Neon changes
    ├── init_schema.sql             # full-schema snapshot for local Docker; must match migrations (CI-checked)
    └── maintenance/reset_schema.sql  # DESTRUCTIVE: drop all tables (R&D only)
```

## Firmware (ESP-IDF v6)

Target: **ESP32-S3**, 16 MB flash, single-app-large partition table. Built
with `idf.py`. `main.c` boot sequence:

1. NVS + WiFi STA; block until IP (5 quick retries, then restart). After boot a lost AP is
   retried forever: 5 quick retries, then an `esp_timer` backoff of 1 s doubling to 30 s.
2. Load activation state from NVS (namespace `stitch_dev`).
   - Not activated → POST hardcoded 12-char SLPT + MAC to
     `/api/devices/activate`, store `mqtt_pass`, restart.
   - Activated → start MQTT with `(username=MAC, password=nvs.mqtt_pass)`.
3. Arm the **PCNT peripheral** for the stitch pulse (hardware edge counter
   with a 1 µs nanosecond glitch filter — no ISR, no software debounce).
4. Attach ISRs for foot / trim / wiper buttons (20 ms debounce in ISR).
5. Queue one `boot` session event, then run the segmentation state machine; push each piece
   and each operator login/logout event into the RAM outbox. A publisher task (core 0) sends
   the oldest entry at QoS 1 (pieces topic or sessions topic by entry kind), stamps
   `sent_at_ms`, and removes it only after the broker's PUBACK (10 s timeout, then resend).
   Outbox: 64 entries / 48 KB, drops the oldest when full; a reboot loses what is still queued.

**Peripherals on shared I²C bus:**

- **TSC2007** touch controller
- **TCA9534** GPIO expander (buttons + LEDs)
- **PN532** NFC reader: operator badge login. A card appearing on the reader is a tap;
  it logs that badge in (replacing the previous operator). Tapping the logged-in badge
  again does nothing. Logout = "LOG OUT" button on the LCD, or auto-logout after
  `OPERATOR_IDLE_LOGOUT_MS` (30 min) without a stitch. Reboot = logged out. The operator
  is latched when a piece starts and sent as `operator_uid` (uppercase hex, no separators).
  Every login/logout also goes out as a session event (see "Operator session events").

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
  "boot_id": 2864434397,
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
  "operator_uid": "04A1B2C3",
  "segments": [
    {"segment_index": 1, "type": "stitch", "stitch_count": 320, "duration_ms": 5000, "avg_hz": 64.0},
    {"segment_index": 2, "type": "adjust", "duration_ms": 2000},
    {"segment_index": 3, "type": "stitch", "stitch_count": 220, "duration_ms": 3500, "avg_hz": 62.9}
  ],
  "sent_at_ms": 734600
}
```

`boot_id` and `sent_at_ms` (migration 003) are optional; firmware before them sends neither
and is ingested exactly as before (no dedupe, timed at arrival). `boot_id` is a random uint32
drawn once per boot (`esp_random()` after WiFi is up); `piece_seq` restarts at 1 every boot,
so `(device_mac, boot_id, piece_seq)` identifies a piece. `sent_at_ms` is the uptime when this
copy was sent (appended by the publisher task, so a resend has a later value); the ingestor
uses `sent_at_ms - piece_completed_at_ms` as the piece's age.

`operator_uid` (Phase 3.4) is optional: firmware omits it when nobody is logged in, and
pre-3.4 firmware never sends it. The ingestor normalises it (strips spaces/colons,
uppercases) and stores NULL for anything that isn't 4-10 bytes of hex, without dropping
the piece.

**Operator session events** (Phase 4.0, QoS 1 on `stitch/device/<MAC>/sessions`, same outbox
as pieces so the order is preserved). The piece JSON is unchanged.

```json
{
  "device_mac": "AA:BB:CC:DD:EE:FF",
  "boot_id": 2864434397,
  "event_seq": 7,
  "type": "logout",
  "operator_uid": "04A1B2C3",
  "reason": "idle",
  "event_at_ms": 734100,
  "last_activity_ms": 633900,
  "sent_at_ms": 734600
}
```

- `type`: `boot` (once per boot, first in the stream, no operator), `login` (`reason`
  `badge`), `logout` (`reason` `button` | `idle` | `replaced`).
- A badge swap is `logout(replaced)` for the old badge, then `login` for the new one.
- `event_seq` restarts at 1 every boot (own counter, not `piece_seq`).
- `last_activity_ms` (logout only): for `idle`, the last stitch (or the login time if no
  stitch); otherwise equal to `event_at_ms`. The backend ends an idle session there, so the
  30 min wait before an auto-logout is never attended time.
- Times are uptime ms; the event time is backdated by `sent_at_ms - event_at_ms` like pieces.
- Firmware before 4.0 sends no session events: those devices have no sessions, and attended
  time shows as unknown for them. The firmware queues events in `state.c` (inside the state
  mutex, so the queue order is the state order, 8 deep, never blocking) and the segmentation
  loop turns them into JSON.

To force re-provisioning: put a fresh SLPT in `SLPT`, set `DEBUG_FORCE_REACTIVATION 1`
and flash. The NVS wipe runs once per firmware build (keyed on the ELF SHA-256, stored
as `reset_build` in NVS), so the restart after a successful activation keeps the new
credentials. Each SLPT is single-use: a rebuild needs a fresh one.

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

**Piece ingest (idempotent, loss-tolerant).** `insert_piece` returns `inserted`,
`duplicate` or `unknown_device`. It inserts with `ON CONFLICT DO NOTHING` against the unique
key `(device_mac, boot_id, piece_seq)` (partial, `boot_id IS NOT NULL`), so a QoS 1 redelivery
or a firmware resend is ignored. `received_at = now() - age` when the piece's age (from
`sent_at_ms`) is between 0 and 24 h, else `now()`; `ingested_at` defaults to `now()`. A bad
`boot_id` (not a whole number in 0..2^32-1) is stored as NULL, never dropping the piece. The
ingestor connects with a fixed client id (`MQTT_CLIENT_ID`, default `stitch-ingestor`),
`clean_session=False` and subscribes at QoS 1, so Mosquitto queues pieces for it while it is
down (`max_queued_messages 10000` in `mosquitto.fly.conf`). Only one process may use that
client id. Connection-level DB errors are retried 3 times (1, 2, 4 s) before a piece is
logged as `PIECE LOST`. Known limits: the firmware outbox is RAM only; the uptime clock is
uint32 ms, so ages across its 49.7-day wrap fall back to arrival time.

**Machine ↔ device pairing.** Devices can be paired to one machine
(`devices.machine_id` FK, unique). The ingestor (`db_helpers.insert_piece`)
snapshots `org_id`, `machine_id` and `line_id` into each piece from `devices` →
`line_stations`, so historical data survives later pairing changes. Pieces from a
MAC with no `devices` row are dropped.

**Operators and badges (Phase 3.4).** `operators` (org_id, name, employee_code,
badge_uid, active). One *active* holder per badge per org (partial unique index), so a
deactivated operator's badge can be reissued and the same physical badge may exist in two
orgs. At ingest `insert_piece` joins `operators` on the device's own org + badge + active
and snapshots `operator_id`; the raw badge is kept in `pieces.operator_badge_uid` even when
nobody holds it. `/api/operators`: list/detail for any role; create/PATCH and
`/unknown-badges` (badges on unattributed pieces, last N days) for admin + supervisor.
No DELETE: deactivate instead. Registering a badge can back-fill that org's pieces from it
(`backfill_days`, max 30), only where `operator_id IS NULL`. A machine's "current operator"
is the operator of its latest piece if it arrived within 30 min. Badge UIDs are not secret
(clonable), so attribution is analytics, not proof of identity.

**Operator sessions (Phase 4.0).** `operator_sessions`: one row per badge login on a device,
snapshotting `org_id`, `machine_id`, `line_id` and `operator_id` (ACTIVE holder of the badge in
the device's org, NULL if unregistered) at login. `ended_at` NULL = still logged in; a partial
unique index allows one open session per device. `db_helpers.insert_session_event` returns
`ok` / `duplicate` / `unknown_device` / `invalid` / `no_open_session`:
- `login`: duplicate if `(device_mac, boot_id, login_seq)` exists; otherwise closes whatever is
  still open on the device (`replaced`) and inserts.
- `logout`: closes the open session of that badge on that boot; `idle` ends at the last activity.
- Any event (incl. `boot`) closes the device's open sessions from other boots at their last
  activity (newest piece of that device + boot in the session, else its start), reason `reboot`.
- Queries treat an open session as running until now while it shows activity within
  `SESSION_IDLE_LIMIT_MIN` (30), else as ended at its last activity (dead node, lost logout).
- Attended time today = this operator's sessions clipped to the org day, merged with
  `range_agg` so the same badge on two machines isn't counted twice.
- API: `GET /api/operators/<id>/sessions?days=7` (any role, max 30 days); operator `today`
  gains `sessions_today`, `attended_ms`, `pieces_per_attended_hour` (NULL without sessions).
  A machine's `current_operator` comes from the open session on devices that send sessions
  (`source: "session"`, with `since` and `badge_uid`, `id` NULL for an unregistered badge),
  else from the latest piece within 30 min (`source: "piece"`).
- Registering a badge with `backfill_days` also fills `operator_id` on that badge's sessions.

**Standard times (Phase 4.1).** A `style` (garment style / SKU, unique `code` per org) has an
operation bulletin in `style_operations` (`seq`, `name`, `standard_time_ms` per piece; the UI
enters seconds and shows SMV minutes). `line_style_runs` records which style a line runs and
since when (one open run per line); `station_operations` maps (line station, style) to an
operation, kept per style so switching back restores the mapping.
- Ingest: `insert_piece` snapshots `style_id`, `operation_id` and `standard_time_ms` from the run
  covering the piece's own `received_at` and the station's mapping (active operations only).
  Any missing link leaves them NULL. Re-timing an operation only affects new pieces.
- Bulletin edits (`PUT /api/styles/<id>/operations`, full ordered list) keep the ids of rows
  sent with an id; operations left out are deleted, or deactivated if pieces use them, and
  their station mappings are removed. Styles are deactivated, never deleted (not while running).
- Changeover `POST /api/lines/<id>/style {style_id, started_at?}`: `started_at` may be up to
  24 h back but not before the current run's start, and then re-stamps that line's pieces since
  then. `DELETE /api/lines/<id>/style` stops the style. These are the only snapshot rewrites,
  plus: mapping a station (`PUT /api/lines/<id>/stations/<sid>/operation`) fills pieces of that
  station in the current run (max 24 h) that have no standard yet.
- Efficiency (operator `today`): `efficiency_pct` = Σ `standard_time_ms` of COMPLETED pieces ÷
  `attended_ms` × 100 (abandoned pieces earn nothing; None without >= 6 min logged in or without
  any piece carrying a standard), plus `earned_ms` and `pieces_without_standard`. Line detail:
  `style_run`, per station `operation` and `rollup.performance_pct` = Σ standard ÷ Σ cycle time of
  today's completed pieces with a standard (ignores idle between pieces).
- Reads for any role; writes (styles, bulletins, changeovers, mapping) for admin + supervisor.

**Lines and stations.** A `line` has an ordered list of `line_stations`,
each referencing one machine. `line_stations` has `UNIQUE(machine_id)` so a
machine belongs to at most one line. Bottleneck detection: the station with
the highest avg cycle time gets `is_bottleneck: true` in the line detail
response.

**Org scoping.** Every query filters by `org_id` taken from the verified JWT
(`current_org_id()`), never from the request body. Machines, lines, devices,
operators, provisioning tokens, invitations and pieces all carry `org_id`. "Today" is the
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

**Database migrations (dbmate v2.38, plain SQL):**

A schema change is one PR with two edits: a new `sql/migrations/NNN_name.sql`
(`-- migrate:up` / `-- migrate:down` sections, each run in one transaction) and the same
change in `sql/init_schema.sql` (new columns go at the END of the `CREATE TABLE`). Never
edit a migration that has run on production; add a new one.

- PR → `check` migrates a throwaway Postgres, tests rollback of the newest migration and
  diffs the result against `init_schema.sql`; `preview` migrates a fresh Neon branch
  `preview/pr-<n>` copied from production (deleted when the PR closes).
- Push to `main` → `migrate` runs `dbmate up` on Neon production (environment `production`).
- **Deploy order:** wait for `migrate` to be green, *then* `fly deploy -c backend/fly.toml`.
  Migrations run before new code, so each must work with the backend already running
  (expand/contract: add nullable columns/new tables first, drop old ones in a later release).

```bash
# local / manual (dbmate binary from github.com/amacneil/dbmate/releases)
export DBMATE_MIGRATIONS_DIR=sql/migrations DBMATE_NO_DUMP_SCHEMA=true
export DATABASE_URL="postgres://stitch_user:stitch_pass@localhost:5432/stitch_db?sslmode=disable"
dbmate new add_operators   # creates sql/migrations/<timestamp>_add_operators.sql; rename to NNN_
dbmate status
dbmate up
dbmate rollback            # newest migration only; never on production
```

Setup (once): GitHub environment `production` with secret `DATABASE_URL`
(stitch_migrator, **direct** host without `-pooler`, `sslmode=require`, no
`channel_binding`); repo secret `NEON_API_KEY`; repo variables `NEON_PROJECT_ID` and
optionally `NEON_PARENT_BRANCH` / `NEON_DATABASE` (default `neondb`). Keep `PG_MAJOR`
in the workflow equal to Neon's Postgres version.

**Database reset (R&D only, destroys all data):** run
`sql/maintenance/reset_schema.sql` on Neon as the table owner, then re-run the
"DB migrations" workflow (Actions → Run workflow). Local Docker DB:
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
fly deploy -c fly.toml --build-arg VITE_API_BASE_URL=https://stitch-backend.fly.dev
fly deploy -c mosquitto/fly.toml

# Debugging a suspended frontend:
fly scale count 1 --app stitch-frontend
fly machine start <id>
```

## Environment variables

**Backend `.env`:**
- `JWT_SECRET_KEY` (min 32 bytes)
- `JWT_ACCESS_EXPIRES_SEC`, `JWT_REFRESH_EXPIRES_SEC`
- `DATABASE_URL` (Neon, role `stitch_app`, pooled `-pooler` host is fine, `sslmode=require`).
  The migration role's URL lives only in GitHub, never on Fly.
- `SLPT_EXPIRY_MINUTES` (default 10)
- `MQTT_BROKER_URL` (public broker address handed to devices at activation)
- `MQTT_BROKER`, `MQTT_PORT`, `MQTT_TOPIC`, `MQTT_USER`, `MQTT_PASSWORD` (ingestor)
- `MQTT_CLIENT_ID` (ingestor, default `stitch-ingestor`): fixed id of its persistent broker
  session. Must be unique: never run two ingestors with the same id.
- `DYNSEC_ADMIN_USER`, `DYNSEC_ADMIN_PASSWORD` (provisioning). `DYNSEC_DEVICE_ROLE`
  (default `device`) now only names the legacy shared role that activation removes.
- `CORS_ALLOWED_ORIGINS` (comma-separated; defaults to `*` if unset)
- `INVITE_EXPIRY_HOURS` (default 72)

**Frontend `.env`:**
- `VITE_API_BASE_URL` (e.g. `https://stitch-backend.fly.dev`)

**Firmware (compile-time):**
- `main/secrets.h` (git-ignored; copy `main/secrets.example.h`): `WIFI_SSID`, `WIFI_PASS`,
  `SLPT` (fresh token from dashboard, single-use). The build stops with `#error` if missing.
- `main.c`: `ACTIVATION_URL`, `MQTT_BROKER_URI` (not secret)

**Known gap:** the firmware outbox is RAM only, so pieces and session events still queued at
a reboot or power cut are lost (a lost logout is closed at the next boot event). A flash-backed outbox is planned (see `scope/progress.md` "Data integrity").

## Current phase

**Living progress ledger lives in `scope/progress.md`** — check there for
phase status, what's in flight, and the backlog. `scope/project_scope.md`
is the frozen original proposal and should not be edited.

Headline: Phase 3 complete (machines, dashboard, lines + bottleneck
detection). PCNT-based stitch counting shipped. **Phase 3.4 Operators +
NFC shipped (migration 002, verified 2026-12-13)**. Phase 4 started with 4.0 operator
sessions (migration 004, verified 2026-12-20) and 4.1 standard times (migration 005). Next:
4.2 operator efficiency views, then line efficiency and bottleneck trends. A maintenance module
(Phase 5) is explicitly held until the analytics core is trusted in
production.

## Conventions and preferences

- Custom design system in `App.css` — **no Tailwind, no component library**.
  Styles use BEM-ish class names (`.line-tile`, `.station-card--bottleneck`,
  `.app-nav__link`).
- Charts are **inline SVG** when possible (hourly throughput on the
  dashboard), not a charting library.
- Schema changes only through `sql/migrations/` + matching `init_schema.sql`; never in
  the Neon SQL editor.
- All DB queries go through `db_helpers.py` (API and ingestor). No raw SQL in route
  handlers. Every function on org data takes `org_id`.
- Backend route handlers in `device_helpers.py` / `auth_helpers.py`; thin
  wrappers in `main.py` just register them.
- Firmware uses **ESP-IDF directly, not Arduino**. FreeRTOS tasks pinned
  where it matters (LVGL on core 1). ISRs are `IRAM_ATTR` and strictly
  deferred to tasks via queues.
- Snapshot pattern: anything that could change later (pairing, line
  assignment, operator, style/operation/standard time) is snapshotted onto the `pieces` row at
  ingest time, not joined live.
- All times in firmware are **ms since boot** (`esp_timer_get_time()/1000`),
  not wall-clock. Backend converts to UTC on ingest using `NOW() AT TIME ZONE
  'UTC'` as the piece-received baseline.
