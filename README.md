<p align="center">
  <img src="frontend/src/assets/brand/logo-mark.svg" alt="Stitch Intelligence logo" width="96">
</p>

<h1 align="center">Stitch Intelligence</h1>

<p align="center">
  Real-time production and operator-efficiency monitoring for industrial sewing lines.
</p>

---

Stitch Intelligence puts a small ESP32-S3 node on each industrial sewing machine (Juki / Hoshin).
The node reads the machine's stitch pulse, presser foot, trim and wiper signals, splits the work
into **pieces** on the device, and publishes one JSON record per piece over MQTT. A Flask backend
ingests those pieces into Postgres, and a React dashboard shows supervisors, per machine, line and
operator, how fast work is moving and where the bottleneck is.

## Features

- **Piece-level telemetry from the edge.** An on-device state machine records cycle time,
  stitching vs adjustment time, stitch count, micro-stops and trim/wipe time for every garment piece.
- **Hardware stitch counting.** The ESP32-S3 PCNT peripheral counts stitch pulses with a hardware
  glitch filter, with no ISR load. Machine signals are optocoupler-isolated.
- **Operator attribution with NFC badges.** Operators tap a badge on the node's PN532 reader to log
  in, and every piece carries the badge of whoever was logged in when it started.
- **Production lines and bottleneck detection.** Build a line as an ordered list of stations, and
  the dashboard highlights the station with the highest average cycle time.
- **Loss-tolerant data path.** The firmware keeps an outbox of pieces until the broker acknowledges
  them, ingest is idempotent (`boot_id` + `piece_seq`), and the ingestor keeps a persistent MQTT
  session so pieces queue up while it restarts.
- **Multi-tenant and invite-only.** Organizations, admin / supervisor / viewer roles, hashed
  single-use invite links, and every query scoped by organization.
- **Secure device provisioning.** Each node is activated with a single-use token and gets its own
  MQTT credentials and an ACL that lets it publish only to its own topic.

## Architecture

```mermaid
flowchart LR
    subgraph Factory floor
        M[Sewing machine] -->|pulse / foot / trim / wiper| N[ESP32-S3 node<br/>LCD + NFC]
    end
    N -->|"MQTT QoS 1<br/>stitch/device/&lt;MAC&gt;/pieces"| B[(Mosquitto 2.0<br/>Dynamic Security)]
    B --> I[MQTT ingestor]
    I --> DB[(Postgres<br/>Neon)]
    API[Flask REST API<br/>JWT auth] --> DB
    UI[React dashboard] -->|HTTPS| API
    N -.->|one-time activation| API
```

| Layer | Tech |
|---|---|
| Firmware | ESP-IDF v6 (C), FreeRTOS, LVGL v9 on an ST7789V LCD, PN532 NFC, WS2812 status LED |
| Broker | Eclipse Mosquitto 2.0 with the Dynamic Security plugin (per-device credentials and ACLs) |
| Backend | Python 3.11, Flask, SQLAlchemy, paho-mqtt, JWT (access + refresh) |
| Database | PostgreSQL (Neon in production), schema changes via dbmate migrations in GitHub Actions |
| Frontend | React + Vite, a custom CSS design system and inline-SVG charts (no UI or chart libraries) |
| Hosting | Fly.io (backend, frontend and broker as separate apps) |

### How a piece is detected

```
ST_IDLE ──stitch──► ST_SEWING ──300 ms idle──► ST_ADJUSTING ──stitch──► ST_SEWING
                         │                          │
                         └──trim──► ST_FINALIZING ──wiper──► emit piece, back to ST_IDLE
                                                              │
                                                 60 s silence ─┴► emit ABANDONED
```

