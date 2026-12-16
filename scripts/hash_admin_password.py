#!/usr/bin/env python3
"""Make the hash for one admin account, for ADMIN_ACCOUNTS on Render.

    python3 scripts/hash_admin_password.py irving

Asks for the password twice at a hidden prompt and prints one line,
"name": "hash", ready to go inside ADMIN_ACCOUNTS:

    {"irving": "pbkdf2_sha256$...", "dwight": "pbkdf2_sha256$...", "tools": "pbkdf2_sha256$..."}

The password is never printed, never written to a file and never taken from
the command line, where shell history would keep it.  The hash cannot be
turned back into the password, but treat it as private all the same.
"""
import getpass
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "api"))
from admin_accounts import NAME_RE, hash_password  # noqa: E402

MIN_LENGTH = 12


def main() -> int:
    if len(sys.argv) != 2 or not NAME_RE.match(sys.argv[1].strip().lower()):
        print("Usage: hash_admin_password.py NAME   (2-32 lowercase letters, digits, - or _)", file=sys.stderr)
        return 2
    name = sys.argv[1].strip().lower()
    if name == "shared":
        print("'shared' is reserved for the old shared login.", file=sys.stderr)
        return 2
    first = getpass.getpass(f"Password for {name}: ")
    if len(first) < MIN_LENGTH:
        print(f"Use at least {MIN_LENGTH} characters.", file=sys.stderr)
        return 1
    if getpass.getpass("Again: ") != first:
        print("The two entries differ. Nothing printed.", file=sys.stderr)
        return 1
    print(f"{json.dumps(name)}: {json.dumps(hash_password(first))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
