"""SQLite proposal store. This is what makes daily re-runs safe:
a proposal is identified by its fingerprint, and once a fingerprint has been approved,
rejected or applied it is never queued again."""
import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
  fingerprint TEXT PRIMARY KEY,
  kind TEXT, title TEXT, account_id TEXT, slug TEXT, confidence TEXT,
  payload TEXT,                 -- full proposal JSON (changes, create, expect, evidence)
  status TEXT,                  -- pending | approved | rejected | applied | failed | superseded
  first_seen TEXT, last_seen TEXT, decided_at TEXT, reviewer_note TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, meta TEXT
);
"""
DECIDED = ("approved", "rejected", "applied", "failed")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def connect(path=None):
    db = sqlite3.connect(path or config.STATE_DB)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def upsert_run(db, proposals, meta):
    """Insert new proposals, refresh evidence on still-pending ones, skip decided ones,
    and retire pending ones the latest run no longer produces."""
    ts = now()
    db.execute("INSERT INTO runs(started, meta) VALUES (?, ?)", (ts, json.dumps(meta)))
    stats = {"new": 0, "still_pending": 0, "skipped_already_decided": 0, "superseded": 0, "confirmed": 0}
    seen = set()
    for p in proposals:
        if p["kind"] == "confirmed":
            stats["confirmed"] += 1
        fp = p["fingerprint"]
        seen.add(fp)
        row = db.execute("SELECT status FROM proposals WHERE fingerprint=?", (fp,)).fetchone()
        if row is None:
            status = "info" if p["kind"] == "confirmed" else "pending"
            db.execute("""INSERT INTO proposals VALUES (?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)""",
                       (fp, p["kind"], p["title"], p.get("account_id"), p.get("slug"), p["confidence"],
                        json.dumps(p, default=str), status, ts, ts))
            if status == "pending":
                stats["new"] += 1
        elif row["status"] in DECIDED:
            stats["skipped_already_decided"] += 1
            db.execute("UPDATE proposals SET last_seen=? WHERE fingerprint=?", (ts, fp))
        else:
            if row["status"] == "pending":
                stats["still_pending"] += 1
            db.execute("UPDATE proposals SET payload=?, last_seen=?, status=CASE WHEN status='superseded' "
                       "THEN 'pending' ELSE status END WHERE fingerprint=?", (json.dumps(p, default=str), ts, fp))
    for row in db.execute("SELECT fingerprint, status FROM proposals WHERE status IN ('pending','info')").fetchall():
        if row["fingerprint"] not in seen:
            db.execute("UPDATE proposals SET status=? WHERE fingerprint=?",
                       ("superseded" if row["status"] == "pending" else "stale-info", row["fingerprint"]))
            stats["superseded"] += row["status"] == "pending"
    db.commit()
    return stats


def get(db, fp):
    row = db.execute("SELECT * FROM proposals WHERE fingerprint=?", (fp,)).fetchone()
    return dict(row) | {"p": json.loads(row["payload"])} if row else None


def list_by_status(db, statuses):
    q = f"SELECT * FROM proposals WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY kind, title"
    return [dict(r) | {"p": json.loads(r["payload"])} for r in db.execute(q, statuses).fetchall()]


def set_status(db, fp, status, note=None, result=None):
    db.execute("UPDATE proposals SET status=?, decided_at=?, reviewer_note=COALESCE(?, reviewer_note), "
               "result=COALESCE(?, result) WHERE fingerprint=?",
               (status, now(), note, json.dumps(result, default=str) if result is not None else None, fp))
    db.commit()
