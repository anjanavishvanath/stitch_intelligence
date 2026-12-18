"""MQTT subscriber that persists completed pieces to Postgres.

Topic: stitch/device/<MAC>/pieces   Payload: piece JSON (see CLAUDE.md).

Each piece is inserted via db_helpers.insert_piece, which snapshots org_id, machine_id,
line_id and operator_id at ingest time. Pieces from a MAC with no devices row are dropped.
`operator_uid` is optional (firmware before Phase 3.4 never sends it); an invalid one is
logged and stored as NULL, and never causes the piece to be dropped.

Tolerant to malformed payloads and unknown topics: logs a warning and moves on.
A bad message must never crash the ingestor; live deployments depend on it.

No lost pieces across ingestor restarts: the client uses a FIXED client id with
clean_session=False and subscribes at QoS 1, so the broker queues pieces for this session
while the ingestor is down (deploys, crashes) and delivers them on reconnect. Only ONE
process may use MQTT_CLIENT_ID at a time; a second one would keep kicking the first off.
Duplicates (QoS 1 redelivery, firmware resends) are absorbed by insert_piece's unique key.
A DB error that looks transient is retried a few times before the piece is given up.
"""

import json
import os
import re
import time

import paho.mqtt.client as mqtt
from sqlalchemy.exc import InterfaceError, OperationalError

from utilities.badge_uid import normalize_badge_uid
from utilities.db_helpers import (
    PIECE_DUPLICATE, PIECE_UNKNOWN_DEVICE, insert_piece,
)

# --- MQTT config ---
MQTT_BROKER = os.getenv("MQTT_BROKER", "mqtt_broker")
MQTT_PORT = int(os.getenv("MQTT_PORT", 1883))
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "stitch/#")
MQTT_USER = os.getenv("MQTT_USER")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD")
# Fixed id = persistent broker session. Must be unique to this one ingestor process.
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "stitch-ingestor")

# Waits between DB attempts for one piece (total ~7 s, well inside the 60 s keepalive).
DB_RETRY_DELAYS_SEC = (1, 2, 4)

# stitch/device/<MAC>/pieces — capture the MAC
PIECES_TOPIC_RE = re.compile(r"^stitch/device/([^/]+)/pieces$")


def persist_piece(device_mac: str, payload: dict) -> None:
    """Insert one piece. Never raises.

    Connection-level DB errors (Neon restart, network blip) are retried; anything else
    (bad data) is logged once, because retrying would fail the same way.
    """
    raw_uid = payload.get("operator_uid")
    if raw_uid is not None and normalize_badge_uid(raw_uid) is None:
        print(f"Ignoring invalid operator_uid from {device_mac}: {str(raw_uid)[:40]!r}", flush=True)
    piece_ref = f"{device_mac} boot={payload.get('boot_id')} seq={payload.get('piece_seq')}"
    for attempt in range(len(DB_RETRY_DELAYS_SEC) + 1):
        try:
            result = insert_piece(device_mac.upper(), payload)
        except (OperationalError, InterfaceError) as e:
            # Connection-level: DB restarting, network blip, dropped pooled connection.
            if attempt < len(DB_RETRY_DELAYS_SEC):
                delay = DB_RETRY_DELAYS_SEC[attempt]
                print(f"DB unavailable for piece {piece_ref} ({e.__class__.__name__}); "
                      f"retry in {delay}s", flush=True)
                time.sleep(delay)
                continue
            print(f"PIECE LOST: DB unavailable after {attempt + 1} attempts, {piece_ref}: {e}",
                  flush=True)
            return
        except Exception as e:  # noqa: BLE001
            print(f"DB insert (piece) failed for {piece_ref}: {e}", flush=True)
            return
        if result == PIECE_DUPLICATE:
            print(f"Duplicate piece ignored: {piece_ref}", flush=True)
        elif result == PIECE_UNKNOWN_DEVICE:
            print(f"Dropped piece from unknown device {device_mac}", flush=True)
        return


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        session = "resumed" if flags.get("session present") else "new"
        print(f"Connected to MQTT broker at {MQTT_BROKER}:{MQTT_PORT} "
              f"as {MQTT_CLIENT_ID} ({session} session)", flush=True)
        # QoS 1: the broker queues pieces for this persistent session while we are offline.
        client.subscribe(MQTT_TOPIC, qos=1)
        print(f"Subscribed to topic: {MQTT_TOPIC} (QoS 1)", flush=True)
    else:
        print(f"Connect failed: result code {rc}", flush=True)


def on_disconnect(client, userdata, rc):
    print(f"Disconnected (rc={rc}). Paho will auto-reconnect.", flush=True)


def on_message(client, userdata, msg):
    raw = msg.payload.decode(errors="replace")
    print(f"[{msg.topic}] {raw}", flush=True)

    # Route on topic. Ignore anything that doesn't match the pieces pattern
    # (e.g. $CONTROL/dynamic-security, heartbeats, etc.)
    piece_match = PIECES_TOPIC_RE.match(msg.topic)
    if not piece_match:
        return

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"Skipping malformed JSON on {msg.topic}: {e}", flush=True)
        return

    if not isinstance(payload, dict):
        print(f"Skipping non-object payload on {msg.topic}", flush=True)
        return

    persist_piece(piece_match.group(1), payload)


if __name__ == "__main__":
    client = mqtt.Client(client_id=MQTT_CLIENT_ID, clean_session=False)
    if MQTT_USER and MQTT_PASSWORD:
        client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
    else:
        print("WARNING: MQTT_USER / MQTT_PASSWORD not set; attempting anonymous connect.", flush=True)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    while True:
        try:
            print(f"Connecting to MQTT broker {MQTT_BROKER}:{MQTT_PORT}...", flush=True)
            client.connect(MQTT_BROKER, MQTT_PORT, 60)
            break
        except Exception as e:
            print(f"Connect failed: {e}. Retrying in 5s...", flush=True)
            time.sleep(5)

    client.loop_forever()
