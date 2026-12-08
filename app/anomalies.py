"""Anomaly Detector: every payment of one resident's month, sorted by whether it can go into the books as it is.

It reads what the checks already found (open flags: possible copies, unusual amounts, unclear bills, card payments and
bills that differ, payments that could be one of several bills, payments with no bill) and writes nothing. Nothing goes
into the books without a bill, so a payment with no bill is an anomaly too. Each card payment goes in exactly one group,
so the two amounts add up to the card total:

    saved     a saved bill backs it and nothing about it looks off
    anomaly   something looks off: no bill backs it, an open flag on the payment, or one on the bill that backs it

With no card statement for the month, the saved bills are sorted the same way. `other_bills` counts the month's saved bills that look off but back no card payment of
the month (a possible copy, say), so nothing flagged is left out of the picture. Without a statement a possible copy
is left out of the amounts (never counted twice, as on the home screen) and counted in `other_bills` instead.

    GET /anomalies?person_id=p_a&month=2026-11
    {"over": "card" | "bills", "total_cents": 45584, "count": 13,
     "groups": [{"key": "saved", "label": "Reconciled", "cents": 34912, "count": 10, "open": 0}, ...],
     (with no card statement the "saved" group's label is "Recorded": nothing is reconciled yet)
     "kinds": {"choose_match": 1, "amount_mismatch": 1, "missing_receipt": 1, "duplicate_bill": 1},
     "other_bills": 1,
     "spikes": [{"category": "medical", "label": "Medical", "cents": 17499, "usual_cents": 2500}]}

"open" in a group: how many of its payments still wait for a person (an open flag). A payment closed without a bill
stays an anomaly (there is still no bill) but no longer waits.

Reviewing them by hand (the home screen opens this in the chat):

    GET  /anomalies/review?person_id=p_a&month=2026-11&show=all|anomaly|no_bill
         (anomaly is everything waiting, as all; no_bill only the payments with no bill) the waiting items as an answer card (A2UI, like a chat answer), each with what can be done: Open bill,
         Review, match, clear it (the Card statements calls), or Not a copy
    POST /anomalies/spikes/clear {"person_id", "month", "category"}
         a spending spike checked and found right: it is no longer shown for that month, with who checked it
    POST /anomalies/flags/{flag_id}/not-a-copy
         a possible copy that is its own bill: the flag is closed with who checked it, the bill counts again, and it is
         matched to a card payment still waiting for a bill, as when a bill is saved (reconcile/rematch.py)
"""
from __future__ import annotations

from datetime import date
from statistics import median

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from . import access, db

router = APIRouter()
READ = access.require("reconcile:read")
COPY_WRITE = access.require("receipts:write")
MONTH = r"^20\d{2}-(0[1-9]|1[0-2])$"
MAX_REVIEW = 20

LABELS = {"saved": "Reconciled", "anomaly": "Exception"}
# With no transactions for the month nothing is reconciled yet: a receipt with nothing to review is only recorded.
LABELS_NO_STATEMENT = {**LABELS, "saved": "Recorded"}


def _group(key: str, rows: list[dict], labels: dict = LABELS) -> dict:
    return {"key": key, "label": labels[key], "cents": sum(r["cents"] for r in rows), "count": len(rows),
            "open": sum(1 for r in rows if r.get("waiting"))}


def month(conn, person_id: str, month: str) -> dict:
    """The month's payments in groups, and its spending spikes (see the module notes)."""
    return {**_payments(conn, person_id, month), "spikes": spikes(conn, person_id, month)}


# Spending spikes: a category that cost far more this month than in a usual month. Judged on the three months before,
# and only when each of them has saved bills (too little history: nothing is said). A usual month is their median.
SPIKE_HISTORY = 3
SPIKE_TIMES = 2          # at least twice a usual month
SPIKE_FLOOR_CENTS = 4000  # and at least $40 more, so small amounts never count as a spike


def spikes(conn, person_id: str, month_: str) -> list[dict]:
    """[{"category", "label", "cents", "usual_cents"}] for the month, biggest rise first; checked ones are left out."""
    from .reports import _by_category, _months_back, _totals

    months = _months_back(month_, SPIKE_HISTORY + 1)
    before = months[:-1]
    if any(not row["bills"] for m, row in _totals(conn, person_id, before).items()):
        return []
    cats = _by_category(conn, person_id, months)
    checked = {r["category"] for r in conn.execute(
        "select category from spike_reviews where person_id = ? and month = ?", (person_id, month_)).fetchall()}
    found = []
    for category, cents in cats[month_].items():
        usual = int(median(cats[m].get(category, 0) for m in before))
        if category not in checked and cents >= SPIKE_TIMES * usual and cents - usual >= SPIKE_FLOOR_CENTS:
            found.append({"category": category, "label": category[:1].upper() + category[1:], "cents": cents,
                          "usual_cents": usual})
    return sorted(found, key=lambda s: s["usual_cents"] - s["cents"])


