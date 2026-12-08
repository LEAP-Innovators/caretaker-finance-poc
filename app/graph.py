"""The graph: who looks after whom, their bills, shops, categories, card lines, matches and flags, in PostgreSQL with
Apache AGE, in the same database as the record (app/db.py).

The tables stay the record, and every amount an answer gives comes from them. The graph is a copy shaped for
questions that follow links ("which shops does Agnes Ellis use for medicine?", "which bills explain this flag?") and for
GraphRAG. It is filled by the graph.sync step (app/flows): the whole graph when the app starts, and one person's part
after each saved bill. A sync writes with MERGE, so running it again changes nothing.

    GRAPH_NAME   the graph's name in the database (the image sets caretaker_graph). Not set: no graph; nothing else
                 changes. A scratch schema (tests, evals) gets a graph of its own, <schema>_graph.

The database needs the age extension (Azure Database for PostgreSQL: allow AGE in azure.extensions and
shared_preload_libraries; the local database in docker compose has it). The first sync makes the graph.

Nodes and links (amounts in whole cents, dates YYYY-MM-DD, as in the database):
    (Caretaker {id, name})   -[:LOOKS_AFTER]->  (Person {id, name, fund_type})
    (Person)   -[:HAS_BILL]->  (Bill {id, date, month, shop, total_cents, tax_cents})  -[:AT]->  (Shop {key, name})
    (Bill)     -[:HAS_ITEM]->  (Item {id, description, quantity, total_cents})  -[:IN]->  (Category {name})
    (Person)   -[:PAID]->      (CardLine {id, date, description, amount_cents})  -[:AT]->  (Shop)
    (CardLine) -[:MATCHES {method}]-> (Bill)
    (Flag {id, kind, status, detail, created_at})  -[:ON]->  (Bill) and/or (CardLine)

Reading it (for the Summarizer): `graph.query(cypher, columns, people=caller.people, ...)` runs a read-only query and
returns one dict per row, keyed by `columns` (the names after RETURN, in order). Every query must keep to the caller's
people: start from `(p:Person) WHERE $people IS NULL OR p.id IN $people`. To sort, name the values in a WITH first
(AGE sorts only by names a WITH gave): `WITH s.name AS shop, count(b) AS n RETURN shop, n ORDER BY n DESC`.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

from . import db
from .receipts.names import shop_key

log = logging.getLogger("caretaker.graph")


def _why(error) -> str:
    """What the database refused, for the log: its error code and first line, never a row's values."""
    diag = getattr(error, "diag", None)
    return f"{getattr(error, 'sqlstate', None) or type(error).__name__}: {getattr(diag, 'message_primary', None) or ''}"


class GraphOff(Exception):
    """No graph set up ("graph_off") or it did not answer ("graph_unavailable")."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


NAME = re.compile(r"[a-z_][a-z0-9_]{2,62}")
COLUMN = re.compile(r"[a-z_][a-z0-9_]*")
_made: set[str] = set()  # graphs known to exist, so each is checked once per process


def on() -> bool:
    return bool(os.environ.get("GRAPH_NAME", "").strip())


def name() -> str:
    """The graph's name: GRAPH_NAME, or <schema>_graph in a scratch schema."""
    base = os.environ.get("GRAPH_NAME", "").strip().lower()
    if not base:
        raise GraphOff("graph_off")
    schema = db.schema()
    chosen = base if schema == "public" else f"{schema}_graph"
    if not NAME.fullmatch(chosen):
        raise GraphOff("graph_off")
    return chosen


def forget() -> None:
    """Nothing to close: the graph uses the database's own connections. Kept so a stop can say so."""
    _made.clear()


def _key(shop: str | None) -> str | None:
    if not shop or not shop.strip():
        return None
    return shop_key(shop) or shop.strip().lower()


def _agtype(text: Any) -> Any:
    """A value AGE returned (agtype text) as plain Python: strings, numbers, lists, maps, None."""
    if text is None:
        return None
    return json.loads(re.sub(r"::(vertex|edge|path)\b", "", str(text)))


def _cypher(conn, statement: str, params: dict | None = None, columns: tuple[str, ...] = ("done",),
            graph: str | None = None) -> list[dict]:
    """One Cypher statement on the graph (or on `graph`, another graph in the database, such as SAFE's), in the
    connection's transaction. The graph's name and the column names are checked plain names; values only ever travel
    as the parameter map."""
    graph = graph or name()
    if not NAME.fullmatch(graph):
        raise ValueError("a graph's name is a plain lower-case name")
    if not all(COLUMN.fullmatch(c) for c in columns):
        raise ValueError("graph columns are plain lower-case names")
    if "$$" in statement:
        raise ValueError("a graph statement never holds $$")
    shape = ", ".join(f"{c} ag_catalog.agtype" for c in columns)
    sql = f"select * from ag_catalog.cypher('{graph}', $${statement}$$, %s) as ({shape})"
    rows = conn.raw.execute(sql, (json.dumps(params or {}),)).fetchall()
    return [{c: _agtype(row[c]) for c in columns} for row in rows]


