"""Reconciliation endpoints (owner: Tanuj). See spec section 5.2 for the rules and section 4 for the payloads.

To build here:
    POST /reconcile/statements            CSV (date, description, amount) and person_id in; lines, matches, flags out
    GET  /reconcile/flags                 open flags, filter by person_id
    POST /reconcile/flags/{id}/choose     a person picks the bill for a choose_match flag
Write only to statements, card_lines, matches and flags. Use app.db.session() for the database.

How it runs (copy app/receipts: workflows.py, steps.py, routes.py):
    workflows.py   ReconcileStatement(statement_id, person_id): steps reconcile.read_lines, reconcile.match,
                   reconcile.check_unusual, called by name; nothing imported from the app
    steps.py       the steps over the pieces below; add the module to app/worker.py PARTS
    routes.py      temporal.run(...) with workflow id reconcile-<statement id>; permissions with
                   Depends(access.require("reconcile:write")) / ("reconcile:read") and caller.check_person(person_id)

Ready to use (tested in tests/reconcile):
    statements.read(csv_text, month)   checks the file and returns the lines, card numbers covered; raises Refused
    matching.run(lines, bills)         match / choose_match / leave / amount_mismatch / missing_receipt per line
    matching.detail(decision)          the flag's words for a caretaker
    checks.unusual(bill, saved)        the unusual_amount check for one bill

Already joined up with the other parts:
    rematch.bill_saved(bill_id)        runs after Receipts saves a bill (the BillSaved flow, app/flows): card lines with an
                                       open missing_receipt flag are matched again. Give every missing_receipt flag its
                                       card_line_id, or the line is never looked at again.
    Page                               a missing_receipt flag's "Upload the bill" button calls
                                       app.uploadFor({person_id, line_date, amount_cents, description, card_line_id});
                                       a flag about a bill can link to it with app.billLink(bill, "See the bill").
    Graph and MCP                      card lines, matches and flags are written into the graph (app/graph.py), and the
                                       MCP list_flags tool reads open flags, so both follow your tables with no extra work.
"""
from datetime import datetime
from pathlib import PureWindowsPath

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import access, db, temporal
from ..receipts.service import check_person, Refused as ReceiptRefused
from . import matching, statements, steps
from .workflows import ReconcileStatement, StatementRequest, TASK_QUEUE

router = APIRouter(tags=["reconcile"])
READ = access.require("reconcile:read")
WRITE = access.require("reconcile:write")


@router.post("/reconcile/statements")
async def import_statement(file: UploadFile, person_id: str = Form(...), month: str = Form(...),
                           caller: access.Caller = Depends(WRITE)):
    caller.check_person(person_id)
    try:
        await run_in_threadpool(check_person, person_id)
        raw = await file.read(statements.MAX_BYTES + 1)
        if len(raw) > statements.MAX_BYTES:
            raise statements.Refused("statement_too_large")
        rows = statements.read(raw.decode("utf-8-sig"), month)
        # Each upload is its own statement (an id the workflow keeps through retries); a transaction already in is never
        # added again, whichever upload brought it (steps.new_rows), and the answer says how many were already in.
        request = StatementRequest(db.new_id("s"), person_id, month,
                                   statements.covered(PureWindowsPath(file.filename or "statement.csv").name), rows)
        if temporal.on():
            # Unique workflow execution, stable ledger import ID.
            return await temporal.run(ReconcileStatement.run, request,
                                      workflow_id=f"reconcile-{db.new_id('run')}",
                                      task_queue=temporal.queue(TASK_QUEUE),
                                      summary=f"Reconcile {await run_in_threadpool(db.person_name, person_id)}'s "
                                              f"{datetime.strptime(month, '%Y-%m'):%B %Y} transactions with receipts")
        for step in (steps.read_lines, steps.match, steps.check_unusual):
            await run_in_threadpool(step, request)
        return await run_in_threadpool(steps.finish, request)
    except UnicodeError:
        raise HTTPException(422, "invalid_statement_format") from None
    except (statements.Refused, ReceiptRefused, temporal.Refused) as error:
        raise HTTPException(error.status, error.reason) from None


