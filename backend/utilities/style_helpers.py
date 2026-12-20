"""Standard times API (Phase 4.1): styles, operation bulletins, line changeovers, station mapping.

Every handler takes org_id from the verified JWT (current_org_id), never from the request.
Roles are enforced in main.py: reads for any org member, writes for admin + supervisor.
Styles are deactivated, never deleted, so past pieces keep their style.
"""
from datetime import datetime

from flask import request, jsonify

from .auth_helpers import current_user_id, current_org_id
from .db_helpers import (
    MAX_OPERATIONS_PER_STYLE, MAX_STYLE_BACKDATE_H,
    create_style, end_line_style, get_style_for_org, get_styles_for_org,
    replace_style_operations, set_line_style, set_station_operation, update_style,
)

MAX_CODE_LEN = 50
MAX_NAME_LEN = 100
MAX_STANDARD_MS = 3_600_000


def _clean_text(v, max_len: int) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError
    v = v.strip()
    if len(v) > max_len:
        raise ValueError
    return v or None


def _int_id(v) -> int | None:
    """A positive JSON integer, else None."""
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        return None
    return v


def _err(msg: str, code: int):
    return jsonify({"msg": msg}), code


def _internal(what: str, e: Exception):
    print(f"Error {what} for org {current_org_id()}: {e}")
    return _err("Internal server error", 500)


# --- styles -----------------------------------------------------------------
def list_styles_route():
    try:
        return jsonify(get_styles_for_org(current_org_id())), 200
    except Exception as e:
        return _internal("listing styles", e)


def get_style_route(style_id: int):
    st = get_style_for_org(style_id, current_org_id())
    if st is None:
        return _err("Style not found", 404)
    return jsonify(st), 200


def create_style_route():
    data = request.get_json() or {}
    try:
        code = _clean_text(data.get("code"), MAX_CODE_LEN)
        name = _clean_text(data.get("name"), MAX_NAME_LEN)
    except ValueError:
        return _err("code or name is invalid or too long", 400)
    if not code:
        return _err("code is required", 400)
    try:
        status, st = create_style(current_org_id(), current_user_id(), code, name)
    except Exception as e:
        return _internal("creating a style", e)
    if status == "code_taken":
        return _err(f"A style with code {code} already exists", 409)
    return jsonify(st), 201


def update_style_route(style_id: int):
    data = request.get_json() or {}
    fields = {}
    try:
        if "code" in data:
            code = _clean_text(data.get("code"), MAX_CODE_LEN)
            if not code:
                return _err("code cannot be empty", 400)
            fields["code"] = code
        if "name" in data:
            fields["name"] = _clean_text(data.get("name"), MAX_NAME_LEN)
    except ValueError:
        return _err("code or name is invalid or too long", 400)
    if "active" in data:
        if not isinstance(data["active"], bool):
            return _err("active must be true or false", 400)
        fields["active"] = data["active"]
    try:
        status, st = update_style(current_org_id(), style_id, fields)
    except Exception as e:
        return _internal(f"updating style {style_id}", e)
    if status == "not_found":
        return _err("Style not found", 404)
    if status == "no_fields":
        return _err("No updatable fields", 400)
    if status == "code_taken":
        return _err("Another style already has that code", 409)
    if status == "running":
        return _err("A line is running this style; change the line's style first", 409)
    return jsonify(st), 200


def replace_operations_route(style_id: int):
    """PUT the whole ordered bulletin: {"operations": [{"id"?, "name", "standard_time_ms"}]}."""
    data = request.get_json() or {}
    raw = data.get("operations")
    if not isinstance(raw, list) or len(raw) > MAX_OPERATIONS_PER_STYLE:
        return _err(f"operations must be a list of at most {MAX_OPERATIONS_PER_STYLE}", 400)
    ops = []
    for i, r in enumerate(raw, start=1):
        if not isinstance(r, dict):
            return _err(f"operation {i}: must be an object", 400)
        try:
            name = _clean_text(r.get("name"), MAX_NAME_LEN)
        except ValueError:
            return _err(f"operation {i}: name is invalid or too long", 400)
        if not name:
            return _err(f"operation {i}: name is required", 400)
        std = r.get("standard_time_ms")
        if isinstance(std, float) and std.is_integer():
            std = int(std)
        if isinstance(std, bool) or not isinstance(std, int) or not (1 <= std <= MAX_STANDARD_MS):
            return _err(f"operation {i}: standard_time_ms must be 1..{MAX_STANDARD_MS}", 400)
        op_id = None
        if r.get("id") is not None:
            op_id = _int_id(r.get("id"))
            if op_id is None:
                return _err(f"operation {i}: bad id", 400)
        ops.append({"id": op_id, "name": name, "standard_time_ms": std})
    try:
        status, result = replace_style_operations(current_org_id(), style_id, ops)
    except Exception as e:
        return _internal(f"replacing operations of style {style_id}", e)
    if status == "not_found":
        return _err("Style not found", 404)
    if status == "bad_id":
        return _err("An operation id does not belong to this style (or is repeated)", 400)
    return jsonify({"operations": result}), 200


# --- line changeover + station mapping --------------------------------------
def set_line_style_route(line_id: int):
    """POST {"style_id", "started_at"?} - started_at ISO 8601 with a timezone, up to 24 h back."""
    data = request.get_json() or {}
    style_id = _int_id(data.get("style_id"))
    if style_id is None:
        return _err("style_id is required", 400)
    started_at = None
    if data.get("started_at") not in (None, ""):
        try:
            started_at = datetime.fromisoformat(str(data["started_at"]).replace("Z", "+00:00"))
        except ValueError:
            return _err("started_at must be an ISO 8601 time", 400)
        if started_at.tzinfo is None:
            return _err("started_at needs a timezone (e.g. ...Z or +05:30)", 400)
    try:
        status, result = set_line_style(current_org_id(), current_user_id(), line_id,
                                        style_id, started_at)
    except Exception as e:
        return _internal(f"setting the style of line {line_id}", e)
    if status == "not_found":
        return _err("Line not found", 404)
    if status == "bad_style":
        return _err("Style not found or deactivated", 400)
    if status == "bad_time":
        return _err(f"started_at must be within the last {MAX_STYLE_BACKDATE_H} h and not "
                    f"before the current style's start", 400)
    return jsonify(result), 200


def end_line_style_route(line_id: int):
    try:
        status = end_line_style(current_org_id(), line_id)
    except Exception as e:
        return _internal(f"ending the style of line {line_id}", e)
    if status == "not_found":
        return _err("Line not found", 404)
    if status == "no_run":
        return _err("This line has no style running", 409)
    return jsonify({"ok": True}), 200


def set_station_operation_route(line_id: int, station_id: int):
    """PUT {"style_id", "operation_id"} - operation_id null removes the mapping."""
    data = request.get_json() or {}
    style_id = _int_id(data.get("style_id"))
    if style_id is None:
        return _err("style_id is required", 400)
    op_id = None
    if data.get("operation_id") is not None:
        op_id = _int_id(data.get("operation_id"))
        if op_id is None:
            return _err("bad operation_id", 400)
    try:
        status, result = set_station_operation(current_org_id(), line_id, station_id, style_id, op_id)
    except Exception as e:
        return _internal(f"mapping station {station_id} of line {line_id}", e)
    if status == "not_found":
        return _err("Station not found on this line", 404)
    if status == "bad_style":
        return _err("Style not found", 400)
    if status == "bad_operation":
        return _err("Operation not found in this style", 400)
    return jsonify(result), 200
