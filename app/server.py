"""Web server: Meta's webhook, a health check and a small local status page."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from app import __version__
from app.auth import (LOGIN_CSRF_COOKIE, LOGIN_HTML, SESSION_COOKIE, AdminAuth, RateLimiter, client_ip, csrf_ok,
                      parse_form)
from app.bot import Bot, Comment, is_stop, mask
from app.client import APIError, InstagramClient
from app.config import Settings, load_settings, require_credentials
from app.db import Database, iso, now_utc
from app.logging_setup import setup_logging
from app.mailer import Mailer

logger = logging.getLogger(__name__)

MAX_BODY = 256 * 1024


def valid_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header[7:].strip().lower().encode(), expected.encode())


def _epoch(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number / 1000 if number > 1e12 else number


def events(payload: dict):
    """Yield ('comment', Comment) and ('message', dict) from a Meta webhook payload."""
    if payload.get("object") not in ("instagram", "page"):
        return
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        messages = [m for m in entry.get("messaging") or [] if isinstance(m, dict)]
        for change in entry.get("changes") or []:
            value = change.get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict):
                continue
            if change.get("field") == "comments":
                author = value.get("from") or {}
                media = value.get("media") or {}
                comment_id = str(value.get("id") or value.get("comment_id") or "")
                stamp = _epoch(entry.get("time"))
                if comment_id:
                    yield "comment", Comment(
                        id=comment_id, text=str(value.get("text") or ""), media_id=str(media.get("id") or ""),
                        user_id=str(author.get("id") or "") or None, username=author.get("username"),
                        parent_id=value.get("parent_id"),
                        created=datetime.fromtimestamp(stamp, timezone.utc) if stamp else None)
            elif change.get("field") in ("messages", "messaging_postbacks"):
                messages.append(value)
        for event in messages:
            sender = str((event.get("sender") or {}).get("id") or "")
            message, postback = event.get("message"), event.get("postback")
            item = message or postback
            if not sender or not isinstance(item, dict) or item.get("is_echo"):
                continue
            stamp = _epoch(event.get("timestamp") or entry.get("time"))
            yield "message", {
                "user_id": sender,
                "text": item.get("text") or item.get("title"),
                "payload": (item.get("quick_reply") or {}).get("payload") if message else item.get("payload"),
                "key": f"msg:{item.get('mid') or f'{sender}:{stamp}'}",
                "sent_at": datetime.fromtimestamp(stamp, timezone.utc) if stamp else now_utc(),
            }


def process(bot: Bot, payload: dict) -> None:
    """Handle one stored webhook payload. Each event is marked only after it was handled."""
    for kind, event in events(payload):
        if kind == "comment":
            outcome = bot.handle_comment(event)
            logger.info("Comment %s (webhook) from %s: %s", event.id, mask(event.user_id), outcome)
        elif event["user_id"] != bot.settings.ig_user_id and not bot.db.was_seen(event["key"]):
            if bot.db.claim_message(event["user_id"], event["text"] or "", event["sent_at"], "webhook"):
                outcome = bot.handle_message(event["user_id"], event["text"], event["payload"], event["sent_at"])
                logger.info("Message (webhook) from %s: %s", mask(event["user_id"]), outcome)
            bot.db.mark_seen(event["key"])


def process_inbox(bot: Bot) -> None:
    for row in bot.db.all("SELECT * FROM inbox ORDER BY id"):
        try:
            process(bot, json.loads(row["payload"]))
        except Exception as exc:
            logger.warning("Event could not be processed (%s); attempt %d", type(exc).__name__, row["attempts"] + 1)
            if not isinstance(exc, APIError):
                logger.debug("details", exc_info=True)
            if row["attempts"] < 4:
                bot.db.run("UPDATE inbox SET attempts = attempts + 1 WHERE id = ?", row["id"])
                return  # keep the order and try again shortly
        bot.db.run("DELETE FROM inbox WHERE id = ?", row["id"])


class Workers:
    """Two threads: incoming events, and the periodic jobs."""

    def __init__(self, bot: Bot) -> None:
        self.bot, self.stop, self.wake = bot, threading.Event(), threading.Event()
        self.threads = [threading.Thread(target=self._inbox, daemon=True),
                        threading.Thread(target=self._periodic, daemon=True)]

    def start(self) -> None:
        for thread in self.threads:
            thread.start()

    def close(self) -> None:
        self.stop.set()
        self.wake.set()
        for thread in self.threads:
            thread.join(timeout=5)

    def _safely(self, job) -> None:
        try:
            job()
        except APIError as exc:
            logger.warning("%s: %s", job.__name__, exc)
        except Exception:
            logger.exception("%s failed", getattr(job, "__name__", "job"))

    def _inbox(self) -> None:
        while not self.stop.is_set():
            self.wake.clear()
            self._safely(lambda: process_inbox(self.bot))
            self.wake.wait(timeout=10)

    def _periodic(self) -> None:
        bot, s = self.bot, self.bot.settings
        due = {"scan": 0.0, "daily": 0.0}
        while not self.stop.wait(s.poll_seconds):
            now = time.monotonic()
            for job in (bot.run_queue, bot.run_followups, bot.poll_messages):
                self._safely(job)
            if now >= due["scan"]:
                due["scan"] = now + s.reconcile_seconds
                self._safely(bot.scan_comments)
            if now >= due["daily"]:
                due["daily"] = now + 86400
                self._safely(self._daily)

    def _daily(self) -> None:
        s, db = self.bot.settings, self.bot.db
        logger.info("Deleted %d old log rows", db.delete_old_logs(s.log_retention_days))
        expires = self.bot.client.token_expiry()
        if expires and (expires - now_utc()).days <= 14:
            logger.warning("Your access token expires on %s. Create a new one.", expires.date())


def create_app(settings: Settings | None = None, db: Database | None = None, bot: Bot | None = None,
               auth: AdminAuth | None = None, start_workers: bool = True) -> FastAPI:
    state: dict = {"bot": bot, "auth": auth}
    bad_requests = RateLimiter(30)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state["bot"] is None:
            cfg = settings or load_settings()
            setup_logging(cfg.log_dir, cfg.log_level, cfg.log_retention_days)
            require_credentials(cfg)
            database = db or Database(cfg.data_dir / "bot.db")
            state["bot"] = Bot(cfg, database, InstagramClient(cfg, database), Mailer(cfg, database))
        state["auth"] = state["auth"] or AdminAuth.from_env()
        state["workers"] = Workers(state["bot"])
        if start_workers:
            state["workers"].start()
            logger.info("Bot %s started", __version__)
        yield
        if start_workers:
            state["workers"].close()

    # No interactive API docs: fewer pages, and they would load scripts from a third-party CDN.
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def caller(request: Request) -> str:
        return client_ip(request.client.host if request.client else None, request.headers.get("x-forwarded-for"))

    @app.get("/healthz")
    def healthz() -> dict:
        state["bot"].db.one("SELECT 1")
        return {"status": "ok", "version": __version__}

    @app.get("/webhook")
    def verify(mode: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
               challenge: str = Query("", alias="hub.challenge")) -> PlainTextResponse:
        expected = state["bot"].settings.webhook_verify_token
        if mode == "subscribe" and expected and hmac.compare_digest(token.encode(), expected.encode()):
            return PlainTextResponse(challenge)
        raise HTTPException(403, "Verification failed")

    @app.post("/webhook")
    async def receive(request: Request) -> Response:
        current: Bot = state["bot"]
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                return JSONResponse({"detail": "Too large"}, status_code=413)
        body = bytes(body)
        if not valid_signature(body, request.headers.get("x-hub-signature-256"), current.settings.ig_app_secret):
            # Only unsigned or forged requests are limited, so Meta's own bursts are never refused.
            status = 403 if bad_requests.allow(caller(request)) else 429
            return JSONResponse({"detail": "Invalid signature"}, status_code=status)
        try:
            payload = json.loads(body)
            stops = [e for kind, e in events(payload) if kind == "message" and is_stop(e["text"])]
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(400, "Invalid payload") from None
        for stop in stops:  # recorded at once, before anything else
            if stop["user_id"] != current.settings.ig_user_id:
                current.db.opt_out(stop["user_id"])
        current.db.run("INSERT INTO inbox (payload, created_at) VALUES (?, ?)", body.decode("utf-8"), iso())
        state["workers"].wake.set()
        return JSONResponse({"status": "accepted"})

    # ---- status page (reach it over an SSH tunnel; Caddy does not publish it)
    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request) -> Response:
        token = request.cookies.get(LOGIN_CSRF_COOKIE) or secrets.token_urlsafe(24)
        response = HTMLResponse(LOGIN_HTML.format(csrf=html.escape(token), msg=""))
        response.set_cookie(LOGIN_CSRF_COOKIE, token, httponly=True, samesite="strict", max_age=900, path="/login")
        return response

    @app.post("/login")
    async def login(request: Request) -> Response:
        adm: AdminAuth = state["auth"]
        if not adm.configured:
            return JSONResponse({"detail": "Status page login is not set up"}, status_code=503)
        if not adm.login_limiter.allow(caller(request)):
            return JSONResponse({"detail": "Too many attempts"}, status_code=429)
        form = parse_form((await request.body())[:4096])
        if not csrf_ok(request.cookies.get(LOGIN_CSRF_COOKIE), form.get("csrf_token")):
            return JSONResponse({"detail": "CSRF check failed"}, status_code=403)
        if not adm.check_credentials(form.get("username", ""), form.get("password", "")):
            return JSONResponse({"detail": "Wrong username or password"}, status_code=401)
        cookie, _ = adm.new_session()
        response = RedirectResponse("/status", status_code=303)
        response.set_cookie(SESSION_COOKIE, cookie, httponly=True, samesite="strict", secure=adm.cookie_secure,
                            max_age=adm.ttl, path="/")
        return response

    @app.get("/status", response_class=HTMLResponse)
    def status(request: Request) -> Response:
        adm: AdminAuth = state["auth"]
        if not adm.read_session(request.cookies.get(SESSION_COOKIE)):
            return RedirectResponse("/login", status_code=303)
        rows = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>"
                       for k, v in summary(state["bot"]).items())
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Bot status</title>"
                            f"<body style='font-family:system-ui'><h1>Bot {__version__}</h1><table>{rows}</table>")

    return app


def summary(bot: Bot) -> dict:
    """Counts only: no names, emails or message text."""
    db = bot.db

    def count(sql: str) -> int:
        return db.one(sql)["n"]

    return {
        "Sends today": f"{db.sends_today()} of {bot.settings.daily_send_cap}",
        "Waiting for cap room": count("SELECT count(*) n FROM queue"),
        "Comments answered": count("SELECT count(*) n FROM comments"),
        "Emails collected": count("SELECT count(*) n FROM users WHERE email IS NOT NULL"),
        "Opted out": count("SELECT count(*) n FROM users WHERE opted_out_at IS NOT NULL"),
        "Sending paused until": db.paused_until() or "not paused",
        "Errors today": db.one("SELECT count(*) n FROM api_log WHERE (status IS NULL OR status >= 300) "
                                     "AND created_at >= ?", iso(now_utc().replace(hour=0, minute=0)))["n"],
    }


app = create_app()
