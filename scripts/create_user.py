"""Create or update a DataPilot user (password is asked for, never typed on the command line).

Run:  uv run python scripts/create_user.py bibhas --name "Bibhas Deb" --role approver
      uv run python scripts/create_user.py analyst --name "Data Analyst" --role viewer
"""
import argparse
import getpass

from datapilot.api.auth import ROLES, UserStore


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("username")
    parser.add_argument("--name", help="display name (default: username)")
    parser.add_argument("--role", choices=ROLES, default="viewer")
    args = parser.parse_args()

    password = getpass.getpass(f"Password for {args.username}: ")
    if len(password) < 8:
        raise SystemExit("Use at least 8 characters.")
    if password != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    UserStore().upsert(args.username, args.name or args.username, password, args.role)
    print(f"User '{args.username}' saved with role '{args.role}'.")


if __name__ == "__main__":
    main()
