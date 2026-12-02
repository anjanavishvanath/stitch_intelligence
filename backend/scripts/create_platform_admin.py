"""Create the platform-admin account (run once per environment).

Platform admins create organizations and belong to none. There is deliberately no HTTP
route for this: the only way to get one is shell access to the backend with DATABASE_URL.

Usage (from backend/):
    python scripts/create_platform_admin.py --email you@example.com --username anjana
On Fly:
    fly ssh console -a stitch-backend -C "python scripts/create_platform_admin.py --email ... --username ..."

The password is prompted for (not echoed, not in shell history). Set PLATFORM_ADMIN_PASSWORD
instead for non-interactive use.
"""

import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from utilities.auth_helpers import hash_password, USERNAME_RE  # noqa: E402
from utilities.db_helpers import get_user_by_email, insert_platform_admin  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--email", required=True)
    p.add_argument("--username", required=True)
    args = p.parse_args()

    email = args.email.strip().lower()
    if not USERNAME_RE.match(args.username):
        print("Username must be 3-30 characters: letters, numbers, _ . -")
        return 1
    if get_user_by_email(email):
        print(f"A user with email {email} already exists.")
        return 1

    password = os.getenv("PLATFORM_ADMIN_PASSWORD")
    if not password:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat password: "):
            print("Passwords do not match.")
            return 1
    try:
        pw_hash = hash_password(password)
    except ValueError as e:
        print(e)
        return 1

    user_id = insert_platform_admin(args.username, email, pw_hash)
    print(f"Platform admin created (user id {user_id}). Log in at the dashboard and open Organizations.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
