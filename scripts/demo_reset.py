"""Puts the hosted demo back to the state its script starts from. Two steps, run in the app's container, with a restart
of the app between them (the Reset demo data workflow does all three):

    python -m scripts.demo_reset set-aside     moves the app's own tables into a schema of their own (kept_<time>) and
                                               makes new ones from the seed (the restart then reads the starting
                                               policies in again)
    python -m scripts.demo_reset build         imports every seed statement, records the Walmart receipt of Nov 14 for
                                               Agnes Ellis, picks the Great Clips receipt of Nov 12 for the Nov 12
                                               transaction, marks her Medical spending variance as reviewed, and
                                               checks the numbers the demo script expects

Nothing is deleted: what people did in the demo (receipts they scanned, reconciliations, chats, feedback, policies they
added) stays in the kept schema, and comes back with

    python -m scripts.demo_reset put-back kept_<time>     the data in use now is set aside the same way; restart after

`set-aside` refuses a database whose residents are not exactly the seed's made-up ones, so it can never run on real
data. Receipt photos and policy files in storage are left alone. `build` can run again: it skips what is already there.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from app import db, env

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seed"
PERSON, MONTH = "p_a", "2026-11"
# The Walmart receipt of Nov 14 ($52.73): the expense category of an item the reader gave none, as a person would
# pick it on the card.
WALMART = {"milk": "groceries", "bread": "groceries", "snack": "groceries", "ibuprofen": "pharmacy",
           "vitamin": "pharmacy", "paper towels": "household", "toothpaste": "personal care"}
# What the demo script starts from, for Agnes Ellis in November 2026: its "home screen must show" line.
EXPECTED = {"lines": 13, "matched": 10, "reconciled": 9, "card_cents": 45584, "reconciled_cents": 21713,
            "flags": ["amount_mismatch", "choose_match", "missing_receipt", "unusual_amount"], "receipts": 12,
            "balance_cents": 79416, "variances": [("pharmacy", 5690, 899)]}


def seed_people() -> dict[str, str]:
    return {p["id"]: p["name"] for p in json.loads((SEED / "seed.json").read_text(encoding="utf-8"))["people"]}


#: A kept schema's name: kept_ and the UTC time the data was set aside.
KEPT = re.compile("kept_[0-9]{8}t[0-9]{6}z")


def _connection():
    """A connection of its own, closed after use: the graph extension keeps what it knew of a graph in the session,
    and a pooled connection that dropped one fails on its next use ("protocol synchronization was lost")."""
    import psycopg

    return psycopg.connect(db.url(), autocommit=True, connect_timeout=10, **db.password())


def _tables(raw, schema: str) -> list[str]:
    return [row[0] for row in raw.execute(
        "select tablename from pg_tables where schemaname = %s and tableowner = current_user order by tablename",
        (schema,)).fetchall()]


def _move(raw, source: str, target: str) -> list[str]:
    """Every table of the app in `source` into `target`, rows, indexes and links between them included."""
    tables = _tables(raw, source)
    raw.execute(f'create schema if not exists "{target}"')
    for table in tables:
        raw.execute(f'alter table "{source}"."{table}" set schema "{target}"')
    return tables


def _new_kept_name(raw) -> str:
    while True:
        name = "kept_" + time.strftime("%Y%m%dt%H%M%Sz", time.gmtime())
        if not raw.execute("select 1 from pg_namespace where nspname = %s", (name,)).fetchone():
            return name
        time.sleep(1)


def _drop_graphs(raw) -> None:
    """The graphs are made from the tables (the app writes them again when it starts), so they are not kept."""
    if raw.execute("select to_regclass('ag_catalog.ag_graph') is not null").fetchone()[0]:
        from app import graph
        from app.safe import kgraph
        for name in ({graph.name(), kgraph.name()} if graph.on() else set()):
            if raw.execute("select 1 from ag_catalog.ag_graph where name = %s", (name,)).fetchone():
                raw.execute("select ag_catalog.drop_graph(%s, true)", (name,))


def set_aside() -> tuple[str, list[str]]:
    """Moves the app's tables out of its schema into a kept schema of their own. The kept schema's name and the tables
    moved. All of the tables or none: a failure part-way leaves the data where it was."""
    schema = db.schema()
    with _connection() as raw:
        with raw.transaction():
            if "people" in _tables(raw, schema):
                found = dict(raw.execute(f'select id, name from "{schema}".people').fetchall())
                if found and found != seed_people():
                    raise SystemExit("Stopped: the residents here are not the seed's made-up ones. Nothing was "
                                     "changed.")
            kept = _new_kept_name(raw)
            tables = _move(raw, schema, kept)
        _drop_graphs(raw)
    return kept, tables


def put_back(kept: str) -> str:
    """Brings the data in the kept schema back into use. The data in use until now is set aside the same way; its
    kept schema's name is returned."""
    if not KEPT.fullmatch(kept):
        raise SystemExit(f"Stopped: a kept schema's name looks like kept_20261209t031500z, not {kept}. Nothing was "
                         "changed.")
    schema = db.schema()
    with _connection() as raw:
        with raw.transaction():
            if "people" not in _tables(raw, kept):
                raise SystemExit(f"Stopped: {kept} holds no data of the app. Nothing was changed.")
            now_kept = _new_kept_name(raw)
            _move(raw, schema, now_kept)
            _move(raw, kept, schema)
            raw.execute(f'drop schema "{kept}"')  # empty now; this fails, and nothing changes, if it is not
        _drop_graphs(raw)
    return now_kept


