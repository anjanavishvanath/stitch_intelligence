import secrets
import re
import os
from flask import request, jsonify
from flask_jwt_extended import get_jwt_identity
from datetime import datetime, timezone, timedelta
from .db_helpers import (
    insert_provisioning_token,
    get_provisioning_token,
    activate_device_in_db,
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

def generate_slpt(user_id: int, enrollment_id: str) -> dict:
    """Generates a SLPT and stores it in the DB linked to the user and MAC."""
    slpt_value = secrets.token_hex(6)
    expires_datetime = datetime.now(timezone.utc) + timedelta(minutes=SLPT_EXPIRY_MINUTES)
    expires_timestamp_unix = int(expires_datetime.timestamp()) #calculating unix timestamp (seconds since epoc) for js to understand
    insert_provisioning_token(
        slpt_value=slpt_value,
        user_id=user_id,
        enrollment_id=enrollment_id, #mac address
        expires_at=expires_datetime
    )
    return {
        "slpt": slpt_value,
        "expires_timestamp_unix": expires_timestamp_unix,
        "expires_in_seconds": SLPT_EXPIRY_MINUTES * 60
    }

def provision_device():
    user_identity = get_jwt_identity()
    user_id = int(user_identity)
    data = request.get_json() # parse request body
    enrollment_id_raw = data.get('enrollment_id')
    if not enrollment_id_raw:
        return jsonify({"msg":"Enrollment ID (MAC Address) is required"}), 400
    
    enrollment_id = enrollment_id_raw.upper().strip()
    mac_pattern = r"^([0-9A-F]{2}[:-]){5}([0-9A-F]{2})$"
    if not re.match(mac_pattern, enrollment_id):
        return jsonify({"msg":"Enrollment ID (MAC Address) is not valid"}), 400
    try:
        token_data = generate_slpt(user_id, enrollment_id)
        return jsonify ({
            "msg": "Token successfully generated",
            "slpt": token_data['slpt'],
            "expires_in_seconds": token_data['expires_in_seconds'],
            "expires_at_unix": token_data['expires_timestamp_unix']
        }), 201
    except Exception as e:
        print(f"Error generating SLPT: {e}")
        return jsonify({"msg": "Internal server error during token generation"}), 500

def activate_device():
    data = request.get_json()
    slpt_raw = data.get("slpt")
    mac_raw = data.get("mac")
    
    if not slpt_raw or not mac_raw:
        return jsonify({"msg":"Missing token or MAC"}), 400
        
    slpt = slpt_raw.strip()
    mac = mac_raw.upper().strip()
    
    print(f"DEBUG: Attempting activation for MAC: [{mac}] with SLPT: [{slpt}]")
    token_record = get_provisioning_token(slpt) # lookup token
    if not token_record:
        return jsonify({"msg": "Invalid provisioning token"}), 404
    #  security checks
    if token_record["is_used"]:
        return jsonify({"msg": "Token already used"}), 403
    if token_record["enrollment_id"] != mac:
        return jsonify({"msg": "MAC address mismatch"}), 403
    if token_record['expires_at'].replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        return jsonify({"msg": "Token expired"}), 403
    try:
        # Success. Generate a random mqtt password
        mqtt_password = secrets.token_hex(16)
        activate_device_in_db(mac, token_record["user_id"], mqtt_password, data.get("os_version", "unknown"))

        # Register the device's credentials at the broker so they take effect immediately.
        # Idempotent: if a row from a previous activation existed, the broker side updates the password too.
        try:
            register_device_client(mac, mqtt_password)
        except BrokerAdminError as e:
            # DB row is already committed; report the broker-side failure and let the client retry
            # with a fresh provisioning token. The DB and broker are both ON CONFLICT-tolerant, so a
            # retry overwrites cleanly without leaving zombie state.
            print(f"Broker registration failed for {mac}: {e}", flush=True)
            return jsonify({
                "msg": "Device record created but broker registration failed; please re-provision and retry.",
                "error": str(e)
            }), 500

        return jsonify({
            "msg": "Device activated",
            "device_id": mac,        # fornow setting mac, later can have separate device ids
            "mqtt_user": mac,        # same for mqqt user
            "mqtt_pass": mqtt_password,
            "broker_url": BROKER_URL # laptop IP for the MQTT broker
        }), 200
    except Exception as e:
        print(f"Error activating device: {e}")
        return jsonify({"msg": "Internal server error during device activation"}), 500

def get_user_devices():
    """Return every device in the requester's organization, with rollups + latest piece."""
    user_id = int(get_jwt_identity())
    try:
        devices = get_devices_with_pieces_for_org(user_id)
        return jsonify({"devices": devices}), 200
    except Exception as e:
        print(f"Error fetching devices for user {user_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_device_pieces(device_id: int):
    """Return recent pieces for one device, scoped to the requester's org."""
    user_id = int(get_jwt_identity())
    try:
        limit = int(request.args.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 200))  # clamp

    device = get_device_in_org(device_id, user_id)
    if device is None:
        return jsonify({"msg": "Device not found"}), 404

    try:
        rows = get_pieces_for_device(device["device_mac"], limit=limit)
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
    user_id = int(get_jwt_identity())
    try:
        return jsonify(get_org_summary(user_id)), 200
    except Exception as e:
        print(f"Error building summary for user {user_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_hourly_throughput():
    """Today's pieces per hour, for the dashboard chart."""
    user_id = int(get_jwt_identity())
    try:
        return jsonify({"hourly": get_org_hourly_throughput(user_id)}), 200
    except Exception as e:
        print(f"Error building hourly throughput for user {user_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


# ============================================================
# Machines — org-scoped CRUD + pair/unpair
# ============================================================
def list_machines():
    """List all machines in the requester's organization, with pairing + rollups."""
    user_id = int(get_jwt_identity())
    try:
        return jsonify({"machines": get_machines_for_org(user_id)}), 200
    except Exception as e:
        print(f"Error listing machines for user {user_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def create_machine_route():
    """Create a new machine owned by the requester (scoped to their org)."""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"msg": "name is required"}), 400
    try:
        machine = create_machine(
            user_id=user_id,
            name=name,
            model=(data.get("model") or None),
            serial_number=(data.get("serial_number") or None),
            description=(data.get("description") or None),
            max_rpm=int(data.get("max_rpm") or 0),
        )
        if machine is None:
            return jsonify({"msg": "user has no organization"}), 400
        return jsonify(machine), 201
    except Exception as e:
        print(f"Error creating machine for user {user_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_machine_route(machine_id: int):
    """Fetch a single machine, org-scoped."""
    user_id = int(get_jwt_identity())
    machine = get_machine_for_org(machine_id, user_id)
    if machine is None:
        return jsonify({"msg": "Machine not found"}), 404
    return jsonify(machine), 200


def update_machine_route(machine_id: int):
    """PATCH a machine (name/model/serial/description/max_rpm), org-scoped."""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    if not update_machine(machine_id, user_id, data):
        return jsonify({"msg": "Machine not found or no updatable fields"}), 404
    return jsonify(get_machine_for_org(machine_id, user_id)), 200


def delete_machine_route(machine_id: int):
    """Delete a machine. Any paired device is unpaired (FK ON DELETE SET NULL)."""
    user_id = int(get_jwt_identity())
    if not delete_machine(machine_id, user_id):
        return jsonify({"msg": "Machine not found"}), 404
    return jsonify({"msg": "deleted"}), 200


def pair_device_route(machine_id: int):
    """Pair a device with this machine. Body: {"device_id": N}."""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    device_id = data.get("device_id")
    if device_id is None:
        return jsonify({"msg": "device_id is required"}), 400
    try:
        ok, msg = pair_device_to_machine(machine_id, int(device_id), user_id)
    except Exception as e:
        print(f"pair failed: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    if not ok:
        return jsonify({"msg": msg}), 404
    return jsonify({"msg": msg}), 200


def unpair_device_route(machine_id: int):
    """Unpair whichever device is currently attached to this machine."""
    user_id = int(get_jwt_identity())
    if not unpair_device_from_machine(machine_id, user_id):
        return jsonify({"msg": "No device paired or machine not found"}), 404
    return jsonify({"msg": "unpaired"}), 200


# ============================================================
# Lines — org-scoped CRUD + station manipulation
# ============================================================

def list_lines():
    user_id = int(get_jwt_identity())
    try:
        return jsonify({"lines": get_lines_for_org(user_id)}), 200
    except Exception as e:
        print(f"Error listing lines: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def create_line_route():
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"msg": "name is required"}), 400
    try:
        line = create_line(user_id, name, description=(data.get("description") or None))
        if line is None:
            return jsonify({"msg": "user has no organization"}), 400
        return jsonify(line), 201
    except Exception as e:
        print(f"Error creating line: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def get_line_route(line_id: int):
    user_id = int(get_jwt_identity())
    line = get_line_for_org(line_id, user_id)
    if line is None:
        return jsonify({"msg": "Line not found"}), 404
    return jsonify(line), 200


def update_line_route(line_id: int):
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    if not update_line(line_id, user_id, data):
        return jsonify({"msg": "Line not found or no updatable fields"}), 404
    return jsonify(get_line_for_org(line_id, user_id)), 200


def delete_line_route(line_id: int):
    user_id = int(get_jwt_identity())
    if not delete_line(line_id, user_id):
        return jsonify({"msg": "Line not found"}), 404
    return jsonify({"msg": "deleted"}), 200


def add_station_route(line_id: int):
    """Body: {"machine_id": N}. Appends at the end of the line."""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    machine_id = data.get("machine_id")
    if machine_id is None:
        return jsonify({"msg": "machine_id is required"}), 400
    try:
        ok, msg = add_station_to_line(line_id, int(machine_id), user_id)
    except Exception as e:
        return jsonify({"msg": f"Internal server error: {e}"}), 500
    if not ok:
        return jsonify({"msg": msg}), 400
    return jsonify(get_line_for_org(line_id, user_id)), 200


def remove_station_route(line_id: int, station_id: int):
    user_id = int(get_jwt_identity())
    if not remove_station(line_id, station_id, user_id):
        return jsonify({"msg": "Station not found"}), 404
    return jsonify(get_line_for_org(line_id, user_id)), 200


def move_station_route(line_id: int, station_id: int):
    """Body: {"direction": "up" | "down"}. Swaps with the neighbouring station."""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    direction = data.get("direction")
    if not move_station(line_id, station_id, direction, user_id):
        return jsonify({"msg": "Station not found or already at end"}), 400
    return jsonify(get_line_for_org(line_id, user_id)), 200