import os
from dotenv import load_dotenv
from flask import Flask
from flask_cors import CORS
from flask_jwt_extended import JWTManager, jwt_required

from utilities.auth_helpers import (
    login, refresh, logout, invite_preview, accept_invite,
    org_required, platform_admin_required,
)
from utilities.org_helpers import (
    create_org_route, list_orgs_route,
    create_invite_route, list_invites_route, revoke_invite_route,
    list_users_route, update_user_route,
)
from utilities.device_helpers import (
    provision_device, activate_device, get_user_devices, get_device_pieces, get_summary,
    get_hourly_throughput,
    list_machines, create_machine_route, get_machine_route, update_machine_route,
    delete_machine_route, pair_device_route, unpair_device_route,
    list_lines, create_line_route, get_line_route, update_line_route,
    delete_line_route, add_station_route, remove_station_route, move_station_route,
)
from utilities.style_helpers import (
    list_styles_route, get_style_route, create_style_route, update_style_route,
    replace_operations_route, set_line_style_route, end_line_style_route,
    set_station_operation_route,
)
from utilities.operator_helpers import (
    list_operators_route, create_operator_route, get_operator_route,
    update_operator_route, unknown_badges_route, operator_sessions_route,
)

load_dotenv()

app = Flask(__name__)
app.config["JWT_SECRET_KEY"] = os.getenv("JWT_SECRET_KEY")
app.config["JWT_ALGORITHM"] = "HS256"
jwt = JWTManager(app)
_allowed_origins = [o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", "*").split(",") if o.strip()]
CORS(app, resources={r"/api/*": {"origins": _allowed_origins}}, supports_credentials=False)

# Role policy (org members):
#   viewer     - read everything in their org
#   supervisor - viewer + create/edit machines, lines, stations, pairing, operators
#   admin      - supervisor + device provisioning + team (invites, users)
ANY_ROLE = None
EDITORS = ("admin", "supervisor")
ADMINS = ("admin",)


# --- AUTH ---------------------------------------------------------------
# There is no signup: accounts are created only by accepting an invite.
@app.route('/api/auth/login', methods=['POST'])
def login_route():
    return login()

@app.route('/api/auth/refresh', methods=['POST'])
@jwt_required(refresh=True)
def refresh_route():
    return refresh()

@app.route('/api/auth/logout', methods=['POST'])
@jwt_required(refresh=True)
def logout_route():
    return logout()

@app.route('/api/auth/invite', methods=['GET'])
def invite_preview_route():
    return invite_preview()

@app.route('/api/auth/accept-invite', methods=['POST'])
def accept_invite_route():
    return accept_invite()


# --- PLATFORM ADMIN -----------------------------------------------------
@app.route('/api/admin/orgs', methods=['GET'])
@platform_admin_required
def admin_list_orgs():
    return list_orgs_route()

@app.route('/api/admin/orgs', methods=['POST'])
@platform_admin_required
def admin_create_org():
    return create_org_route()


# --- ORG TEAM -----------------------------------------------------------
@app.route('/api/org/invites', methods=['GET'])
@org_required(ADMINS)
def org_list_invites():
    return list_invites_route()

@app.route('/api/org/invites', methods=['POST'])
@org_required(ADMINS)
def org_create_invite():
    return create_invite_route()

@app.route('/api/org/invites/<int:invite_id>', methods=['DELETE'])
@org_required(ADMINS)
def org_revoke_invite(invite_id):
    return revoke_invite_route(invite_id)

@app.route('/api/org/users', methods=['GET'])
@org_required(ADMINS)
def org_list_users():
    return list_users_route()

@app.route('/api/org/users/<int:user_id>', methods=['PATCH'])
@org_required(ADMINS)
def org_update_user(user_id):
    return update_user_route(user_id)


# --- DEVICES ------------------------------------------------------------
@app.route('/api/devices/provision', methods=['POST'])
@org_required(ADMINS)
def provision_device_route():
    return provision_device()

# Called by the ESP32 itself; authenticated by the single-use SLPT, not a JWT.
@app.route('/api/devices/activate', methods=["POST"])
def activate_device_route():
    return activate_device()

@app.route('/api/devices/by_user', methods=['GET'])
@org_required(ANY_ROLE)
def get_user_devices_route():
    return get_user_devices()

@app.route('/api/devices/<int:device_id>/pieces', methods=['GET'])
@org_required(ANY_ROLE)
def get_device_pieces_route(device_id):
    return get_device_pieces(device_id)

@app.route('/api/summary', methods=['GET'])
@org_required(ANY_ROLE)
def get_summary_route():
    return get_summary()

@app.route('/api/summary/hourly', methods=['GET'])
@org_required(ANY_ROLE)
def get_hourly_route():
    return get_hourly_throughput()


# --- MACHINES -----------------------------------------------------------
@app.route('/api/machines', methods=['GET'])
@org_required(ANY_ROLE)
def list_machines_route():
    return list_machines()

@app.route('/api/machines', methods=['POST'])
@org_required(EDITORS)
def create_machine_route_endpoint():
    return create_machine_route()

@app.route('/api/machines/<int:machine_id>', methods=['GET'])
@org_required(ANY_ROLE)
def get_machine_route_endpoint(machine_id):
    return get_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>', methods=['PATCH'])
@org_required(EDITORS)
def update_machine_route_endpoint(machine_id):
    return update_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>', methods=['DELETE'])
@org_required(EDITORS)
def delete_machine_route_endpoint(machine_id):
    return delete_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>/pair', methods=['POST'])
@org_required(EDITORS)
def pair_device_route_endpoint(machine_id):
    return pair_device_route(machine_id)

@app.route('/api/machines/<int:machine_id>/unpair', methods=['POST'])
@org_required(EDITORS)
def unpair_device_route_endpoint(machine_id):
    return unpair_device_route(machine_id)


# --- LINES --------------------------------------------------------------
@app.route('/api/lines', methods=['GET'])
@org_required(ANY_ROLE)
def list_lines_route():
    return list_lines()

@app.route('/api/lines', methods=['POST'])
@org_required(EDITORS)
def create_line_route_endpoint():
    return create_line_route()

@app.route('/api/lines/<int:line_id>', methods=['GET'])
@org_required(ANY_ROLE)
def get_line_route_endpoint(line_id):
    return get_line_route(line_id)

@app.route('/api/lines/<int:line_id>', methods=['PATCH'])
@org_required(EDITORS)
def update_line_route_endpoint(line_id):
    return update_line_route(line_id)

@app.route('/api/lines/<int:line_id>', methods=['DELETE'])
@org_required(EDITORS)
def delete_line_route_endpoint(line_id):
    return delete_line_route(line_id)

@app.route('/api/lines/<int:line_id>/stations', methods=['POST'])
@org_required(EDITORS)
def add_station_route_endpoint(line_id):
    return add_station_route(line_id)

@app.route('/api/lines/<int:line_id>/stations/<int:station_id>', methods=['DELETE'])
@org_required(EDITORS)
def remove_station_route_endpoint(line_id, station_id):
    return remove_station_route(line_id, station_id)

@app.route('/api/lines/<int:line_id>/stations/<int:station_id>/reorder', methods=['PATCH'])
@org_required(EDITORS)
def move_station_route_endpoint(line_id, station_id):
    return move_station_route(line_id, station_id)



# --- OPERATORS (Phase 3.4) -------------------------------------------------
# No DELETE: operators are deactivated (PATCH active=false) so past pieces keep them.
@app.route('/api/operators', methods=['GET'])
@org_required(ANY_ROLE)
def list_operators_endpoint():
    return list_operators_route()

@app.route('/api/operators', methods=['POST'])
@org_required(EDITORS)
def create_operator_endpoint():
    return create_operator_route()

# Registered before /<int:operator_id>; the int converter keeps the two apart anyway.
@app.route('/api/operators/unknown-badges', methods=['GET'])
@org_required(EDITORS)
def unknown_badges_endpoint():
    return unknown_badges_route()

@app.route('/api/operators/<int:operator_id>', methods=['GET'])
@org_required(ANY_ROLE)
def get_operator_endpoint(operator_id):
    return get_operator_route(operator_id)

@app.route('/api/operators/<int:operator_id>', methods=['PATCH'])
@org_required(EDITORS)
def update_operator_endpoint(operator_id):
    return update_operator_route(operator_id)

# Phase 4.0: login/logout history (?days=7, max 30).
@app.route('/api/operators/<int:operator_id>/sessions', methods=['GET'])
@org_required(ANY_ROLE)
def operator_sessions_endpoint(operator_id):
    return operator_sessions_route(operator_id)

# --- STANDARD TIMES (Phase 4.1) --------------------------------------------
# Styles are deactivated (PATCH active=false), never deleted, so past pieces keep them.
@app.route('/api/styles', methods=['GET'])
@org_required(ANY_ROLE)
def list_styles_endpoint():
    return list_styles_route()

@app.route('/api/styles', methods=['POST'])
@org_required(EDITORS)
def create_style_endpoint():
    return create_style_route()

@app.route('/api/styles/<int:style_id>', methods=['GET'])
@org_required(ANY_ROLE)
def get_style_endpoint(style_id):
    return get_style_route(style_id)

@app.route('/api/styles/<int:style_id>', methods=['PATCH'])
@org_required(EDITORS)
def update_style_endpoint(style_id):
    return update_style_route(style_id)

@app.route('/api/styles/<int:style_id>/operations', methods=['PUT'])
@org_required(EDITORS)
def replace_operations_endpoint(style_id):
    return replace_operations_route(style_id)

@app.route('/api/lines/<int:line_id>/style', methods=['POST'])
@org_required(EDITORS)
def set_line_style_endpoint(line_id):
    return set_line_style_route(line_id)

@app.route('/api/lines/<int:line_id>/style', methods=['DELETE'])
@org_required(EDITORS)
def end_line_style_endpoint(line_id):
    return end_line_style_route(line_id)

@app.route('/api/lines/<int:line_id>/stations/<int:station_id>/operation', methods=['PUT'])
@org_required(EDITORS)
def set_station_operation_endpoint(line_id, station_id):
    return set_station_operation_route(line_id, station_id)

if __name__ == '__main__':
    app.run(host="0.0.0.0", port=5000)
