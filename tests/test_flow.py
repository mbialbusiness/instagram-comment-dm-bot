from datetime import timedelta

from conftest import ACCOUNT

from app.config import Campaign, Followup
from app.db import iso, now_utc

FULL = Campaign(id="guide", keywords=["guide"], link="https://example.com/g", public_replies=["Check your DMs"],
                require_follow=True, collect_email=True)


def test_private_reply_goes_first_and_only_once(rig):
    assert rig.comment() == "replied"
    assert rig.comment() == "duplicate"
    assert [path for path, _ in rig.meta.sent] == [f"{ACCOUNT}/messages", "c1/replies"]


def test_own_replies_and_non_matches_are_ignored(rig):
    assert rig.comment("1", parent_id="x") == "ignored"
    assert rig.comment("2", "hello") == "no_match"
    assert rig.meta.sent == []


def test_delivery_without_optional_steps(rig):
    rig.comment()
    assert rig.say(payload="GO:guide") == "delivered"
    assert rig.meta.texts()[-1] == "Here is your link: https://example.com/g"


def test_follow_then_email_then_link(make_rig):
    rig = make_rig(campaigns=[FULL])
    rig.meta.follows = False
    rig.comment()
    assert rig.say(payload="GO:guide") == "asked_follow"
    rig.meta.follows = True
    assert rig.say(payload="CHECK:guide") == "asked_email"
    assert rig.say(payload="EMAIL_YES") == "asked_address"
    assert rig.say(text="nope") == "invalid_email"
    assert rig.say(text="A.Person@Example.com") == "delivered"
    assert rig.db.user("u1")["email"] == "a.person@example.com"
    assert rig.mail == []  # email sending is off by default


def test_smtp_sends_nothing_but_a_code_until_the_address_is_proven(make_rig):
    rig = make_rig(campaigns=[FULL], email_backend="smtp")
    rig.comment()
    rig.say(payload="GO:guide")
    assert rig.say(text="stranger@example.com") == "sent_code"
    assert len(rig.mail) == 1 and "example.com/g" not in rig.mail[0][2]
    assert rig.say(text="000000x") == "wrong_code"
    code = rig.mail[0][2].split("Your code is ")[1][:6]
    assert rig.say(text=code) == "delivered"
    assert "https://example.com/g" in rig.mail[1][2]
    assert rig.db.user("u1")["email_verified"] == 1


def test_three_wrong_codes_give_the_link_in_the_chat_only(make_rig):
    rig = make_rig(campaigns=[FULL], email_backend="smtp")
    rig.comment()
    rig.say(payload="GO:guide")
    rig.say(text="stranger@example.com")
    assert [rig.say(text="1"), rig.say(text="2"), rig.say(text="3")] == ["wrong_code", "wrong_code", "delivered"]
    assert len(rig.mail) == 1


def test_verification_codes_are_rate_limited_per_address(make_rig):
    rig = make_rig(campaigns=[FULL], email_backend="smtp")
    for number in "12":
        rig.comment(number)
        rig.say(number, payload="GO:guide")
        rig.say(number, text="victim@example.com")
    assert len(rig.mail) == 1


def test_stop_is_recorded_and_nothing_else_is_sent(rig):
    rig.comment()
    before = len(rig.meta.sent)
    assert rig.say(text="Stop.") == "opted_out"
    assert rig.say(payload="GO:guide") == "ignored_opted_out"
    assert rig.comment("1b") == "replied"  # a different person
    assert rig.bot.handle_message("stranger", "STOP") == "opted_out"
    assert rig.db.is_opted_out("stranger")
    assert not [b for _, b in rig.meta.sent[before:] if b.get("recipient") == {"id": "u1"}]


def test_no_flow_starts_unless_it_can_finish_under_the_cap(make_rig):
    rig = make_rig(campaigns=[FULL], daily_send_cap=8)  # one full flow needs 6
    assert rig.comment("1") == "replied"
    assert rig.comment("2") == "queued"
    rig.say("1", payload="GO:guide")
    rig.say("1", payload="EMAIL_NO")
    assert rig.db.sends_today() <= 8
    assert rig.say("1", text="STOP") == "opted_out"


