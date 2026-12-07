"""The one PostgreSQL database all the parts share. The graph lives in it too, with Apache AGE (app/graph.py).

DATABASE_URL  postgresql://<user>:<password>@<host>:5432/<database> (a secret when it holds the password). Local:
              docker compose starts one; scripts.local_env writes the address into .env without the password
APP_DB_PASSWORD  the password, when DATABASE_URL leaves it out (local: kept once, under its own name)
DB_SCHEMA     the schema the tables live in: public when not set. The tests and evals each make one of their own
              (scratch_schema), so they never touch the real tables
DB_POOL_SIZE  the most connections the app keeps open (default 10)
PHOTO_DIR     private bill photos (data/photos)
DRAFT_CACHE   the seed's saved reader answers by photo hash (seed/drafts): read only, part of the repo
READ_CACHE    new reader answers by photo hash (data/drafts, git-ignored): a real bill's full text never lands in
              the repo, and a bill read once is never read (or sent to the model) again

Queries are written with ? for each value, as everywhere in the app; session() turns them into the driver's own
marks. Rows come back as dicts.
"""
from __future__ import annotations

import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = Path(__file__).with_name("schema.sql")
SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class NoDatabase(RuntimeError):
    """DATABASE_URL is not set, or DB_SCHEMA is not a plain schema name."""


def path(name: str, default: str) -> Path:
    value = Path(os.environ.get(name) or default)
    return value if value.is_absolute() else ROOT / value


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


def url() -> str:
    value = os.environ.get("DATABASE_URL", "").strip()
    if not value:
        raise NoDatabase("DATABASE_URL is not set")
    return value


def password() -> dict:
    """{"password": APP_DB_PASSWORD} when DATABASE_URL leaves the password out and APP_DB_PASSWORD is set, else {}:
    what each connection adds to the address."""
    secret = os.environ.get("APP_DB_PASSWORD", "")
    return {"password": secret} if secret and urlsplit(url()).password is None else {}


def schema() -> str:
    name = os.environ.get("DB_SCHEMA", "").strip() or "public"
    if not SCHEMA_NAME.fullmatch(name):
        raise NoDatabase("DB_SCHEMA must be a plain lower-case name")
    return name


@lru_cache(maxsize=512)
def marks(sql: str) -> str:
    """The query with each ? as %s, the driver's mark, and every % doubled so the driver reads it as itself. A ?
    inside quotes is text, not a value, and stays."""
    out, quoted, comment = [], False, False
    for n, char in enumerate(sql):
        if comment:  # a -- comment runs to the end of its line; its words are not SQL
            comment = char != "\n"
            out.append("%%" if char == "%" else char)
            continue
        if char == "'":
            quoted = not quoted
        elif char == "-" and not quoted and sql[n + 1:n + 2] == "-":
            comment = True
        if char == "%":
            out.append("%%")
        elif char == "?" and not quoted:
            out.append("%s")
        else:
            out.append(char)
    return "".join(out)


