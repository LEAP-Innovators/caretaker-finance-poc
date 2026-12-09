from collections import Counter

from temporalio import activity

from .. import db, graph, tracing
from . import checks, matching, statements
from .workflows import TASK_QUEUE, WORKFLOWS, StatementRequest


def free_bills(conn, person_id):
    return conn.execute("""select * from bills b where person_id = ? and status = 'saved'
        and not exists (select 1 from matches m where m.bill_id = b.id)
        order by bill_date, id""", (person_id,)).fetchall()


def write_flag(conn, kind, detail, bill_id=None, line_id=None):
    if not conn.execute("""select 1 from flags where kind=? and bill_id is not distinct from ?
                        and card_line_id is not distinct from ?""",
                        (kind, bill_id, line_id)).fetchone():
        conn.execute("""insert into flags (id,kind,bill_id,card_line_id,detail,created_at)
            values (?,?,?,?,?,?)""", (db.new_id("f"), kind, bill_id, line_id, detail, db.now()))


@activity.defn(name="reconcile.read_lines")
def read_lines(request: StatementRequest) -> None:
    # One trace per step in Langfuse (app/tracing.py), the statement as the session: timings and errors, no amounts.
    with tracing.trace("reconcile.read_lines", session=request.statement_id,
                       metadata={"month": request.month, "lines": len(request.rows)}):
        with db.session() as conn:
            db.write_lock(conn)
            if conn.execute("select 1 from statements where id=?", (request.statement_id,)).fetchone():
                return
            conn.execute("insert into statements values (?,?,?,?,?)",
                         (request.statement_id, request.person_id, request.month, request.file_name, db.now()))
            conn.executemany("insert into card_lines values (?,?,?,?,?,?)", [
                (f"{request.statement_id}-{row['position']:05}", request.statement_id, request.person_id,
                 row["line_date"], row["description"], row["amount_cents"]) for row in new_rows(conn, request)
            ])


def _line_key(row) -> tuple:
    return row["line_date"], statements.compared(row["description"]), row["amount_cents"]


def new_rows(conn, request: StatementRequest) -> list[dict]:
    """The rows not in yet for this person: the same month uploaded again, under another name or with more lines, adds
    only what is new. Counted, not just looked up: two identical purchases on one day are two transactions."""
    known = Counter(_line_key(row) for row in conn.execute(
        "select line_date, description, amount_cents from card_lines where person_id=?", (request.person_id,)))
    rows = []
    for row in request.rows:
        if known[_line_key(row)]:
            known[_line_key(row)] -= 1
        else:
            rows.append(row)
    return rows


@activity.defn(name="reconcile.match")
def match(request: StatementRequest) -> None:
    with tracing.trace("reconcile.match", session=request.statement_id, metadata={"month": request.month}):
        with db.session() as conn:
            db.write_lock(conn)
            lines = conn.execute("""select * from card_lines l where statement_id=?
                and not exists(select 1 from matches m where m.card_line_id=l.id)
                and not exists(select 1 from flags f where f.card_line_id=l.id)
                order by line_date,id""", (request.statement_id,)).fetchall()
            for decision in matching.run(lines, free_bills(conn, request.person_id)):
                line_id = decision.line["id"]
                if decision.outcome == "match":
                    conn.execute("insert into matches values (?,?,?,?,?)",
                                 (db.new_id("m"), decision.bills[0]["id"], line_id, "auto", db.now()))
                elif decision.flag:
                    bill_id = decision.bills[0]["id"] if decision.flag == "amount_mismatch" else None
                    write_flag(conn, decision.flag, matching.detail(decision), bill_id, line_id)
                elif decision.outcome == "leave":
                    write_flag(conn, "choose_match", "Several receipts fit this transaction. Pick the correct receipt.",
                               line_id=line_id)


@activity.defn(name="reconcile.check_unusual")
def check_unusual(request: StatementRequest) -> None:
    with tracing.trace("reconcile.check_unusual", session=request.statement_id, metadata={"month": request.month}):
        with db.session() as conn:
            db.write_lock(conn)
            saved = conn.execute("""select * from bills where person_id=? and status='saved'
                and duplicate_of is null""", (request.person_id,)).fetchall()
            for bill in saved:
                if bill["bill_date"].startswith(request.month):
                    unusual = checks.unusual(bill, saved)
                    if unusual:
                        write_flag(conn, "unusual_amount", unusual["detail"], bill_id=bill["id"])


