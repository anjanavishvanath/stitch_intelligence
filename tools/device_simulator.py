"""Sewing-machine piece simulator: publishes piece JSON like firmware_v0.4 does.

Connects with a device's provisioned MQTT credentials and publishes one completed piece
on `stitch/device/<MAC>/pieces` (QoS 1) every few seconds, using the same JSON contract as
the firmware (see CLAUDE.md "Piece JSON schema"), including the optional `operator_uid`
added in Phase 3.4.

Operator options (Phase 3.4):
    --operator-uid 04A1B2C3          every piece carries this badge
    --operator-uid 04A1B2C3,0499AABB  rotate badges every --swap-every pieces (badge swaps)
    (none)                            no operator_uid key, exactly like pre-3.4 firmware
    --operator-uid "04 A1 B2 C3 "     old spaced format; the ingestor normalises it
    --operator-uid ZZZ                invalid; the ingestor logs it and stores NULL

Data-integrity options (migration 003):
    (default)          random `boot_id` per run + `sent_at_ms`, like current firmware
    --legacy           neither key, exactly like firmware before 003 (no dedupe)
    --boot-id N        fixed boot_id, e.g. to re-run and prove the ingestor ignores repeats
    --duplicate        publish every piece twice (QoS 1 redelivery / resend): one row each
    --age-sec N        pretend each piece was buffered N s before sending; received_at is
                       backdated by N s (ingested_at stays the arrival time)

Usage:
    pip install paho-mqtt
    python tools/device_simulator.py --mac AA:BB:CC:DD:EE:03 --password <mqtt_pass> \\
        --broker localhost --operator-uid 04A1B2C3

Run several instances in parallel to simulate a line. Ctrl+C to stop.
"""

import argparse
import json
import random
import signal
import sys
import time

import paho.mqtt.client as mqtt


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Simulate a sewing-machine node publishing pieces.")
    p.add_argument("--mac", required=True, help="MAC of the provisioned device (MQTT username).")
    p.add_argument("--password", required=True, help="mqtt_pass returned by /api/devices/activate.")
    p.add_argument("--broker", default="localhost", help="Broker host or IP.")
    p.add_argument("--port", type=int, default=1883)
    p.add_argument("--cycle-sec", type=float, default=12.0, help="Mean piece cycle time.")
    p.add_argument("--count", type=int, default=0, help="Stop after N pieces (0 = forever).")
    p.add_argument("--operator-uid", default=None,
                   help="Badge UID(s) to send as operator_uid; comma-separated to rotate.")
    p.add_argument("--swap-every", type=int, default=5, help="Pieces per badge when rotating.")
    p.add_argument("--abandon-rate", type=float, default=0.05, help="Share of ABANDONED pieces.")
    p.add_argument("--legacy", action="store_true",
                   help="Omit boot_id and sent_at_ms (firmware before migration 003).")
    p.add_argument("--boot-id", type=int, default=None,
                   help="Fixed boot_id (0..4294967295); default random per run.")
    p.add_argument("--duplicate", action="store_true", help="Publish every piece twice.")
    p.add_argument("--age-sec", type=float, default=0.0,
                   help="Send each piece as if it waited this long in the device's outbox.")
    return p.parse_args()


