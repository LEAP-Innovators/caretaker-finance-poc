"""A newly saved bill is matched again against the card lines still waiting for a bill (spec 5.2 rules, matching.py).

Runs as the reconcile.rematch_bill step of the BillSaved flow (app/flows), right after Receipts saves a bill. Only card
lines with an open missing_receipt flag are looked at, and only an outcome that involves the new bill changes anything:

    match            the match is written (method auto) and the missing_receipt flag is closed
    choose_match     the missing_receipt flag is closed and a choose_match flag is opened: a person picks
    amount_mismatch  the missing_receipt flag is closed and an amount_mismatch flag is opened on the bill
    leave            (more than three bills fit) nothing changes: the missing_receipt flag stays open for a person

Lines are taken oldest first and the bill is matched at most once. Safe to run twice: a bill that already has a match
is left alone, and a line that has one is never looked at.
"""
from __future__ import annotations

from .. import db
from . import matching


def bill_saved(bill_id: str) -> dict:
    """{"matched": [card lines now matched to the bill], "flags": [flags opened]}."""
    with db.session() as conn:
        db.write_lock(conn)
        bill = conn.execute("select id, person_id from bills where id = ? and status = 'saved'", (bill_id,)).fetchone()
        if not bill or conn.execute("select 1 from matches where bill_id = ?", (bill_id,)).fetchone():
            return {"matched": [], "flags": []}
        free = conn.execute("""select id, person_id, shop, bill_date, total_cents from bills b
                               where person_id = ? and status = 'saved'
                               and not exists (select 1 from matches m where m.bill_id = b.id)""",
                            (bill["person_id"],)).fetchall()
        waiting = conn.execute("""select l.id, l.line_date, l.description, l.amount_cents, f.id as flag_id, f.status as flag_status
                                  from card_lines l join flags f on f.card_line_id = l.id
                                  where l.person_id = ? and f.kind = 'missing_receipt' and (f.status = 'open' or exists
                                        (select 1 from flag_reviews r where r.flag_id=f.id))
                                  and not exists (select 1 from matches m where m.card_line_id = l.id)
                                  order by l.line_date, l.id""", (bill["person_id"],)).fetchall()
        matched, opened = [], []
        for line in waiting:
            decision = matching.decide(line, free)
            if line["flag_status"] == "closed" and decision.outcome != "match":
                continue
            if not any(found["id"] == bill_id for found in decision.bills):
                continue
            if decision.outcome == "leave":  # too many receipts it could be: the transaction stays open for a person
                continue
            conn.execute("update flags set status = 'closed' where id = ?", (line["flag_id"],))
            if decision.outcome == "match":
                conn.execute("""insert into matches (id, bill_id, card_line_id, method, matched_at)
                                values (?, ?, ?, 'auto', ?)""", (db.new_id("m"), bill_id, line["id"], db.now()))
                matched.append({"card_line_id": line["id"], "line_date": line["line_date"],
                                "description": line["description"], "amount_cents": line["amount_cents"],
                                "closed_flag": line["flag_id"]})
                break
            if decision.flag:
                flag = {"id": db.new_id("f"), "kind": decision.flag, "card_line_id": line["id"],
                        "bill_id": bill_id if decision.flag == "amount_mismatch" else None,
                        "detail": matching.detail(decision)}
                conn.execute("""insert into flags (id, kind, bill_id, card_line_id, detail, status, created_at)
                                values (?, ?, ?, ?, ?, 'open', ?)""",
                             (flag["id"], flag["kind"], flag["bill_id"], flag["card_line_id"], flag["detail"],
                              db.now()))
                opened.append(flag)
    return {"matched": matched, "flags": opened}