def test_queued_start_runs_when_there_is_room(make_rig):
    rig = make_rig(daily_send_cap=3)
    rig.comment("1")
    assert rig.comment("2") == "queued"
    rig.bot.run_queue()
    assert len(rig.meta.sent) == 2
    rig.db.run("DELETE FROM api_log")  # a new day
    rig.db.run("DELETE FROM flows")
    rig.db.run("UPDATE queue SET next_at = ?", iso())
    rig.bot.run_queue()
    assert len(rig.meta.sent) == 4 and rig.db.one("SELECT count(*) n FROM queue")["n"] == 0


def test_queued_start_expires_after_metas_seven_days(make_rig):
    rig = make_rig(daily_send_cap=1)
    assert rig.comment("1") == "queued"
    rig.db.run("UPDATE queue SET expires_at = ?", iso(now_utc() - timedelta(seconds=1)))
    rig.bot.run_queue()
    assert rig.meta.sent == [] and rig.db.one("SELECT count(*) n FROM queue")["n"] == 0


def test_followup_only_inside_the_window_and_never_late(make_rig):
    campaign = Campaign(id="guide", keywords=["guide"], link="x", require_follow=True,
                        followup=Followup(after_hours=1, text="Still want it?"))
    rig = make_rig(campaigns=[campaign])
    rig.meta.follows = False
    rig.comment()
    rig.say(payload="GO:guide")
    rig.db.run("UPDATE followups SET due_at = ?", iso(now_utc() - timedelta(hours=3)))
    rig.bot.run_followups()
    assert "Still want it?" not in rig.meta.texts()


def test_dm_is_refused_after_24_hours(rig):
    rig.comment()
    rig.say(payload="GO:guide")
    rig.db.save_user("u1", last_message_at=iso(now_utc() - timedelta(hours=25)))
    before = len(rig.meta.sent)
    rig.db.enqueue("dm", "k", "u1", {"text": "late", "buttons": None}, now_utc() + timedelta(hours=1))
    rig.bot.run_queue()
    assert len(rig.meta.sent) == before


def test_three_restriction_errors_pause_sending(rig):
    rig.meta.errors = [(400, {"code": 368, "message": "blocked"})] * 3
    for number in "123":
        assert rig.comment(number) == "failed"
    assert rig.db.paused_until()
    assert rig.comment("4") == "queued"
    rig.db.reset_breaker()
    assert not rig.db.paused_until()


def test_token_is_sent_in_a_header_not_the_url(rig):
    rig.comment()
    assert all("access_token" not in str(r.url) for r in rig.meta.requests)
    assert all(r.url.host == "graph.facebook.com" for r in rig.meta.requests)


def test_backup_scan_ignores_old_comments_and_does_not_answer_twice(rig):
    rig.comment()
    stamp = (now_utc() + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    rig.meta.comments = {"m1": [
        {"id": "c1", "text": "guide", "timestamp": stamp, "from": {"id": "u1"}},
        {"id": "c2", "text": "guide", "timestamp": "2020-01-01T00:00:00+0000", "from": {"id": "u2"}}]}
    before = len(rig.meta.sent)
    rig.bot.scan_comments()
    assert len(rig.meta.sent) == before


def test_message_poller_picks_up_a_missed_tap_once(rig):
    rig.comment()
    stamp = now_utc().strftime("%Y-%m-%dT%H:%M:%S+0000")
    rig.meta.conversations = [{"id": "t1", "updated_time": stamp,
                               "participants": {"data": [{"id": ACCOUNT}, {"id": "u1"}]}}]
    rig.meta.messages = {"t1": [{"id": "x", "from": {"id": "u1"}, "message": "Send it to me",
                                 "created_time": stamp}]}
    rig.db.run("UPDATE meta SET value = ?", iso(now_utc() - timedelta(hours=1)))
    rig.bot.poll_messages()
    rig.bot.poll_messages()
    assert rig.meta.texts().count("Here is your link: https://example.com/g") == 1


def test_connect_subscribes_the_linked_page_with_its_token(rig):
    assert "My Page" in rig.client.connect()
    last = rig.meta.requests[-1]
    assert last.url.path.endswith("/p1/subscribed_apps") and last.headers["authorization"] == "Bearer page-token"
    assert rig.db.sends_today() == 0