def make_piece(seq: int, now_ms: int, cycle_s: float, idle_before_ms: int, abandoned: bool) -> dict:
    """One piece with 1-3 stitch segments and adjustments between them."""
    total_ms = int(random.uniform(0.7, 1.3) * cycle_s * 1000)
    trim_wipe = 0 if abandoned else random.randint(400, 900)
    work_ms = total_ms - trim_wipe
    n_stitch = random.randint(1, 3)
    adjust_ms = int(work_ms * random.uniform(0.1, 0.3)) if n_stitch > 1 else 0
    stitch_ms = work_ms - adjust_ms
    segments, idx, stitches_total = [], 1, 0
    for i in range(n_stitch):
        dur = stitch_ms // n_stitch
        hz = round(random.uniform(45, 75), 1)
        count = int(dur / 1000 * hz)
        stitches_total += count
        segments.append({"segment_index": idx, "type": "stitch", "stitch_count": count,
                         "duration_ms": dur, "avg_hz": hz})
        idx += 1
        if i < n_stitch - 1:
            segments.append({"segment_index": idx, "type": "adjust",
                             "duration_ms": adjust_ms // (n_stitch - 1)})
            idx += 1
    return {
        "piece_seq": seq,
        "piece_started_at_ms": now_ms - total_ms,
        "piece_completed_at_ms": now_ms,
        "idle_before_ms": idle_before_ms,
        "total_cycle_time_ms": total_ms,
        "total_stitching_ms": stitch_ms,
        "total_adjustment_ms": adjust_ms,
        "total_stitches": stitches_total,
        "avg_stitch_hz": round(stitches_total / (stitch_ms / 1000), 1) if stitch_ms else 0,
        "adjustment_count": n_stitch - 1,
        "trim_and_wipe_time_ms": trim_wipe,
        "status": "ABANDONED" if abandoned else "COMPLETED",
        "segments": segments,
    }


def main() -> None:
    args = parse_args()
    topic = f"stitch/device/{args.mac}/pieces"
    badges = [b for b in (args.operator_uid or "").split(",") if b] if args.operator_uid else []
    boot_id = args.boot_id if args.boot_id is not None else random.getrandbits(32)
    if not args.legacy:
        print(f"[sim] boot_id={boot_id}", flush=True)

    client = mqtt.Client(client_id=f"simulator-{args.mac}")
    client.username_pw_set(args.mac, args.password)
    connected = {"ok": False}

    def on_connect(_c, _u, _f, rc):
        if rc == 0:
            connected["ok"] = True
            print(f"[sim] connected to {args.broker}:{args.port} as {args.mac}", flush=True)
        else:
            print(f"[sim] connect failed rc={rc} (4=bad creds, 5=not authorised)", flush=True)
            sys.exit(2)

    client.on_connect = on_connect

    def handle_sigint(_signum, _frame):
        print("\n[sim] stopping", flush=True)
        client.loop_stop()
        client.disconnect()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_sigint)
    client.connect(args.broker, args.port, keepalive=30)
    client.loop_start()
    deadline = time.monotonic() + 5.0
    while not connected["ok"] and time.monotonic() < deadline:
        time.sleep(0.05)
    if not connected["ok"]:
        print("[sim] no CONNACK within 5s; bailing.", flush=True)
        sys.exit(2)

    boot = time.monotonic()
    seq, last_done_ms = 0, 0
    while args.count == 0 or seq < args.count:
        idle_s = random.uniform(1.0, 4.0)
        time.sleep(idle_s + args.cycle_sec * 0.2)  # don't actually wait a whole cycle
        seq += 1
        now_ms = int((time.monotonic() - boot) * 1000) + int(args.cycle_sec * 1000)
        piece = make_piece(seq, now_ms, args.cycle_sec, int(idle_s * 1000),
                           random.random() < args.abandon_rate)
        payload = {"device_mac": args.mac, **piece}
        if badges:
            payload["operator_uid"] = badges[((seq - 1) // max(1, args.swap_every)) % len(badges)]
        if not args.legacy:
            # Firmware order: boot_id is part of the piece, sent_at_ms is stamped at send time.
            payload["boot_id"] = boot_id
            payload["sent_at_ms"] = now_ms + int(args.age_sec * 1000)
        for _ in range(2 if args.duplicate else 1):
            info = client.publish(topic, json.dumps(payload), qos=1)
            info.wait_for_publish(timeout=5)
        print(f"[sim] piece {seq:>4} {piece['status']:<9} cycle={piece['total_cycle_time_ms']:>6} ms"
              f"  operator_uid={payload.get('operator_uid', '-')}"
              f"{'  x2' if args.duplicate else ''}", flush=True)
        last_done_ms = now_ms
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
