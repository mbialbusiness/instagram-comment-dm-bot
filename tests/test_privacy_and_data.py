import ast
import io
import logging
import re
import sqlite3
from datetime import timedelta

import pytest
from conftest import ROOT, TOKEN

from app import db as database
from app.db import Database, SchemaTooNew, iso, now_utc
from app.privacy import export_leads, forget
from app.redact import redact_text


def test_old_logs_are_deleted_and_nothing_else(rig):
    rig.comment()
    rig.db.save_user("u1", email="a@example.com")
    rig.db.opt_out("u9")
    old = iso(now_utc() - timedelta(days=90))
    for sql in ("UPDATE api_log SET created_at = ?", "UPDATE seen SET at = ?",
                "UPDATE comments SET created_at = ?", "UPDATE users SET updated_at = ?"):
        rig.db.run(sql, old)
    assert rig.db.delete_old_logs(30) == 2
    assert rig.db.is_opted_out("u9") and rig.db.user("u1")["email"] == "a@example.com"
    assert rig.comment() == "duplicate"


def test_export_and_forget(rig):
    rig.comment("1")
    rig.comment("2")
    rig.db.save_user("u1", email="a@example.com", username="=cmd")
    rig.db.save_user("u2", email="b@example.com")
    rig.say("2", text="STOP")
    out = io.StringIO()
    assert export_leads(rig.db, out) == 1
    assert "a@example.com" in out.getvalue() and "'=cmd" in out.getvalue() and "b@example.com" not in out.getvalue()
    assert forget(rig.db, "a@example.com") == 1
    assert forget(rig.db, "@name2") == 1
    everything = "\n".join(rig.db._conn.iterdump())
    for gone in ("a@example.com", "b@example.com", "name1", "name2", "=cmd"):
        assert gone not in everything
    assert rig.db.is_opted_out("u2")
    assert rig.comment("1") == "duplicate"


def test_database_holds_no_comment_text_and_no_token(rig):
    rig.comment("1", "guide my secret sentence")
    everything = "\n".join(rig.db._conn.iterdump())
    assert "secret sentence" not in everything and TOKEN not in everything


def test_migrations_run_automatically_and_refuse_a_newer_database(tmp_path, monkeypatch):
    path = tmp_path / "bot.db"
    Database(path).save_user("u1", email="a@example.com")
    monkeypatch.setattr(database, "MIGRATIONS", [*database.MIGRATIONS, "ALTER TABLE users ADD COLUMN extra TEXT;"])
    upgraded = Database(path)
    assert upgraded.user("u1") == {**upgraded.user("u1"), "email": "a@example.com", "extra": None}
    monkeypatch.undo()
    with pytest.raises(SchemaTooNew):
        Database(path)


def test_a_failing_migration_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "bot.db"
    Database(path)
    monkeypatch.setattr(database, "MIGRATIONS", [*database.MIGRATIONS, "CREATE TABLE extra (a); BROKEN;"])
    with pytest.raises(sqlite3.Error):
        Database(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extra'").fetchone()


def test_redaction():
    text = redact_text(f"/x?access_token={TOKEN}&hub.verify_token=abc token {TOKEN} mail jane@example.com")
    assert TOKEN not in text and "=abc" not in text and "jane@" not in text


def test_logs_are_redacted(tmp_path):
    from app.logging_setup import setup_logging

    root = logging.getLogger()
    before = list(root.handlers)
    setup_logging(tmp_path, retention_days=30)
    logging.getLogger("x").warning("token %s", TOKEN)
    added = [h for h in root.handlers if h not in before]
    for handler in added:
        handler.close()
        root.removeHandler(handler)
    assert TOKEN not in (tmp_path / "bot.log").read_text("utf-8")


def test_the_only_address_in_the_code_is_meta():
    """Privacy claim: no telemetry, licence checks or calls home."""
    hosts = set()
    for path in (ROOT / "app").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                hosts |= set(re.findall(r"https?://([A-Za-z0-9.\-]+)", node.value))
    assert hosts == {"graph.facebook.com"}
