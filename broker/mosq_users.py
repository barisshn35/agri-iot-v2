#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import os
import re
import secrets
import sys
from pathlib import Path

ITERATIONS = 101
SALT_LEN = 12
MIN_PASSWORD = 12
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
EDGE_USER_RE = re.compile(r"^edge[0-9]+$")
BASE = Path(__file__).resolve().parent
TIERS = ("fog", "cloud", "hub")
MONITOR_LISTENER_USERS = {"hub": "monitor"}


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = secrets.token_bytes(SALT_LEN) if salt is None else salt
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations, 64)
    return f"$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(encoded: str, password: str) -> bool:
    parts = encoded.split("$")
    if len(parts) != 5 or parts[1] != "7":
        return False
    iterations, salt, digest = int(parts[2]), base64.b64decode(parts[3]), base64.b64decode(parts[4])
    calculated = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations, len(digest))
    return hmac.compare_digest(calculated, digest)


def roles_dir(tier: str) -> Path:
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier!r}, expected one of {', '.join(TIERS)}")
    return BASE / "roles" / tier


def available_roles(tier: str) -> list[str]:
    return sorted(path.stem for path in roles_dir(tier).glob("*.acl"))


def role_lines(tier: str, role: str, user: str) -> list[str]:
    path = roles_dir(tier) / f"{role}.acl"
    if not path.is_file():
        raise ValueError(f"unknown role {role!r} for tier {tier}, have: {', '.join(available_roles(tier))}")
    lines = (raw.strip() for raw in path.read_text(encoding="utf-8").splitlines())
    return [line.replace("@USER@", user) for line in lines if line]


def build_acl(tier: str, users: dict[str, str]) -> str:
    lines: list[str] = []
    for user in sorted(users):
        lines += [f"user {user}", *role_lines(tier, users[user], user), ""]
    return "\n".join(lines)


def check_user(tier: str, user: str, role: str) -> None:
    if not USER_RE.match(user):
        raise ValueError(f"invalid user name {user!r}: letters, digits, '_', '.', '-', at most 64")
    if role == "edge-vm" and not EDGE_USER_RE.match(user):
        raise ValueError(f"role edge-vm needs the EDGE_ID as user name, got {user!r}")
    if MONITOR_LISTENER_USERS.get(tier) == user and role != "monitor":
        raise ValueError(f"user {user!r} on {tier} belongs to the monitor listener and must have role monitor")
    role_lines(tier, role, user)


def read_pairs(path: Path, separator: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                key, _, value = line.partition(separator)
                pairs[key.strip()] = value.strip()
    return pairs


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.chmod(temporary, 0o640)
    os.replace(temporary, path)


def secrets_dir(tier: str, override: str | None = None) -> Path:
    return Path(override) if override else BASE / tier / "secrets"


def read_passwd(directory: Path) -> dict[str, str]:
    return {**read_pairs(directory / "passwd", ":"), **read_pairs(directory / "passwd-monitor", ":")}


def passwd_text(passwd: dict[str, str]) -> str:
    return "".join(f"{user}:{value}\n" for user, value in sorted(passwd.items()))


def write_all(tier: str, directory: Path, passwd: dict[str, str], users: dict[str, str]) -> None:
    listener_user = MONITOR_LISTENER_USERS.get(tier)
    write_private(directory / "passwd", passwd_text({user: value for user, value in passwd.items() if user != listener_user}))
    write_private(directory / "users.roles", "".join(f"{user} {role}\n" for user, role in sorted(users.items())))
    write_private(directory / "acl", build_acl(tier, {user: role for user, role in users.items() if user != listener_user}))
    if listener_user:
        write_private(directory / "passwd-monitor", passwd_text({user: value for user, value in passwd.items() if user == listener_user}))
        write_private(directory / "acl-monitor", build_acl(tier, {user: role for user, role in users.items() if user == listener_user}))


def add_user(tier: str, user: str, role: str, password: str, directory: Path) -> None:
    check_user(tier, user, role)
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password too short, at least {MIN_PASSWORD} characters")
    passwd = read_passwd(directory)
    users = read_pairs(directory / "users.roles", " ")
    passwd[user] = hash_password(password)
    users[user] = role
    write_all(tier, directory, passwd, users)


def remove_user(tier: str, user: str, directory: Path) -> bool:
    passwd = read_passwd(directory)
    users = read_pairs(directory / "users.roles", " ")
    found = passwd.pop(user, None) is not None
    found = users.pop(user, None) is not None or found
    write_all(tier, directory, passwd, users)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mosquitto users for one broker tier")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="password is read from stdin, one line")
    add.add_argument("--tier", required=True, choices=TIERS)
    add.add_argument("--user", required=True)
    add.add_argument("--role", required=True)
    add.add_argument("--secrets-dir")
    check = commands.add_parser("check")
    check.add_argument("--tier", required=True, choices=TIERS)
    check.add_argument("--user", required=True)
    check.add_argument("--role", required=True)
    remove = commands.add_parser("remove")
    remove.add_argument("--tier", required=True, choices=TIERS)
    remove.add_argument("--user", required=True)
    remove.add_argument("--secrets-dir")
    roles = commands.add_parser("roles")
    roles.add_argument("--tier", required=True, choices=TIERS)
    args = parser.parse_args(argv)
    try:
        if args.command == "add":
            directory = secrets_dir(args.tier, args.secrets_dir)
            add_user(args.tier, args.user, args.role, sys.stdin.readline().rstrip("\r\n"), directory)
            print(f"{args.user} ({args.role}) -> {directory}")
        elif args.command == "check":
            check_user(args.tier, args.user, args.role)
            print(f"{args.user} ({args.role}) on {args.tier}: valid")
        elif args.command == "remove":
            if not remove_user(args.tier, args.user, secrets_dir(args.tier, args.secrets_dir)):
                print(f"{args.user}: not found", file=sys.stderr)
                return 1
        else:
            print("\n".join(available_roles(args.tier)))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
