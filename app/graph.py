"""The graph: who looks after whom, their bills, shops, categories, card lines, matches and flags, in Neo4j.

The SQLite database stays the record, and every amount an answer gives comes from it. The graph is a copy shaped for
questions that follow links ("which shops does Agnes Ellis use for medicine?", "which bills explain this flag?") and for
GraphRAG. It is filled by the graph.sync step (app/flows): the whole graph when the app starts, and one person's part
after each saved bill. A sync writes with MERGE, so running it again changes nothing.

    NEO4J_URI        bolt://localhost:7687 (docker compose starts Neo4j). Not set: no graph; nothing else changes.
    NEO4J_USER       neo4j
    NEO4J_PASSWORD   in .env (scripts.local_env makes it)

Nodes and links (amounts in whole cents, dates YYYY-MM-DD, as in the database):
    (Caretaker {id, name})   -[:LOOKS_AFTER]->  (Person {id, name, fund_type})
    (Person)   -[:HAS_BILL]->  (Bill {id, date, month, shop, total_cents, tax_cents})  -[:AT]->  (Shop {key, name})
    (Bill)     -[:HAS_ITEM]->  (Item {id, description, quantity, total_cents})  -[:IN]->  (Category {name})
    (Person)   -[:PAID]->      (CardLine {id, date, description, amount_cents})  -[:AT]->  (Shop)
    (CardLine) -[:MATCHES {method}]-> (Bill)
    (Flag {id, kind, status, detail, created_at})  -[:ON]->  (Bill) and/or (CardLine)

Reading it (for the Summarizer): `graph.query(cypher, people=caller.people, ...)` runs a read-only query. Every query
must keep to the caller's people: start from `(p:Person) WHERE $people IS NULL OR p.id IN $people`.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any

from . import db
from .receipts.names import shop_key


class GraphOff(Exception):
    """No graph set up ("graph_off") or it did not answer ("graph_unavailable")."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


_driver = None
_one_sync = threading.Lock()  # a sync reads and writes as one: an older read never lands after a newer one


def on() -> bool:
    return bool(os.environ.get("NEO4J_URI", "").strip())


def driver():
    global _driver
    if not on():
        raise GraphOff("graph_off")
    if _driver is None:
        from neo4j import GraphDatabase
        _driver = GraphDatabase.driver(os.environ["NEO4J_URI"].strip(),
                                       auth=(os.environ.get("NEO4J_USER", "neo4j").strip() or "neo4j",
                                             os.environ.get("NEO4J_PASSWORD", "")),
                                       connection_timeout=5, max_transaction_retry_time=10,
                                       liveness_check_timeout=0,
                                       notifications_min_severity="OFF")
    return _driver


def forget() -> None:
    global _driver, _keys_made
    if _driver is not None:
        _driver.close()
    _driver = None
    _keys_made = False


_keys_made = False


