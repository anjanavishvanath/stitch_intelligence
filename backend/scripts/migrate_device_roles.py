"""One-off: move existing device MQTT clients from the shared `device` role to per-device roles.

Each MAC-named client gets role `device-<MAC>` (publish to stitch/device/<MAC>/pieces only)
and loses the shared role. Passwords are untouched, so devices keep working without a
re-flash. Other clients (ingestor, dynsec-admin, test users like `deviceA`) are left alone.

Run where the broker is reachable with the backend's env (DYNSEC_ADMIN_*, MQTT_BROKER):
    fly ssh console -c backend/fly.toml
    cd /app && python scripts/migrate_device_roles.py            # dry run: shows the plan
    cd /app && python scripts/migrate_device_roles.py --apply    # does it

Safe to re-run. Order per client: create role -> add it -> remove shared role, so a
device never loses its publish right mid-way.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utilities.broker_admin import (  # noqa: E402
    LEGACY_SHARED_ROLE, _MAC_RE, _client_roles, _send_control, assign_device_role, device_role_name,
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
    names = r.get("data", {}).get("clients", [])

    todo, skipped = [], []
    for name in names:
        name = name if isinstance(name, str) else name.get("username")
        if not _MAC_RE.match(name or ""):
            skipped.append(name)
            continue
        roles = _client_roles(name) or []
        if device_role_name(name) in roles and LEGACY_SHARED_ROLE not in roles:
            print(f"ok       {name}  {roles}")
            continue
        todo.append(name)
        print(f"migrate  {name}  {roles} -> [{device_role_name(name)}]")

    print(f"\nskipped (not an uppercase MAC): {skipped}")
    if not args.apply:
        print(f"\nDry run: {len(todo)} client(s) to migrate. Re-run with --apply.")
        return 0

    failed = 0
    for name in todo:
        try:
            assign_device_role(name)
            print(f"done     {name}  {_client_roles(name)}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAILED   {name}: {e}")
    print(f"\n{len(todo) - failed} migrated, {failed} failed.")
    if not failed:
        print(f"When every device is migrated, the shared role can go:\n"
              f"  mosquitto_ctrl ... dynsec deleteRole {LEGACY_SHARED_ROLE}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