def list_flags(conn, person_id):
    rows = conn.execute("""select f.*, coalesce(l.person_id,b.person_id) as person_id,
        l.line_date,l.description,l.amount_cents,b.bill_date,b.shop,b.total_cents as bill_total_cents
        from flags f left join card_lines l on f.card_line_id=l.id
        left join bills b on f.bill_id=b.id where f.status='open'
        and coalesce(l.person_id,b.person_id)=? order by f.created_at,f.id""", (person_id,)).fetchall()
    free = free_bills(conn, person_id)
    for row in rows:
        if row["kind"] == "choose_match":
            row["options"] = [{"bill_id": b["id"], "person_id": person_id, "bill_date": b["bill_date"],
                               "shop": b["shop"], "total_cents": b["total_cents"]}
                              for b in matching.candidates(row, free)]
    return rows


def refresh_choices(conn, person_id):
    """After a receipt is reconciled, the other open "multiple possible receipts" exceptions name only the receipts
    still free: one that named the receipt just taken would offer a choice that is refused."""
    free = free_bills(conn, person_id)
    for flag in conn.execute("""select f.id as flag_id, f.detail, l.* from flags f join card_lines l
            on l.id = f.card_line_id where f.status = 'open' and f.kind = 'choose_match' and l.person_id = ?""",
                             (person_id,)).fetchall():
        left = matching.candidates(flag, free)
        said = matching.detail(matching.Decision(flag, "choose_match", left)) if left else flag["detail"]
        if said != flag["detail"]:
            conn.execute("update flags set detail = ? where id = ?", (said, flag["flag_id"]))


def sync_person(person_id):
    try:
        graph.sync(person_id)
        return "synced"
    except graph.GraphOff as error:
        return "off" if error.reason == "graph_off" else "behind"


@activity.defn(name="reconcile.finish")
def finish(request: StatementRequest) -> dict:
    with tracing.trace("reconcile.finish", session=request.statement_id, metadata={"month": request.month}) as step:
        with db.session() as conn:
            counts = conn.execute("""select count(*) as lines,count(m.id) as matched from card_lines l
                left join matches m on m.card_line_id=l.id where l.statement_id=?""",
                                  (request.statement_id,)).fetchone()
            flags = list_flags(conn, request.person_id)
        graph_state = sync_person(request.person_id)
        # already_in: rows of this upload that were in before it (lines counts only what it added).
        already_in = len(request.rows) - counts["lines"]
        step.update(metadata={**counts, "already_in": already_in, "open_exceptions": len(flags), "graph": graph_state})
        return {"statement_id": request.statement_id, **counts, "already_in": already_in, "flags": flags,
                "graph": graph_state}


ACTIVITIES = [read_lines, match, check_unusual, finish]


# A transaction is reconciled when it has a receipt and nothing about either still waits for a person: no open
# exception on the transaction or on its receipt. One rule, used by every screen and answer (vocabulary.py).
RECONCILED = """m.id is not null and not exists (select 1 from flags f where f.status = 'open'
    and (f.card_line_id = l.id or f.bill_id = m.bill_id))"""


def month_review(conn, person_id, month):
    """({"lines", "matched", "reconciled"}, the month's open exceptions). lines: money out only (a refund or a deposit
    has no receipt to match), the same count reports.py and the chat use; matched: has a receipt; reconciled: has a
    receipt and no open exception (what people are shown)."""
    counts = conn.execute(f"""select count(*) as lines, count(m.id) as matched,
            coalesce(sum(case when {RECONCILED} then 1 else 0 end), 0) as reconciled
        from card_lines l left join matches m on m.card_line_id=l.id
        where l.person_id=? and substr(l.line_date,1,7)=? and l.amount_cents < 0""", (person_id, month)).fetchone()
    flags = [f for f in list_flags(conn, person_id)
             if (f["line_date"] or f["bill_date"] or "").startswith(month + "-")]
    return counts, flags
