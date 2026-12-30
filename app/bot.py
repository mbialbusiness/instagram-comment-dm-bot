"""What the bot does: answer comments, run the DM flow, and the background jobs.

Everything that can send runs under one lock, so a comment seen by the webhook and by the backup
scan at the same moment is answered once.
"""

from __future__ import annotations

import json
import logging
import random
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.client import APIError, Blocked, CapReached, InstagramClient
from app.config import Campaign, Settings
from app.db import Database, iso, now_utc, parse_time, sha
from app.mailer import Mailer
from app.matcher import route_campaign_for_comment

logger = logging.getLogger(__name__)

STOP_WORDS = {"stop", "unsubscribe", "cancel"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
ACTIVE_STATES = ("awaiting_tap", "awaiting_follow", "email_question", "awaiting_email", "awaiting_code", "done")


def mask(value: str | None) -> str:
    return f"...{value[-4:]}" if value else "unknown"


def is_stop(text: str | None) -> bool:
    return (text or "").strip().lower().rstrip(" .!") in STOP_WORDS


@dataclass
class Comment:
    id: str
    text: str
    media_id: str = ""
    user_id: str | None = None
    username: str | None = None
    parent_id: str | None = None
    hidden: bool = False
    created: datetime | None = None


def flow_cost(campaign: Campaign, settings: Settings) -> int:
    """Most messages one person's flow normally uses."""
    cost = 2  # private reply + the link
    cost += bool(campaign.public_replies) + campaign.require_follow + bool(campaign.followup)
    if campaign.collect_email:
        cost += 2 + (settings.email_backend == "smtp")
    return cost


class Bot:
    def __init__(self, settings: Settings, db: Database, client: InstagramClient, mailer: Mailer | None = None) -> None:
        self.settings, self.db, self.client = settings, db, client
        self.mailer = mailer or Mailer(settings, db)
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ comments
    def handle_comment(self, c: Comment) -> str:
        with self.lock:
            if c.parent_id or c.hidden or (c.user_id and c.user_id == self.settings.ig_user_id):
                return "ignored"
            if self.db.was_seen(f"comment:{c.id}"):
                return "duplicate"
            campaign, _keyword = route_campaign_for_comment(self.settings.campaigns, c.media_id, c.text)
            outcome = "no_match"
            if campaign:
                expires = (c.created or now_utc()) + timedelta(days=7)
                if self.db.is_opted_out(c.user_id, c.username):
                    outcome = "opted_out"
                elif now_utc() > expires:
                    outcome = "too_old"
                else:
                    outcome = self._start_or_queue(campaign, c.id, c.user_id, c.username, expires)
            self.db.mark_seen(f"comment:{c.id}")
            return outcome

    def _start_or_queue(self, campaign: Campaign, comment_id: str, user_id: str | None, username: str | None,
                        expires: datetime) -> str:
        key = user_id or comment_id
        waiting = self.db.one("SELECT 1 FROM queue WHERE kind = 'start'")  # first come, first served
        if not waiting and not self.db.paused_until() and self._reserve(campaign, key):
            return self._start_flow(campaign, comment_id, user_id, username, expires)
        self.db.enqueue("start", comment_id, user_id,
                        {"campaign": campaign.id, "username": username}, expires)
        logger.info("Comment %s waits for room under the daily cap", comment_id)
        return "queued"

    def _reserve(self, campaign: Campaign, key: str) -> bool:
        return self.db.reserve_flow(key, flow_cost(campaign, self.settings), self.settings.daily_send_cap,
                                    self.settings.flow_hold_hours)

    def _start_flow(self, campaign: Campaign, comment_id: str, user_id: str | None, username: str | None,
                    expires: datetime) -> str:
        key = user_id or comment_id
        try:
            sent = self.client.private_reply(comment_id, campaign.message,
                                             [(campaign.button, f"GO:{campaign.id}")], user_id)
        except CapReached:
            self.db.release_flow(key)
            self.db.enqueue("start", comment_id, user_id, {"campaign": campaign.id, "username": username}, expires)
            return "queued"
        except (Blocked, APIError) as exc:
            self.db.release_flow(key)
            if isinstance(exc, APIError) and exc.status == 0:
                raise  # network error: the event stays in the inbox and is tried again
            logger.warning("Private reply to comment %s failed: %s", comment_id, exc)
            return "failed"
        recipient = str(sent.get("recipient_id") or user_id or "")
        self.db.run("INSERT INTO comments (comment_id, user_id, username, campaign_id, private_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (comment_id) DO UPDATE SET private_at = excluded.private_at",
                    comment_id, recipient, username, campaign.id, iso(), iso())
        if recipient:
            self.db.run("UPDATE OR REPLACE flows SET user_id = ? WHERE user_id = ?", recipient, key)
            self.db.use_reservation(recipient)
            self.db.save_user(recipient, username=username, state="awaiting_tap", campaign_id=campaign.id, tries=0)
        if campaign.public_replies:
            text = random.choice(campaign.public_replies)
            try:
                self.client.public_reply(comment_id, text)
                self.db.run("UPDATE comments SET public_at = ? WHERE comment_id = ?", iso(), comment_id)
                self.db.use_reservation(recipient)
            except (Blocked, APIError) as exc:
                logger.warning("Public reply to comment %s not sent: %s", comment_id, exc)
        return "replied"

    # ------------------------------------------------------------------ messages
    def handle_message(self, user_id: str, text: str | None, payload: str | None = None,
                       sent_at: datetime | None = None, username: str | None = None) -> str:
        if is_stop(text):  # before the lock: an opt-out never waits behind a send
            self.db.opt_out(user_id)
            logger.info("User %s opted out", mask(user_id))
            return "opted_out"
        with self.lock:
            user = self.db.user(user_id)
            if not user or user["state"] == "new":
                return "ignored_unknown"
            if user["opted_out_at"]:
                return "ignored_opted_out"
            payload = payload or ""
            campaign_id = payload.split(":", 1)[1] if payload.startswith(("GO:", "CHECK:")) else user["campaign_id"]
            campaign = self.settings.campaign(campaign_id)
            if not campaign:
                return "ignored_campaign_off"
            last = parse_time(user["last_message_at"])
            sent_at = min(sent_at or now_utc(), now_utc())
            self.db.save_user(user_id, last_message_at=iso(max(sent_at, last) if last else sent_at))
            try:
                outcome = self._step(self.db.user(user_id), campaign, (text or "").strip(), payload)
            except Blocked as exc:
                logger.info("Not sent to %s: %s", mask(user_id), exc)
                return "blocked"
            except APIError as exc:
                if exc.status == 0:
                    raise
                logger.warning("Meta refused a message to %s: %s", mask(user_id), exc)
                return "failed"
            logger.info("Message from %s handled: %s (%d chars)", mask(user_id), outcome, len(text or ""))
            return outcome

    def _dm(self, user_id: str, text: str, buttons: list[tuple[str, str]] | None = None) -> None:
        try:
            self.client.dm(user_id, text, buttons)
        except CapReached:
            last = parse_time(self.db.user(user_id)["last_message_at"])
            self.db.enqueue("dm", f"{user_id}:{sha(text)[:12]}", user_id, {"text": text, "buttons": buttons},
                            last + timedelta(hours=24))
            return
        self.db.use_reservation(user_id)

    def _step(self, user: dict, campaign: Campaign, text: str, payload: str) -> str:
        uid, state, lower = user["user_id"], user["state"], text.lower()
        no = payload == "EMAIL_NO" or lower.rstrip(".!") in (campaign.email_no.lower(), "no", "no thanks", "skip")
        tap = payload.startswith(("GO:", "CHECK:")) or lower in (campaign.button.lower(), campaign.follow_button.lower())

        if state in ("awaiting_tap", "awaiting_follow") or (state == "done" and tap):
            if not tap:
                return "ignored_not_tap"
            if state == "awaiting_tap" and campaign.followup:
                self.db.run("INSERT OR REPLACE INTO followups VALUES (?, ?, ?)", uid, campaign.id,
                            iso(now_utc() + timedelta(hours=campaign.followup.after_hours)))
            if campaign.require_follow:
                profile = self.client.profile(uid)
                if profile.get("username"):
                    self.db.save_user(uid, username=profile["username"])
                if not profile.get("is_user_follow_business"):
                    self._dm(uid, campaign.follow_message, [(campaign.follow_button, f"CHECK:{campaign.id}")])
                    self.db.save_user(uid, state="awaiting_follow", campaign_id=campaign.id)
                    return "asked_follow"
            if campaign.collect_email and not user["email"]:
                self._ask_email_question(uid, campaign)
                return "asked_email"
            return self._finish(uid, campaign)

        if state not in ("email_question", "awaiting_email", "awaiting_code"):
            return "ignored_nothing_pending"
        if no:
            return self._finish(uid, campaign)
        if EMAIL_RE.match(text) and ".." not in text:
            return self._got_email(uid, campaign, lower)
        if state == "email_question":
            if payload == "EMAIL_YES" or lower.rstrip(".!") in (campaign.email_yes.lower(), "yes", "ok", "sure"):
                self._dm(uid, f"{campaign.email_prompt}\n\n{campaign.consent_line}".strip(),
                         [(campaign.email_no, "EMAIL_NO")])
                self.db.save_user(uid, state="awaiting_email")
                return "asked_address"
            self._ask_email_question(uid, campaign)
            return "asked_email_again"

        tries = user["tries"] + 1
        self.db.save_user(uid, tries=tries)
        if state == "awaiting_code":
            expires = parse_time(user["code_expires"])
            if expires and now_utc() < expires and secrets.compare_digest(sha(text), user["code_hash"] or ""):
                self.db.save_user(uid, email_verified=1, code_hash=None, code_expires=None)
                self.mailer.send(uid, user["email"], "link", "Your link",
                                 f"{campaign.delivery_message.replace('{url}', campaign.link)}\n\n"
                                 "Reply STOP to our Instagram message to opt out.")
                return self._finish(uid, campaign)
            if tries >= 3:
                return self._finish(uid, campaign)
            self._dm(uid, "That code doesn't match. Try again, or reply 'skip'.", [(campaign.email_no, "EMAIL_NO")])
            return "wrong_code"
        if tries >= 3:
            return self._finish(uid, campaign)
        self._dm(uid, "That doesn't look like an email address. Try again, or reply 'skip'.",
                 [(campaign.email_no, "EMAIL_NO")])
        return "invalid_email"

    def _ask_email_question(self, uid: str, campaign: Campaign) -> None:
        self._dm(uid, campaign.email_question, [(campaign.email_yes, "EMAIL_YES"), (campaign.email_no, "EMAIL_NO")])
        self.db.save_user(uid, state="email_question", campaign_id=campaign.id, tries=0)

    def _got_email(self, uid: str, campaign: Campaign, email: str) -> str:
        self.db.save_user(uid, email=email, email_verified=0, email_at=iso(), consent_text=campaign.consent_line,
                          tries=0)
        if self.settings.email_backend != "smtp":
            return self._finish(uid, campaign)
        code = f"{secrets.randbelow(10**6):06d}"
        if not self.mailer.send(uid, email, "code", "Your code",
                                f"Your code is {code}. Type it in the Instagram chat within 30 minutes.\n"
                                "If you didn't ask for this, ignore this email."):
            return self._finish(uid, campaign)
        self.db.save_user(uid, state="awaiting_code", code_hash=sha(code),
                          code_expires=iso(now_utc() + timedelta(minutes=30)))
        self._dm(uid, "I emailed you a 6-digit code. Type it here, or reply 'skip'.", [(campaign.email_no, "EMAIL_NO")])
        return "sent_code"

    def _finish(self, uid: str, campaign: Campaign) -> str:
        self._dm(uid, campaign.delivery_message.replace("{url}", campaign.link))
        self.db.save_user(uid, state="done", code_hash=None, code_expires=None, tries=0)
        self.db.release_flow(uid)
        self.db.run("DELETE FROM followups WHERE user_id = ?", uid)
        return "delivered"

    # ------------------------------------------------------------------ background jobs
    def run_queue(self) -> None:
        for item in self.db.all("SELECT * FROM queue WHERE next_at <= ? ORDER BY id", iso()):
            with self.lock:
                if self.db.paused_until():
                    return
                data, expires = json.loads(item["payload"]), parse_time(item["expires_at"])
                if now_utc() > expires or not self.db.one("SELECT 1 FROM queue WHERE id = ?", item["id"]):
                    self.db.run("DELETE FROM queue WHERE id = ?", item["id"])
                    continue
                if item["kind"] == "start":
                    campaign = self.settings.campaign(data["campaign"])
                    if campaign and not self.db.is_opted_out(item["user_id"], data.get("username")):
                        if not self._reserve(campaign, item["user_id"] or item["ref"]):
                            self.db.run("UPDATE queue SET next_at = ? WHERE kind = 'start'",
                                        iso(now_utc() + timedelta(minutes=15)))
                            continue
                        self.db.run("DELETE FROM queue WHERE id = ?", item["id"])
                        self._start_flow(campaign, item["ref"], item["user_id"], data.get("username"), expires)
                        continue
                else:
                    try:
                        self.client.dm(item["user_id"], data["text"],
                                       [tuple(b) for b in data["buttons"] or []])
                    except CapReached:
                        self.db.run("UPDATE queue SET next_at = ? WHERE id = ?",
                                    iso(now_utc() + timedelta(minutes=15)), item["id"])
                        continue
                    except (Blocked, APIError) as exc:
                        logger.info("Queued message dropped: %s", exc)
                self.db.run("DELETE FROM queue WHERE id = ?", item["id"])

    def run_followups(self) -> None:
        """Only inside Meta's 24-hour window, and never late."""
        for row in self.db.all("SELECT * FROM followups WHERE due_at <= ?", iso()):
            with self.lock:
                campaign = self.settings.campaign(row["campaign_id"])
                late = now_utc() - parse_time(row["due_at"]) > timedelta(hours=1)
                if self.db.run("DELETE FROM followups WHERE user_id = ?", row["user_id"]) and campaign \
                        and campaign.followup and not late:
                    try:
                        self.client.dm(row["user_id"], campaign.followup.text,
                                       [(campaign.button, f"GO:{campaign.id}")])
                    except (Blocked, APIError) as exc:
                        logger.info("Follow-up not sent: %s", exc)

    def scan_comments(self, max_age_hours: float = 6) -> None:
        """Backup for missed webhooks. Never answers comments older than the installation."""
        cutoff = max(self.db.installed_at(), now_utc() - timedelta(hours=max_age_hours))
        for media in self.client.recent_media():
            for raw in self.client.comments(media["id"]):
                created = parse_time((raw.get("timestamp") or "").replace("+0000", "+00:00"))
                if not created or created < cutoff:
                    continue
                author = raw.get("from") or {}
                outcome = self.handle_comment(Comment(
                    id=str(raw["id"]), text=raw.get("text") or "", media_id=str(media["id"]),
                    user_id=str(author.get("id") or "") or None,
                    username=raw.get("username") or author.get("username"),
                    parent_id=raw.get("parent_id"), hidden=bool(raw.get("hidden")), created=created))
                if outcome not in ("duplicate", "ignored", "no_match"):
                    logger.info("Comment %s (backup scan): %s", raw["id"], outcome)

    def poll_messages(self) -> None:
        """Backup for missed DM webhooks. Only reads chats of people who are in a flow."""
        cutoff = max(self.db.installed_at(), now_utc() - timedelta(hours=24))
        for conv in self.client.conversations():
            people = (conv.get("participants") or {}).get("data") or []
            other = next((p for p in people if str(p.get("id")) != self.settings.ig_user_id), None)
            if not other:
                continue
            uid = str(other.get("id"))
            user = self.db.user(uid)
            if not user or user["state"] not in ACTIVE_STATES or user["opted_out_at"]:
                continue
            updated = str(conv.get("updated_time") or "")
            if self.db.was_seen(f"conv:{conv['id']}:{updated}"):
                continue
            for msg in sorted(self.client.messages(conv["id"]), key=lambda m: str(m.get("created_time"))):
                sent = parse_time((msg.get("created_time") or "").replace("+0000", "+00:00"))
                key = f"msg:{msg.get('id')}"
                if str((msg.get("from") or {}).get("id")) != uid or not sent or sent < cutoff or self.db.was_seen(key):
                    continue
                if self.db.claim_message(uid, msg.get("message") or "", sent, "poller"):
                    outcome = self.handle_message(uid, msg.get("message"), sent_at=sent)
                    logger.info("Message (backup poll) from %s: %s", mask(uid), outcome)
                self.db.mark_seen(key)
            self.db.mark_seen(f"conv:{conv['id']}:{updated}")
