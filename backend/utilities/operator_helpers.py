"""Operators API (Phase 3.4): CRUD, badge registration and today's per-operator numbers.
Phase 4.0 adds each operator's login/logout sessions.

Every handler takes org_id from the verified JWT (current_org_id), never from the request.
Roles are enforced in main.py: reads for any org member, writes for admin + supervisor.
Operators are never deleted (that would erase attribution on past pieces); deactivate instead.
"""

from flask import request, jsonify

from .auth_helpers import current_user_id, current_org_id
from .badge_uid import normalize_badge_uid
from .db_helpers import (
    MAX_BACKFILL_DAYS,
    create_operator,
    update_operator,
    get_operators_for_org,
    get_operator_for_org,
    get_operator_today,
    get_operator_sessions,
    get_unknown_badges,
)

MAX_NAME_LEN = 100
MAX_CODE_LEN = 50


def _clean_text(v, max_len: int) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError
    v = v.strip()
    if len(v) > max_len:
        raise ValueError
    return v or None


def _parse_badge(raw) -> tuple[bool, str | None]:
    """(ok, badge). Empty/None clears the badge; anything else must be a valid UID."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return True, None
    badge = normalize_badge_uid(raw)
    return (badge is not None), badge


def _parse_backfill(data: dict) -> int:
    try:
        days = int(data.get("backfill_days") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(days, MAX_BACKFILL_DAYS))


def _badge_taken(info: dict):
    holder = (info or {}).get("holder")
    msg = (f"Badge is already assigned to {holder}" if holder
           else "Badge is already assigned to another active operator")
    return jsonify({"msg": msg}), 409


def list_operators_route():
    org_id = current_org_id()
    try:
        return jsonify(get_operators_for_org(org_id)), 200
    except Exception as e:
        print(f"Error listing operators for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def create_operator_route():
    org_id = current_org_id()
    data = request.get_json() or {}
    try:
        name = _clean_text(data.get("name"), MAX_NAME_LEN)
        code = _clean_text(data.get("employee_code"), MAX_CODE_LEN)
    except ValueError:
        return jsonify({"msg": "name or employee_code is invalid or too long"}), 400
    if not name:
        return jsonify({"msg": "name is required"}), 400
    ok, badge = _parse_badge(data.get("badge_uid"))
    if not ok:
        return jsonify({"msg": "badge_uid must be 4-10 bytes of hex, e.g. 04A1B2C3"}), 400
    try:
        status, result = create_operator(org_id, current_user_id(), name, code, badge,
                                         backfill_days=_parse_backfill(data))
    except Exception as e:
        print(f"Error creating operator for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    if status == "badge_taken":
        return _badge_taken(result)
    return jsonify(result), 201


def get_operator_route(operator_id: int):
    org_id = current_org_id()
    op = get_operator_for_org(operator_id, org_id)
    if op is None:
        return jsonify({"msg": "Operator not found"}), 404
    try:
        op["today"] = get_operator_today(operator_id, org_id)
    except Exception as e:
        print(f"Error building operator {operator_id} detail for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    return jsonify(op), 200


def update_operator_route(operator_id: int):
    org_id = current_org_id()
    data = request.get_json() or {}
    fields = {}
    try:
        if "name" in data:
            name = _clean_text(data.get("name"), MAX_NAME_LEN)
            if not name:
                return jsonify({"msg": "name cannot be empty"}), 400
            fields["name"] = name
        if "employee_code" in data:
            fields["employee_code"] = _clean_text(data.get("employee_code"), MAX_CODE_LEN)
    except ValueError:
        return jsonify({"msg": "name or employee_code is invalid or too long"}), 400
    if "badge_uid" in data:
        ok, badge = _parse_badge(data.get("badge_uid"))
        if not ok:
            return jsonify({"msg": "badge_uid must be 4-10 bytes of hex, e.g. 04A1B2C3"}), 400
        fields["badge_uid"] = badge
    if "active" in data:
        if not isinstance(data["active"], bool):
            return jsonify({"msg": "active must be true or false"}), 400
        fields["active"] = data["active"]
    try:
        status, result = update_operator(org_id, operator_id, fields,
                                         backfill_days=_parse_backfill(data))
    except Exception as e:
        print(f"Error updating operator {operator_id} for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500
    if status == "not_found":
        return jsonify({"msg": "Operator not found"}), 404
    if status == "no_fields":
        return jsonify({"msg": "No updatable fields"}), 400
    if status == "badge_taken":
        return _badge_taken(result)
    return jsonify(result), 200


def unknown_badges_route():
    org_id = current_org_id()
    try:
        days = int(request.args.get("days", 7))
    except (TypeError, ValueError):
        days = 7
    try:
        return jsonify(get_unknown_badges(org_id, days)), 200
    except Exception as e:
        print(f"Error listing unknown badges for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500


def operator_sessions_route(operator_id: int):
    org_id = current_org_id()
    if get_operator_for_org(operator_id, org_id) is None:
        return jsonify({"msg": "Operator not found"}), 404
    try:
        days = int(request.args.get("days", 7))
    except (TypeError, ValueError):
        days = 7
    try:
        return jsonify(get_operator_sessions(operator_id, org_id, days)), 200
    except Exception as e:
        print(f"Error listing sessions of operator {operator_id} for org {org_id}: {e}")
        return jsonify({"msg": "Internal server error"}), 500
