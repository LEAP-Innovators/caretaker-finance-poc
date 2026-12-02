"""Fills an empty database with the seed data (seed/seed.json). Does nothing when people already exist."""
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
            conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents,
                            status, created_at) values (?, ?, ?, ?, ?, ?, ?, 'saved', ?)""",
                         (bill["id"], bill["person_id"], bill["caretaker_id"], bill["shop"], bill["bill_date"],
                          bill["total_cents"], bill["tax_cents"], f"{bill['bill_date']}T12:00:00+00:00"))
            for n, item in enumerate(bill["items"], 1):
                conn.execute("""insert into bill_items (id, bill_id, description, quantity, total_cents, category)
                                values (?, ?, ?, ?, ?, ?)""", (f"{bill['id']}_i{n}", bill["id"], item["description"],
                                                              item["quantity"], item["total_cents"], item["category"]))
    return len(data["bills"])
