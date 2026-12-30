"""Single-admin status page auth: scrypt password hash, signed session cookie, CSRF, rate limiting.

Deliberately dependency-free (stdlib only). The Meta webhook routes are NOT covered by this module:
they are protected by the X-Hub-Signature-256 check instead.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from urllib.parse import parse_qs

SESSION_COOKIE = "ig_admin_session"
LOGIN_CSRF_COOKIE = "ig_login_csrf"
SESSION_TTL_SECONDS = 8 * 3600
# The reverse proxy (Caddy, in the same docker network) sets X-Forwarded-For to the real client IP.
# That header is only believed when the direct TCP peer is a trusted proxy; otherwise any client could
# forge it to dodge the rate limiter. Override with TRUSTED_PROXY_CIDRS (comma separated).
DEFAULT_TRUSTED_PROXY_CIDRS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


def _trusted_networks() -> list:
    raw = os.getenv("TRUSTED_PROXY_CIDRS")
    raw = DEFAULT_TRUSTED_PROXY_CIDRS if raw is None else raw
    nets = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            try:
                nets.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                continue
    return nets


def client_ip(peer: str | None, forwarded_for: str | None) -> str:
    """Real client IP for rate limiting. Uses X-Forwarded-For only if the direct peer is a trusted proxy."""
    peer = (peer or "").strip() or "unknown"
    if not forwarded_for:
        return peer
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not any(peer_ip in net for net in _trusted_networks()):
        return peer
    # Rightmost entry is the one appended by our own proxy; anything left of it is client-supplied.
    candidate = forwarded_for.split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32,
                        maxmem=64 * 1024 * 1024)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(hash_b64)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=_unb64(salt_b64), n=int(n), r=int(r), p=int(p),
                            dklen=len(expected), maxmem=64 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


class RateLimiter:
    """In-memory sliding window per key. Good enough for a single-process local status page."""

    def __init__(self, limit: int, window: float = 60.0) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if len(self._hits) > 10_000:  # stop memory growing with every new address
            for old in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window]:
                del self._hits[old]
            if len(self._hits) > 10_000:
                self._hits.clear()
        q = self._hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


@dataclass
class AdminAuth:
    username: str = ""
    password_hash: str = field(default="", repr=False)
    session_secret: str = field(default="", repr=False)
    cookie_secure: bool = False
    login_attempts_per_min: int = 5
    ttl: int = SESSION_TTL_SECONDS

    def __post_init__(self) -> None:
        self.login_limiter = RateLimiter(self.login_attempts_per_min)

    @classmethod
    def from_env(cls) -> "AdminAuth":
        return cls(
            username=os.getenv("ADMIN_USERNAME", "").strip(),
            password_hash=os.getenv("ADMIN_PASSWORD_HASH", "").strip(),
            session_secret=os.getenv("SESSION_SECRET", "").strip(),
            cookie_secure=os.getenv("SESSION_COOKIE_SECURE", "").strip() in {"1", "true", "yes"},
        )

    @property
    def configured(self) -> bool:
        return bool(self.username and self.password_hash and len(self.session_secret) >= 32)

    # ---- credentials
    def check_credentials(self, username: str, password: str) -> bool:
        # Always run the hash so timing does not reveal whether the username matched.
        ok_pw = verify_password(password, self.password_hash) if self.password_hash else False
        ok_user = hmac.compare_digest(username.encode(), self.username.encode())
        return ok_pw and ok_user

    # ---- session tokens (stateless, HMAC-signed)
    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self.session_secret.encode(), payload.encode(), hashlib.sha256).digest())

    def new_session(self, now: float | None = None) -> tuple[str, str]:
        """Return (cookie_value, csrf_token)."""
        csrf = secrets.token_urlsafe(24)
        body = _b64(json.dumps({"u": self.username, "exp": int((now or time.time()) + self.ttl), "c": csrf}).encode())
        return f"{body}.{self._sign(body)}", csrf

    def read_session(self, cookie: str | None, now: float | None = None) -> dict | None:
        if not cookie or "." not in cookie or not self.configured:
            return None
        body, sig = cookie.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sign(body)):
            return None
        try:
            data = json.loads(_unb64(body))
        except (ValueError, json.JSONDecodeError):
            return None
        if data.get("exp", 0) < (now or time.time()) or data.get("u") != self.username:
            return None
        return data


def csrf_ok(expected: str | None, supplied: str | None) -> bool:
    return bool(expected) and bool(supplied) and hmac.compare_digest(str(expected), str(supplied))


def parse_form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}


LOGIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Login</title>
<style>body{{font-family:system-ui;max-width:340px;margin:12vh auto;padding:0 1rem}}input,button{{width:100%;
padding:.6rem;margin:.3rem 0;box-sizing:border-box}}.err{{color:#b00020}}</style></head><body>
<h2>Bot status login</h2>{msg}<form method="post" action="/login">
<input type="hidden" name="csrf_token" value="{csrf}">
<input name="username" placeholder="Username" autocomplete="username" required>
<input name="password" type="password" placeholder="Password" autocomplete="current-password" required>
<button type="submit">Sign in</button></form></body></html>"""
