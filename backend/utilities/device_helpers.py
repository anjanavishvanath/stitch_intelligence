import secrets
import re
import os
from flask import request, jsonify
from datetime import datetime, timezone, timedelta
from .auth_helpers import current_user_id, current_org_id
from .db_helpers import (
    insert_provisioning_token,
    get_device_org,
    activate_device_with_token,
    get_devices_with_pieces_for_org,
    get_device_in_org,
    get_pieces_for_device,
    get_org_summary,
    get_org_hourly_throughput,
    create_machine,
    get_machines_for_org,
    get_machine_for_org,
    update_machine,
    delete_machine,
    pair_device_to_machine,
    unpair_device_from_machine,
    create_line,
    get_lines_for_org,
    get_line_for_org,
    update_line,
    delete_line,
    add_station_to_line,
    remove_station,
    move_station,
)
from .broker_admin import register_device_client, BrokerAdminError

SLPT_EXPIRY_MINUTES = int(os.getenv("SLPT_EXPIRY_MINUTES", 10))
BROKER_URL = os.getenv("MQTT_BROKER_URL", "192.168.1.2")
MAC_RE = re.compile(r"^([0-9A-F]{2}[:-]){5}([0-9A-F]{2})$")

# activate_device_with_token status -> (HTTP code, message). Firmware treats 400/403/404 as
# "needs a fresh SLPT", so keep these codes stable.
_ACTIVATION_ERRORS = {
    "invalid":         (404, "Invalid provisioning token"),
    "used":            (403, "Token already used"),
    "mismatch":        (403, "MAC address mismatch"),
    "expired":         (403, "Token expired"),
    "owned_elsewhere": (403, "This device is registered to another organization"),
}


def provision_device():
    """Org admin: issue a single-use SLPT for a MAC. Refuses MACs owned by another org."""
    org_id = current_org_id()
    data = request.get_json(silent=True) or {}
    enrollment_id = (data.get('enrollment_id') or '').upper().strip()
    if not enrollment_id:
        return jsonify({"msg": "Enrollment ID (MAC Address) is required"}), 400
    if not MAC_RE.match(enrollment_id):
        return jsonify({"msg": "Enrollment ID (MAC Address) is not valid"}), 400

    owner = get_device_org(enrollment_id)
    if owner is not None and owner != org_id:
        # Don't say which org; just that it isn't available to this one.
        return jsonify({"msg": "This device is registered to another organization"}), 409

    slpt = secrets.token_hex(6)
    expires = datetime.now(timezone.utc) + timedelta(minutes=SLPT_EXPIRY_MINUTES)
    try:
        insert_provisioning_token(slpt, org_id, current_user_id(), enrollment_id, expires)
    except Exception as e:  # noqa: BLE001
        print(f"Error generating SLPT: {e}", flush=True)
        return jsonify({"msg": "Internal server error during token generation"}), 500
    return jsonify({
        "msg": "Token successfully generated",
        "slpt": slpt,
        "expires_in_seconds": SLPT_EXPIRY_MINUTES * 60,
        "expires_at_unix": int(expires.timestamp()),
    }), 201


def activate_device():
    """Called by the ESP32 (no JWT): {slpt, mac, os_version?} -> MQTT credentials."""
    data = request.get_json(silent=True) or {}
    slpt = (data.get("slpt") or "").strip()
    mac = (data.get("mac") or "").upper().strip()
    if not slpt or not mac:
        return jsonify({"msg": "Missing token or MAC"}), 400

    status, _org_id = activate_device_with_token(slpt, mac, data.get("os_version", "unknown"))
    if status != "ok":
        code, msg = _ACTIVATION_ERRORS.get(status, (400, "Activation refused"))
        print(f"Activation refused for {mac}: {status}", flush=True)
        return jsonify({"msg": msg}), code

    # Credentials exist only at the broker and in this response; they are not stored in Postgres.
    mqtt_password = secrets.token_hex(16)
    try:
        register_device_client(mac, mqtt_password)
    except BrokerAdminError as e:
        print(f"Broker registration failed for {mac}: {e}", flush=True)
        return jsonify({
            "msg": "Device record created but broker registration failed; please re-provision and retry.",
        }), 500

    return jsonify({
        "msg": "Device activated",
        "device_id": mac,
        "mqtt_user": mac,
        "mqtt_pass": mqtt_password,
        "broker_url": BROKER_URL,
    }), 200