def reseed() -> int:
    """The tables again, with the seed's residents, receipts, earlier months and opening balances: what the app does
    when it starts on an empty database. Done here too, so the app is never left without its tables if the restart
    that follows is late. The number of receipts loaded."""
    from app import seed_loader

    db.init()
    loaded = seed_loader.load_if_empty()
    seed_loader.load_history()
    seed_loader.load_balances()
    return loaded


class Hosted:
    """The app in this container, called as a signed-in person: the paths the page itself uses."""

    def __init__(self, base: str | None = None):
        import requests

        from app.login import COOKIE, signature
        # APP_URL: the app somewhere else than this container's own port (a developer's local copy).
        self.base = (base or os.environ.get("APP_URL") or "http://127.0.0.1:8080").rstrip("/")
        self.http = requests.Session()
        if os.environ.get("DEMO_SESSION_SECRET"):
            until = str(int(time.time()) + 3600)
            self.http.headers["Cookie"] = f"{COOKIE}={until}.{signature(until)}"

    def wait_until_ready(self, seconds: int = 180) -> None:
        """The app answers and is ready for people (it has just been restarted)."""
        import requests

        end = time.time() + seconds
        while True:
            try:
                if self.http.get(self.base + "/health/ready", timeout=10).status_code == 200:
                    return
            except requests.RequestException:
                pass
            if time.time() > end:
                raise SystemExit(f"Stopped: the app at {self.base} was not ready after {seconds} seconds")
            time.sleep(3)

    def get(self, path, **kwargs):
        import requests

        # The app closes a connection left idle for a few seconds, and a read sent as it closes fails once ("Remote
        # end closed connection without response"). A read changes nothing, so it is sent again; a change never is.
        try:
            return self.http.get(self.base + path, timeout=60, **kwargs)
        except requests.ConnectionError:
            return self.http.get(self.base + path, timeout=60, **kwargs)

    def post(self, path, **kwargs):
        return self.http.post(self.base + path, timeout=300, **kwargs)


def _ok(response):
    if response.status_code >= 400:
        raise SystemExit(f"Stopped: {response.request.method} {response.request.url} answered "
                         f"{response.status_code}: {response.text[:300]}")
    return response.json()


