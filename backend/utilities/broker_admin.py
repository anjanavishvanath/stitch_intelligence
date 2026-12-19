"""Backend → Mosquitto Dynamic Security plugin control client.

Used by `device_helpers.activate_device` to register a device's MQTT credentials
at the broker the moment they're issued. Idempotent: re-running with the same
MAC updates the password and re-asserts the device's own role (see register_device_client).

Connects as the dynsec admin user (creds from Fly secrets) over Fly's private
6PN network (MQTT_BROKER=stitch-mqtt.internal). Connection is short-lived per
call — opens, sends the batch, waits for the response, disconnects.
"""

import json
import os
import re
import threading
import uuid
import paho.mqtt.client as mqtt


MQTT_BROKER = os.getenv("MQTT_BROKER", "stitch-mqtt.internal")
MQTT_PORT = int(os.getenv("MQTT_PORT", 1883))
DYNSEC_ADMIN_USER = os.getenv("DYNSEC_ADMIN_USER")
DYNSEC_ADMIN_PASSWORD = os.getenv("DYNSEC_ADMIN_PASSWORD")
# Shared role every device used to get (ACL stitch/device/+/pieces). Removed from clients
# by assign_device_role / scripts/migrate_device_roles.py; delete it once nobody holds it.
LEGACY_SHARED_ROLE = os.getenv("DYNSEC_DEVICE_ROLE", "device")

CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = "$CONTROL/dynamic-security/v1/response"

CONNECT_TIMEOUT_SEC = 10
RESPONSE_TIMEOUT_SEC = 10


class BrokerAdminError(Exception):
    """Raised when a control-message round-trip cannot be completed."""


def _send_control(commands: list) -> dict:
    """Open an admin connection, publish a batch of dynsec commands, await the response, disconnect.

    Returns the parsed response payload (`{"responses": [...]}`).
    Raises BrokerAdminError on connect/timeout/parse failure.
    """
    if not DYNSEC_ADMIN_USER or not DYNSEC_ADMIN_PASSWORD:
        raise BrokerAdminError(
            "DYNSEC_ADMIN_USER / DYNSEC_ADMIN_PASSWORD not set; cannot reach dynsec plugin."
        )

    state = {}
    connected = threading.Event()
    subscribed = threading.Event()
    response_received = threading.Event()

    # Random correlation tag so a stale response from an earlier failed call can't be misread.
    correlation = uuid.uuid4().hex

    def on_connect(client, userdata, flags, rc):
        if rc != 0:
            state["error"] = f"Admin connect refused (rc={rc}); check DYNSEC_ADMIN_USER/PASSWORD."
            connected.set()
            response_received.set()
            return
        connected.set()
        client.subscribe(RESPONSE_TOPIC, qos=1)

    def on_subscribe(client, userdata, mid, granted_qos):
        if 128 in granted_qos:
            state["error"] = "Admin not authorised to subscribe to dynsec response topic."
            response_received.set()
            return
        subscribed.set()

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode())
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            state["error"] = f"Could not parse dynsec response: {e}"
        else:
            state["response"] = payload
        response_received.set()

    client = mqtt.Client(client_id=f"stitch-backend-admin-{correlation}")
    client.username_pw_set(DYNSEC_ADMIN_USER, DYNSEC_ADMIN_PASSWORD)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    try:
        client.connect_async(MQTT_BROKER, MQTT_PORT, keepalive=30)
        client.loop_start()

        if not connected.wait(CONNECT_TIMEOUT_SEC):
            raise BrokerAdminError(f"Timed out connecting to {MQTT_BROKER}:{MQTT_PORT}")
        if "error" in state:
            raise BrokerAdminError(state["error"])
        if not subscribed.wait(CONNECT_TIMEOUT_SEC):
            raise BrokerAdminError("Timed out waiting for response-topic subscription")

        client.publish(CONTROL_TOPIC, json.dumps({"commands": commands}), qos=1)

        if not response_received.wait(RESPONSE_TIMEOUT_SEC):
            raise BrokerAdminError(f"Timed out waiting for dynsec response after {RESPONSE_TIMEOUT_SEC}s")
        if "error" in state:
            raise BrokerAdminError(state["error"])

        return state["response"]
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:  # noqa: BLE001 — cleanup best-effort
            pass


def _check_responses(responses: list, ignore_errors: dict | None = None) -> None:
    """Raise BrokerAdminError if any response carries an unexpected error.

    `ignore_errors` maps command-name → list of substrings that, if present in the error,
    are treated as acceptable (for idempotency).
    """
    ignore_errors = ignore_errors or {}
    for r in responses:
        cmd = r.get("command", "<unknown>")
        err = r.get("error")
        if not err:
            continue
        ignored = ignore_errors.get(cmd, [])
        if any(s.lower() in err.lower() for s in ignored):
            continue
        raise BrokerAdminError(f"dynsec {cmd} failed: {err}")


# Mosquitto 2.0 dynsec does NOT expand %u / %c in ACL topics (only the acl_file plugin
# does), so a shared role cannot say "your own topic". Each device gets its own role whose
# ACLs are its own pieces and sessions topics. The legacy shared role is removed from the client.
DEVICE_ROLE_PREFIX = "device-"
_MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def device_role_name(mac: str) -> str:
    return f"{DEVICE_ROLE_PREFIX}{mac}"


