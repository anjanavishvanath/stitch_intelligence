"""MQTT subscriber that persists completed pieces and operator session events to Postgres.

Topics (payloads: see CLAUDE.md):
    stitch/device/<MAC>/pieces     piece JSON
    stitch/device/<MAC>/sessions   operator session event JSON (Phase 4.0: boot/login/logout)

Each piece is inserted via db_helpers.insert_piece, which snapshots org_id, machine_id,
line_id and operator_id at ingest time. Pieces from a MAC with no devices row are dropped.
`operator_uid` is optional (firmware before Phase 3.4 never sends it); an invalid one is
logged and stored as NULL, and never causes the piece to be dropped.
Session events go to db_helpers.insert_session_event (opens/closes operator_sessions rows).
Firmware before Phase 4.0 never publishes them; nothing else depends on them arriving.

Tolerant to malformed payloads and unknown topics: logs a warning and moves on.
A bad message must never crash the ingestor; live deployments depend on it.

No lost messages across ingestor restarts: the client uses a FIXED client id with
clean_session=False and subscribes at QoS 1, so the broker queues messages for this session
while the ingestor is down (deploys, crashes) and delivers them on reconnect. Only ONE
process may use MQTT_CLIENT_ID at a time; a second one would keep kicking the first off.
Duplicates (QoS 1 redelivery, firmware resends) are absorbed by unique keys.
A DB error that looks transient is retried a few times before the message is given up.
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
    SESSION_OK, insert_session_event,
)

# --- MQTT config ---
MQTT_BROKER = os.getenv("MQTT_BROKER", "mqtt_broker")
MQTT_PORT = int(os.getenv("MQTT_PORT", 1883))
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "stitch/#")
MQTT_USER = os.getenv("MQTT_USER")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD")
# Fixed id = persistent broker session. Must be unique to this one ingestor process.
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "stitch-ingestor")

# Waits between DB attempts for one message (total ~7 s, well inside the 60 s keepalive).
DB_RETRY_DELAYS_SEC = (1, 2, 4)

# stitch/device/<MAC>/<kind> - capture the MAC and the kind
DEVICE_TOPIC_RE = re.compile(r"^stitch/device/([^/]+)/(pieces|sessions)$")


def _with_db_retries(fn, what: str, ref: str):
    """Run fn() and return its result, or None if it failed. Never raises.

    Connection-level DB errors (Neon restart, network blip) are retried; anything else
    (bad data) is logged once, because retrying would fail the same way.
    """
    for attempt in range(len(DB_RETRY_DELAYS_SEC) + 1):
        try:
            return fn()
        except (OperationalError, InterfaceError) as e:
            # Connection-level: DB restarting, network blip, dropped pooled connection.
            if attempt < len(DB_RETRY_DELAYS_SEC):
                delay = DB_RETRY_DELAYS_SEC[attempt]
                print(f"DB unavailable for {what} {ref} ({e.__class__.__name__}); "
                      f"retry in {delay}s", flush=True)
                time.sleep(delay)
                continue
            print(f"{what.upper()} LOST: DB unavailable after {attempt + 1} attempts, {ref}: {e}",
                  flush=True)
            return None
        except Exception as e:  # noqa: BLE001
            print(f"DB write ({what}) failed for {ref}: {e}", flush=True)
            return None
    return None


def persist_piece(device_mac: str, payload: dict) -> None:
    """Insert one piece. Never raises."""
    raw_uid = payload.get("operator_uid")
    if raw_uid is not None and normalize_badge_uid(raw_uid) is None:
        print(f"Ignoring invalid operator_uid from {device_mac}: {str(raw_uid)[:40]!r}", flush=True)
    piece_ref = f"{device_mac} boot={payload.get('boot_id')} seq={payload.get('piece_seq')}"
    result = _with_db_retries(lambda: insert_piece(device_mac.upper(), payload), "piece", piece_ref)
    if result == PIECE_DUPLICATE:
        print(f"Duplicate piece ignored: {piece_ref}", flush=True)
    elif result == PIECE_UNKNOWN_DEVICE:
        print(f"Dropped piece from unknown device {device_mac}", flush=True)


def persist_session_event(device_mac: str, payload: dict) -> None:
    """Apply one operator session event. Never raises."""
    ref = (f"{device_mac} boot={payload.get('boot_id')} seq={payload.get('event_seq')} "
           f"{str(payload.get('type'))[:10]}")
    result = _with_db_retries(lambda: insert_session_event(device_mac.upper(), payload),
                              "session event", ref)
    if result is not None and result != SESSION_OK:
        # duplicate / unknown_device / invalid / no_open_session: logged, nothing stored.
        print(f"Session event {ref}: {result}", flush=True)


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        session = "resumed" if flags.get("session present") else "new"
        print(f"Connected to MQTT broker at {MQTT_BROKER}:{MQTT_PORT} "
              f"as {MQTT_CLIENT_ID} ({session} session)", flush=True)
        # QoS 1: the broker queues messages for this persistent session while we are offline.
        client.subscribe(MQTT_TOPIC, qos=1)
        print(f"Subscribed to topic: {MQTT_TOPIC} (QoS 1)", flush=True)
    else:
        print(f"Connect failed: result code {rc}", flush=True)


def on_disconnect(client, userdata, rc):
    print(f"Disconnected (rc={rc}). Paho will auto-reconnect.", flush=True)


def on_message(client, userdata, msg):
    raw = msg.payload.decode(errors="replace")
    print(f"[{msg.topic}] {raw}", flush=True)

    # Route on topic. Ignore anything that isn't a device's pieces or sessions topic
    # (e.g. $CONTROL/dynamic-security, heartbeats, etc.)
    match = DEVICE_TOPIC_RE.match(msg.topic)
    if not match:
        return

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"Skipping malformed JSON on {msg.topic}: {e}", flush=True)
        return

    if not isinstance(payload, dict):
        print(f"Skipping non-object payload on {msg.topic}", flush=True)
        return

    device_mac, kind = match.group(1), match.group(2)
    if kind == "pieces":
        persist_piece(device_mac, payload)
    else:
        persist_session_event(device_mac, payload)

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
