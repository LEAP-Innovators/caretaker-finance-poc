"""SAFE's knowledge graph: the policy documents, their sections, the rules they state, what the rules are about and
what the sections name, in Apache AGE next to the finance graph (app/graph.py), as a graph of its own.

    (Document {id, short, title, scope, owner}) -[:HAS]-> (Section {id, ref, title, page, document})
    (Section) -[:STATES]-> (Rule {id, kind, statement, amount_cents, scope, owner}) -[:ABOUT]-> (Topic {name})
    (Section) -[:MENTIONS]-> (Term {name})
    (Rule {scope: 'user'}) -[:CONFLICTS_WITH {why}]-> (Rule {scope: 'company'})

The tables (safe_*) stay the record; the graph is for following links when answering (GraphRAG: the sections a
question finds lead, through shared topics and terms, to the other sections that bear on it). It is written per
document after each reading, so writing one again changes nothing. Its name is the finance graph's plus "_safe";
with GRAPH_NAME not set there is no graph, and answers use the sections found by meaning and words alone.
"""
from __future__ import annotations

import json

from .. import db, graph

DOCUMENT_WRITES: list[tuple[str, str]] = [
    ("document", """UNWIND $rows AS r MERGE (d:Document {id: r.id})
                    SET d.short = r.short, d.title = r.title, d.scope = r.scope, d.owner = r.owner"""),
    ("sections", """UNWIND $rows AS r MERGE (s:Section {id: r.id})
                    SET s.ref = r.ref, s.title = r.title, s.page = r.page, s.document = r.document_id
                    WITH s, r MATCH (d:Document {id: r.document_id}) MERGE (d)-[:HAS]->(s)"""),
    ("rules", """UNWIND $rows AS r MERGE (x:Rule {id: r.id})
                 SET x.kind = r.kind, x.statement = r.statement, x.amount_cents = r.amount_cents,
                     x.scope = r.scope, x.owner = r.owner
                 WITH x, r MATCH (s:Section {id: r.section_id}) MERGE (s)-[:STATES]->(x)"""),
    ("topics", "UNWIND $rows AS r MERGE (:Topic {name: r.name})"),
    ("rule_topics", "UNWIND $rows AS r MATCH (x:Rule {id: r.id}), (t:Topic {name: r.topic}) MERGE (x)-[:ABOUT]->(t)"),
    ("terms", "UNWIND $rows AS r MERGE (:Term {name: r.name})"),
    ("section_terms", """UNWIND $rows AS r MATCH (s:Section {id: r.id}), (m:Term {name: r.term})
                         MERGE (s)-[:MENTIONS]->(m)"""),
]
FORGET: list[str] = [
    "MATCH (d:Document {id: $id})-[:HAS]->(:Section)-[:STATES]->(x:Rule) DETACH DELETE x",
    "MATCH (d:Document {id: $id})-[:HAS]->(s:Section) DETACH DELETE s",
    "MATCH (d:Document {id: $id}) DETACH DELETE d",
]
CLEAR_CONFLICTS = "MATCH (:Rule)-[c:CONFLICTS_WITH]->(:Rule) DELETE c"
CONFLICTS = """UNWIND $rows AS r MATCH (u:Rule {id: r.user_rule_id}), (c:Rule {id: r.company_rule_id})
               MERGE (u)-[k:CONFLICTS_WITH]->(c) SET k.why = r.why"""

# The sections that share topics (through their rules) or terms with the sections a question found, among the
# documents this reader may see. Common words every section names ("resident", "facility") count for little.
RELATED_BY_TOPIC = """
MATCH (s:Section)-[:STATES]->(:Rule)-[:ABOUT]->(t:Topic)<-[:ABOUT]-(:Rule)<-[:STATES]-(o:Section)<-[:HAS]-(d:Document)
WHERE s.id IN $ids AND NOT o.id IN $ids AND (d.scope = 'company' OR d.owner = $owner)
RETURN o.id AS section_id, t.name AS link
"""
RELATED_BY_TERM = """
MATCH (s:Section)-[:MENTIONS]->(m:Term)<-[:MENTIONS]-(o:Section)<-[:HAS]-(d:Document)
WHERE s.id IN $ids AND NOT o.id IN $ids AND (d.scope = 'company' OR d.owner = $owner) AND NOT m.name IN $common
RETURN o.id AS section_id, m.name AS link
"""
COMMON_TERMS = ["resident", "facility", "beneficiary", "receipt"]