@router.get("/reconcile/flags")
def flags(person_id: str, caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    with db.session() as conn:
        return steps.list_flags(conn, person_id)


class Choice(BaseModel):
    bill_id: str


@router.post("/reconcile/flags/{flag_id}/choose")
def choose(flag_id: str, choice: Choice, caller: access.Caller = Depends(WRITE)):
    with db.session() as conn:
        db.write_lock(conn)
        line = conn.execute("""select l.*, f.status, f.kind from flags f
            join card_lines l on l.id=f.card_line_id where f.id=?""", (flag_id,)).fetchone()
        if not line:
            raise HTTPException(404, "flag_not_found")
        caller.check_person(line["person_id"])
        if line["status"] != "open" or line["kind"] != "choose_match" or conn.execute(
                "select 1 from matches where card_line_id=?", (line["id"],)).fetchone():
            raise HTTPException(409, "flag_no_longer_open")
        eligible = matching.candidates(line, steps.free_bills(conn, line["person_id"]))
        if not any(row["id"] == choice.bill_id for row in eligible):
            raise HTTPException(409, "bill_not_eligible")
        conn.execute("insert into flag_reviews values (?,?,?)", (flag_id, caller.id, db.now()))
        match_id = db.new_id("m")
        conn.execute("insert into matches values (?,?,?,?,?)",
                     (match_id, choice.bill_id, line["id"], "person", db.now()))
        conn.execute("update flags set status='closed' where card_line_id=? and kind='choose_match'", (line["id"],))
        steps.refresh_choices(conn, line["person_id"])
    return {"match_id": match_id, "bill_id": choice.bill_id, "card_line_id": line["id"],
            "graph": steps.sync_person(line["person_id"])}

@router.post("/reconcile/flags/{flag_id}/resolve")
def resolve(flag_id: str, caller: access.Caller = Depends(WRITE)):
    with db.session() as conn:
        db.write_lock(conn)
        flag = conn.execute("""select f.*, coalesce(l.person_id,b.person_id) as person_id,
            l.amount_cents,l.line_date,l.description from flags f
            left join card_lines l on l.id=f.card_line_id left join bills b on b.id=f.bill_id
            where f.id=?""", (flag_id,)).fetchone()
        if not flag:
            raise HTTPException(404, "flag_not_found")
        caller.check_person(flag["person_id"])
        if flag["status"] == "open":
            if flag["kind"] == "choose_match":
                raise HTTPException(409, "choose_bill_first")
            if flag["kind"] == "amount_mismatch":
                free = steps.free_bills(conn, flag["person_id"])
                eligible = [b for b in free if b["id"] == flag["bill_id"]]
                if not matching.mismatch(flag, eligible) or conn.execute(
                        "select 1 from matches where card_line_id=?", (flag["card_line_id"],)).fetchone():
                    raise HTTPException(409, "bill_not_eligible")
                conn.execute("insert into matches values (?,?,?,?,?)",
                             (db.new_id("m"), flag["bill_id"], flag["card_line_id"], "person", db.now()))
                steps.refresh_choices(conn, flag["person_id"])
            conn.execute("insert into flag_reviews values (?,?,?)", (flag_id, caller.id, db.now()))
            conn.execute("update flags set status='closed' where id=?", (flag_id,))
        elif not conn.execute("select 1 from flag_reviews where flag_id=?", (flag_id,)).fetchone():
            raise HTTPException(409, "flag_no_longer_open")
    return {"status": "closed", "graph": steps.sync_person(flag["person_id"])}


@router.get("/reconcile/workspace")
def workspace(person_id: str, month: str, caller: access.Caller = Depends(READ)):
    from .. import graph

    caller.check_person(person_id)
    with db.session() as conn:
        counts, flags = steps.month_review(conn, person_id, month)
        # Money on the card this month, and how much of it a saved bill backs (for the home screen's money card).
        # Only money out: a refund coming back is not a payment and needs no bill.
        money = conn.execute(f"""select coalesce(sum(-l.amount_cents), 0) as card_cents,
                coalesce(sum(case when m.id is not null then -l.amount_cents else 0 end), 0) as matched_cents,
                coalesce(sum(case when {steps.RECONCILED} then -l.amount_cents else 0 end), 0) as reconciled_cents
            from card_lines l left join matches m on m.card_line_id = l.id
            where l.person_id = ? and substr(l.line_date, 1, 7) = ? and l.amount_cents < 0""",
                             (person_id, month)).fetchone()
        # Which transaction paid for which receipt, from the records: shown when the graph cannot answer. The
        # records are the source of truth; the graph is built from them.
        recorded = conn.execute("""select l.line_date as date, b.shop, b.id as bill_id, b.bill_date, l.amount_cents
            from card_lines l join matches m on m.card_line_id = l.id join bills b on b.id = m.bill_id
            where l.person_id = ? and substr(l.line_date, 1, 7) = ? order by l.line_date, b.id""",
                                (person_id, month)).fetchall()
    links = None
    graph_state = "off"
    if graph.on():
        try:
            links = graph.query("""MATCH (p:Person {id:$person})-[:PAID]->(l:CardLine)-[:MATCHES]->(b:Bill)
                WHERE ($people IS NULL OR p.id IN $people) AND l.date STARTS WITH $month
                WITH l.date AS date, b.shop AS shop, b.id AS bill_id, b.date AS bill_date,
                     l.amount_cents AS amount_cents
                RETURN date, shop, bill_id, bill_date, amount_cents ORDER BY date, bill_id""",
                ("date", "shop", "bill_id", "bill_date", "amount_cents"),
                people=caller.people, person=person_id, month=month)
            graph_state = "available"
        except graph.GraphOff:
            graph_state = "unavailable"
    return {**counts, **money, "flags": flags, "links": recorded if links is None else links,
            "links_from": "records" if links is None else "graph", "graph": graph_state,
            "workflow": "Temporal" if temporal.on() else "Local", "rules": policy_sections(caller)}


EVIDENCE_QUESTION = "records receipts statements accounting separate resident funds"


def policy_sections(caller: access.Caller) -> list[dict]:
    """The company policy sections on keeping and accounting for residents' money (SAFE, app/safe), found by their
    words (no model call: the page asks for the workspace several times a minute)."""
    from ..safe import service as safe

    if not caller.may("safe:read"):
        return []
    found = safe.search(caller, EVIDENCE_QUESTION, meaning=False)
    return [{"cite": safe.cite(s), "title": s["title"], "text": s["text"], "document_id": s["document_id"]}
            for s in found["sources"]]
