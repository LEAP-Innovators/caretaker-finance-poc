"""Reports a person asks for from the chat's + menu: a resident's spending over six months, and the family statement
(what was spent for the resident in one month, by category, with the bills behind it). Built by code from the saved
bills (a possible copy is never counted), drawn as the same A2UI answer card as a chat answer, and saved as a chat
(summarizer/service.py note) that shows the report as it stands now when reopened.

    GET /reports/trend?person_id=p_a&month=2026-11
    GET /reports/family-statement?person_id=p_a&month=2026-11
    {"answer": "...", "a2ui": {...}, "summary": {...}, "bills": [...], "figures": [], "steps": []}
"""
from __future__ import annotations

from datetime import date
from statistics import median

from fastapi import APIRouter, Depends, HTTPException, Query

from . import access, db
from .reconcile.steps import RECONCILED

router = APIRouter()
READ = access.require("receipts:read")
MONTH = r"^20\d{2}-(0[1-9]|1[0-2])$"
TREND_MONTHS = 6


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _month_name(month: str, short: bool = False) -> str:
    return date.fromisoformat(month + "-01").strftime("%b %Y" if short else "%B %Y")


def _months_back(month: str, count: int) -> list[str]:
    """`count` months ending with `month`, oldest first."""
    year, number = int(month[:4]), int(month[5:7])
    out = []
    for _ in range(count):
        out.append(f"{year:04}-{number:02}")
        number -= 1
        if number == 0:
            year, number = year - 1, 12
    return out[::-1]


def _name(conn, person_id: str) -> str:
    row = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
    return row["name"] if row else "this resident"


def _by_category(conn, person_id: str, months: list[str]) -> dict[str, dict[str, int]]:
    """{month: {category: cents}} from the items of saved bills that are not copies."""
    rows = conn.execute(f"""select substr(b.bill_date, 1, 7) as month, coalesce(i.category, 'other') as category,
            sum(i.total_cents) as cents from bills b join bill_items i on i.bill_id = b.id
        where b.person_id = ? and b.status = 'saved' and b.duplicate_of is null
          and substr(b.bill_date, 1, 7) in ({', '.join('?' * len(months))})
        group by 1, 2""", (person_id, *months)).fetchall()
    out: dict[str, dict[str, int]] = {m: {} for m in months}
    for row in rows:
        out[row["month"]][row["category"]] = row["cents"] or 0
    return out


def _totals(conn, person_id: str, months: list[str]) -> dict[str, dict]:
    rows = conn.execute(f"""select substr(bill_date, 1, 7) as month, sum(total_cents) as cents, count(*) as bills
        from bills where person_id = ? and status = 'saved' and duplicate_of is null
          and substr(bill_date, 1, 7) in ({', '.join('?' * len(months))}) group by 1""",
                        (person_id, *months)).fetchall()
    found = {r["month"]: {"cents": r["cents"] or 0, "bills": r["bills"]} for r in rows}
    return {m: found.get(m, {"cents": 0, "bills": 0}) for m in months}


UNSPLIT = "tax and other charges"  # receipt totals minus their items, as the chat calls it (summarizer/lookups.py)


def _label(category: str) -> str:
    return category[:1].upper() + category[1:]


