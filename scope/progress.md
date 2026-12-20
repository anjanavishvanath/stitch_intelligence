# Stitch Intelligence — Progress Ledger

This is the living progress document. `scope/project_scope.md` is the frozen
original proposal; this file tracks what has actually shipped, what is in
flight, and what comes next.

**Status legend:** ✅ shipped · 🚧 in progress · ⏭️ next · 🔭 planned · ❄️ deferred

---

## North Star

Build an **operator- and line-level efficiency analytics platform** for
garment production. The system continuously answers:

- How many pieces did each operator / line produce per hour?
- How does each operator compare to the **standard time** for the SKU they
  are working on?
- Where is the **bottleneck** on each line right now, and how has it
  trended over the past day / week / month?
- Which stations are drifting below baseline, and when did the drift start?

Once that platform is stable in production and trusted by supervisors, a
**maintenance module** will be layered on top (see "Phase 5" below — kept
optional and strictly deferred until the analytics core is proven).

---

## Phase 1 — Hardware integration & signal isolation ✅

- ✅ ESP32-S3 node interfaced to Juki / Hoshin machine data ports
- ✅ Optocoupler isolation: TLP2361 (PULSEOUT, high-speed) + TLP293-4
  (TRIM, WIPER, FOOT digital lines)
- ✅ Power rail: 24 V → 5 V via XL1509-5.0 buck → 3.3 V via AP2114H LDO
- ✅ Pin mapping locked in `firmware/hardware_config.h`
  (PULSEOUT=IO14, FOOT=IO15, TRIM=IO16, WIPER=IO17)

## Phase 2 — Firmware & edge logic ✅ (TinyML deferred to Phase 6)

- ✅ ESP-IDF v6 firmware (switched from Arduino early)
- ✅ Piece-level segmentation state machine (IDLE → SEWING → ADJUSTING →
  FINALIZING), emits one JSON per piece with per-segment breakdown
- ✅ **PCNT peripheral** replacing GPIO ISR for stitch counting — zero
  software debounce, nanosecond glitch filter in hardware
- ✅ Foot / trim / wiper still ISR-driven with 20 ms per-button debounce
- ✅ NVS activation + SLPT provisioning flow
- ✅ MQTT publish of complete piece JSON at QoS 1
- ❄️ TinyML "Gold Standard" signature recognition — **deferred**; the
  segmentation state machine already gives us per-piece cycle times, which
  is enough for the analytics MVP. Revisit once we need per-operation
  classification (e.g. "sleeve attach" vs "collar").

## Phase 2.5 — On-device peripherals ✅

- ✅ ST7789V 320×240 LCD over i80 8-bit parallel, LVGL v9
- ✅ TSC2007 touch controller (Y-axis calibration applied)
- ✅ TCA9534 I²C GPIO expander (buttons + LEDs)
- ✅ PN532 NFC reader driver (reads UID; badge login + `operator_uid` in piece JSON shipped in 3.4)
- ✅ WS2812 NeoPixel status indicator (boot / wifi / activating / idle /
  sewing / adjusting / finalizing / error)

## Phase 3 — Cloud ingestion, dashboard, lines ✅

- ✅ 3.1 **Machines as first-class entities** with device pairing. Pieces
  snapshot `machine_id` at ingest time via subquery.
- ✅ 3.2 **Dashboard revamp**: KPI strip + line tiles + inline-SVG hourly
  throughput chart. Org-scoped queries throughout.
- ✅ 3.3 **Production lines**: assemble a line as an ordered list of
  stations (one machine per station), bottleneck detection highlights the
  station with the highest avg cycle time, drag-to-reorder station strip.

## Phase 3.5 — Tenancy hardening ✅ (done ahead of 3.4)

- ✅ `organizations` table; integer `org_id` on users, machines, lines, devices,
  provisioning tokens and pieces (pieces snapshot it at ingest). Replaces the
  free-text `organization` name, which let anyone join any org at signup.
- ✅ Invite-only accounts: platform admin creates orgs, org admins invite users
  (hashed single-use tokens, 72 h). Public signup removed.
- ✅ Roles admin / supervisor / viewer enforced per route; Team and Organizations pages.
- ✅ Device provisioning/activation refuses MACs owned by another org; MQTT
  password no longer stored in Postgres.
- ✅ Refresh re-reads claims from the DB; frontend logout revokes the refresh token.
- ✅ "Today" and hourly buckets use the org's timezone, with index-friendly range filters.
- 🔭 Email delivery for invites (today the inviter copies the link).
- 🔭 Platform-admin tool to release a squatted MAC (a MAC activated by the wrong org).

