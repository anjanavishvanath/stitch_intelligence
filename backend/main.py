import os
from dotenv import load_dotenv
from flask import Flask
from flask_cors import CORS
from flask_jwt_extended import JWTManager, jwt_required
from utilities.auth_helpers import signup, login, refresh, logout
from utilities.device_helpers import (
    provision_device, activate_device, get_user_devices, get_device_pieces, get_summary,
    get_hourly_throughput,
    list_machines, create_machine_route, get_machine_route, update_machine_route,
    delete_machine_route, pair_device_route, unpair_device_route,
    list_lines, create_line_route, get_line_route, update_line_route,
    delete_line_route, add_station_route, remove_station_route, move_station_route,
)

load_dotenv()

app = Flask(__name__)
app.config["JWT_SECRET_KEY"] = os.getenv("JWT_SECRET_KEY")
app.config["JWT_ALGORITHM"] = "HS256"
jwt = JWTManager(app)
_allowed_origins = [o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", "*").split(",") if o.strip()]
CORS(app, resources={r"/api/*": {"origins": _allowed_origins}}, supports_credentials=False)

# --- AUTHENTICATION ROUTE ---
@app.route('/api/auth/signup', methods=['POST'])
def signup_route():
    return signup()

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

# --- DEVICE PROVISIONING ROUTES ---
@app.route('/api/devices/provision', methods=['POST'])
@jwt_required()
def provision_device_route():
    return provision_device()

@app.route('/api/devices/activate', methods=["POST"])
def activate_device_route():
    return activate_device()

@app.route('/api/devices/by_user', methods=['GET'])
@jwt_required()
def get_user_devices_route():
    return get_user_devices()

@app.route('/api/devices/<int:device_id>/pieces', methods=['GET'])
@jwt_required()
def get_device_pieces_route(device_id):
    return get_device_pieces(device_id)

@app.route('/api/summary', methods=['GET'])
@jwt_required()
def get_summary_route():
    return get_summary()

@app.route('/api/summary/hourly', methods=['GET'])
@jwt_required()
def get_hourly_route():
    return get_hourly_throughput()

# --- MACHINE ROUTES ---
@app.route('/api/machines', methods=['GET'])
@jwt_required()
def list_machines_route():
    return list_machines()

@app.route('/api/machines', methods=['POST'])
@jwt_required()
def create_machine_route_endpoint():
    return create_machine_route()

@app.route('/api/machines/<int:machine_id>', methods=['GET'])
@jwt_required()
def get_machine_route_endpoint(machine_id):
    return get_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>', methods=['PATCH'])
@jwt_required()
def update_machine_route_endpoint(machine_id):
    return update_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>', methods=['DELETE'])
@jwt_required()
def delete_machine_route_endpoint(machine_id):
    return delete_machine_route(machine_id)

@app.route('/api/machines/<int:machine_id>/pair', methods=['POST'])
@jwt_required()
def pair_device_route_endpoint(machine_id):
    return pair_device_route(machine_id)

@app.route('/api/machines/<int:machine_id>/unpair', methods=['POST'])
@jwt_required()
def unpair_device_route_endpoint(machine_id):
    return unpair_device_route(machine_id)

# --- LINE ROUTES ---
@app.route('/api/lines', methods=['GET'])
@jwt_required()
def list_lines_route():
    return list_lines()

@app.route('/api/lines', methods=['POST'])
@jwt_required()
def create_line_route_endpoint():
    return create_line_route()

@app.route('/api/lines/<int:line_id>', methods=['GET'])
@jwt_required()
def get_line_route_endpoint(line_id):
    return get_line_route(line_id)

@app.route('/api/lines/<int:line_id>', methods=['PATCH'])
@jwt_required()
def update_line_route_endpoint(line_id):
    return update_line_route(line_id)

@app.route('/api/lines/<int:line_id>', methods=['DELETE'])
@jwt_required()
def delete_line_route_endpoint(line_id):
    return delete_line_route(line_id)

@app.route('/api/lines/<int:line_id>/stations', methods=['POST'])
@jwt_required()
def add_station_route_endpoint(line_id):
    return add_station_route(line_id)

@app.route('/api/lines/<int:line_id>/stations/<int:station_id>', methods=['DELETE'])
@jwt_required()
def remove_station_route_endpoint(line_id, station_id):
    return remove_station_route(line_id, station_id)

@app.route('/api/lines/<int:line_id>/stations/<int:station_id>/reorder', methods=['PATCH'])
@jwt_required()
def move_station_route_endpoint(line_id, station_id):
    return move_station_route(line_id, station_id)

if __name__ == '__main__':
    app.run(host="0.0.0.0", port=5000)


