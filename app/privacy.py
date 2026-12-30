"""Export collected leads, and delete one person's data."""

from __future__ import annotations

import csv
from typing import TextIO

from app.db import Database

COLUMNS = ("email", "username", "campaign_id", "email_at", "email_verified", "consent_text", "opted_out_at")


def _safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text  # no spreadsheet formulas


def export_leads(db: Database, out: TextIO, *, include_opted_out: bool = False) -> int:
    where = "email IS NOT NULL" + ("" if include_opted_out else " AND opted_out_at IS NULL")
    rows = db.all(f"SELECT {', '.join(COLUMNS)} FROM users WHERE {where} ORDER BY email_at")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows([_safe(row[c]) for c in COLUMNS] for row in rows)
    return len(rows)


def forget(db: Database, who: str) -> int:
    """Delete a person found by username, email or Instagram id. Returns how many people matched.

    Two things stay, without name or email: the ids of comments already answered (so they are not
    answered again) and, if the person sent STOP, the id marked as opted out.
    """
    who = who.strip().lstrip("@")
    ids = {r["user_id"] for r in db.all(
        "SELECT user_id FROM users WHERE user_id = ? OR lower(username) = lower(?) OR lower(email) = lower(?)",
        who, who, who)}
    ids |= {r["user_id"] for r in db.all(
        "SELECT user_id FROM comments WHERE user_id IS NOT NULL AND (user_id = ? OR lower(username) = lower(?))",
        who, who)}
    ids.discard("")
    for uid in ids:
        user = db.user(uid)
        opted_out = user["opted_out_at"] if user else None
        for table in ("users", "flows", "followups", "queue", "email_log"):
            db.run(f"DELETE FROM {table} WHERE user_id = ?", uid)
        db.run("UPDATE comments SET user_id = NULL, username = NULL WHERE user_id = ?", uid)
        db.run("DELETE FROM inbox WHERE instr(payload, ?)", f'"{uid}"')
        db.run("DELETE FROM seen WHERE key LIKE ? OR key LIKE ?", f"fp:%:{uid}:%", f"msg:{uid}:%")
        if opted_out:
            db.save_user(uid, opted_out_at=opted_out)
    db.run("PRAGMA wal_checkpoint(TRUNCATE)")
    return len(ids)