## Infra — Automated schema migrations ✅

- ✅ dbmate migrations in `sql/migrations/` (`001_init.sql` = schema after Phase 3.5),
  applied by GitHub Actions: throwaway-Postgres check + `init_schema.sql` drift check
  on every PR, a Neon preview branch per PR, `dbmate up` on Neon production on push to
  main. Replaces pasting SQL into the Neon editor.
- ✅ Least-privilege roles: `stitch_migrator` owns tables (GitHub only),
  `stitch_app` (Fly backend + ingestor) can only read/write rows.
- ✅ Live since 2026-12-07: production migrated by CI, Fly backend on `stitch_app`, platform
  admin → org → invite → org-admin login verified end to end on Fly.
- 🔭 Add a DB-free `/api/health` route before re-adding a Fly `http_service` check
  (a check on a missing route 404s, marks machines unhealthy and stalls requests).
- 🔭 Put `VITE_API_BASE_URL` in `frontend/fly.toml` `[build.args]` so frontend deploys
  can't fall back to localhost.
- 🔭 Run `fly deploy` for the backend from the same workflow after `migrate` succeeds.

## Phase 3.4 — Operators + NFC attribution ✅ (verified on Fly + bench 2026-12-13)

**Goal:** every piece in the DB carries an `operator_id`, so we can slice
production by operator and compute per-operator efficiency.

Decided 2026-12-08: a badge tap logs in (replacing the previous operator); tapping the
same badge again does nothing; logout is an LCD button; 30 min without stitching
auto-logs out; the piece belongs to the operator logged in when it started.

- ✅ **Firmware:** PN532 tap detection (card appearing, 2 empty polls to clear), operator
  state in `state.c`, LCD "LOG OUT" button, blue LED flash on tap, `operator_uid` latched
  at piece start and omitted when nobody is logged in. Bench-tested 2026-12-13.
- ✅ **DB:** migration `002_operators` — `operators` table (one active holder per badge
  per org), `pieces.operator_id` (FK, SET NULL) + `pieces.operator_badge_uid`.
- ✅ **Ingestor:** snapshots `operator_id` from the badge within the device's org; invalid
  UIDs stored as NULL, never drop the piece. Old firmware unaffected.
- ✅ **API:** `/api/operators` list/create/detail/PATCH (no delete, deactivate instead),
  `/api/operators/unknown-badges`, back-fill on registration. Covered by `test_tenancy.py`.
