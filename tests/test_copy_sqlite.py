"""The one-time copy from an app's earlier SQLite file into PostgreSQL (scripts/copy_sqlite_to_postgres.py): every row,
references kept, the saved order kept, and never twice."""
import json
import sqlite3

import pytest

from app import db
from scripts import copy_sqlite_to_postgres as copier


def snapshot() -> dict[str, list[dict]]:
    """Every table's rows, in the order they were saved where that is kept, without seq."""
    out = {}
    with db.session() as conn:
        for table in copier.TABLES:
            order = "seq" if table in copier.ORDERED else "1"
            rows = conn.execute(f"select * from {table} order by {order}").fetchall()
            key = (lambda r: r.get("seq") or 0) if table in copier.ORDERED else (lambda r: json.dumps(r, default=str))
            out[table] = [{k: v for k, v in r.items() if k != "seq"} for r in sorted(rows, key=key)]
    return out


def as_sqlite(data: dict[str, list[dict]], file) -> None:
    """The data as the earlier app kept it: one SQLite file, rows in the order they were saved."""
    conn = sqlite3.connect(file)
    for table, rows in data.items():
        with db.session() as pg:
            columns = copier._columns_postgres(pg, table)
        columns = [c for c in columns if c != "seq"]
        conn.execute(f"create table {table} ({', '.join(columns)})")
        conn.executemany(f"insert into {table} values ({', '.join('?' * len(columns))})",
                         [[row[c] for c in columns] for row in rows])
    conn.commit()
    conn.close()


def test_every_row_is_copied_once_with_its_order_and_references(client, tmp_path):
    with db.session() as conn:  # a copy that points at a bill saved after it, and two chats saved in turn
        late = conn.execute("select id from bills order by id desc limit 1").fetchone()["id"]
        first = conn.execute("select id from bills order by id limit 1").fetchone()["id"]
        conn.execute("update bills set duplicate_of = ? where id = ?", (late, first))
    for question in ("How much in November?", "And groceries?"):
        client.post("/chat", json={"question": question, "person_id": "p_a"}, headers={"X-Caller": "c_1"})
    before = snapshot()
    assert before["chats"] and before["bills"]
    file = tmp_path / "poc.db"
    as_sqlite(before, file)
    with db.scratch_schema("test_copy"):
        counts = copier.copy(file)
        assert counts["bills"] == len(before["bills"]) and counts["chats"] == len(before["chats"])
        after = snapshot()
        assert after == before
        with db.session() as conn:  # new rows still come after the copied ones
            conn.execute("""insert into conversations (id, caller_id, title, created_at, updated_at)
                            values ('cv_new', 'c_1', 'New', 'now', 'now')""")
            conn.execute("""insert into chats (id, conversation_id, question, answer, created_at)
                            values ('ch_new', 'cv_new', 'New?', 'Yes.', 'now')""")
            last = conn.execute("select id from chats order by seq desc limit 1").fetchone()["id"]
        assert last == "ch_new"
        with pytest.raises(copier.Refused):
            copier.copy(file)  # never twice


def test_a_missing_file_copies_nothing(fresh, tmp_path):
    assert copier.main([str(tmp_path / "none.db")]) == 1