def _make_keys(session) -> None:
    """One node per id (per key for shops, per name for categories). Made once per connection."""
    global _keys_made
    if not _keys_made:
        for label, key in KEYS:
            session.run(f"CREATE CONSTRAINT {label.lower()}_{key} IF NOT EXISTS "
                        f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE").consume()
        _keys_made = True


def _key(shop: str | None) -> str | None:
    if not shop or not shop.strip():
        return None
    return shop_key(shop) or shop.strip().lower()


def rows(conn, person_id: str | None = None) -> dict[str, list[dict]]:
    """What the graph should hold, read from the database: everyone, or one person's part."""
    person = "and p.id = ?" if person_id else ""
    args = (person_id,) if person_id else ()
    people = conn.execute(f"""select p.id, p.name, p.fund_type, p.caretaker_id, c.name as caretaker
                              from people p join caretakers c on c.id = p.caretaker_id where 1 = 1 {person}""",
                          args).fetchall()
    bills = conn.execute(f"""select b.id, b.person_id, b.shop, b.bill_date, b.total_cents, b.tax_cents from bills b
                             join people p on p.id = b.person_id where b.status = 'saved' {person}""", args).fetchall()
    items = conn.execute(f"""select i.id, i.bill_id, i.description, i.quantity, i.total_cents, i.category
                             from bill_items i join bills b on b.id = i.bill_id join people p on p.id = b.person_id
                             where b.status = 'saved' {person}""", args).fetchall()
    lines = conn.execute(f"""select l.id, l.person_id, l.line_date, l.description, l.amount_cents from card_lines l
                             join people p on p.id = l.person_id where 1 = 1 {person}""", args).fetchall()
    matches = conn.execute(f"""select m.card_line_id, m.bill_id, m.method from matches m
                               join card_lines l on l.id = m.card_line_id join people p on p.id = l.person_id
                               where 1 = 1 {person}""", args).fetchall()
    flags = conn.execute(f"""select f.id, f.kind, f.status, f.detail, f.created_at, f.bill_id, f.card_line_id
                             from flags f left join bills b on b.id = f.bill_id
                             left join card_lines l on l.id = f.card_line_id
                             join people p on p.id = coalesce(b.person_id, l.person_id) where 1 = 1 {person}""",
                         args).fetchall()
    caretakers = {(p["caretaker_id"], p["caretaker"]) for p in people}
    return {
        "caretakers": [{"id": cid, "name": name} for cid, name in sorted(caretakers)],
        "people": people,
        "bills": [{**b, "month": b["bill_date"][:7], "shop_key": _key(b["shop"])} for b in bills],
        "items": items,
        "lines": [{**l, "shop_key": _key(l["description"])} for l in lines],
        "matches": matches,
        "flags": flags,
    }


# One MERGE statement per kind of row, run in this order inside one transaction.
WRITES: list[tuple[str, str]] = [
    ("caretakers", "UNWIND $rows AS r MERGE (c:Caretaker {id: r.id}) SET c.name = r.name"),
    ("people", """UNWIND $rows AS r MERGE (p:Person {id: r.id}) SET p.name = r.name, p.fund_type = r.fund_type
                  WITH p, r MERGE (c:Caretaker {id: r.caretaker_id}) MERGE (c)-[:LOOKS_AFTER]->(p)"""),
    ("bills", """UNWIND $rows AS r MERGE (b:Bill {id: r.id})
                 SET b.date = r.bill_date, b.month = r.month, b.shop = r.shop, b.total_cents = r.total_cents,
                     b.tax_cents = r.tax_cents
                 WITH b, r MATCH (p:Person {id: r.person_id}) MERGE (p)-[:HAS_BILL]->(b)
                 WITH b, r WHERE r.shop_key IS NOT NULL
                 MERGE (s:Shop {key: r.shop_key}) ON CREATE SET s.name = r.shop MERGE (b)-[:AT]->(s)"""),
    ("items", """UNWIND $rows AS r MERGE (i:Item {id: r.id})
                 SET i.description = r.description, i.quantity = r.quantity, i.total_cents = r.total_cents
                 WITH i, r MATCH (b:Bill {id: r.bill_id}) MERGE (b)-[:HAS_ITEM]->(i)
                 WITH i, r MERGE (c:Category {name: r.category}) MERGE (i)-[:IN]->(c)"""),
    ("lines", """UNWIND $rows AS r MERGE (l:CardLine {id: r.id})
                 SET l.date = r.line_date, l.description = r.description, l.amount_cents = r.amount_cents
                 WITH l, r MATCH (p:Person {id: r.person_id}) MERGE (p)-[:PAID]->(l)
                 WITH l, r WHERE r.shop_key IS NOT NULL
                 MERGE (s:Shop {key: r.shop_key}) ON CREATE SET s.name = r.description MERGE (l)-[:AT]->(s)"""),
    ("matches", """UNWIND $rows AS r MATCH (l:CardLine {id: r.card_line_id}), (b:Bill {id: r.bill_id})
                   MERGE (l)-[m:MATCHES]->(b) SET m.method = r.method"""),
    ("flags", """UNWIND $rows AS r MERGE (f:Flag {id: r.id})
                 SET f.kind = r.kind, f.status = r.status, f.detail = r.detail, f.created_at = r.created_at
                 WITH f, r OPTIONAL MATCH (b:Bill {id: r.bill_id})
                 FOREACH (_ IN CASE WHEN b IS NULL THEN [] ELSE [1] END | MERGE (f)-[:ON]->(b))
                 WITH f, r OPTIONAL MATCH (l:CardLine {id: r.card_line_id})
                 FOREACH (_ IN CASE WHEN l IS NULL THEN [] ELSE [1] END | MERGE (f)-[:ON]->(l))"""),
]

# A full sync also takes out what the database no longer has (after data/ is reset, say), so the chat never reads
# an old flag or bill. Flags first, then what they point at. Shops and categories are shared names and stay.
PRUNES: list[tuple[str, str]] = [
    ("flags", "MATCH (n:Flag) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("items", "MATCH (n:Item) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("bills", "MATCH (n:Bill) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("lines", "MATCH (n:CardLine) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("people", "MATCH (n:Person) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("caretakers", "MATCH (n:Caretaker) WHERE NOT n.id IN $ids DETACH DELETE n"),
]
UNMATCH = """MATCH (l:CardLine)-[m:MATCHES]->(b:Bill) WHERE NOT (l.id + ' ' + b.id) IN $pairs DELETE m"""


KEYS = [("Caretaker", "id"), ("Person", "id"), ("Bill", "id"), ("Item", "id"), ("Shop", "key"), ("Category", "name"),  # vocabulary-ok: graph labels
        ("CardLine", "id"), ("Flag", "id")]  # vocabulary-ok: graph labels


def sync(person_id: str | None = None) -> dict[str, int]:
    """Writes everyone (or one person's part) into the graph. Returns how many rows of each kind were written.
    A full sync (no person) also removes what the database no longer has; one person's sync only adds and updates.

    One sync at a time in this process, each reading the database only once it may write, so a sync that read the
    database earlier can never write over a later one (the worker is the only writer)."""
    from neo4j.exceptions import Neo4jError, DriverError

    if not on():
        raise GraphOff("graph_off")
    with _one_sync:
        with db.session() as conn:
            found = rows(conn, person_id)

        def write(tx):
            if person_id is None:
                for kind, statement in PRUNES:
                    tx.run(statement, ids=[row["id"] for row in found[kind]]).consume()
                tx.run(UNMATCH, pairs=[f"{m['card_line_id']} {m['bill_id']}" for m in found["matches"]]).consume()
            for kind, statement in WRITES:
                if found[kind]:
                    tx.run(statement, rows=found[kind]).consume()

        try:
            with driver().session() as session:
                _make_keys(session)
                session.execute_write(write)
        except (Neo4jError, DriverError, OSError):
            forget()
            raise GraphOff("graph_unavailable") from None
    return {kind: len(found[kind]) for kind, _ in WRITES}


RESTING_SECONDS = 30
_resting_until = 0.0  # after the graph fails to answer, reads skip it for a while instead of each waiting for it


def query(cypher: str, *, people: frozenset[str] | None, **params: Any) -> list[dict]:
    """A read-only query. `people` is the caller's people (None: everyone) and is passed as $people.

    A graph that did not answer is left alone for RESTING_SECONDS: the page's figures never wait on it again and again
    (one wait of up to 15 s, not one per request)."""
    global _resting_until
    from neo4j import READ_ACCESS
    from neo4j.exceptions import Neo4jError, DriverError
    if "$people" not in cypher:
        raise ValueError("every graph query keeps to the caller's people: use $people")
    if time.monotonic() < _resting_until:
        raise GraphOff("graph_unavailable")
    try:
        with driver().session(default_access_mode=READ_ACCESS) as session:
            result = session.execute_read(lambda tx: tx.run(cypher, people=None if people is None else sorted(people),
                                                            **params).data())
    except (Neo4jError, DriverError, OSError):
        forget()
        _resting_until = time.monotonic() + RESTING_SECONDS
        raise GraphOff("graph_unavailable") from None
    return result