- ✅ **Frontend:** `OperatorsPage.jsx` (roster, unknown badges → register),
  `OperatorDetail.jsx` (today's KPIs, per-machine vs others, hourly chart), current
  operator on Machines, operator on Sensors pieces.
- ✅ Forced reactivation (`DEBUG_FORCE_REACTIVATION`) now wipes NVS once per build, so it can't burn an SLPT in a reboot loop.
- ✅ MQTT: per-device dynsec role `device-<MAC>` (publish only to its own pieces topic),
  replacing the shared `device` role. Migration script `backend/scripts/migrate_device_roles.py`.
- 🔭 3.4b: operator **name** on the LCD (needs a backend → device MQTT topic + ACL).
- ✅ Operator sessions (login/logout events) for attended time: shipped as Phase 4.0 below.

**Done when:** a piece arriving at the dashboard shows which operator sewed
it, and the operators page can register / deactivate badges.

---

## Data integrity — before Phase 4 ✅ (deployed + bench-verified 2026-12-19)

Phase 4 efficiency numbers are only as good as the piece counts, so this goes first.
Proposal: https://claude.ai/artifact/XPeAgHHfmGycP2TLByjQqC

- ✅ **Idempotent ingest:** firmware sends a random per-boot `boot_id` (optional key, old
  firmware still accepted); migration `003_piece_idempotency` adds `pieces.boot_id`, a partial
  unique index on (device_mac, boot_id, piece_seq) and `pieces.ingested_at`; `insert_piece`
  uses `ON CONFLICT DO NOTHING`. Backend tests + local Mosquitto end-to-end pass.
- ✅ **No lost pieces during MQTT outages:** firmware RAM outbox (64 pieces / 48 KB) + publisher
  task that removes a piece only after PUBACK. Pieces carry `sent_at_ms`, so `received_at`
  is backdated to when the piece was sewn. Bench-tested with the AP off.
- ✅ **No lost pieces during ingestor restarts/deploys:** ingestor uses a persistent MQTT
  session (fixed client id, clean_session=False, QoS 1) and retries DB connection errors;
  broker `max_queued_messages 10000`.
- ✅ **WiFi auto-reconnect:** after the 5 quick retries, an `esp_timer` backoff (1 s doubling
  to 30 s) retries forever; before this the node stayed offline after any AP outage.
- 🔭 Flash-backed outbox so a reboot during an outage loses nothing (overlaps Phase 7
  "store-and-forward").
- ✅ Operator sessions (login/logout events) for attended time: Phase 4.0 below.

---

## Phase 4 — Efficiency analytics core 🔭

This is the North Star. Depends on Phase 3.4 for operator attribution.

### 4.0 Operator sessions ✅ (deployed + bench-verified 2026-12-20)
Attended time is the denominator of operator efficiency (standard minutes ÷ attended
minutes). Plan: https://claude.ai/artifact/FgtyZC8hKyjfQBGyWuQStL (approved 2026-12-19).
- ✅ Firmware: badge login/logout (incl. swap and idle auto-logout) and one `boot` event per
  boot go through the existing outbox to `stitch/device/<MAC>/sessions`. Piece JSON unchanged.
- ✅ Broker: per-device role also allows the sessions topic (`broker_admin.py`); existing
  roles get it from `backend/scripts/add_sessions_acl.py`. Must run before new firmware.
- ✅ Migration `004_operator_sessions`: one row per login, snapshot of org/machine/line/operator,
  one open session per device, idempotent on (device_mac, boot_id, login_seq).
- ✅ Ingestor + API: idle logout ends at the last stitch; a reboot closes the old session at
  its last piece; attended time today merged with `range_agg`; `GET /api/operators/<id>/sessions`;
  current operator from the open session; badge back-fill covers sessions.
- ✅ Dashboard: "Logged in today" + pieces per logged-in hour and a 7-day login list on the
  operator page; "since 08:14" / unregistered badge on the machine card.
- Tests: `test_sessions.py` (44 checks) + `test_tenancy.py` pass; dbmate up/rollback/up equals
  `init_schema.sql`; simulator → local Mosquitto 2.0 → ingestor end to end; `state.c` +
  outbox host-tested with ASan. Firmware not compiled in the cloud container (no ESP-IDF).
- Bench (2026-12-20): login/logout, badge swap and reboot closing the old session all
  verified on prod (Neon rows + operator page).
- Deploy order: migration (CI) → backend → `add_sessions_acl.py --apply` → frontend → firmware.

### 4.1 Standard times 🚧 (built 2026-12-20, not deployed)
Plan: https://claude.ai/artifact/RARReBqMojT4yupXfmK7H3 (approved 2026-12-20).
- 🚧 Migration `005_standard_times`: `styles`, `style_operations` (operation bulletin with
  `standard_time_ms`), `line_style_runs` (which style a line runs since when),
  `station_operations` (station → operation per style); `pieces` gets `style_id`,
  `operation_id`, `standard_time_ms` snapshotted at ingest from the run covering the piece's time.
- 🚧 API: styles CRUD (deactivate, no delete), bulletin replace keeping ids, changeover with
  optional backdate up to 24 h (re-stamps that line), station mapping (fills that station's
  pieces in the current run that have no standard), efficiency on operator `today`,
  performance % per station on line detail.
- 🚧 Dashboard: new Styles page + bulletin editor with paste from Excel (seconds or SMV);
  line detail shows the running style, changeover form and an operation dropdown per station;
  operator page "Efficiency today" KPI; style shown on line cards.
- Deferred: operator skill levels (needs a learning-curve policy), shift schedules (4.2).
- Tests: `test_standards.py` (60 checks) + `test_sessions.py` + `test_tenancy.py` pass;
  dbmate up/rollback/up equals `init_schema.sql`.
- Deploy order: migration (CI) → backend → frontend. No firmware or broker change.

### 4.2 Operator efficiency views
- 🔭 Per-operator dashboard: pieces/hour, avg cycle time, % of standard
  time, comparison with peers on the same operation.
- 🔭 Shift summary: operator A did 240 pieces at 92% of standard on
  machine 7 during shift 1.
- 🔭 Hourly throughput chart with target overlay.

### 4.3 Line efficiency and bottleneck trends
- 🔭 Line throughput over time with target vs actual.
- 🔭 Bottleneck history: which station was the slowest hour-by-hour,
  shift-by-shift, day-by-day. Reveal chronic vs intermittent bottlenecks.
- 🔭 Balance view: cycle-time distribution across stations, colour-coded
  against standard time.

### 4.4 Drift and alerts
- 🔭 Baseline rolling windows (e.g. 7-day median per station per SKU)
- 🔭 Flag when current hour deviates > X% from baseline, with an "started
  drifting at HH:MM" marker.
- 🔭 Optional email / in-app notification (no paging system yet).

### 4.5 Reports and exports
- 🔭 Shift report PDF: line summary, operator leaderboard, bottleneck
  callouts.
- 🔭 CSV export of pieces for ad-hoc analysis.

**Done when:** a supervisor can open the dashboard and, within 30 seconds,
answer: "Which operator is below standard today? Which station on which
line is the bottleneck? Is it getting worse?"

---

## Phase 5 — Maintenance module 🔭 OPTIONAL — keep deferred

Explicitly **not to be started** until Phase 4 is in production and
trusted. Listed here so it isn't lost.

### 5.1 Fault flagging (operator-facing)
- 🔭 Add a "Report issue" tap-target on the LCD UI. Operator selects from
  a short categorical list (needle broken, thread shredding, timing off,
  foot pedal stuck, electrical, other).
- 🔭 Firmware publishes to `stitch/device/<MAC>/faults`; backend ingests
  into a `faults` table (device, machine, operator, category, free-text,
  opened_at, closed_at, closed_by).
- 🔭 Dashboard surfaces open faults per line.

### 5.2 Mechanic flow (RFID-driven)
- 🔭 Mechanics carry RFID cards, distinguishable from operator badges by
  role in the `operators` / new `mechanics` table.
- 🔭 Tap-in at a machine → firmware opens a "repair in progress" state,
  publishes `maintenance_start`. Tap-out closes it, publishes
  `maintenance_end` + duration.
- 🔭 Mechanic picks the fault being addressed (or "preventive") on the
  LCD, which closes the linked `faults` row on tap-out.

### 5.3 Preventive maintenance calls
- 🔭 Schedule rules per machine (every N pieces, every N hours of
  spindle-on time, or weekly).
- 🔭 PM due list on the dashboard + LED hint on the NeoPixel (e.g.
  slow-blink amber when a PM is due).
- 🔭 Mechanic completes PM → logged against machine history.

### 5.4 Reports
- 🔭 MTBF / MTTR per machine. Fault category Pareto. Mechanic workload.

**Done when:** a factory can run its preventive-maintenance program from
Stitch Intelligence instead of a spreadsheet, and historical fault +
repair data is queryable.

---

## Phase 6 — TinyML signature recognition 🔭 (resurrected from Phase 2)

Only after Phase 4 is stable. The segmentation state machine gives us
cycle times; TinyML would let us classify *which operation* is being
performed within a piece, enabling SKU-less standard times and finer
operator skill analysis.

- 🔭 "Gold Standard" training recordings per operation (sleeve attach,
  collar, hem, etc.).
- 🔭 On-device inference over a 5-10 s sliding window of PULSEOUT +
  FOOT + TRIM telemetry.
- 🔭 Publish classified `operation` label alongside each piece.

## Phase 7 — Mesh / resilience 🔭 (from original scope)

Original scope called for ESP-NOW / ESP-MESH. We shipped MQTT-over-WiFi
instead because it's simpler and factory WiFi was adequate. Revisit only
if a deployment hits WiFi reliability issues.

- 🔭 ESP-NOW fallback: if WiFi down for > N minutes, buffer pieces in NVS
  and relay via peer nodes to a gateway node that owns the uplink.
- 🔭 Store-and-forward: pieces are never lost — ESP32 persists unsent
  pieces to flash, flushes on reconnect.

---

## Deferred / explicitly out of scope

- ❄️ **TinyML signatures (was Phase 2)** — Phase 6.
- ❄️ **ESP-MESH / ESP-NOW (was Phase 3)** — Phase 7.
- ❄️ **Maintenance module (never in original scope)** — Phase 5, held
  until analytics core is trusted in production.

---

## How to use this file

- When a phase item ships, flip its status to ✅ and move the "Current
  focus" marker in `CLAUDE.md` if the whole phase closes.
- When planning a new sub-feature, add it under the appropriate phase
  with status 🔭 rather than starting a new document.
- `scope/project_scope.md` is **frozen** — do not edit it. It is the
  historical proposal that explains why the project exists.