def build(http) -> dict:
    """The demo's starting state, made through the app's own API. Returns Agnes Ellis's November workspace."""
    people = {p["id"]: p for p in _ok(http.get("/people"))}
    if {key: p["name"] for key, p in people.items()} != seed_people():
        raise SystemExit("Stopped: the residents here are not the seed's. Wipe first, then start the app.")
    for path in sorted((SEED / "statements").glob("*.csv")):
        person_id, month = path.stem.rsplit("_", 1)
        imported = _ok(http.post("/reconcile/statements", headers={"X-Caller": people[person_id]["caretaker_id"]},
                                 data={"person_id": person_id, "month": month},
                                 files={"file": (path.name, path.read_bytes(), "text/csv")}))
        print(f"{people[person_id]['name']}, {month}: {imported.get('lines', '?')} transactions")
    as_caretaker = {"X-Caller": people[PERSON]["caretaker_id"]}
    workspace = f"/reconcile/workspace?person_id={PERSON}&month={MONTH}"

    receipts = _ok(http.get(f"/bills?person_id={PERSON}&month={MONTH}", headers=as_caretaker))
    if not any(b["shop"] == "Walmart" and b["total_cents"] == 5273 for b in receipts):
        photo = (SEED / "photos" / "demo_walmart_person_a.jpg").read_bytes()
        draft = _ok(http.post("/receipts/scan", headers=as_caretaker, data={"person_id": PERSON},
                              files={"photo": ("walmart-nov14.jpg", photo, "image/jpeg")}))
        if (draft["shop"], draft["bill_date"], draft["total_cents"]) != ("Walmart", "2026-11-14", 5273):
            raise SystemExit(f"Stopped: the Walmart receipt was read as {draft['shop']}, {draft['bill_date']}, "
                             f"{draft['total_cents']} cents")
        items = []
        for item in draft["items"]:
            said = " ".join((item.get("description") or "").lower().split())
            category = item.get("category") or next((c for word, c in WALMART.items() if word in said), None)
            if category is None:
                raise SystemExit(f"Stopped: no expense category is known for the item {item.get('description')!r}")
            items.append({**item, "category": category})
        saved = _ok(http.post(f"/receipts/{draft['draft_id']}/save", headers=as_caretaker,
                              json={"shop": draft["shop"], "bill_date": draft["bill_date"],
                                    "total_cents": draft["total_cents"], "tax_cents": draft["tax_cents"],
                                    "items": items}))
        print(f"Recorded the Walmart receipt of Nov 14: it reconciles {len(saved.get('matched_card_lines', []))} "
              "transaction")

    for flag in _ok(http.get(workspace, headers=as_caretaker))["flags"]:
        if flag["kind"] == "choose_match" and flag["line_date"] == "2026-11-12":
            pick = next(o for o in flag["options"] if o["bill_date"] == "2026-11-12")
            _ok(http.post(f"/reconcile/flags/{flag['id']}/choose", headers=as_caretaker,
                          json={"bill_id": pick["bill_id"]}))
            print("Picked the Great Clips receipt of Nov 12 for the Nov 12 transaction")

    # The demo script shows one spending variance, Pharmacy: the Medical one (the Millbrook Medical Supply receipt,
    # which stays open as an exception) was marked as reviewed before the demo.
    anomalies = f"/anomalies?person_id={PERSON}&month={MONTH}"
    if any(s["category"] == "medical" for s in _ok(http.get(anomalies, headers=as_caretaker))["spikes"]):
        _ok(http.post("/anomalies/spikes/clear", headers=as_caretaker,
                      json={"person_id": PERSON, "month": MONTH, "category": "medical"}))
        print("Marked the Medical spending variance as reviewed")

    space = _ok(http.get(workspace, headers=as_caretaker))
    found = {key: space[key] for key in ("lines", "matched", "reconciled", "card_cents", "reconciled_cents")}
    found["flags"] = sorted(f["kind"] for f in space["flags"])
    found["receipts"] = len(_ok(http.get(f"/bills?person_id={PERSON}&month={MONTH}", headers=as_caretaker)))
    found["balance_cents"] = _ok(http.get(f"/balance?person_id={PERSON}", headers=as_caretaker))["balance_cents"]
    found["variances"] = [(s["category"], s["cents"], s["usual_cents"])
                          for s in _ok(http.get(anomalies, headers=as_caretaker))["spikes"]]
    if found != EXPECTED:
        raise SystemExit(f"Stopped: Agnes Ellis's November is {found}, the demo script expects {EXPECTED}")
    print(f"Agnes Ellis, November 2026: {found['reconciled']} of {found['lines']} reconciled, "
          f"{len(found['flags'])} exceptions, {found['receipts']} receipts: as the demo script expects")
    return space


def policies_ready(http, wait_seconds: int = 240) -> list[str]:
    """The starting policies are read in after the app starts: waits until each one is ready, and names them."""
    end = time.time() + wait_seconds
    while True:
        documents = _ok(http.get("/safe/documents", headers={"X-Caller": "s_1"}))["documents"]
        if documents and all(d["status"] == "ready" for d in documents):
            return [d["title"] for d in documents]
        if time.time() > end or any(d["status"] == "failed" for d in documents):
            states = ", ".join(f"{d['title']}: {d['status']}" for d in documents) or "there are none"
            raise SystemExit(f"Stopped: the starting policies are not ready ({states}). Restart the app, then build "
                             "again.")
        time.sleep(2)


def main(argv: list[str]) -> None:
    env.load()
    if argv == ["set-aside"]:
        kept, tables = set_aside()
        print(f"Set aside {len(tables)} tables as {kept} and loaded the seed again ({reseed()} receipts). Restart the "
              f"app now: it reads the starting policies in again. To undo: put-back {kept}")
    elif argv[:1] == ["put-back"] and len(argv) == 2:
        now_kept = put_back(argv[1])
        print(f"{argv[1]} is in use again. What was in use until now is kept as {now_kept}. Restart the app now.")
    elif argv == ["build"]:
        http = Hosted()
        http.wait_until_ready()
        build(http)
        for title in policies_ready(http):
            print(f"Policy ready: {title}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