def get_user_devices():
    """Return every device in the requester's organization, with rollups + latest piece."""
    org_id = current_org_id()
    try:
        devices = get_devices_with_pieces_for_org(org_id)
        return jsonify({"devices": devices}), 200
    except Exception as e:
        print(f"Error fetching devices for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_device_pieces(device_id: int):
    """Return recent pieces for one device, scoped to the requester's org."""
    org_id = current_org_id()
    try:
        limit = int(request.args.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 200))  # clamp

    device = get_device_in_org(device_id, org_id)
    if device is None:
        return jsonify({"msg": "Device not found"}), 404

    try:
        rows = get_pieces_for_device(org_id, device["device_mac"], limit=limit)
        return jsonify({
            "device_id":   device["id"],
            "device_mac":  device["device_mac"],
            "device_name": device["device_name"],
            "pieces":      rows,
        }), 200
    except Exception as e:
        print(f"Error fetching pieces for device {device_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_summary():
    """Org-wide summary for the dashboard header strip."""
    org_id = current_org_id()
    try:
        return jsonify(get_org_summary(org_id)), 200
    except Exception as e:
        print(f"Error building summary for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_hourly_throughput():
    """Today's pieces per hour, for the dashboard chart."""
    org_id = current_org_id()
    try:
        return jsonify({"hourly": get_org_hourly_throughput(org_id)}), 200
    except Exception as e:
        print(f"Error building hourly throughput for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


# ============================================================
# Machines — org-scoped CRUD + pair/unpair
# ============================================================
def list_machines():
    """List all machines in the requester's organization, with pairing + rollups."""
    org_id = current_org_id()
    try:
        return jsonify({"machines": get_machines_for_org(org_id)}), 200
    except Exception as e:
        print(f"Error listing machines for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def create_machine_route():
    """Create a new machine owned by the requester (scoped to their org)."""
    org_id = current_org_id()
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"msg": "name is required"}), 400
    try:
        machine = create_machine(
            org_id=org_id,
            user_id=current_user_id(),
            name=name,
            model=(data.get("model") or None),
            serial_number=(data.get("serial_number") or None),
            description=(data.get("description") or None),
            max_rpm=int(data.get("max_rpm") or 0),
        )
        return jsonify(machine), 201
    except Exception as e:
        print(f"Error creating machine for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_machine_route(machine_id: int):
    """Fetch a single machine, org-scoped."""
    org_id = current_org_id()
    machine = get_machine_for_org(machine_id, org_id)
    if machine is None:
        return jsonify({"msg": "Machine not found"}), 404
    return jsonify(machine), 200


MACHINE_TEXT_LIMITS = {"name": 100, "model": 100, "serial_number": 100, "description": 500}


def _clean_machine_text(v, max_len: int) -> str | None:
    """Strip a text field; blank becomes None. Raises ValueError on non-string or too long."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError
    v = v.strip()
    if len(v) > max_len:
        raise ValueError
    return v or None


def update_machine_route(machine_id: int):
    """PATCH a machine (name/model/serial/description/max_rpm), org-scoped.

    Only the machines row changes. Pieces keep their machine_id snapshot, so history is untouched
    (name/model are looked up live, so a rename also relabels past data).
    """
    org_id = current_org_id()
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"msg": "Body must be a JSON object"}), 400

    fields = {}
    for key, max_len in MACHINE_TEXT_LIMITS.items():
        if key in data:
            try:
                fields[key] = _clean_machine_text(data[key], max_len)
            except ValueError:
                return jsonify({"msg": f"{key} must be text of at most {max_len} characters"}), 400
    if "name" in fields and not fields["name"]:
        return jsonify({"msg": "name cannot be empty"}), 400
    if "max_rpm" in data:
        rpm = data["max_rpm"]
        if rpm is None or rpm == "":
            rpm = 0
        if isinstance(rpm, bool) or not isinstance(rpm, (int, str)):
            return jsonify({"msg": "max_rpm must be a whole number >= 0"}), 400
        try:
            rpm = int(rpm)
        except ValueError:
            return jsonify({"msg": "max_rpm must be a whole number >= 0"}), 400
        if rpm < 0 or rpm > 100000:
            return jsonify({"msg": "max_rpm must be a whole number >= 0"}), 400
        fields["max_rpm"] = rpm
    if not fields:
        return jsonify({"msg": "No editable fields given"}), 400

    try:
        updated = update_machine(machine_id, org_id, fields)
    except Exception as e:
        print(f"Error updating machine {machine_id} for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    if not updated:
        return jsonify({"msg": "Machine not found"}), 404
    return jsonify(get_machine_for_org(machine_id, org_id)), 200


def delete_machine_route(machine_id: int):
    """Delete a machine. Any paired device is unpaired (FK ON DELETE SET NULL)."""
    org_id = current_org_id()
    if not delete_machine(machine_id, org_id):
        return jsonify({"msg": "Machine not found"}), 404
    return jsonify({"msg": "deleted"}), 200


def pair_device_route(machine_id: int):
    """Pair a device with this machine. Body: {"device_id": N}."""
    org_id = current_org_id()
    data = request.get_json() or {}
    device_id = data.get("device_id")
    if device_id is None:
        return jsonify({"msg": "device_id is required"}), 400
    try:
        ok, msg = pair_device_to_machine(machine_id, int(device_id), org_id)
    except Exception as e:
        print(f"pair failed: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    if not ok:
        return jsonify({"msg": msg}), 404
    return jsonify({"msg": msg}), 200


def unpair_device_route(machine_id: int):
    """Unpair whichever device is currently attached to this machine."""
    org_id = current_org_id()
    if not unpair_device_from_machine(machine_id, org_id):
        return jsonify({"msg": "No device paired or machine not found"}), 404
    return jsonify({"msg": "unpaired"}), 200


# ============================================================
# Lines — org-scoped CRUD + station manipulation
# ============================================================

def list_lines():
    org_id = current_org_id()
    try:
        return jsonify({"lines": get_lines_for_org(org_id)}), 200
    except Exception as e:
        print(f"Error listing lines: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def create_line_route():
    org_id = current_org_id()
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"msg": "name is required"}), 400
    try:
        line = create_line(org_id, current_user_id(), name, description=(data.get("description") or None))
        return jsonify(line), 201
    except Exception as e:
        print(f"Error creating line: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_line_route(line_id: int):
    org_id = current_org_id()
    line = get_line_for_org(line_id, org_id)
    if line is None:
        return jsonify({"msg": "Line not found"}), 404
    return jsonify(line), 200


def update_line_route(line_id: int):
    org_id = current_org_id()
    data = request.get_json() or {}
    if not update_line(line_id, org_id, data):
        return jsonify({"msg": "Line not found or no updatable fields"}), 404
    return jsonify(get_line_for_org(line_id, org_id)), 200


def delete_line_route(line_id: int):
    org_id = current_org_id()
    if not delete_line(line_id, org_id):
        return jsonify({"msg": "Line not found"}), 404
    return jsonify({"msg": "deleted"}), 200


def add_station_route(line_id: int):
    """Body: {"machine_id": N}. Appends at the end of the line."""
    org_id = current_org_id()
    data = request.get_json() or {}
    machine_id = data.get("machine_id")
    if machine_id is None:
        return jsonify({"msg": "machine_id is required"}), 400
    try:
        ok, msg = add_station_to_line(line_id, int(machine_id), org_id)
    except Exception as e:
        print(f"add_station failed: {e}", flush=True)
        return jsonify({"msg": "Internal server error"}), 500
    if not ok:
        return jsonify({"msg": msg}), 400
    return jsonify(get_line_for_org(line_id, org_id)), 200


def remove_station_route(line_id: int, station_id: int):
    org_id = current_org_id()
    if not remove_station(line_id, station_id, org_id):
        return jsonify({"msg": "Station not found"}), 404
    return jsonify(get_line_for_org(line_id, org_id)), 200


def move_station_route(line_id: int, station_id: int):
    """Body: {"direction": "up" | "down"}. Swaps with the neighbouring station."""
    org_id = current_org_id()
    data = request.get_json() or {}
    direction = data.get("direction")
    if not move_station(line_id, station_id, direction, org_id):
        return jsonify({"msg": "Station not found or already at end"}), 400
    return jsonify(get_line_for_org(line_id, org_id)), 200