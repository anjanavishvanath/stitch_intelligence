"""Organization, invitation and team-management handlers.

Platform admin: create / list organizations (each new org gets an invite for its first admin).
Org admin:      invite users, list / revoke invites, list users, change role, deactivate.

Invite tokens are 32 random bytes (urlsafe). The raw token is returned exactly once, in the
response to the create call, for the inviter to copy as a link. Only its SHA-256 is stored.
"""

import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import request, jsonify

from .auth_helpers import current_user_id, current_org_id, hash_token
from .db_helpers import (
    ROLES,
    create_organization, is_valid_timezone, list_organizations,
    get_user_by_email, create_invitation, list_invitations, revoke_invitation,
    list_org_users, update_org_user,
)

INVITE_EXPIRY_HOURS = int(os.getenv("INVITE_EXPIRY_HOURS", 72))
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]


def _issue_invite(org_id: int, email: str, role: str, invited_by: int | None) -> dict:
    raw = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=INVITE_EXPIRY_HOURS)
    inv = create_invitation(org_id, email, role, hash_token(raw), invited_by, expires_at)
    # The frontend turns invite_path into a full link with its own origin.
    inv["token"] = raw
    inv["invite_path"] = f"/accept-invite?token={raw}"
    return inv


def _validate_invitee(email: str, role: str):
    if not EMAIL_RE.match(email):
        return jsonify({"msg": "A valid email is required"}), 400
    if role not in ROLES:
        return jsonify({"msg": f"role must be one of: {', '.join(ROLES)}"}), 400
    if get_user_by_email(email):
        return jsonify({"msg": "A user with this email already exists"}), 409
    return None


# ============================================================
# Platform admin
# ============================================================
def create_org_route():
    """POST /api/admin/orgs {name, timezone, admin_email, slug?} → org + first-admin invite."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    tz = (data.get("timezone") or "Asia/Colombo").strip()
    admin_email = (data.get("admin_email") or "").strip().lower()
    slug = (data.get("slug") or _slugify(name)).strip().lower()

    if not name:
        return jsonify({"msg": "name is required"}), 400
    if not SLUG_RE.match(slug):
        return jsonify({"msg": "slug must be lowercase letters, numbers and dashes"}), 400
    if not is_valid_timezone(tz):
        return jsonify({"msg": f"Unknown timezone: {tz}"}), 400
    err = _validate_invitee(admin_email, "admin")
    if err:
        return err

    org = create_organization(name, slug, tz)
    if org is None:
        return jsonify({"msg": f"An organization with slug '{slug}' already exists"}), 409
    invite = _issue_invite(org["id"], admin_email, "admin", current_user_id())
    return jsonify({"organization": org, "invite": invite}), 201


def list_orgs_route():
    return jsonify({"organizations": list_organizations()}), 200


# ============================================================
# Org admin: invitations
# ============================================================
def create_invite_route():
    """POST /api/org/invites {email, role}"""
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    role = (data.get("role") or "viewer").strip()
    err = _validate_invitee(email, role)
    if err:
        return err
    return jsonify(_issue_invite(current_org_id(), email, role, current_user_id())), 201


def list_invites_route():
    return jsonify({"invites": list_invitations(current_org_id())}), 200


def revoke_invite_route(invite_id: int):
    if not revoke_invitation(current_org_id(), invite_id):
        return jsonify({"msg": "Invite not found or no longer pending"}), 404
    return jsonify({"msg": "revoked"}), 200


# ============================================================
# Org: users
# ============================================================
def list_users_route():
    return jsonify({"users": list_org_users(current_org_id())}), 200


def update_user_route(user_id: int):
    """PATCH /api/org/users/<id> {role?, active?}"""
    data = request.get_json(silent=True) or {}
    role = data.get("role")
    active = data.get("active")
    if role is None and active is None:
        return jsonify({"msg": "Nothing to update"}), 400
    if role is not None and role not in ROLES:
        return jsonify({"msg": f"role must be one of: {', '.join(ROLES)}"}), 400
    if active is not None and not isinstance(active, bool):
        return jsonify({"msg": "active must be true or false"}), 400
    ok, msg = update_org_user(current_org_id(), user_id, role, active)
    if not ok:
        return jsonify({"msg": msg}), 404 if msg == "User not found" else 409
    return jsonify({"users": list_org_users(current_org_id())}), 200
