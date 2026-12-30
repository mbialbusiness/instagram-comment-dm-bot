"""Settings from .env, campaigns from campaigns.yaml. One install serves one Instagram account."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
MATCH_MODES = {"word", "exact", "contains"}


class ConfigError(ValueError):
    """A setting is missing or wrong. The message says what to change."""


@dataclass(frozen=True)
class Followup:
    after_hours: float
    text: str


@dataclass(frozen=True)
class Campaign:
    id: str
    keywords: list[str]
    link: str
    enabled: bool = True
    match_mode: str = "word"
    case_sensitive: bool = False
    media_ids: list[str] = field(default_factory=list)  # empty = every post
    priority: int = 0
    public_replies: list[str] = field(default_factory=list)
    message: str = "Thanks for commenting! Tap below and I'll send it."
    button: str = "Send it to me"
    delivery_message: str = "Here is your link: {url}"
    require_follow: bool = False
    follow_message: str = "Please follow this account, then tap the button below."
    follow_button: str = "I'm following"
    collect_email: bool = False
    email_question: str = "Want updates by email too?"
    email_yes: str = "Yes, email me"
    email_no: str = "No thanks"
    email_prompt: str = "What's your email address?"
    consent_line: str = "By sending your email you agree to receive updates. Reply STOP to opt out."
    followup: Followup | None = None

    @property
    def scope(self) -> str:
        return "media_ids" if self.media_ids else "all"


@dataclass(frozen=True)
class Settings:
    ig_app_id: str = ""
    ig_app_secret: str = field(default="", repr=False)
    ig_access_token: str = field(default="", repr=False)
    ig_user_id: str = ""
    webhook_verify_token: str = field(default="", repr=False)
    api_version: str = "v27.0"
    daily_send_cap: int = 30
    min_delay_seconds: float = 5.0
    max_delay_seconds: float = 20.0
    flow_hold_hours: float = 3.0
    poll_seconds: float = 30.0
    reconcile_seconds: float = 180.0
    log_retention_days: int = 30
    email_backend: str = "none"  # "none" or "smtp"
    daily_email_cap: int = 50
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    email_from_name: str = ""
    email_from_address: str = ""
    log_level: str = "INFO"
    data_dir: Path = ROOT / "data"
    log_dir: Path = ROOT / "logs"
    campaigns: list[Campaign] = field(default_factory=list)

    def campaign(self, campaign_id: str | None) -> Campaign | None:
        return next((c for c in self.campaigns if c.id == campaign_id and c.enabled), None)


def parse_campaign(raw: dict, index: int) -> Campaign:
    where = f"campaign #{index + 1}"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a block of settings")
    known = set(Campaign.__dataclass_fields__) - {"media_ids", "match_mode"} | {"posts", "match"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"{where}: unknown setting(s): {', '.join(unknown)}")
    cid = str(raw.get("id") or "").strip()
    keywords = [str(k).strip() for k in raw.get("keywords") or [] if str(k).strip()]
    link = str(raw.get("link") or "").strip()
    if not cid or ":" in cid:
        raise ConfigError(f"{where}: 'id' is required and cannot contain ':'")
    if not keywords or not link:
        raise ConfigError(f"campaign '{cid}': 'keywords' and 'link' are required")
    values = {k: v for k, v in raw.items() if k not in ("posts", "match", "followup") and v is not None}
    values.update(
        id=cid, keywords=keywords, link=link,
        media_ids=[str(m).strip() for m in raw.get("posts") or []],
        match_mode=str(raw.get("match") or "word"),
        public_replies=[str(r) for r in raw.get("public_replies") or []],
    )
    if values["match_mode"] not in MATCH_MODES:
        raise ConfigError(f"campaign '{cid}': 'match' must be one of {', '.join(sorted(MATCH_MODES))}")
    if raw.get("followup"):
        item = raw["followup"]
        hours = float(item.get("after_hours", 20))
        if not 0 < hours <= 23 or not str(item.get("text") or "").strip():
            raise ConfigError(f"campaign '{cid}': followup needs 'text' and 'after_hours' of at most 23")
        values["followup"] = Followup(after_hours=hours, text=str(item["text"]))
    return Campaign(**values)


def load_campaigns(path: Path) -> list[Campaign]:
    if not path.is_file():
        raise ConfigError(f"{path.name} not found. Copy campaigns.example.yaml to {path.name}.")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    campaigns = [parse_campaign(raw, i) for i, raw in enumerate(data.get("campaigns") or [])]
    if len({c.id for c in campaigns}) != len(campaigns):
        raise ConfigError("campaign ids must be unique")
    return campaigns


def load_settings(root: Path = ROOT) -> Settings:
    load_dotenv(root / ".env", override=False)

    def text(name: str, default: str = "") -> str:
        return os.getenv(name, "").strip() or default

    def number(name: str, default: float, kind=float):
        try:
            return kind(text(name, str(default)))
        except ValueError:
            raise ConfigError(f"{name} must be a number") from None

    def path(name: str, default: str) -> Path:
        p = Path(text(name, default))
        return p if p.is_absolute() else root / p

    settings = Settings(
        ig_app_id=text("IG_APP_ID"),
        ig_app_secret=text("IG_APP_SECRET"),
        ig_access_token=text("IG_ACCESS_TOKEN"),
        ig_user_id=text("IG_USER_ID"),
        webhook_verify_token=text("WEBHOOK_VERIFY_TOKEN"),
        api_version=text("IG_API_VERSION", "v27.0"),
        daily_send_cap=number("DAILY_SEND_CAP", 30, int),
        min_delay_seconds=number("MIN_DELAY_SECONDS", 5.0),
        max_delay_seconds=number("MAX_DELAY_SECONDS", 20.0),
        flow_hold_hours=number("FLOW_HOLD_HOURS", 3.0),
        poll_seconds=number("POLL_SECONDS", 30.0),
        reconcile_seconds=number("RECONCILE_SECONDS", 180.0),
        log_retention_days=number("LOG_RETENTION_DAYS", 30, int),
        email_backend=text("EMAIL_BACKEND", "none").lower(),
        daily_email_cap=number("DAILY_EMAIL_CAP", 50, int),
        smtp_host=text("SMTP_HOST"),
        smtp_port=number("SMTP_PORT", 587, int),
        smtp_user=text("SMTP_USER"),
        smtp_password=text("SMTP_PASSWORD"),
        email_from_name=text("EMAIL_FROM_NAME"),
        email_from_address=text("EMAIL_FROM_ADDRESS"),
        log_level=text("LOG_LEVEL", "INFO").upper(),
        data_dir=path("DATA_DIR", "data"),
        log_dir=path("LOG_DIR", "logs"),
        campaigns=load_campaigns(path("CAMPAIGNS_FILE", "campaigns.yaml")),
    )
    if settings.daily_send_cap < 1 or settings.log_retention_days < 1:
        raise ConfigError("DAILY_SEND_CAP and LOG_RETENTION_DAYS must be at least 1")
    if not 0 <= settings.min_delay_seconds <= settings.max_delay_seconds:
        raise ConfigError("MIN_DELAY_SECONDS must be between 0 and MAX_DELAY_SECONDS")
    if settings.email_backend not in ("none", "smtp"):
        raise ConfigError("EMAIL_BACKEND must be 'none' or 'smtp'")
    if settings.email_backend == "smtp" and not (settings.smtp_host and settings.email_from_address):
        raise ConfigError("EMAIL_BACKEND=smtp needs SMTP_HOST and EMAIL_FROM_ADDRESS")
    from app.bot import flow_cost  # imported here because bot.py imports this module

    needed = max((flow_cost(c, settings) for c in settings.campaigns if c.enabled), default=0)
    if settings.daily_send_cap < needed:
        raise ConfigError(f"DAILY_SEND_CAP must be at least {needed}, or no conversation could ever start")
    return settings


def require_credentials(settings: Settings) -> None:
    missing = [n for n, v in (("IG_APP_SECRET", settings.ig_app_secret), ("IG_ACCESS_TOKEN", settings.ig_access_token),
                              ("IG_USER_ID", settings.ig_user_id),
                              ("WEBHOOK_VERIFY_TOKEN", settings.webhook_verify_token)) if not v]
    if missing:
        raise ConfigError(f"Fill in {', '.join(missing)} in .env")
