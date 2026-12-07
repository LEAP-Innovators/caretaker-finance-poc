"""Copies an app's data from its earlier SQLite file into PostgreSQL, once, before the app first starts on it.

    DATABASE_URL=... python -m scripts.copy_sqlite_to_postgres /path/to/poc.db

Makes the tables (app/db.py) when they are missing and copies every row of every table the file has, in an order that
keeps each reference valid. Receipts, their items and chats keep the order they were saved in (SQLite's row order).
It refuses when any of those tables in PostgreSQL already holds a row, so it can never copy twice or mix two
databases; nothing is written then. Prints how many rows each table got, never a value. The graph is not copied: the
app writes it again from the tables when it starts.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

# Every table, parents before children. (bills.duplicate_of points at another bill: set after all bills are in.)
TABLES = ("caretakers", "people", "balances", "bills", "drafts", "bill_items", "statements", "card_lines",
          "item_vectors", "matches", "flags", "conversations", "chats", "feedback", "pending_work", "spike_reviews",
          "flag_reviews")
ORDERED = {"bills", "bill_items", "chats"}  # their SQLite row order becomes seq


class Refused(Exception):
    pass


def _columns_sqlite(source: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in source.execute(f"pragma table_info({table})")]


def _columns_postgres(conn, table: str) -> list[str]:
    return [row["column_name"] for row in conn.execute(
        """select column_name from information_schema.columns where table_schema = current_schema()
           and table_name = ? order by ordinal_position""", (table,)).fetchall()]


def copy(file: Path) -> dict[str, int]:
    """Rows copied per table. Raises Refused when PostgreSQL already holds data, FileNotFoundError without the file."""
    from app import db

    if not file.is_file():
        raise FileNotFoundError(str(file))
    db.init()
    source = sqlite3.connect(f"file:{file.as_posix()}?mode=ro", uri=True)
    try:
        have = {row[0] for row in source.execute("select name from sqlite_master where type = 'table'")}
        counts: dict[str, int] = {}
        with db.session() as conn:
            db.write_lock(conn)
            full = [t for t in TABLES if conn.execute(f"select 1 from {t} limit 1").fetchone()]
            if full:
                raise Refused("PostgreSQL already holds rows in: " + ", ".join(full))
            for table in TABLES:
                if table not in have:
                    continue
                target = set(_columns_postgres(conn, table))
                columns = [c for c in _columns_sqlite(source, table) if c in target]
                picked = ", ".join(columns + (["rowid"] if table in ORDERED else []))
                rows = source.execute(f"select {picked} from {table}"
                                      + (" order by rowid" if table in ORDERED else "")).fetchall()
                names = columns + (["seq"] if table in ORDERED else [])
                later = []
                if table == "bills" and "duplicate_of" in columns:  # copies after the bills they copy
                    at = columns.index("duplicate_of")
                    later = [(row[at], row[columns.index("id")]) for row in rows if row[at] is not None]
                    rows = [tuple(None if n == at else value for n, value in enumerate(row)) for row in rows]
                if rows:
                    marks = ", ".join("?" * len(names))
                    conn.executemany(f"insert into {table} ({', '.join(names)}) values ({marks})", rows)
                for original, bill_id in later:
                    conn.execute("update bills set duplicate_of = ? where id = ?", (original, bill_id))
                if table in ORDERED:  # new rows are numbered after the copied ones
                    conn.execute(f"""select setval(pg_get_serial_sequence('{table}', 'seq'),
                                     coalesce((select max(seq) from {table}), 0) + 1, false)""")
                counts[table] = len(rows)
        db.init()  # the stored text in today's words (vocabulary), as on any start
        return counts
    finally:
        source.close()


def main(argv: list[str]) -> int:
    from app import env

    if len(argv) != 1:
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    env.load()
    try:
        counts = copy(Path(argv[0]))
    except (Refused, FileNotFoundError) as error:
        print(f"Nothing copied: {error}")
        return 1
    for table, n in counts.items():
        print(f"{table:<15} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
