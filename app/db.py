"""The one SQLite database all three parts share. Paths come from the environment so tests use their own copy.

DB_PATH      the database file (data/poc.db)
PHOTO_DIR    private bill photos (data/photos)
DRAFT_CACHE  the seed's saved reader answers by photo hash (seed/drafts): read only, part of the repo
READ_CACHE   new reader answers by photo hash (data/drafts, git-ignored): a real bill's full text never lands in
             the repo, and a bill read once is never sent to Azure again
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = Path(__file__).with_name("schema.sql")


def path(name: str, default: str) -> Path:
    value = Path(os.environ.get(name) or default)
    return value if value.is_absolute() else ROOT / value


def db_path() -> Path:
    return path("DB_PATH", "data/poc.db")


def photo_dir() -> Path:
    return path("PHOTO_DIR", "data/photos")


def draft_cache() -> Path:
    return path("DRAFT_CACHE", "seed/drafts")


def read_cache() -> Path:
    return path("READ_CACHE", "data/drafts")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _row(cursor, row):
    return {column[0]: value for column, value in zip(cursor.description, row)}


def connect() -> sqlite3.Connection:
    file = db_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(file, timeout=10)
    conn.row_factory = _row
    conn.execute("pragma foreign_keys = on")
    return conn


def person_name(person_id: str | None) -> str:
    """A resident's name for labels such as Temporal summaries; the id when it is not known."""
    if not person_id:
        return "every resident"
    with session() as conn:
        row = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
    return row["name"] if row else person_id


@contextmanager
def session():
    """One connection, committed when the block ends without an error, rolled back otherwise."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"pragma table_info({table})").fetchall()}


def _ensure_summarizer(conn: sqlite3.Connection) -> None:
    """Older PoC DBs had a flat chats table; add conversation columns without wiping seed data."""
    cols = _column_names(conn, "chats")
    if "conversation_id" not in cols:
        conn.execute("alter table chats add column conversation_id text")
    cols = _column_names(conn, "chats")
    if "figures" not in cols:
        conn.execute("alter table chats add column figures text not null default '[]'")
    if "steps" not in cols:
        conn.execute("alter table chats add column steps text not null default '[]'")
    if "tools_used" not in cols:
        conn.execute("alter table chats add column tools_used text not null default '[]'")
    if "visual" not in cols:
        conn.execute("alter table chats add column visual text not null default 'null'")
    if "context" not in cols:
        conn.execute("alter table chats add column context text not null default ''")


def init() -> None:
    with session() as conn:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        _ensure_summarizer(conn)