def _payments(conn, person_id: str, month: str) -> dict:
    lines = conn.execute("""select l.id, -l.amount_cents as cents, m.bill_id,
            (select string_agg(f.kind, ',') from flags f where f.status = 'open' and f.card_line_id = l.id) as line_flags,
            (select string_agg(f.kind, ',') from flags f where f.status = 'open' and f.bill_id = m.bill_id
                and f.bill_id is not null) as bill_flags
        from card_lines l left join matches m on m.card_line_id = l.id
        where l.person_id = ? and substr(l.line_date, 1, 7) = ? and l.amount_cents < 0
        order by l.line_date, l.id""", (person_id, month)).fetchall()
    open_flags = conn.execute("""select f.kind, f.bill_id, f.card_line_id from flags f
        left join card_lines l on l.id = f.card_line_id left join bills b on b.id = f.bill_id
        where f.status = 'open' and coalesce(l.person_id, b.person_id) = ?
          and substr(coalesce(l.line_date, b.bill_date), 1, 7) = ?""", (person_id, month)).fetchall()
    kinds: dict[str, int] = {}
    for flag in open_flags:
        kinds[flag["kind"]] = kinds.get(flag["kind"], 0) + 1
    bills = conn.execute("""select b.id, b.total_cents as cents, b.duplicate_of is not null as copy,
            exists (select 1 from flags f where f.status = 'open' and f.bill_id = b.id) as flagged
        from bills b where b.person_id = ? and b.status = 'saved' and substr(b.bill_date, 1, 7) = ?""",
                         (person_id, month)).fetchall()

    if lines:
        groups: dict[str, list] = {"saved": [], "anomaly": []}
        for line in lines:
            kinds_here = [k for k in (line["line_flags"] or "").split(",") if k]
            off = bool(kinds_here) or bool(line["bill_flags"])
            groups["anomaly" if off or not line["bill_id"] else "saved"].append({**line, "waiting": off})
        # Bills already in the bar: those backing a payment, and those named by a payment's own flag (a bill that
        # differs a little from the payment, say).
        ids = {line["id"] for line in lines}
        shown = {line["bill_id"] for line in lines if line["bill_id"]}
        shown |= {f["bill_id"] for f in open_flags if f["bill_id"] and f["card_line_id"] in ids}
        other = sum(1 for b in bills if b["flagged"] and b["id"] not in shown)
        return {"over": "card", "total_cents": sum(l["cents"] for l in lines), "count": len(lines),
                "groups": [_group(key, rows) for key, rows in groups.items()], "kinds": kinds, "other_bills": other}

    counted = [{**b, "cents": b["cents"] or 0, "waiting": b["flagged"]} for b in bills if not b["copy"]]  # never twice
    groups = {"saved": [b for b in counted if not b["flagged"]], "anomaly": [b for b in counted if b["flagged"]]}
    return {"over": "bills", "total_cents": sum(b["cents"] for b in counted), "count": len(counted),
            "groups": [_group(key, rows, LABELS_NO_STATEMENT) for key, rows in groups.items()], "kinds": kinds,
            "other_bills": sum(1 for b in bills if b["copy"] and b["flagged"])}


