"""Tests never touch the network or your real data: Meta is faked and the database is temporary."""

import hashlib
import hmac
import json
import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.bot import Bot, Comment  # noqa: E402
from app.client import InstagramClient  # noqa: E402
from app.config import Campaign, Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.mailer import Mailer  # noqa: E402

SECRET, VERIFY, TOKEN, ACCOUNT = "app-secret", "verify-token", "EAAtesttoken0000000000000000", "1000"


@pytest.fixture(autouse=True)
def isolation(monkeypatch, tmp_path):
    """No real network, and nothing read from the .env of whoever runs the tests."""
    real_connect = socket.socket.connect

    def guarded(self, address, *a, **k):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError(f"Real network access blocked in tests: {host}")
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    for name in list(os.environ):
        if name.startswith(("IG_", "SMTP_", "EMAIL_", "ADMIN_", "DAILY_")) or name in (
                "WEBHOOK_VERIFY_TOKEN", "SESSION_SECRET", "DATA_DIR", "LOG_DIR", "CAMPAIGNS_FILE"):
            monkeypatch.delenv(name)


class FakeMeta:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []  # (path, body) of every send
        self.requests: list[httpx.Request] = []
        self.follows = True
        self.errors: list[tuple[int, dict]] = []  # queued error answers for sends
        self.comments: dict[str, list] = {}
        self.conversations: list = []
        self.messages: dict[str, list] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.split("/", 2)[2]
        if request.method == "POST":
            if self.errors:
                status, error = self.errors.pop(0)
                return httpx.Response(status, json={"error": error})
            if path.endswith("/subscribed_apps"):
                return httpx.Response(200, json={"success": True})
            body = json.loads(request.content)
            self.sent.append((path, body))
            recipient = body.get("recipient", {})
            return httpx.Response(200, json={"recipient_id": "u" + recipient["comment_id"][1:]}
                                  if "comment_id" in recipient else {"id": "1"})
        if path == "me":
            return httpx.Response(400, json={"error": {"message": "nonexisting field"}})
        if path == "me/accounts":
            return httpx.Response(200, json={"data": [{"id": "p1", "name": "My Page", "access_token": "page-token",
                                                       "instagram_business_account": {"id": ACCOUNT,
                                                                                      "username": "me"}}]})
        if path.endswith("/media"):
            return httpx.Response(200, json={"data": [{"id": m} for m in self.comments]})
        if path.endswith("/comments"):
            return httpx.Response(200, json={"data": self.comments[path.split("/")[0]]})
        if path.endswith("/conversations"):
            return httpx.Response(200, json={"data": self.conversations})
        if path.endswith("/messages"):
            return httpx.Response(200, json={"data": self.messages[path.split("/")[0]]})
        return httpx.Response(200, json={"username": "someone", "is_user_follow_business": self.follows})

    def texts(self) -> list[str]:
        return [b.get("message")["text"] if isinstance(b.get("message"), dict) else b["message"]
                for _path, b in self.sent]


class Rig:
    def __init__(self, tmp_path, meta=None, mail=None, **settings):
        values = dict(
            ig_app_id="1", ig_app_secret=SECRET, ig_access_token=TOKEN, ig_user_id=ACCOUNT,
            webhook_verify_token=VERIFY, min_delay_seconds=0, max_delay_seconds=0, daily_send_cap=1000,
            data_dir=tmp_path / "data", log_dir=tmp_path / "logs",
            campaigns=[Campaign(id="guide", keywords=["guide"], link="https://example.com/g",
                                public_replies=["Check your DMs"])])
        values.update(settings)
        self.settings = Settings(**values)
        self.meta = meta or FakeMeta()
        self.mail: list[tuple[str, str, str]] = [] if mail is None else mail
        self.db = Database(self.settings.data_dir / "bot.db")
        self.client = InstagramClient(self.settings, self.db, http=httpx.Client(
            transport=httpx.MockTransport(self.meta)), sleep=lambda _s: None)
        self.bot = Bot(self.settings, self.db, self.client, Mailer(
            self.settings, self.db, lambda _s, to, subject, body: self.mail.append((to, subject, body)) or True))

    def comment(self, number="1", text="guide please", **extra) -> str:
        return self.bot.handle_comment(Comment(
            id="c" + number, text=text, media_id="m1", user_id="u" + number, username="name" + number,
            created=datetime.now(timezone.utc), **extra))

    def say(self, number="1", text="", payload="") -> str:
        return self.bot.handle_message("u" + number, text, payload)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.fixture
def make_rig(tmp_path):
    return lambda **kwargs: Rig(tmp_path, **kwargs)


def sign(body: bytes, secret: str = SECRET) -> dict:
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
