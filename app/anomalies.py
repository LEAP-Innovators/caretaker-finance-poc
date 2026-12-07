"""Anomaly Detector: every payment of one resident's month, sorted by whether it can go into the books as it is.

It reads what the checks already found (open flags: possible copies, unusual amounts, card payments and bills that
differ, payments that could be one of several bills, payments with no bill) and writes nothing. Each card payment goes
in exactly one group, so the three amounts add up to the card total:

    saved     a saved bill backs it and nothing about it looks off
    anomaly   something looks off: an open flag on the payment (other than "no bill"), or on the bill that backs it
    no_bill   no saved bill backs it yet

With no card statement for the month, the saved bills are sorted instead (saved / anomaly; a bill is its own record,
so there is no no_bill group). `other_bills` counts the month's saved bills that look off but back no card payment of
the month (a possible copy, say), so nothing flagged is left out of the picture. Without a statement a possible copy
is left out of the amounts (never counted twice, as on the home screen) and counted in `other_bills` instead.

    GET /anomalies?person_id=p_a&month=2026-11
    {"over": "card" | "bills", "total_cents": 45584, "count": 13,
     "groups": [{"key": "saved", "label": "Saved bill", "cents": 34912, "count": 10, "open": 0}, ...],
     "kinds": {"choose_match": 1, "amount_mismatch": 1, "missing_receipt": 1, "duplicate_bill": 1},
     "other_bills": 1}

"open" in a group: how many of its payments still wait for a person (an open flag). A payment closed without a bill
stays in no_bill (there is still no bill) but no longer waits.

Reviewing them by hand (the home screen opens this in the chat):

    GET  /anomalies/review?person_id=p_a&month=2026-11&show=all|anomaly|no_bill
         the waiting items as an answer card (A2UI, like a chat answer), each with what can be done: Open bill,
         Review, match, clear it (the Card statements calls), or Not a copy
    POST /anomalies/flags/{flag_id}/not-a-copy
         a possible copy that is its own bill: the flag is closed with who checked it, and the bill counts again
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from . import access, db

router = APIRouter()
READ = access.require("reconcile:read")
COPY_WRITE = access.require("receipts:write")
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"
MAX_REVIEW = 20

LABELS = {"saved": "Saved bill", "anomaly": "Anomaly", "no_bill": "No bill saved"}


def _group(key: str, rows: list[dict]) -> dict:
    return {"key": key, "label": LABELS[key], "cents": sum(r["cents"] for r in rows), "count": len(rows),
            "open": sum(1 for r in rows if r.get("waiting"))}


def month(conn, person_id: str, month: str) -> dict:
    """The month's payments in groups (see the module notes)."""
    lines = conn.execute("""select l.id, -l.amount_cents as cents, m.bill_id,
            (select group_concat(f.kind) from flags f where f.status = 'open' and f.card_line_id = l.id) as line_flags,
            (select group_concat(f.kind) from flags f where f.status = 'open' and f.bill_id = m.bill_id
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
        groups: dict[str, list] = {"saved": [], "anomaly": [], "no_bill": []}
        for line in lines:
            kinds_here = [k for k in (line["line_flags"] or "").split(",") if k]
            off = [k for k in kinds_here if k != "missing_receipt"] or bool(line["bill_flags"])
            groups["anomaly" if off else "saved" if line["bill_id"] else "no_bill"].append(
                {**line, "waiting": bool(off) or "missing_receipt" in kinds_here})
        # Bills already in the bar: those backing a payment, and those named by a payment's own flag (a bill that
        # differs a little from the payment, say).
        ids = {line["id"] for line in lines}
        shown = {line["bill_id"] for line in lines if line["bill_id"]}             | {f["bill_id"] for f in open_flags if f["bill_id"] and f["card_line_id"] in ids}
        other = sum(1 for b in bills if b["flagged"] and b["id"] not in shown)
        return {"over": "card", "total_cents": sum(l["cents"] for l in lines), "count": len(lines),
                "groups": [_group(key, rows) for key, rows in groups.items()], "kinds": kinds, "other_bills": other}

    counted = [{**b, "cents": b["cents"] or 0, "waiting": b["flagged"]} for b in bills if not b["copy"]]  # never twice
    groups = {"saved": [b for b in counted if not b["flagged"]], "anomaly": [b for b in counted if b["flagged"]]}
    return {"over": "bills", "total_cents": sum(b["cents"] for b in counted), "count": len(counted),
            "groups": [_group(key, rows) for key, rows in groups.items()], "kinds": kinds,
            "other_bills": sum(1 for b in bills if b["copy"] and b["flagged"])}


@router.get("/anomalies")
def anomalies(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
              caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    with db.session() as conn:
        return month(conn, person_id, month_)


SHOW = {"all": None, "anomaly": lambda kind: kind != "missing_receipt", "no_bill": lambda kind: kind == "missing_receipt"}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


@router.get("/anomalies/review")
def review(person_id: str, month_: str = Query(..., alias="month", pattern=MONTH),
           show: str = Query("all", pattern="^(all|anomaly|no_bill)$"), caller: access.Caller = Depends(READ)):
    """The month's waiting items as an answer card a person works through: each can be opened, and cleared or
    matched by a caller who may change things. Built by code from the flags; no model is asked."""
    from .reconcile import steps
    from .summarizer import a2ui, visual

    caller.check_person(person_id)
    with db.session() as conn:
        name = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
        rows = steps.list_flags(conn, person_id)
        picture = month(conn, person_id, month_)
    keep = SHOW[show]
    rows = [r for r in rows if (r["line_date"] or r["bill_date"] or "").startswith(month_ + "-")
            and (keep is None or keep(r["kind"]))]
    items, more = visual.tasks(rows, month_, caller.may("reconcile:write"), limit=MAX_REVIEW)
    who = name["name"] if name else "this resident"
    when = date.fromisoformat(month_ + "-01").strftime("%B %Y")
    counts = {g["key"]: g for g in picture["groups"]}
    tiles = [{"label": "Anomaly", "value": str(counts["anomaly"]["count"])}]
    if "no_bill" in counts:
        tiles.append({"label": "No bill saved", "value": str(counts["no_bill"]["count"])})
    what = {"all": "to check", "anomaly": "that look off", "no_bill": "with no bill saved"}[show]
    if items:
        answer = (f"{_plural(len(rows), 'item', 'items')} {what} for {who}, {when}. Open one to look at it, then "
                  f"clear it or match it once it is checked.")
    else:
        answer = f"Nothing {what} for {who}, {when}."
    summary = {"title": f"{when} · {who}", "tiles": tiles, "flags": items,
               "links": [{"label": "Card statements", "page": "reconcile", "month": month_}]}
    if more:
        summary["flags_more"] = more
    surface = a2ui.answer_surface(f"anomalies-{person_id}-{month_}-{show}", answer, [], [], items, summary)
    return {"answer": answer, "a2ui": surface, "summary": summary, "figures": [], "bills": [], "steps": [],
            "show": show, "count": len(rows)}


@router.post("/anomalies/flags/{flag_id}/not-a-copy")
def not_a_copy(flag_id: str, caller: access.Caller = Depends(COPY_WRITE)):
    """A bill flagged as a possible copy is its own bill: it counts again, and the flag closes with who checked it.
    Doing it twice is harmless."""
    with db.session() as conn:
        conn.execute("begin immediate")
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
    return {"status": "closed", "bill_id": flag["bill_id"], "counted": True}
