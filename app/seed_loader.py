"""Fills an empty database with the seed data (seed/seed.json), and adds the earlier months (seed/history.json).
A demo receipt gets its original photo when first opened (demo_photo)."""
from __future__ import annotations

import json
import os
import re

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
        conn.executemany("insert into caretakers (id, name) values (?, ?)",
                         [(c["id"], c["name"]) for c in data["caretakers"]])
        conn.executemany("insert into people (id, name, caretaker_id, fund_type) values (?, ?, ?, ?)",
                         [(p["id"], p["name"], p["caretaker_id"], p["fund_type"]) for p in data["people"]])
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


def demo_bill(bill_id: str) -> dict | None:
    """The demo receipt with this id as the seed printed it (seed/seed.json or seed/history.json), or None."""
    for file in (seed_file(), history_file()):
        if file.exists():
            for bill in json.loads(file.read_text(encoding="utf-8"))["bills"]:
                if bill["id"] == bill_id:
                    return bill
    return None


def demo_photo(bill_id: str) -> bytes | None:
    """The original photo of a demo receipt: the seed's own photo of it when there is one (the labelled photos the
    reader evals read), else its printed lines drawn the same way. None for any receipt that is not a demo one: a
    scanned receipt keeps the photo it was scanned from, and no photo is ever made up for it."""
    bill = demo_bill(bill_id)
    if bill is None:
        return None
    # The file name comes from the seed's own id, never from the request, and only in the seed's shape (b_0001).
    own = bill["id"]
    if re.fullmatch(r"b_\d{4}", own):
        folder = db.path("SEED_PHOTOS", "seed/photos").resolve()
        kept = (folder / f"labelled_{own}.jpg").resolve()
        if kept.parent == folder and kept.exists():
            return kept.read_bytes()
    from .receipts.printed import lines, photo
    return photo(lines(bill))
