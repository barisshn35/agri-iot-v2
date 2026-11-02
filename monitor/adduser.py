#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.auth import MIN_PASSWORD_LEN, USERNAME_PATTERN, hash_password
from app.db import Database


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage monitor users")
    parser.add_argument("username", nargs="?")
    parser.add_argument("--delete", action="store_true", help="delete the user")
    parser.add_argument("--list", action="store_true", help="list users")
    args = parser.parse_args(argv)

    db = Database(Path(os.environ.get("DB_PATH", "data/monitor.db")))
    if args.list:
        for name in db.list_users():
            print(name)
        return 0
    if not args.username:
        parser.error("username is required")
    if not re.match(USERNAME_PATTERN, args.username):
        print("Username: 2-32 chars, letters/digits/._- (must start with a letter or digit).", file=sys.stderr)
        return 2
    if args.delete:
        ok = db.delete_user(args.username)
        print("deleted" if ok else "no such user")
        return 0 if ok else 1

    password = getpass.getpass("Password / Şifre: ")
    if len(password) < MIN_PASSWORD_LEN:
        print(f"Password must be at least {MIN_PASSWORD_LEN} characters / "
              f"Şifre en az {MIN_PASSWORD_LEN} karakter olmalı.", file=sys.stderr)
        return 2
    if getpass.getpass("Repeat / Tekrar: ") != password:
        print("Passwords do not match / Şifreler eşleşmiyor.", file=sys.stderr)
        return 2
    created = db.set_user(args.username, hash_password(password))
    print(("created " if created else "password changed for ") + args.username)
    return 0


if __name__ == "__main__":
    sys.exit(main())