def device_topic(mac: str) -> str:
    return f"stitch/device/{mac}/pieces"


def device_sessions_topic(mac: str) -> str:
    """Operator login/logout events (Phase 4.0)."""
    return f"stitch/device/{mac}/sessions"


def device_topics(mac: str) -> list[str]:
    """Every topic a device may publish to: its own pieces and sessions topics."""
    return [device_topic(mac), device_sessions_topic(mac)]


def _device_acls(mac: str) -> list[dict]:
    return [{"acltype": "publishClientSend", "topic": t, "allow": True, "priority": 0}
            for t in device_topics(mac)]


def _check_mac(mac: str) -> None:
    # Also guarantees no MQTT wildcard (+, #) or / can end up in the ACL topic.
    if not _MAC_RE.match(mac or ""):
        raise BrokerAdminError(f"Refusing to build an ACL for malformed MAC {mac!r}")


def _client_roles(mac: str) -> list[str] | None:
    """Role names held by a client, or None if the client doesn't exist."""
    resp = _send_control([{"command": "getClient", "username": mac}])
    r = next((x for x in resp.get("responses", []) if x.get("command") == "getClient"), {})
    if r.get("error"):
        if "not found" in r["error"].lower():
            return None
        raise BrokerAdminError(f"dynsec getClient failed: {r['error']}")
    return [x.get("rolename") for x in r.get("data", {}).get("client", {}).get("roles", [])]


def role_publish_topics(role: str) -> list[str] | None:
    """publishClientSend topics a role allows, or None if the role doesn't exist."""
    resp = _send_control([{"command": "getRole", "rolename": role}])
    r = next((x for x in resp.get("responses", []) if x.get("command") == "getRole"), {})
    if r.get("error"):
        if "not found" in r["error"].lower():
            return None
        raise BrokerAdminError(f"dynsec getRole failed: {r['error']}")
    return [a.get("topic") for a in r.get("data", {}).get("role", {}).get("acls", [])
            if a.get("acltype") == "publishClientSend" and a.get("allow")]


def ensure_device_role(mac: str) -> str:
    """Create (or complete) the per-device role: publish to its own pieces + sessions topics only.

    Idempotent. On an existing role (e.g. created before Phase 4.0 with only the pieces ACL)
    every ACL is (re-)added; "already exists" answers are fine.
    """
    _check_mac(mac)
    role = device_role_name(mac)
    acls = _device_acls(mac)
    resp = _send_control([{"command": "createRole", "rolename": role,
                           "textname": f"Publish own topics only ({mac})", "acls": acls}])
    r = next((x for x in resp.get("responses", []) if x.get("command") == "createRole"), {})
    if r.get("error"):
        if "exist" not in r["error"].lower():
            raise BrokerAdminError(f"dynsec createRole failed: {r['error']}")
        resp = _send_control([{"command": "addRoleACL", "rolename": role, **acl} for acl in acls])
        _check_responses(resp.get("responses", []), ignore_errors={"addRoleACL": ["exist"]})
    return role


def assign_device_role(mac: str) -> None:
    """Give an existing client its per-device role and drop the legacy shared role.

    Verified with getClient afterwards: addClientRole has been seen to answer
    "Internal error" while actually succeeding, so its response isn't trusted.
    """
    role = ensure_device_role(mac)
    _send_control([
        {"command": "addClientRole", "username": mac, "rolename": role, "priority": -1},
        {"command": "removeClientRole", "username": mac, "rolename": LEGACY_SHARED_ROLE},
    ])
    roles = _client_roles(mac)
    if roles is None:
        raise BrokerAdminError(f"dynsec client {mac} not found")
    if role not in roles:
        raise BrokerAdminError(f"dynsec client {mac} still lacks role {role}: {roles}")


def register_device_client(mac: str, password: str) -> None:
    """Idempotently register a device with the broker (called at activation).

    MQTT username = MAC (what activate_device returns to the device). The client gets only
    its own role `device-<MAC>`, which may publish to stitch/device/<MAC>/pieces and
    stitch/device/<MAC>/sessions and nothing else, so one leaked device password can't publish as another device. Re-activating an
    existing client rotates its password and re-asserts the role.
    """
    role = ensure_device_role(mac)
    resp = _send_control([
        {"command": "createClient", "username": mac, "password": password,
         "textname": f"Sewing device {mac}",
         "roles": [{"rolename": role, "priority": -1}]},
    ])
    r = next((x for x in resp.get("responses", []) if x.get("command") == "createClient"), {})
    if not r.get("error"):
        return
    if "exist" not in r["error"].lower():
        raise BrokerAdminError(f"dynsec createClient failed: {r['error']}")

    # Existing client: rotate the password, then fix up its roles (may still hold the shared one).
    resp = _send_control([{"command": "setClientPassword", "username": mac, "password": password}])
    _check_responses(resp.get("responses", []))
    assign_device_role(mac)


def revoke_device_client(mac: str) -> None:
    """Remove a device and its role from the broker. Idempotent: silent if already gone."""
    response = _send_control([
        {"command": "deleteClient", "username": mac},
        {"command": "deleteRole", "rolename": device_role_name(mac)},
    ])
    _check_responses(
        response.get("responses", []),
        ignore_errors={"deleteClient": ["not found", "does not exist"],
                       "deleteRole": ["not found", "does not exist"]},
    )
