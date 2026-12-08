"""MQTT subscriber that persists completed pieces to Postgres.

Topic: stitch/device/<MAC>/pieces   Payload: piece JSON (see CLAUDE.md).

Each piece is inserted via db_helpers.insert_piece, which snapshots org_id, machine_id,
line_id and operator_id at ingest time. Pieces from a MAC with no devices row are dropped.
`operator_uid` is optional (firmware before Phase 3.4 never sends it); an invalid one is
logged and stored as NULL, and never causes the piece to be dropped.

Tolerant to malformed payloads and unknown topics: logs a warning and moves on.
A bad message must never crash the ingestor; live deployments depend on it.
"""

import json
import os
import re
import time

import paho.mqtt.client as mqtt

from utilities.badge_uid import normalize_badge_uid
from utilities.db_helpers import insert_piece

# --- MQTT config ---
MQTT_BROKER = os.getenv("MQTT_BROKER", "mqtt_broker")
MQTT_PORT = int(os.getenv("MQTT_PORT", 1883))
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "stitch/#")
MQTT_USER = os.getenv("MQTT_USER")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD")

# stitch/device/<MAC>/pieces — capture the MAC
PIECES_TOPIC_RE = re.compile(r"^stitch/device/([^/]+)/pieces$")


def persist_piece(device_mac: str, payload: dict) -> None:
    """Insert one piece. Never raises."""
    raw_uid = payload.get("operator_uid")
    if raw_uid is not None and normalize_badge_uid(raw_uid) is None:
        print(f"Ignoring invalid operator_uid from {device_mac}: {str(raw_uid)[:40]!r}", flush=True)
    try:
        if not insert_piece(device_mac.upper(), payload):
            print(f"Dropped piece from unknown device {device_mac}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"DB insert (piece) failed for {device_mac}: {e}", flush=True)


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print(f"Connected to MQTT broker at {MQTT_BROKER}:{MQTT_PORT}", flush=True)
        client.subscribe(MQTT_TOPIC)
        print(f"Subscribed to topic: {MQTT_TOPIC}", flush=True)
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
    client = mqtt.Client()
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
