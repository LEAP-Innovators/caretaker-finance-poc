"""The balance of a resident's funds: what the facility's ledger held on a day (the opening balance), plus money in,
minus the transactions since.

    GET /balance?person_id=   {"person_id", "opening_cents", "opening_date", "money_in_cents", "money_out_cents",
                               "balance_cents", "transactions", "as_of"}

The opening balance is a figure the facility gives (balances table; the demo's are in seed/balances.json). Everything
after it comes from the imported transactions (card_lines: money out is negative, money in positive), so the balance
is only as current as the last import: "as_of" is the day of the last transaction counted, or the opening day when none
has been imported. No opening balance recorded: there is no balance to give (404 balance_not_known), never a guess.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from . import access, db

router = APIRouter(tags=["balance"])
READ = access.require("reconcile:read")


def of(conn, person_id: str) -> dict | None:
    """The resident's balance, or None when no opening balance is recorded for them."""
    opening = conn.execute("select opening_cents, opening_date from balances where person_id = ?",
                           (person_id,)).fetchone()
    if not opening:
        return None
    moved = conn.execute("""select coalesce(sum(case when amount_cents > 0 then amount_cents else 0 end), 0) as money_in,
            coalesce(sum(case when amount_cents < 0 then -amount_cents else 0 end), 0) as money_out,
            count(*) as transactions, max(line_date) as last
        from card_lines where person_id = ? and line_date >= ?""", (person_id, opening["opening_date"])).fetchone()
    return {"person_id": person_id, "opening_cents": opening["opening_cents"], "opening_date": opening["opening_date"],
            "money_in_cents": moved["money_in"], "money_out_cents": moved["money_out"],
            "balance_cents": opening["opening_cents"] + moved["money_in"] - moved["money_out"],
            "transactions": moved["transactions"], "as_of": moved["last"] or opening["opening_date"]}


@router.get("/balance")
def balance(person_id: str, caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    with db.session() as conn:
        found = of(conn, person_id)
    if found is None:
        raise HTTPException(404, "balance_not_known")
    return found
