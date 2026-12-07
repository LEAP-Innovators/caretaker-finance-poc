"""Fills an empty database with the seed data (seed/seed.json), and adds the earlier months (seed/history.json)."""
from __future__ import annotations

import json
import os

from . import db


def seed_file():
    return db.path("SEED_FILE", "seed/seed.json")


def load_if_empty() -> int:
    """The number of bills loaded (0 when the database already had people)."""
    if os.environ.get("SKIP_SEED") == "1":
        return 0
    data = json.loads(seed_file().read_text(encoding="utf-8"))
    with db.session() as conn:
        if conn.execute("select count(*) as n from people").fetchone()["n"]:
            return 0
        conn.executemany("insert into caretakers (id, name) values (:id, :name)", data["caretakers"])
        conn.executemany("insert into people (id, name, caretaker_id, fund_type) values (:id, :name, :caretaker_id, "
                         ":fund_type)", data["people"])
        for bill in data["bills"]:
            _insert(conn, bill)
    return len(data["bills"])


def _insert(conn, bill: dict) -> None:
    conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents,
                    status, created_at) values (?, ?, ?, ?, ?, ?, ?, 'saved', ?)""",
                 (bill["id"], bill["person_id"], bill["caretaker_id"], bill["shop"], bill["bill_date"],
                  bill["total_cents"], bill["tax_cents"], f"{bill['bill_date']}T12:00:00+00:00"))
    for n, item in enumerate(bill["items"], 1):
        conn.execute("""insert into bill_items (id, bill_id, description, quantity, total_cents, category)
                        values (?, ?, ?, ?, ?, ?)""", (f"{bill['id']}_i{n}", bill["id"], item["description"],
                                                      item["quantity"], item["total_cents"], item["category"]))


def history_file():
    return db.path("HISTORY_FILE", "seed/history.json")


def load_history() -> int:
    """Adds the earlier months (seed/history.json) that are not in the database yet, also to a database seeded
    before they existed. Only for people the database has. The number of bills added."""
    if os.environ.get("SKIP_SEED") == "1" or not history_file().exists():
        return 0
    data = json.loads(history_file().read_text(encoding="utf-8"))
    added = 0
    with db.session() as conn:
        people = {r["id"] for r in conn.execute("select id from people").fetchall()}
        for bill in data["bills"]:
            if bill["person_id"] in people and not conn.execute("select 1 from bills where id = ?",
                                                                (bill["id"],)).fetchone():
                _insert(conn, bill)
                added += 1
    return added


def balances_file():
    return db.path("BALANCES_FILE", "seed/balances.json")


def load_balances() -> int:
    """Gives each resident the demo's opening balance (seed/balances.json) where the database has none yet, also in
    a database seeded before balances existed. A balance already recorded is never changed. The number added."""
    if os.environ.get("SKIP_SEED") == "1" or not balances_file().exists():
        return 0
    data = json.loads(balances_file().read_text(encoding="utf-8"))
    added = 0
    with db.session() as conn:
        people = {r["id"] for r in conn.execute("select id from people").fetchall()}
        have = {r["person_id"] for r in conn.execute("select person_id from balances").fetchall()}
        for person_id, cents in data["people"].items():
            if person_id in people and person_id not in have:
                conn.execute("insert into balances (person_id, opening_cents, opening_date) values (?, ?, ?)",
                             (person_id, cents, data["opening_date"]))
                added += 1
    return added