def _ensure(conn, graph: str | None = None) -> None:
    """The graph (or `graph`) exists (made the first time; the age extension too, where this user may make it)."""
    graph = graph or name()
    if graph in _made:
        return
    if not conn.execute("select 1 from pg_extension where extname = 'age'").fetchone():
        conn.script("create extension if not exists age")
    if not conn.execute("select 1 from ag_catalog.ag_graph where name = ?", (graph,)).fetchone():
        conn.execute("select ag_catalog.create_graph(cast(? as name))", (graph,))
    _made.add(graph)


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
    bills = [{**b, "month": b["bill_date"][:7], "shop_key": _key(b["shop"])} for b in bills]
    lines = [{**l, "shop_key": _key(l["description"])} for l in lines]
    shops: dict[str, str] = {}  # each shop once, named as first seen (a bill's name before a card line's)
    for row, said in [(b, b["shop"]) for b in bills] + [(l, l["description"]) for l in lines]:
        if row["shop_key"]:
            shops.setdefault(row["shop_key"], said)
    return {
        "caretakers": [{"id": cid, "name": name_} for cid, name_ in sorted(caretakers)],
        "people": people,
        "bills": bills,
        "items": items,
        "lines": lines,
        "matches": matches,
        "flags": flags,
        "shops": [{"key": key, "name": said} for key, said in sorted(shops.items())],
        "bill_shops": [{"id": b["id"], "key": b["shop_key"]} for b in bills if b["shop_key"]],
        "line_shops": [{"id": l["id"], "key": l["shop_key"]} for l in lines if l["shop_key"]],
        "flag_bills": [{"id": f["id"], "to": f["bill_id"]} for f in flags if f["bill_id"]],
        "flag_lines": [{"id": f["id"], "to": f["card_line_id"]} for f in flags if f["card_line_id"]],
    }


# One MERGE statement per kind of row, run in this order inside one transaction. (AGE has no ON CREATE SET or
# FOREACH: shops are written once each before the links to them, and a flag's links are their own rows.)
WRITES: list[tuple[str, str]] = [
    ("caretakers", "UNWIND $rows AS r MERGE (c:Caretaker {id: r.id}) SET c.name = r.name"),
    ("people", """UNWIND $rows AS r MERGE (p:Person {id: r.id}) SET p.name = r.name, p.fund_type = r.fund_type
                  WITH p, r MERGE (c:Caretaker {id: r.caretaker_id}) MERGE (c)-[:LOOKS_AFTER]->(p)"""),
    ("shops", "UNWIND $rows AS r MERGE (s:Shop {key: r.key}) SET s.name = coalesce(s.name, r.name)"),
    ("bills", """UNWIND $rows AS r MERGE (b:Bill {id: r.id})
                 SET b.date = r.bill_date, b.month = r.month, b.shop = r.shop, b.total_cents = r.total_cents,
                     b.tax_cents = r.tax_cents
                 WITH b, r MATCH (p:Person {id: r.person_id}) MERGE (p)-[:HAS_BILL]->(b)"""),
    ("bill_shops", "UNWIND $rows AS r MATCH (b:Bill {id: r.id}), (s:Shop {key: r.key}) MERGE (b)-[:AT]->(s)"),
    ("items", """UNWIND $rows AS r MERGE (i:Item {id: r.id})
                 SET i.description = r.description, i.quantity = r.quantity, i.total_cents = r.total_cents
                 WITH i, r MATCH (b:Bill {id: r.bill_id}) MERGE (b)-[:HAS_ITEM]->(i)
                 WITH i, r MERGE (c:Category {name: r.category}) MERGE (i)-[:IN]->(c)"""),
    ("lines", """UNWIND $rows AS r MERGE (l:CardLine {id: r.id})
                 SET l.date = r.line_date, l.description = r.description, l.amount_cents = r.amount_cents
                 WITH l, r MATCH (p:Person {id: r.person_id}) MERGE (p)-[:PAID]->(l)"""),
    ("line_shops", "UNWIND $rows AS r MATCH (l:CardLine {id: r.id}), (s:Shop {key: r.key}) MERGE (l)-[:AT]->(s)"),
    ("matches", """UNWIND $rows AS r MATCH (l:CardLine {id: r.card_line_id}), (b:Bill {id: r.bill_id})
                   MERGE (l)-[m:MATCHES]->(b) SET m.method = r.method"""),
    ("flags", """UNWIND $rows AS r MERGE (f:Flag {id: r.id})
                 SET f.kind = r.kind, f.status = r.status, f.detail = r.detail, f.created_at = r.created_at"""),
    ("flag_bills", "UNWIND $rows AS r MATCH (f:Flag {id: r.id}), (b:Bill {id: r.to}) MERGE (f)-[:ON]->(b)"),
    ("flag_lines", "UNWIND $rows AS r MATCH (f:Flag {id: r.id}), (l:CardLine {id: r.to}) MERGE (f)-[:ON]->(l)"),
]

