"""SQLite storage. One small file on the PVC; every access goes through `conn()`."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "yoto-hub.db")

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS podcasts (
  id            INTEGER PRIMARY KEY,
  feed_url      TEXT NOT NULL UNIQUE,
  title         TEXT NOT NULL DEFAULT '',
  author        TEXT NOT NULL DEFAULT '',
  description   TEXT NOT NULL DEFAULT '',
  image_url     TEXT NOT NULL DEFAULT '',
  -- stream: proxy the publisher's audio on demand; cache: keep a copy on disk
  mode          TEXT NOT NULL DEFAULT 'cache',
  volume_size   INTEGER NOT NULL DEFAULT 50,
  -- volumes always run oldest-first so card contents never shift; latest_size
  -- > 0 adds a rolling "Latest" card with the newest N episodes, newest first
  latest_size   INTEGER NOT NULL DEFAULT 0,
  -- count: volumes of volume_size; season: one card per season; rules: title
  -- rules -> named sections (split if > 100)
  split_mode    TEXT NOT NULL DEFAULT 'count',
  split_rules   TEXT NOT NULL DEFAULT '[]',
  group_id      TEXT NOT NULL DEFAULT '',
  use_group     INTEGER NOT NULL DEFAULT 1,
  enabled       INTEGER NOT NULL DEFAULT 1,
  icon_ref      TEXT NOT NULL DEFAULT '',
  cover_url     TEXT NOT NULL DEFAULT '',
  last_fetched  INTEGER,
  last_synced   INTEGER,
  last_error    TEXT NOT NULL DEFAULT '',
  created_at    INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS episodes (
  id             INTEGER PRIMARY KEY,
  podcast_id     INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
  guid           TEXT NOT NULL,
  title          TEXT NOT NULL,
  pub_date       INTEGER NOT NULL,
  enclosure_url  TEXT NOT NULL,
  enclosure_type TEXT NOT NULL DEFAULT 'audio/mpeg',
  length         INTEGER NOT NULL DEFAULT 0,
  duration       INTEGER NOT NULL DEFAULT 0,
  token          TEXT NOT NULL UNIQUE,
  cache_state    TEXT NOT NULL DEFAULT 'none',  -- none | done | error
  cache_size     INTEGER NOT NULL DEFAULT 0,
  cache_error    TEXT NOT NULL DEFAULT '',
  hidden         INTEGER NOT NULL DEFAULT 0,
  season         INTEGER,
  image_url      TEXT NOT NULL DEFAULT '',
  UNIQUE (podcast_id, guid)
);
CREATE INDEX IF NOT EXISTS episodes_by_podcast ON episodes (podcast_id, pub_date);

CREATE TABLE IF NOT EXISTS volumes (
  id           INTEGER PRIMARY KEY,
  podcast_id   INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
  idx          INTEGER NOT NULL,  -- 0 = rolling Latest card, 1.. = volumes
  card_id      TEXT NOT NULL DEFAULT '',
  title        TEXT NOT NULL DEFAULT '',
  episode_ids  TEXT NOT NULL DEFAULT '[]',
  content_hash TEXT NOT NULL DEFAULT '',
  synced_at    INTEGER,
  UNIQUE (podcast_id, idx)
);

CREATE TABLE IF NOT EXISTS events (
  id    INTEGER PRIMARY KEY,
  ts    INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  level TEXT NOT NULL,
  msg   TEXT NOT NULL
);
"""


def init() -> None:
    global _conn
    os.makedirs(DATA_DIR, exist_ok=True)
    with _lock:
        if _conn is None:
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA foreign_keys=ON")
            _conn.executescript(SCHEMA)
            _migrate(_conn)


MIGRATIONS = [
    "ALTER TABLE podcasts ADD COLUMN split_mode TEXT NOT NULL DEFAULT 'count'",
    "ALTER TABLE episodes ADD COLUMN season INTEGER",
    "ALTER TABLE episodes ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE podcasts ADD COLUMN split_rules TEXT NOT NULL DEFAULT '[]'",
]


def _migrate(c: sqlite3.Connection) -> None:
    for sql in MIGRATIONS:
        try:
            c.execute(sql)
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):
                raise


@contextmanager
def conn() -> Iterator[sqlite3.Connection]:
    if _conn is None:
        init()
    assert _conn is not None
    with _lock:
        yield _conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")


def rows(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def row(sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
    with conn() as c:
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def execute(sql: str, args: tuple | list = ()) -> int:
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid or cur.rowcount


def get_setting(key: str, default: Any = None) -> Any:
    r = row("SELECT value FROM settings WHERE key = ?", (key,))
    return json.loads(r["value"]) if r else default


def set_setting(key: str, value: Any) -> None:
    execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )


def delete_setting(key: str) -> None:
    execute("DELETE FROM settings WHERE key = ?", (key,))


def log(level: str, msg: str) -> None:
    execute("INSERT INTO events (level, msg) VALUES (?, ?)", (level, msg[:2000]))
    execute("DELETE FROM events WHERE id < (SELECT MAX(id) - 500 FROM events)")
