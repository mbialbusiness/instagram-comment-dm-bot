import pytest
from conftest import ROOT

from app.config import Campaign, ConfigError, load_campaigns, load_settings, parse_campaign
from app.matcher import match_keyword, route_campaign_for_comment


@pytest.mark.parametrize("mode,text,found", [
    ("word", "Send the GUIDE!", True), ("word", "guided tour", False), ("contains", "guided tour", True),
    ("exact", " #Guide 🔥 ", True), ("exact", "send me the guide", False), ("word", "", False),
])
def test_match_modes(mode, text, found):
    assert bool(match_keyword(text, ["guide"], match_mode=mode)) is found


def test_routing_prefers_post_then_priority_and_skips_disabled():
    everywhere = Campaign(id="all", keywords=["guide"], link="x", priority=5)
    post = Campaign(id="post", keywords=["guide"], link="x", media_ids=["m1"])
    off = Campaign(id="off", keywords=["guide"], link="x", media_ids=["m1"], priority=9, enabled=False)
    campaigns = [everywhere, post, off]
    assert route_campaign_for_comment(campaigns, "m1", "guide")[0].id == "post"
    assert route_campaign_for_comment(campaigns, "m2", "guide")[0].id == "all"
    assert route_campaign_for_comment(campaigns, "m1", "hello") == (None, None)


def test_optional_steps_are_off_by_default():
    campaign = parse_campaign({"id": "a", "keywords": ["a"], "link": "https://example.com"}, 0)
    assert (campaign.require_follow, campaign.collect_email, campaign.followup) == (False, False, None)


@pytest.mark.parametrize("raw", [
    {"id": "a", "keywords": [], "link": "x"}, {"id": "a:b", "keywords": ["a"], "link": "x"},
    {"id": "a", "keywords": ["a"], "link": "x", "match": "regex"},
    {"id": "a", "keywords": ["a"], "link": "x", "requre_follow": True},
    {"id": "a", "keywords": ["a"], "link": "x", "followup": {"after_hours": 48, "text": "hi"}},
])
def test_bad_campaigns_are_refused(raw):
    with pytest.raises(ConfigError):
        parse_campaign(raw, 0)


def test_example_files_load_with_safe_defaults(tmp_path):
    (tmp_path / "campaigns.yaml").write_text((ROOT / "campaigns.example.yaml").read_text("utf-8"), "utf-8")
    (tmp_path / ".env").write_text((ROOT / ".env.example").read_text("utf-8"), "utf-8")
    settings = load_settings(tmp_path)
    assert settings.daily_send_cap == 30 and settings.email_backend == "none"
    assert load_campaigns(ROOT / "campaigns.example.yaml")[0].id == "guide"


def test_env_example_holds_no_values_for_secrets():
    lines = (ROOT / ".env.example").read_text("utf-8").splitlines()
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    for name in ("IG_APP_SECRET", "IG_ACCESS_TOKEN", "WEBHOOK_VERIFY_TOKEN", "SMTP_PASSWORD", "SESSION_SECRET"):
        assert values[name] == ""


def test_a_cap_too_small_to_finish_any_flow_is_refused(tmp_path):
    (tmp_path / "campaigns.yaml").write_text("campaigns: [{id: a, keywords: [a], link: x}]", "utf-8")
    (tmp_path / ".env").write_text("DAILY_SEND_CAP=1", "utf-8")
    with pytest.raises(ConfigError, match="at least 2"):
        load_settings(tmp_path)