class Connection:
    """One connection in a session: execute and executemany take ? marks; rows are dicts."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql: str, params: Iterable[Any] = ()):
        return self.raw.execute(marks(sql), tuple(params))

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]):
        cursor = self.raw.cursor()
        cursor.executemany(marks(sql), [tuple(row) for row in rows])
        return cursor

    def script(self, sql: str) -> None:
        """Several statements with no values (the schema)."""
        self.raw.execute(sql)


_pools: dict[tuple[str, str], Any] = {}
_pools_lock = threading.Lock()


def _configure(schema_name: str):
    def configure(raw) -> None:
        # The app's schema first; ag_catalog last, for the graph's own functions and types (app/graph.py).
        raw.autocommit = True
        raw.execute(f'set search_path = "{schema_name}", public, ag_catalog')
        raw.autocommit = False
    return configure


def _pool():
    """The connection pool for this address and schema, made the first time it is needed. A test that moves to
    another schema closes the pools of the ones before."""
    key = (url(), schema())
    pool = _pools.get(key)
    if pool is not None:
        return pool
    with _pools_lock:
        pool = _pools.get(key)
        if pool is None:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            for old in [k for k in _pools if k[0] == key[0]]:
                _pools.pop(old).close()
            size = max(1, int(os.environ.get("DB_POOL_SIZE") or 10))
            pool = ConnectionPool(key[0], min_size=1, max_size=size, timeout=15, open=True,
                                  kwargs={"row_factory": dict_row, "connect_timeout": 10, **password()},
                                  configure=_configure(key[1]), name=f"caretaker-{key[1]}")
            _pools[key] = pool
    return pool


def close() -> None:
    """Closes every connection (when the app stops)."""
    with _pools_lock:
        while _pools:
            _pools.popitem()[1].close()


@contextmanager
def session() -> Iterator[Connection]:
    """One connection, committed when the block ends without an error, rolled back otherwise."""
    with _pool().connection() as raw:
        yield Connection(raw)


def write_lock(conn: Connection) -> None:
    """Writers in this schema take turns until the end of the transaction:
    two saves never read the same free bills or card lines and both act on them."""
    conn.execute("select pg_advisory_xact_lock(hashtext(current_schema()))")


def person_name(person_id: str | None) -> str:
    """A resident's name for labels such as Temporal summaries; the id when it is not known."""
    if not person_id:
        return "every resident"
    with session() as conn:
        row = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
    return row["name"] if row else person_id


def _reword_flags(conn: Connection) -> None:
    """Exceptions raised before the controlled vocabulary keep their text in the old everyday words ("The card paid ...
    no bill matches it"). Each is said again in the vocabulary (vocabulary.reword); the rest is untouched. Harmless to
    run again: text already in the vocabulary does not change. Data copied from an older database needs it."""
    from . import vocabulary
    for row in conn.execute("select id, detail from flags").fetchall():
        said = vocabulary.reword(row["detail"] or "")
        if said != row["detail"]:
            conn.execute("update flags set detail = ? where id = ?", (said, row["id"]))


def init() -> None:
    """Makes the schema and its tables when they are missing; harmless to run again (each process does at start)."""
    name = schema()
    with session() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('caretaker-init'))")  # app and worker start together
        conn.script(f'create schema if not exists "{name}"')
        conn.script(SCHEMA.read_text(encoding="utf-8"))
        _reword_flags(conn)
        # Card and account numbers were once covered with the word "[covered]"; now with dots, as banks show them.
        for table, column in (("card_lines", "description"), ("flags", "detail")):
            conn.execute(f"update {table} set {column} = replace({column}, '[covered]', '••••') "
                         f"where {column} like '%[covered]%'")


@contextmanager
def scratch_schema(prefix: str = "scratch") -> Iterator[str]:
    """A new empty schema for one test or eval run, used by every session inside the block and dropped after it."""
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    before = os.environ.get("DB_SCHEMA")
    os.environ["DB_SCHEMA"] = name
    try:
        yield name
    finally:
        if before is None:
            os.environ.pop("DB_SCHEMA", None)
        else:
            os.environ["DB_SCHEMA"] = before
        drop_schema(name)


def drop_schema(name: str) -> None:
    if not SCHEMA_NAME.fullmatch(name) or name == "public":
        raise ValueError("only a scratch schema is dropped")
    import psycopg

    for key in [k for k in _pools if k[1] == name]:
        with _pools_lock:
            pool = _pools.pop(key, None)
        if pool is not None:
            pool.close()
    with psycopg.connect(url(), autocommit=True, connect_timeout=10, **password()) as raw:
        raw.execute(f'drop schema if exists "{name}" cascade')
        # Its own graphs (app/graph.py names them <schema>_graph, and SAFE's <schema>_graph_safe), when the database
        # has the graph extension.
        if raw.execute("select to_regclass('ag_catalog.ag_graph') is not null").fetchone()[0]:
            for graph in (f"{name}_graph", f"{name}_graph_safe"):
                if raw.execute("select 1 from ag_catalog.ag_graph where name = %s", (graph,)).fetchone():
                    raw.execute("select ag_catalog.drop_graph(%s, true)", (graph,))