def name() -> str:
    return f"{graph.name()}_safe"


def write(document_id: str) -> dict[str, int]:
    """The document's part of the graph, written again from the tables (and every clash with company policy)."""
    import psycopg

    if not graph.on():
        raise graph.GraphOff("graph_off")
    try:
        with db.session() as conn:
            conn.execute("select pg_advisory_xact_lock(hashtext(cast(? as text)))", (f"graph:{name()}",))
            graph._ensure(conn, name())
            found = _rows(conn, document_id)
            for statement in FORGET:
                graph._cypher(conn, statement, {"id": document_id}, graph=name())
            if found["document"]:
                for kind, statement in DOCUMENT_WRITES:
                    if found[kind]:
                        graph._cypher(conn, statement, {"rows": found[kind]}, graph=name())
            graph._cypher(conn, CLEAR_CONFLICTS, graph=name())
            conflicts = conn.execute("select user_rule_id, company_rule_id, why from safe_conflicts").fetchall()
            if conflicts:
                graph._cypher(conn, CONFLICTS, {"rows": conflicts}, graph=name())
    except psycopg.Error:
        graph._made.discard(name())
        raise graph.GraphOff("graph_unavailable") from None
    return {kind: len(found[kind]) for kind in ("sections", "rules", "topics", "terms")}


def forget(document_id: str) -> None:
    """Takes a deleted document out of the graph. A graph that is off or down is left as it is."""
    import psycopg

    if not graph.on():
        return
    try:
        with db.session() as conn:
            conn.execute("select pg_advisory_xact_lock(hashtext(cast(? as text)))", (f"graph:{name()}",))
            if not conn.execute("select 1 from ag_catalog.ag_graph where name = ?", (name(),)).fetchone():
                return
            for statement in FORGET:
                graph._cypher(conn, statement, {"id": document_id}, graph=name())
    except psycopg.Error:
        graph._made.discard(name())


def _rows(conn, document_id: str) -> dict[str, list[dict]]:
    document = conn.execute("""select id, short, title, scope, owner_id as owner from safe_documents
                               where id = ? and status <> 'failed'""", (document_id,)).fetchall()
    sections = conn.execute("""select id, document_id, ref, title, page, terms from safe_sections
                               where document_id = ? order by seq""", (document_id,)).fetchall()
    rules = conn.execute("""select r.id, r.section_id, r.topic, r.kind, r.statement, r.amount_cents, d.scope,
                            d.owner_id as owner
                            from safe_rules r join safe_documents d on d.id = r.document_id
                            where r.document_id = ?""", (document_id,)).fetchall()
    section_terms = [{"id": s["id"], "term": term} for s in sections for term in json.loads(s["terms"] or "[]")]
    return {
        "document": document,
        "sections": [{k: v for k, v in s.items() if k != "terms"} for s in sections],
        "rules": [{k: v for k, v in r.items() if k != "topic"} for r in rules],
        "topics": [{"name": t} for t in sorted({r["topic"] for r in rules})],
        "rule_topics": [{"id": r["id"], "topic": r["topic"]} for r in rules],
        "terms": [{"name": t} for t in sorted({row["term"] for row in section_terms})],
        "section_terms": section_terms,
    }


def related(section_ids: list[str], owner: str | None) -> dict[str, list[str]]:
    """{section id: [the topics and terms that link it to the found sections]}, for sections not found themselves.
    Empty when there is no graph, or it does not answer (answers then use what was found by meaning and words)."""
    import psycopg

    if not section_ids or not graph.on():
        return {}
    try:
        with db.session() as conn:
            conn.execute("set transaction read only")
            conn.execute("set local statement_timeout = 10000")
            if not conn.execute("select 1 from ag_catalog.ag_graph where name = ?", (name(),)).fetchone():
                return {}
            params = {"ids": section_ids, "owner": owner or "", "common": COMMON_TERMS}
            rows = graph._cypher(conn, RELATED_BY_TOPIC, params, ("section_id", "link"), graph=name())
            rows += graph._cypher(conn, RELATED_BY_TERM, params, ("section_id", "link"), graph=name())
    except (psycopg.Error, graph.GraphOff):
        return {}
    links: dict[str, list[str]] = {}
    for row in rows:
        found = links.setdefault(row["section_id"], [])
        if row["link"] not in found:
            found.append(row["link"])
    return links