def trend(person_id: str, month: str) -> dict:
    months = _months_back(month, TREND_MONTHS)
    with db.session() as conn:
        who = _name(conn, person_id)
        totals = _totals(conn, person_id, months)
        cats = _by_category(conn, person_id, months)
    # Tax and amounts no item carries are part of a month too: kept as their own part, so the parts add up to the
    # month and a category is never named for money that is not its own.
    for m in months:
        rest = totals[m]["cents"] - sum(cats[m].values())
        if rest > 0:
            cats[m][UNSPLIT] = rest
    this = totals[month]["cents"]
    earlier = [totals[m]["cents"] for m in months[:-1] if totals[m]["bills"]]
    top = max([t["cents"] for t in totals.values()] + [1])
    rows = [{"name": _month_name(m, short=True), "value": _money(totals[m]["cents"]),
             "note": f"{totals[m]['bills']} {'receipt' if totals[m]['bills'] == 1 else 'receipts'}",
             "share": round(totals[m]["cents"] / top, 3)} for m in months]
    summary: dict = {"title": f"Expenses over {TREND_MONTHS} months · {who}",
                     "tiles": [{"label": _month_name(month), "value": _money(this)}],
                     "bars": {"title": "By month", "rows": rows},
                     "links": [{"label": "All receipts", "page": "receipts", "month": month}]}
    if not earlier:
        answer = f"{who}'s expenses were {_money(this)} in {_month_name(month)}. There are no receipts before it yet, so there is nothing to compare."
        return {"answer": answer, "summary": summary, "bills": []}
    usual = int(median(earlier))
    summary["tiles"].append({"label": "A usual month", "value": _money(usual)})
    change = this - usual
    if abs(change) < max(1000, usual // 10):
        answer = f"{who}'s expenses were {_money(this)} in {_month_name(month)}, about the same as a usual month ({_money(usual)})."
    else:
        word = "more" if change > 0 else "less"
        answer = f"{who}'s expenses were {_money(this)} in {_month_name(month)}, {_money(abs(change))} {word} than a usual month ({_money(usual)})."
        # Where most of the difference is: the category that moved the most against its own usual month.
        moved = []
        for category in {c for m in months for c in cats[m]}:
            before = [cats[m].get(category, 0) for m in months[:-1] if totals[m]["bills"]]
            moved.append((cats[month].get(category, 0) - int(median(before)), category, int(median(before))))
        moved.sort(key=lambda m: abs(m[0]), reverse=True)
        if moved and (moved[0][0] > 0) == (change > 0):
            diff, category, before = moved[0]
            answer += (f" Most of it is {category}: {_money(cats[month].get(category, 0))}, usually about "
                       f"{_money(before)}.")
    return {"answer": answer, "summary": summary, "bills": []}


def family(person_id: str, month: str) -> dict:
    with db.session() as conn:
        who = _name(conn, person_id)
        bills = conn.execute("""select id as bill_id, person_id, shop, bill_date, total_cents from bills
            where person_id = ? and status = 'saved' and duplicate_of is null and substr(bill_date, 1, 7) = ?
            order by bill_date, id""", (person_id, month)).fetchall()
        cats = _by_category(conn, person_id, [month])[month]
        card = conn.execute(f"""select count(*) as lines,
                coalesce(sum(case when {RECONCILED} then 1 else 0 end), 0) as reconciled from card_lines l
            left join matches m on m.card_line_id = l.id
            where l.person_id = ? and substr(l.line_date, 1, 7) = ? and l.amount_cents < 0""",
                            (person_id, month)).fetchone()
    total = sum(b["total_cents"] or 0 for b in bills)
    if total - sum(cats.values()) > 0:  # tax and amounts no item carries: their own bar, so the bars add up to the total
        cats[UNSPLIT] = total - sum(cats.values())
    tiles = [{"label": "Expenses", "value": _money(total)}, {"label": "Receipts", "value": str(len(bills))}]
    if card["lines"]:
        tiles.append({"label": "Transactions reconciled", "value": f"{card['reconciled']} of {card['lines']}"})
    ordered = sorted(cats.items(), key=lambda kv: -kv[1])
    top = max([c for _, c in ordered] + [1])
    summary: dict = {"title": f"Resident expense statement · {_month_name(month)} · {who}", "tiles": tiles,
                     "links": [{"label": "Print or save as PDF", "page": "print", "month": month},
                               {"label": "All receipts", "page": "receipts", "month": month}]}
    if ordered:
        summary["bars"] = {"title": "By expense category", "rows": [
            {"name": _label(c), "value": _money(v), "note": "", "share": round(v / top, 3)} for c, v in ordered]}
    if bills:
        biggest = _label(ordered[0][0]) if ordered else ""
        answer = (f"{who}'s expense statement for {_month_name(month)}: {_money(total)} in expenses from {len(bills)} "
                  f"{'receipt' if len(bills) == 1 else 'receipts'}" + (f", mostly {biggest.lower()}." if biggest else "."))
        if card["lines"]:
            answer += f" {card['reconciled']} of {card['lines']} transactions are reconciled with receipts."
    else:
        answer = f"No receipts are recorded for {who} in {_month_name(month)}, so the expense statement is empty."
    return {"answer": answer, "summary": summary, "bills": bills}


BUILDERS = {"trend": trend, "family": family}


def build(kind: str, person_id: str, month: str) -> dict | None:
    """The report's {answer, summary, bills}, or None for a kind that is not a report."""
    return BUILDERS[kind](person_id, month) if kind in BUILDERS else None


def _reply(kind: str, person_id: str, month: str, caller: access.Caller) -> dict:
    from .summarizer import a2ui

    caller.check_person(person_id)
    with db.session() as conn:
        if not conn.execute("select 1 from people where id = ?", (person_id,)).fetchone():
            raise HTTPException(404, "person_not_found")
    built = build(kind, person_id, month)
    bills = [{**b, "total_cents": b["total_cents"]} for b in built["bills"]]
    surface = a2ui.answer_surface(f"report-{kind}-{person_id}-{month}", built["answer"], bills, [], [1],
                                  built["summary"])
    return {"answer": built["answer"], "a2ui": surface, "summary": built["summary"], "bills": bills,
            "figures": [], "steps": [], "kind": kind}


@router.get("/reports/trend")
def trend_report(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
                 caller: access.Caller = Depends(READ)):
    return _reply("trend", person_id, month_, caller)


@router.get("/reports/family-statement")
def family_report(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
                  caller: access.Caller = Depends(READ)):
    return _reply("family", person_id, month_, caller)
