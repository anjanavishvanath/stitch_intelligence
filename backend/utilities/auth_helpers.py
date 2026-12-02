"""Authentication, tokens and the org/role guards used by every route.

Tenancy model:
- A platform admin (users.is_platform_admin) creates organizations. They belong to no org.
- Everyone else belongs to exactly one org with role admin | supervisor | viewer.
- Users join an org only by accepting an invitation; there is no public signup.

Access tokens carry org_id / role so routes need no extra query. They live 15 minutes.
On /refresh the claims are re-read from the users table, so a role change or deactivation
takes effect within one access-token lifetime.
"""

import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import request, jsonify
from flask_jwt_extended import (
    create_access_token, create_refresh_token, decode_token,
    get_jwt_identity, get_jwt, verify_jwt_in_request,
)
from passlib.hash import bcrypt

from .db_helpers import (
    get_user_by_email, get_user_by_id, get_organization,
    insert_refresh_token, is_refresh_token_revoked, revoke_refresh_token,
    get_open_invitation, accept_invitation,
)

JWT_ACCESS_EXPIRES = int(os.getenv("JWT_ACCESS_EXPIRES_SEC", 900))
JWT_REFRESH_EXPIRES = int(os.getenv("JWT_REFRESH_EXPIRES_SEC", 60 * 60 * 24 * 7))

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
MIN_PASSWORD_LEN = 8

# A real bcrypt hash of a random string, used so a login for an unknown email still
# spends the same bcrypt time as a real one (no user-enumeration by timing).
_DUMMY_HASH = bcrypt.hash("stitch-timing-equaliser")


# ============================================================
# Passwords + tokens
# ============================================================
def hash_password(password) -> str:
    """bcrypt-hash a password. Raises ValueError on policy violations."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password is required")
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LEN} characters")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password too long (max 72 bytes)")
    return bcrypt.hash(password)


def verify_password(plaintext, hashed) -> bool:
    return bcrypt.verify(plaintext, hashed)


def hash_token(raw: str) -> str:
    """SHA-256 hex digest of a high-entropy random token (invites). Not for passwords."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _claims_for(user: dict) -> dict:
    org = get_organization(user["org_id"]) if user["org_id"] else None
    return {
        "username": user["username"],
        "email": user["email"],
        "role": user["role"],
        "org_id": user["org_id"],
        "org_name": org["name"] if org else None,
        "is_platform_admin": bool(user["is_platform_admin"]),
    }


def build_tokens(user: dict) -> dict:
    identity = str(user["id"])
    claims = _claims_for(user)
    access = create_access_token(identity=identity, additional_claims=claims,
                                 expires_delta=timedelta(seconds=JWT_ACCESS_EXPIRES))
    # The refresh token carries no authorization claims: /refresh re-reads them from the DB.
    refresh_tok = create_refresh_token(identity=identity,
                                       expires_delta=timedelta(seconds=JWT_REFRESH_EXPIRES))
    decoded = decode_token(refresh_tok)
    return {
        "access": access,
        "refresh": refresh_tok,
        "jti": decoded["jti"],
        "expires_at": datetime.fromtimestamp(decoded["exp"], tz=timezone.utc),
    }


# ============================================================
# Route guards
# ============================================================
def current_user_id() -> int:
    return int(get_jwt_identity())


def current_org_id() -> int:
    return int(get_jwt()["org_id"])


def org_required(roles=None):
    """Require a valid access token for a user inside an org, optionally with one of `roles`.

    Platform admins have no org and are refused here; they use platform_admin_required routes.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            verify_jwt_in_request()
            claims = get_jwt()
            if claims.get("org_id") is None:
                return jsonify({"msg": "This account is not a member of an organization"}), 403
            if roles and claims.get("role") not in roles:
                return jsonify({"msg": "Your role does not allow this action"}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def platform_admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        verify_jwt_in_request()
        if not get_jwt().get("is_platform_admin"):
            return jsonify({"msg": "Platform admin only"}), 403
        return fn(*args, **kwargs)
    return wrapper


# ============================================================
# Handlers
# ============================================================
def login() -> tuple:
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"msg": "Email and password are required"}), 400

    user = get_user_by_email(email)
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return jsonify({"msg": "Invalid email or password"}), 401
    if not verify_password(password, user["password_hash"]):
        return jsonify({"msg": "Invalid email or password"}), 401
    if not user["active"]:
        return jsonify({"msg": "This account has been deactivated"}), 403

    tokens = build_tokens(user)
    try:
        insert_refresh_token(tokens["jti"], user["id"], tokens["expires_at"])
    except Exception as e:  # noqa: BLE001
        print(f"Failed to store refresh token for user {user['id']}: {e}", flush=True)
        return jsonify({"msg": "Login failed"}), 500
    return jsonify({"access": tokens["access"], "refresh": tokens["refresh"]}), 200


def refresh() -> tuple:
    """Issue a new access token. Claims are re-read from the DB, never copied from the old token."""
    jti = get_jwt().get("jti")
    if is_refresh_token_revoked(jti):
        return jsonify({"msg": "Token has been revoked"}), 401
    user = get_user_by_id(current_user_id())
    if user is None or not user["active"]:
        revoke_refresh_token(jti)
        return jsonify({"msg": "Account is no longer active"}), 401
    access = create_access_token(identity=str(user["id"]), additional_claims=_claims_for(user),
                                 expires_delta=timedelta(seconds=JWT_ACCESS_EXPIRES))
    return jsonify({"access": access}), 200


def logout() -> tuple:
    try:
        revoke_refresh_token(get_jwt().get("jti"))
        return jsonify({"msg": "Logged out"}), 200
    except Exception as e:  # noqa: BLE001
        print(f"Failed to revoke refresh token: {e}", flush=True)
        return jsonify({"msg": "Failed to revoke token"}), 500


def invite_preview() -> tuple:
    """GET /api/auth/invite?token=… → which org/email/role this link is for (for the accept page)."""
    raw = (request.args.get("token") or "").strip()
    if not raw:
        return jsonify({"msg": "Missing invite token"}), 400
    inv = get_open_invitation(hash_token(raw))
    if inv is None:
        return jsonify({"msg": "This invite link is invalid, expired or already used"}), 404
    return jsonify(inv), 200


def accept_invite() -> tuple:
    """POST /api/auth/accept-invite {token, email, username, password} → creates the account."""
    data = request.get_json(silent=True) or {}
    raw = (data.get("token") or "").strip()
    email = (data.get("email") or "").strip().lower()
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    if not raw or not email:
        return jsonify({"msg": "Invite token and email are required"}), 400
    if not USERNAME_RE.match(username):
        return jsonify({"msg": "Username must be 3-30 characters: letters, numbers, _ . -"}), 400
    try:
        pw_hash = hash_password(password)
    except ValueError as e:
        return jsonify({"msg": str(e)}), 400

    status, _user_id = accept_invitation(hash_token(raw), email, username, pw_hash)
    if status == "email_taken":
        return jsonify({"msg": "An account with this email already exists"}), 409
    if status != "ok":
        # Same message for unknown / expired / used / revoked / wrong email: don't reveal which.
        return jsonify({"msg": "This invite link is invalid, expired, already used, or for a different email"}), 400
    return jsonify({"msg": "Account created. You can now log in."}), 201