# A full sync also takes out what the database no longer has, so the chat never reads an old flag or bill. Flags
# first, then what they point at. Shops and categories are shared names and stay.
PRUNES: list[tuple[str, str]] = [
    ("flags", "MATCH (n:Flag) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("items", "MATCH (n:Item) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("bills", "MATCH (n:Bill) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("lines", "MATCH (n:CardLine) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("people", "MATCH (n:Person) WHERE NOT n.id IN $ids DETACH DELETE n"),
    ("caretakers", "MATCH (n:Caretaker) WHERE NOT n.id IN $ids DETACH DELETE n"),
]
UNMATCH = """MATCH (l:CardLine)-[m:MATCHES]->(b:Bill) WHERE NOT (l.id + ' ' + b.id) IN $pairs DELETE m"""
SHOWN = ("caretakers", "people", "bills", "items", "lines", "matches", "flags")  # what a sync reports


def sync(person_id: str | None = None) -> dict[str, int]:
    """Writes everyone (or one person's part) into the graph. Returns how many rows of each kind were written.
    A full sync (no person) also removes what the database no longer has; one person's sync only adds and updates.

    One sync at a time across every process (a lock in the database), each reading the tables only once it holds the
    lock and in the same transaction as its writes, so an older read never lands after a newer one."""
    import psycopg

    if not on():
        raise GraphOff("graph_off")
    try:
        with db.session() as conn:
            conn.execute("select pg_advisory_xact_lock(hashtext(cast(? as text)))", (f"graph:{name()}",))
            _ensure(conn)
            found = rows(conn, person_id)
            if person_id is None:
                for kind, statement in PRUNES:
                    _cypher(conn, statement, {"ids": [row["id"] for row in found[kind]]})
                _cypher(conn, UNMATCH, {"pairs": [f"{m['card_line_id']} {m['bill_id']}" for m in found["matches"]]})
            for kind, statement in WRITES:
                if found[kind]:
                    _cypher(conn, statement, {"rows": found[kind]})
    except psycopg.Error as error:
        _made.clear()
        log.warning("Graph not written (%s)", _why(error))
        raise GraphOff("graph_unavailable") from None
    return {kind: len(found[kind]) for kind in SHOWN}


RESTING_SECONDS = 30
_resting_until = 0.0  # after the graph fails to answer, reads skip it for a while instead of each waiting for it


def query(cypher: str, columns: tuple[str, ...], *, people: frozenset[str] | None, **params: Any) -> list[dict]:
    """A read-only query. `columns`: the names it returns, in order. `people` is the caller's people (None: everyone)
    and is passed as $people.

    A graph that did not answer is left alone for RESTING_SECONDS: the page's figures never wait on it again and again
    (one wait, not one per request)."""
    global _resting_until
    import psycopg

    if "$people" not in cypher:
        raise ValueError("every graph query keeps to the caller's people: use $people")
    if not on():
        raise GraphOff("graph_off")
    if time.monotonic() < _resting_until:
        raise GraphOff("graph_unavailable")
    try:
        with db.session() as conn:
            conn.execute("set transaction read only")
            conn.execute("set local statement_timeout = 15000")
            if name() not in _made and not conn.execute("select 1 from ag_catalog.ag_graph where name = ?",
                                                        (name(),)).fetchone():
                return []  # not synced yet: nothing on it
            return _cypher(conn, cypher, {**params, "people": None if people is None else sorted(people)},
                           tuple(columns))
    except psycopg.Error as error:
        _resting_until = time.monotonic() + RESTING_SECONDS
        log.warning("Graph did not answer (%s)", _why(error))
        raise GraphOff("graph_unavailable") from None
