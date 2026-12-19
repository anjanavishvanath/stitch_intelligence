"""One-off (Phase 4.0): let existing devices publish operator session events.

Adds `publishClientSend allow stitch/device/<MAC>/sessions` to every per-device role
`device-<MAC>` that lacks it (roles created at activation from now on already have it).
Passwords and the pieces ACL are untouched, so running devices notice nothing.

Run BEFORE flashing firmware that sends session events: Mosquitto 2.0 answers a denied
QoS 1 publish from an MQTT 3.1.1 client with a normal PUBACK and drops the message, so
without the ACL those events would vanish with no error on the device.

Run where the broker is reachable with the backend's env (DYNSEC_ADMIN_*, MQTT_BROKER):
    fly ssh console -c backend/fly.toml
    cd /app && python scripts/add_sessions_acl.py            # dry run: shows the plan
    cd /app && python scripts/add_sessions_acl.py --apply    # does it

Safe to re-run. Clients that are not an uppercase MAC (ingestor, admin, test users) are skipped.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utilities.broker_admin import (  # noqa: E402
    _MAC_RE, _client_roles, _send_control, device_role_name, device_topics,
    ensure_device_role, role_publish_topics,
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    args = ap.parse_args()

    resp = _send_control([{"command": "listClients", "verbose": False}])
    r = next(x for x in resp["responses"] if x.get("command") == "listClients")
    if r.get("error"):
        print("listClients failed:", r["error"])
        return 1

    todo, skipped, no_role = [], [], []
    for name in r.get("data", {}).get("clients", []):
        name = name if isinstance(name, str) else name.get("username")
        if not _MAC_RE.match(name or ""):
            skipped.append(name)
            continue
        role = device_role_name(name)
        if role not in (_client_roles(name) or []):
            # Still on the old shared role: run migrate_device_roles.py first.
            no_role.append(name)
            continue
        have = role_publish_topics(role) or []
        missing = [t for t in device_topics(name) if t not in have]
        if not missing:
            print(f"ok       {name}  {have}")
            continue
        todo.append(name)
        print(f"add      {name}  + {missing}")

    print(f"\nskipped (not an uppercase MAC): {skipped}")
    if no_role:
        print(f"WITHOUT their own role (run migrate_device_roles.py first): {no_role}")
    if not args.apply:
        print(f"\nDry run: {len(todo)} role(s) to update. Re-run with --apply.")
        return 0

    failed = 0
    for name in todo:
        try:
            ensure_device_role(name)
            have = role_publish_topics(device_role_name(name)) or []
            if not all(t in have for t in device_topics(name)):
                raise RuntimeError(f"ACLs still incomplete: {have}")
            print(f"done     {name}  {have}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAILED   {name}: {e}")
    print(f"\n{len(todo) - failed} updated, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
