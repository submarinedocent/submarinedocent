"""Named admin accounts with hashed passwords.

Separate logins (Irving, 16 December 2026): one Render variable,
ADMIN_ACCOUNTS, holds a JSON object of account name to password hash, e.g.

    {"irving": "pbkdf2_sha256$600000$<salt>$<hash>", "dwight": "...", "tools": "..."}

A password is never stored in plain text.  scripts/hash_admin_password.py
turns a password typed at a hidden prompt into a hash and prints only the
hash.  The hash is PBKDF2-SHA256 from the standard library, so there is no new
dependency to install on Render.

A malformed ADMIN_ACCOUNTS is reported (without its contents) and ignored, so
a paste mistake can never take the site down; the shared ADMIN_USERNAME and
ADMIN_PASSWORD pair, while it is still set, keeps working either way.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
from typing import Dict, List, Optional, Tuple

SCHEME = "pbkdf2_sha256"
ITERATIONS = 600_000          # OWASP's 2023 figure for PBKDF2-SHA256
MIN_ITERATIONS = 100_000
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str, iterations: int = ITERATIONS, salt: Optional[bytes] = None) -> str:
    if not password:
        raise ValueError("empty password")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{SCHEME}${iterations}${_b64(salt)}${_b64(digest)}"


def _parse_hash(stored: str) -> Optional[Tuple[int, bytes, bytes]]:
    try:
        scheme, iterations, salt, digest = stored.split("$")
        n = int(iterations)
        if scheme != SCHEME or n < MIN_ITERATIONS:
            return None
        return n, base64.b64decode(salt, validate=True), base64.b64decode(digest, validate=True)
    except Exception:
        return None


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse_hash(stored)
    if parsed is None:
        return False
    n, salt, digest = parsed
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, n), digest)


def parse_accounts(raw: str) -> Tuple[Dict[str, str], List[str]]:
    """Accounts from the ADMIN_ACCOUNTS text, and warnings that never quote it."""
    raw = (raw or "").strip()
    if not raw:
        return {}, []
    try:
        data = json.loads(raw)
    except ValueError:
        return {}, ["ADMIN_ACCOUNTS is not valid JSON; no named accounts are active"]
    if not isinstance(data, dict):
        return {}, ["ADMIN_ACCOUNTS must be a JSON object of name to hash; no named accounts are active"]
    accounts: Dict[str, str] = {}
    warnings: List[str] = []
    for name, stored in data.items():
        key = str(name).strip().lower()
        if not NAME_RE.match(key):
            warnings.append(f"ADMIN_ACCOUNTS: skipped an account whose name is not 2-32 lowercase letters, digits, - or _")
        elif not isinstance(stored, str) or _parse_hash(stored) is None:
            warnings.append(f"ADMIN_ACCOUNTS: skipped {key!r}: its value is not a {SCHEME} hash "
                            f"from scripts/hash_admin_password.py")
        else:
            accounts[key] = stored
    return accounts, warnings


class AccountChecker:
    """Checks a name and password against the accounts.

    A browser sends the login with every request, and one PBKDF2 check takes a
    noticeable fraction of a second, so a login that has passed once is
    remembered in memory, keyed by an HMAC under a key made fresh at startup.
    Nothing reversible is kept and nothing is written to disk."""

    _CACHE_MAX = 256

    def __init__(self, accounts: Dict[str, str]):
        self.accounts = dict(accounts)
        self._key = secrets.token_bytes(32)
        self._ok: Dict[bytes, str] = {}
        self._lock = threading.Lock()
        self._dummy: Optional[str] = None

    def check(self, username: str, password: str) -> Optional[str]:
        name = (username or "").strip().lower()
        if not name or not password or not self.accounts:
            return None
        tag = hmac.new(self._key, f"{name}\0{password}".encode("utf-8"), hashlib.sha256).digest()
        with self._lock:
            hit = self._ok.get(tag)
        if hit:
            return hit
        stored = self.accounts.get(name)
        if stored is None:
            # Spend the same time on an unknown name, so timing does not say
            # which names exist.
            if self._dummy is None:
                self._dummy = hash_password(secrets.token_urlsafe(16))
            verify_password(password, self._dummy)
            return None
        if not verify_password(password, stored):
            return None
        with self._lock:
            if len(self._ok) >= self._CACHE_MAX:
                self._ok.clear()
            self._ok[tag] = name
        return name