@router.get("/anomalies")
def anomalies(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
              caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    with db.session() as conn:
        return month(conn, person_id, month_)


SHOW = {"all": None, "anomaly": None, "no_bill": lambda kind: kind == "missing_receipt"}  # no_bill: chats kept before


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _spike_item(spike: dict, person_id: str, month_: str, writable: bool) -> dict:
    """A spending spike as a review item (the same shape as summarizer/visual.py tasks)."""
    from .summarizer import visual

    acts = [visual.action("Mark as reviewed", "clear_spike", person_id=person_id, month=month_,
                          description=spike["category"])] if writable else []
    acts.append(visual.action("Open receipts", "bills", month=month_))
    return {"what": f"Spending variance: {spike['label']}",
            "detail": f"{_money(spike['cents'])} this month; a usual month is about {_money(spike['usual_cents'])}.",
            "bill_id": None, "month": month_, "actions": acts}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def review_for(caller: access.Caller, person_id: str, month_: str, show: str = "all") -> dict:
    """The month's waiting items as an answer card a person works through: each can be opened, and cleared or
    matched by a caller who may change things. Built by code from the flags; no model is asked. Also used to show a
    saved list, statement or review chat again as it stands now (summarizer/service.py)."""
    from .reconcile import steps
    from .summarizer import a2ui, visual

    with db.session() as conn:
        name = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
        rows = steps.list_flags(conn, person_id)
        picture = month(conn, person_id, month_)
    keep = SHOW[show]
    rows = [r for r in rows if (r["line_date"] or r["bill_date"] or "").startswith(month_ + "-")
            and (keep is None or keep(r["kind"]))]
    items, more = visual.tasks(rows, month_, caller.may("reconcile:write"), limit=MAX_REVIEW)
    if show != "no_bill":  # spending spikes look off too; they come first, as the biggest picture
        items = [_spike_item(s, person_id, month_, caller.may("receipts:write")) for s in picture["spikes"]] + items
    who = name["name"] if name else "this resident"
    when = date.fromisoformat(month_ + "-01").strftime("%B %Y")
    spikes = len(picture["spikes"]) if show != "no_bill" else 0
    count = len(rows) + spikes
    # "Exceptions" is the same number as on the Reconciliation page: the month's open transaction exceptions. A
    # spending variance is about a category, not a transaction, so it is counted and named apart, never inside it.
    tiles = [{"label": "Exceptions", "value": str(len(rows))}]
    missing = picture["kinds"].get("missing_receipt", 0)
    if missing:
        tiles.append({"label": "Missing receipts", "value": str(missing)})
    if spikes:
        tiles.append({"label": "Spending variances", "value": str(spikes)})
    what = {"all": "to review", "anomaly": "to review", "no_bill": "with a missing receipt"}[show]
    if items:
        parts = [_plural(len(rows), "exception", "exceptions")] if rows else []
        if spikes:
            parts.append(_plural(spikes, "spending variance", "spending variances"))
        answer = (f"{' and '.join(parts)} {what} for {who}, {when}. Open one to review it, then "
                  f"resolve it or reconcile it.")
    else:
        answer = f"Nothing {what} for {who}, {when}."
    summary = {"title": f"{when} · {who}", "tiles": tiles, "flags": items,
               "links": [{"label": "Reconciliation", "page": "reconcile", "month": month_}]}
    if more:
        summary["flags_more"] = more
    # What the list showed, in words, so a follow-up question in the same chat knows what "this one" is.
    context = "\n".join(f"{i['what']}: {i['detail']}" for i in items)
    surface = a2ui.answer_surface(f"anomalies-{person_id}-{month_}-{show}", answer, [], [], items, summary)
    return {"answer": answer, "a2ui": surface, "summary": summary, "figures": [], "bills": [], "steps": [],
            "show": show, "count": count, "context": context}


@router.get("/anomalies/review")
def review(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
           show: str = Query("all", pattern="^(all|anomaly|no_bill)$"), caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    return review_for(caller, person_id, month_, show)


@router.post("/anomalies/flags/{flag_id}/not-a-copy")
def not_a_copy(flag_id: str, caller: access.Caller = Depends(COPY_WRITE)):
    """A bill flagged as a possible copy is its own bill: it counts again, and the flag closes with who checked it.
    Doing it twice is harmless."""
    with db.session() as conn:
        db.write_lock(conn)
        flag = conn.execute("""select f.id, f.kind, f.status, f.bill_id, b.person_id from flags f
            join bills b on b.id = f.bill_id where f.id = ?""", (flag_id,)).fetchone()
        if not flag or flag["kind"] != "duplicate_bill":
            raise HTTPException(404, "flag_not_found")
        caller.check_person(flag["person_id"])
        if flag["status"] == "open":
            conn.execute("update bills set duplicate_of = null where id = ?", (flag["bill_id"],))
            conn.execute("insert into flag_reviews values (?, ?, ?)", (flag_id, caller.id, db.now()))
            conn.execute("update flags set status = 'closed' where id = ?", (flag_id,))
        elif not conn.execute("select 1 from flag_reviews where flag_id = ?", (flag_id,)).fetchone():
            raise HTTPException(409, "flag_no_longer_open")
    # Counted again, the bill may be the one a card payment still waits for: matched as when a bill is saved.
    from .reconcile import rematch
    found = rematch.bill_saved(flag["bill_id"])
    return {"status": "closed", "bill_id": flag["bill_id"], "counted": True,
            "matched_card_lines": found["matched"], "flags": found["flags"]}


class SpikeCheck(BaseModel):
    person_id: str
    month: str = Field(pattern=MONTH)
    category: str = Field(min_length=1, max_length=60)


@router.post("/anomalies/spikes/clear")
def clear_spike(body: SpikeCheck, caller: access.Caller = Depends(COPY_WRITE)):
    """A spending spike a person checked and found right: it is no longer shown for that month. Doing it twice is
    harmless; a category with no spike that month is refused."""
    caller.check_person(body.person_id)
    with db.session() as conn:
        db.write_lock(conn)
        if conn.execute("""select 1 from spike_reviews where person_id = ? and month = ? and category = ?""",
                        (body.person_id, body.month, body.category)).fetchone():
            return {"status": "checked", "category": body.category}
        if body.category not in {s["category"] for s in spikes(conn, body.person_id, body.month)}:
            raise HTTPException(404, "spike_not_found")
        conn.execute("insert into spike_reviews values (?, ?, ?, ?, ?)",
                     (body.person_id, body.month, body.category, caller.id, db.now()))
    return {"status": "checked", "category": body.category}
