import json
import time

import pytest
from conftest import TOKEN, VERIFY, sign
from fastapi.testclient import TestClient

from app.auth import LOGIN_CSRF_COOKIE, AdminAuth, hash_password
from app.server import create_app, process_inbox

PASSWORD = "correct horse battery"


@pytest.fixture
def web(rig):
    auth = AdminAuth(username="admin", password_hash=hash_password(PASSWORD), session_secret="x" * 40)
    with TestClient(create_app(bot=rig.bot, auth=auth, start_workers=False)) as client:
        yield rig, client


def post(client, payload, headers=None):
    body = json.dumps(payload).encode()
    return client.post("/webhook", content=body, headers=sign(body) if headers is None else headers)


def comment_event(cid="c1", text="guide"):
    return {"object": "instagram", "entry": [{"time": time.time(), "changes": [{"field": "comments", "value": {
        "id": cid, "text": text, "from": {"id": "u1", "username": "n"}, "media": {"id": "m1"}}}]}]}


def message_event(text, mid="a"):
    return {"object": "instagram", "entry": [{"time": time.time(), "messaging": [{
        "sender": {"id": "u1"}, "timestamp": time.time() * 1000, "message": {"mid": mid, "text": text}}]}]}


def test_verification(web):
    _rig, client = web
    query = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "42"}
    assert client.get("/webhook", params=query).text == "42"
    for wrong in ("no", "é"):
        assert client.get("/webhook", params={**query, "hub.verify_token": wrong}).status_code == 403


def test_bad_signatures_are_refused_then_limited(web):
    rig, client = web
    assert post(client, comment_event(), headers={}).status_code == 403
    assert post(client, comment_event(), headers={"X-Hub-Signature-256": b"sha256=\xe9"}).status_code == 403
    codes = {post(client, comment_event(), headers={}).status_code for _ in range(40)}
    assert codes == {403, 429}
    assert post(client, comment_event()).status_code == 200  # Meta's signed events still get in
    assert rig.meta.sent == []


def test_oversized_and_broken_bodies(web):
    _rig, client = web
    assert client.post("/webhook", content=b"x" * 300_000).status_code == 413
    body = b"not json"
    assert client.post("/webhook", content=body, headers=sign(body)).status_code == 400


def test_event_is_stored_first_and_removed_after_handling(web):
    rig, client = web
    post(client, comment_event())
    assert rig.meta.sent == [] and rig.db.one("SELECT count(*) n FROM inbox")["n"] == 1
    process_inbox(rig.bot)
    post(client, comment_event())  # Meta redelivers
    process_inbox(rig.bot)
    assert len(rig.meta.sent) == 2 and rig.db.one("SELECT count(*) n FROM inbox")["n"] == 0


def test_event_survives_a_network_failure(web):
    rig, client = web

    def fail(*_a, **_k):
        import httpx
        raise httpx.ConnectError("down")

    real, rig.client.http.request = rig.client.http.request, fail
    post(client, comment_event())
    process_inbox(rig.bot)
    assert rig.db.one("SELECT count(*) n FROM inbox")["n"] == 1
    rig.client.http.request = real
    process_inbox(rig.bot)
    assert len(rig.meta.sent) == 2 and rig.db.one("SELECT count(*) n FROM inbox")["n"] == 0


def test_stop_is_recorded_as_soon_as_it_arrives(web):
    rig, client = web
    post(client, message_event("STOP"))
    assert rig.db.is_opted_out("u1")


def test_message_text_is_not_logged(web, caplog):
    rig, client = web
    post(client, comment_event())
    process_inbox(rig.bot)
    caplog.set_level("INFO")
    post(client, message_event("my private words"))
    process_inbox(rig.bot)
    assert "private words" not in caplog.text and TOKEN not in caplog.text


def test_status_page_needs_login_and_shows_counts_only(web):
    rig, client = web
    rig.comment()
    assert client.get("/status", follow_redirects=False).headers["location"] == "/login"
    client.get("/login")
    form = {"csrf_token": client.cookies.get(LOGIN_CSRF_COOKIE), "username": "admin", "password": PASSWORD}
    assert client.post("/login", data={**form, "password": "x"}).status_code == 401
    assert client.post("/login", data={**form, "csrf_token": "x"}).status_code == 403
    page = client.post("/login", data=form).text
    assert "Sends today" in page and "name1" not in page and ">u1<" not in page
    assert client.get("/docs").status_code == 404 and client.get("/healthz").json()["status"] == "ok"