Each piece is published as JSON with totals and a per-segment breakdown (stitch / adjust). The
full schema is in [`CLAUDE.md`](CLAUDE.md#firmware-esp-idf-v6). New keys are always optional,
so nodes running older firmware keep working.

## Repository layout

```
backend/     Flask API, MQTT ingestor, DB helpers, admin scripts, tests
frontend/    React + Vite dashboard
firmware/    ESP-IDF firmware for the ESP32-S3 node, plus a pulse-counter bench test
mosquitto/   Broker configs (local Docker and Fly.io)
sql/         dbmate migrations and the full-schema snapshot used by local Docker
tools/       device_simulator.py: publishes realistic piece JSON without hardware
scope/       progress.md: the living roadmap
```

## Getting started (local)

**Requirements:** Docker with Docker Compose. Python 3.11+ for the simulator. ESP-IDF v6 only if
you are building firmware.

1. **Configure the backend.** Create `backend/.env`. These are the minimum settings for local
   development (see [`CLAUDE.md`](CLAUDE.md#environment-variables) for the full list):

   ```env
   JWT_SECRET_KEY=change-me-to-a-random-string-of-32-plus-bytes
   DATABASE_URL=postgresql://stitch_user:stitch_pass@db_stitch:5432/stitch_db
   MQTT_BROKER=mqtt_broker
   MQTT_PORT=1883
   MQTT_TOPIC=stitch/device/+/pieces
   MQTT_BROKER_URL=mqtt://localhost:1883
   CORS_ALLOWED_ORIGINS=http://localhost:3000
   ```

2. **Start the stack.** Postgres runs `sql/init_schema.sql` on its first start.

   ```bash
   docker compose up -d --build
   ```

   The dashboard is at http://localhost:3000, the API at http://localhost:5000 and MQTT at
   `localhost:1883` (anonymous locally).

3. **Create the platform admin** (you'll be prompted for the password):

   ```bash
   docker compose exec backend python scripts/create_platform_admin.py --email you@example.com --username admin
   ```

   Log in, create an organization, then open its first-admin invite link.

4. **Send data without hardware.** As the org admin, provision a MAC under *Sensors* to get a
   provisioning token, then activate it the way a node would:

   ```bash
   curl -X POST http://localhost:5000/api/devices/activate \
        -H "Content-Type: application/json" \
        -d '{"slpt": "<token>", "mac": "AA:BB:CC:DD:EE:03"}'
   ```

   The local broker has no Dynamic Security plugin, so this answers with a broker-registration
   error, but the device record is created, and that's all the ingestor needs. The local broker
   accepts any password, so then run:

   ```bash
   pip install paho-mqtt
   python tools/device_simulator.py --mac AA:BB:CC:DD:EE:03 --password local --broker localhost
   ```

   For frontend work with hot reload, run `npm install && npm run dev` in `frontend/`.

### Tests

The backend tests run against a **throwaway** database, never production or your dev data:

```bash
export TEST_DATABASE_URL=postgresql://stitch_user:stitch_pass@localhost:5432/stitch_test
psql "$TEST_DATABASE_URL" -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
python backend/test_scripts/test_tenancy.py
```

Create the `stitch_test` database once with
`docker compose exec database createdb -U stitch_user stitch_test`.

## Firmware

```bash
cd firmware/firmware_v0.4_esp_idf
cp main/secrets.example.h main/secrets.h   # WiFi credentials + provisioning token (git-ignored)
idf.py set-target esp32s3
idf.py build flash monitor
```

The pinout lives only in `main/hardware_config.h`. On first boot the node activates itself with
the single-use token from the dashboard, stores its MQTT credentials in NVS and starts publishing.

## Deployment

Production runs on Fly.io as three apps (backend + ingestor, frontend, broker) with Neon Postgres.
Schema changes go through dbmate migrations in `sql/migrations/`. GitHub Actions checks each PR
against a throwaway database and a Neon preview branch, and migrates production on merge to
`main`. Deploy the backend only after the migration job is green. The full runbook is in
[`CLAUDE.md`](CLAUDE.md#common-commands).

## Roadmap

- ✅ Hardware integration, edge segmentation, on-device LCD / NFC / status LED
- ✅ Cloud ingestion, machines, lines and bottleneck detection, dashboard
- ✅ Multi-tenancy, roles and invite-only accounts
- ✅ Operator login with NFC badges
- ✅ Data integrity: idempotent ingest, outbox, persistent ingestor session, WiFi auto-reconnect
- 🔭 **Next: efficiency analytics.** Standard times per style, operator and line efficiency,
  bottleneck trends, drift alerts, shift reports
- 🔭 Later: a maintenance module, on-device operation recognition (TinyML), mesh fallback

Details and status are in [`scope/progress.md`](scope/progress.md).

## License

Copyright (c) 2026 Anjana. All rights reserved.

This source code is shared for viewing only. No permission is granted to copy, modify, distribute
or use it, in whole or in part, without prior written consent from the copyright holder.
