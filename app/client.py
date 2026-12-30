"""The only code that talks to Meta (graph.facebook.com, Instagram API with Facebook Login)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from app.config import Settings
from app.db import Database
from app.redact import redact_text

logger = logging.getLogger(__name__)

GRAPH_URL = "https://graph.facebook.com"
# Per-comment states (already replied, or too old). They never count against the account.
PERMANENT_SUBCODES = {2534025, 2534022}


class Blocked(Exception):
    """A safety rule stopped a send."""


class CapReached(Blocked):
    pass


class APIError(Exception):
    def __init__(self, status: int, message: str, code: int | None = None, subcode: int | None = None) -> None:
        super().__init__(f"HTTP {status} code={code} subcode={subcode} {message}")
        self.status, self.code, self.subcode, self.message = status, code, subcode, message

    @property
    def is_restriction(self) -> bool:
        if self.subcode in PERMANENT_SUBCODES:
            return False
        return self.code == 368 or any(w in self.message.lower() for w in ("blocked", "restricted", "limited"))


def quick_replies(buttons: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"content_type": "text", "title": title[:20], "payload": payload} for title, payload in buttons[:13]]


class InstagramClient:
    def __init__(self, settings: Settings, db: Database, *, http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.settings, self.db, self.sleep = settings, db, sleep
        # trust_env=False: no proxy taken from the environment can see this traffic.
        self.http = http or httpx.Client(timeout=20.0, trust_env=False)

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, action: str, *, send: bool = False, params: dict | None = None,
              body: dict | None = None, token: str | None = None) -> dict[str, Any]:
        url = f"{GRAPH_URL}/{self.settings.api_version}/{path}"
        headers = {"Authorization": f"Bearer {token or self.settings.ig_access_token}"}
        try:
            response = self.http.request(method, url, params=params, json=body, headers=headers)
        except httpx.HTTPError as exc:
            self.db.log_call(action, send, None, error=type(exc).__name__)
            raise APIError(0, f"network error: {type(exc).__name__}") from None
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.is_success:
            self.db.log_call(action, send, response.status_code)
            if send:
                self.db.reset_breaker()
            return data
        err = data.get("error") or {}
        error = APIError(response.status_code, redact_text(str(err.get("message") or "error")),
                         err.get("code"), err.get("error_subcode"))
        self.db.log_call(action, send, error.status, error.code, error.subcode, error.message)
        if send and error.is_restriction and self.db.record_restriction():
            logger.warning("Three restriction errors in a row: all sending is paused for 6 hours.")
        raise error

    def _send(self, guard: Callable[[], None], path: str, action: str, body: dict) -> dict[str, Any]:
        """Check the rules, wait for the account's next slot, check again, send."""

        def check() -> None:
            if self.db.paused_until():
                raise Blocked("sending is paused after Meta restriction errors")
            if self.db.sends_today() >= self.settings.daily_send_cap:
                raise CapReached("daily send cap reached")
            guard()

        check()
        delay = self.db.reserve_send_slot(self.settings.min_delay_seconds, self.settings.max_delay_seconds)
        if delay > 0:
            self.sleep(delay)
            check()
        return self._call("POST", path, action, send=True, body=body)

    # ---- sends
    def private_reply(self, comment_id: str, text: str, buttons: list[tuple[str, str]],
                      user_id: str | None = None) -> dict:
        def guard() -> None:
            if self.db.is_opted_out(user_id):  # STOP may arrive while waiting for the send slot
                raise Blocked("user opted out")
            row = self.db.one("SELECT private_at FROM comments WHERE comment_id = ?", comment_id)
            if row and row["private_at"]:
                raise Blocked("this comment was already answered")

        return self._send(guard, f"{self.settings.ig_user_id}/messages", "private_reply", {
            "recipient": {"comment_id": comment_id},
            "message": {"text": text, "quick_replies": quick_replies(buttons)},
        })

    def public_reply(self, comment_id: str, text: str) -> dict:
        def guard() -> None:
            row = self.db.one("SELECT public_at FROM comments WHERE comment_id = ?", comment_id)
            if row and row["public_at"]:
                raise Blocked("this comment already has a public reply")

        return self._send(guard, f"{comment_id}/replies", "public_reply", {"message": text})

    def dm(self, user_id: str, text: str, buttons: list[tuple[str, str]] | None = None) -> dict:
        def guard() -> None:
            user = self.db.user(user_id)
            if user and user["opted_out_at"]:
                raise Blocked("user opted out")
            last = datetime.fromisoformat(user["last_message_at"]) if user and user["last_message_at"] else None
            if not last or (datetime.now(timezone.utc) - last).total_seconds() > 24 * 3600:
                raise Blocked("outside Meta's 24-hour messaging window")

        message: dict[str, Any] = {"text": text}
        if buttons:
            message["quick_replies"] = quick_replies(buttons)
        return self._send(guard, f"{self.settings.ig_user_id}/messages", "dm",
                          {"recipient": {"id": user_id}, "messaging_type": "RESPONSE", "message": message})

    # ---- reads
    def profile(self, user_id: str) -> dict:
        return self._call("GET", user_id, "profile", params={"fields": "username,is_user_follow_business"})

    def recent_media(self, limit: int = 10) -> list[dict]:
        return self._call("GET", f"{self.settings.ig_user_id}/media", "media",
                          params={"fields": "id", "limit": limit}).get("data") or []

    def comments(self, media_id: str) -> list[dict]:
        return self._call("GET", f"{media_id}/comments", "comments",
                          params={"fields": "id,text,timestamp,username,from,parent_id,hidden", "limit": 50}
                          ).get("data") or []

    def conversations(self) -> list[dict]:
        return self._call("GET", f"{self.settings.ig_user_id}/conversations", "conversations",
                          params={"platform": "instagram", "fields": "id,participants,updated_time", "limit": 20}
                          ).get("data") or []

    def messages(self, conversation_id: str) -> list[dict]:
        return self._call("GET", f"{conversation_id}/messages", "messages",
                          params={"fields": "id,from,created_time,message", "limit": 10}).get("data") or []

    def connect(self) -> str:
        """Check the token can reach the account, then subscribe its Facebook Page to this app's webhooks."""
        fields = "id,name,access_token,instagram_business_account{id,username}"
        try:
            me = self._call("GET", "me", "connect",
                            params={"fields": "id,name,instagram_business_account{id,username}"})
        except APIError:
            me = {}
        if me.get("instagram_business_account"):  # the token is a Page token
            pages = [{**me, "access_token": self.settings.ig_access_token}]
        else:  # a user or system user token: look through the Pages it manages
            pages = self._call("GET", "me/accounts", "connect", params={"fields": fields}).get("data") or []
        for page in pages:
            account = page.get("instagram_business_account") or {}
            if str(account.get("id")) == self.settings.ig_user_id:
                self._call("POST", f"{page['id']}/subscribed_apps", "connect", token=page.get("access_token"),
                           params={"subscribed_fields": "messages,messaging_postbacks"})
                return f"Connected @{account.get('username')} through the Page '{page.get('name')}'"
        raise APIError(0, "no Facebook Page linked to IG_USER_ID was found for this token")

    def token_expiry(self) -> datetime | None:
        """When the access token expires (None = never). Sends the token to Meta's debug_token only."""
        s = self.settings
        app_token = f"{s.ig_app_id}|{s.ig_app_secret}" if s.ig_app_id else None
        data = self._call("GET", "debug_token", "token_check", token=app_token,
                          params={"input_token": s.ig_access_token}).get("data") or {}
        expires = int(data.get("expires_at") or 0)
        return datetime.fromtimestamp(expires, tz=timezone.utc) if expires else None
