from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections import deque
from typing import Callable

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 128 * 1024 * 1024
MIN_PASSWORD_LEN = 12
USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,31}$"

COOKIE_NAME = "agri_session"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, *, n: int = SCRYPT_N, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=SCRYPT_R, p=SCRYPT_P,
                        dklen=SCRYPT_DKLEN, maxmem=SCRYPT_MAXMEM)
    return f"scrypt${n}${SCRYPT_R}${SCRYPT_P}${_b64e(salt)}${_b64e(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt, expected = encoded.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"), salt=_b64d(salt), n=int(n), r=int(r), p=int(p),
                            dklen=len(_b64d(expected)), maxmem=SCRYPT_MAXMEM)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, _b64d(expected))


_DUMMY_HASH = hash_password("dummy-password-for-timing", salt=b"\x00" * 16)


def check_credentials(lookup: Callable[[str], str | None], username: str, password: str) -> bool:
    stored = lookup(username) if username else None
    ok = verify_password(password, stored if stored else _DUMMY_HASH)
    return ok and stored is not None


def password_fingerprint(secret: str, pw_hash: str) -> str:
    return hmac.new(secret.encode(), pw_hash.encode(), hashlib.sha256).hexdigest()[:16]


class SessionSigner:
    def __init__(self, secret: str, max_age_s: int):
        self._key = hashlib.sha256(("session:" + secret).encode()).digest()
        self.max_age_s = max_age_s

    def sign(self, username: str, fingerprint: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        payload = _b64e(json.dumps({"u": username, "f": fingerprint, "exp": int(now + self.max_age_s)},
                                   separators=(",", ":")).encode())
        sig = _b64e(hmac.new(self._key, payload.encode(), hashlib.sha256).digest())
        return f"{payload}.{sig}"

    def verify(self, token: str | None, now: float | None = None) -> dict | None:
        if not token or len(token) > 1024 or token.count(".") != 1:
            return None
        payload, sig = token.split(".")
        expected = _b64e(hmac.new(self._key, payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(_b64d(payload))
        except (ValueError, TypeError):
            return None
        now = time.time() if now is None else now
        if not isinstance(data, dict) or not isinstance(data.get("exp"), int) or data["exp"] < now:
            return None
        if not isinstance(data.get("u"), str) or not isinstance(data.get("f"), str):
            return None
        return data


class LoginLimiter:

    def __init__(self, attempts: int, lock_s: int, clock: Callable[[], float] = time.time):
        self.attempts = attempts
        self.lock_s = lock_s
        self.clock = clock
        self._lock = threading.Lock()
        self._fails: dict[str, deque[float]] = {}
        self._locked_until: dict[str, float] = {}

    def retry_after(self, ip: str) -> int:
        with self._lock:
            until = self._locked_until.get(ip)
            now = self.clock()
            if until is None:
                return 0
            if until <= now:
                del self._locked_until[ip]
                return 0
            return int(until - now + 0.999)

    def fail(self, ip: str) -> int:
        with self._lock:
            now = self.clock()
            q = self._fails.setdefault(ip, deque())
            q.append(now)
            while q and q[0] < now - self.lock_s:
                q.popleft()
            if len(q) >= self.attempts:
                self._locked_until[ip] = now + self.lock_s
                q.clear()
                return self.lock_s
            if len(self._fails) > 10_000:
                for key in list(self._fails)[:5_000]:
                    self._fails.pop(key, None)
            return 0

    def success(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)
