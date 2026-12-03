"""POST /chat: one question in, one guarded answer out, saved in chats (spec 4 and 5.3).

    {"chat_id", "answer", "figures": [{"label", "cents"}], "bill_ids", "tools_used",
     "bills": [{"bill_id", "person_id", "shop", "bill_date", "total_cents"}], "steps": [str]}

"steps" say in plain words which look-ups ran ("how I worked this out"); a saved answer asked again has none.

The look-ups (lookups.py) keep to the caller's people; the question loop and its guards are in turn.py. "bills" are the
bills behind bill_ids, for the links on the page. Reads the ledger only; writes only to chats.
"""
from __future__ import annotations

import calendar
import json
import re
from datetime import date
from functools import partial

from fastapi import HTTPException

from .. import access, db
from . import lookups, turn
from .guards import dollars_in

MAX_QUESTION = 500


def money_text(cents: int) -> str:
    return f"${cents / 100:,.2f}"


class Refused(Exception):
    def __init__(self, reason: str, status: int = 400):
        self.reason, self.status = reason, status
        super().__init__(reason)


def check_question(question) -> str:
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
        raise Refused("invalid_question", 422)
    return question.strip()


def _caller(caller_id: str, person_id: str | None) -> access.Caller:
    """The caller again, from access.json: a request that reached the worker is checked once more."""
    try:
        found = access.caller(caller_id)
        if not found.may("summarizer:ask"):
            raise HTTPException(403, "not_allowed")
        found.check_person(person_id)
    except HTTPException as refused:
        raise Refused(str(refused.detail), refused.status_code) from None
    return found


def _people(conn, caller: access.Caller) -> list[dict]:
    rows = conn.execute("select id, name from people order by name").fetchall()
    return [r for r in rows if caller.sees(r["id"])]


def _bills(conn, bill_ids: list[str], caller: access.Caller) -> list[dict]:
    if not bill_ids:
        return []
    rows = conn.execute(f"""select id as bill_id, person_id, shop, bill_date, total_cents from bills
                            where id in ({', '.join('?' * len(bill_ids))})""", bill_ids).fetchall()
    order = {bill_id: n for n, bill_id in enumerate(bill_ids)}
    return sorted((r for r in rows if caller.sees(r["person_id"])), key=lambda r: order[r["bill_id"]])


def payload(chat_id: str, result: dict, bills: list[dict], steps: list[str] | None = None) -> dict:
    return {"chat_id": chat_id, "answer": result["answer"],
            "figures": [{"label": money_text(cents), "cents": cents} for cents in result["figures"]],
            "bill_ids": [b["bill_id"] for b in bills], "tools_used": result["tools_used"], "bills": bills,
            "steps": steps or []}


def _when(arguments: dict) -> str:
    """ " in November 2026", " from Nov 10 to Nov 20, 2026", " from Nov 10, 2026" or "" (no dates)."""
    try:
        start = date.fromisoformat(arguments["date_from"]) if arguments.get("date_from") else None
        end = date.fromisoformat(arguments["date_to"]) if arguments.get("date_to") else None
    except (TypeError, ValueError):
        return ""
    short = lambda d: f"{d:%b} {d.day}"
    if start and end and start.day == 1 and (start.year, start.month) == (end.year, end.month)             and end.day == calendar.monthrange(end.year, end.month)[1]:
        return f" in {start:%B %Y}"
    if start and end:
        return f" from {short(start)} to {short(end)}, {end.year}" if start.year == end.year else             f" from {short(start)}, {start.year} to {short(end)}, {end.year}"
    if start:
        return f" from {short(start)}, {start.year}"
    return f" up to {short(end)}, {end.year}" if end else ""


def month_label(month):
    try:
        return date.fromisoformat(month + "-01").strftime("%B %Y")
    except (TypeError, ValueError):
        return "the selected month"


def step_text(step: dict, names: dict[str, str]) -> str:
    """One look-up in plain words, with no ids and no amounts (the answer has those)."""
    arguments, found = step.get("arguments") or {}, step.get("found") or {}
    if "refused" in found:
        return f"Tried a look-up that was turned down: {found['refused']}"
    person = arguments.get("person_id")
    who = names.get(person, "someone else") if person else "everyone you can see"
    category, shop = arguments.get("category"), arguments.get("shop")
    what = f"{category} spending" if category else f"spending at {shop}" if shop else "all spending"
    if step["name"] == "spend_total":
        text = f"Added up {what} for {who}"
    elif step["name"] == "spend_by":
        text = f"Compared {what} by {arguments.get('group_by', 'group')} for {who}"
    elif step["name"] == "list_bills":
        text = f"Listed the bills for {who}"
        text += f" ({category} only)" if category else f" at {shop}" if shop else ""
    elif step["name"] == "reconciliation_status":
        return f"Checked statement lines, matches and open flags for {who} in {month_label(arguments.get('month'))}."
    elif step["name"] == "open_flags":
        count = found.get("flags", 0)
        return f"Checked what is waiting for a look for {who}: " + (
            "nothing open" if not count else "1 open" if count == 1 else f"{count} open")
    else:
        text = f"Looked at saved bills for {who}"
    text += _when(arguments)
    if found.get("nothing"):
        return text + ": no saved bills match"
    count = found.get("bills", 0)
    return text + (": 1 bill" if count == 1 else f": {count} bills")


def offline_example(question, person_id, name, people, trace):
    """Answer the demo's November 2026 starter questions from the same scoped ledger."""
    prompts = {
        f"How much did {name} spend in November?": "total",
        f"How much went on groceries for {name} in November?": "groceries",
        f"Which shop cost the most for {name} in November?": "shop",
    }
    normalized = " ".join(question.casefold().rstrip("?.!").split())
    normalized = normalized.removesuffix(" 2026")
    kind = {q.casefold().rstrip("?"): value for q, value in prompts.items()}.get(normalized)
    if re.fullmatch(r"(?:total )?(?:spend|spending|expenses) (?:of|for) " +
                    re.escape(name.casefold()) + r" in november", normalized):
        kind = "total"
    if not kind:
        return None
    ledger = lookups.Ledger(people)
    filters = dict(person_id=person_id, date_from="2026-11-01", date_to="2026-11-30")
    if kind == "groceries":
        filters["category"] = "groceries"
    if kind == "shop":
        data = ledger.spend_by("shop", **filters)
        tool = "spend_by"
    else:
        data = ledger.spend_total(**filters)
        tool = "spend_total"
    arguments = {**filters, **({"group_by": "shop"} if kind == "shop" else {})}
    trace.append({"name": tool, "arguments": arguments, "found": turn.found(data)})
    if data.get("found") == "nothing":
        return {"answer": f"No saved bills match this question for {name} in November 2026.",
                "bill_ids": [], "figures": [], "tools_used": [tool]}
    if data.get("found") == "incomplete" or "total_cents" not in data:  # an item with no amount: no exact figure
        count = data.get("items_without_amount", 1)
        return {"answer": f"I can't give an exact total for {name}: {count} {'item has' if count == 1 else 'items have'} "
                          "no amount on the bill. You can check it on the Receipts tab.",
                "bill_ids": [b["bill_id"] for b in data.get("bills", [])], "figures": [], "tools_used": [tool]}
    bills = data["bills"]
    if kind == "shop":
        amount = data["groups"][0]["total_cents"]
        shops = [g["group"] for g in data["groups"] if g["total_cents"] == amount]
        text = f"Highest shop spending for {name} in November 2026: {', '.join(shops)} ({money_text(amount)}{' per shop' if len(shops) > 1 else ''})."
        bills = [b for b in bills if b["shop"] in shops]
    else:
        amount = data["total_cents"]
        category = " on groceries before tax" if kind == "groceries" else ""
        text = f"{name} spent {money_text(amount)}{category} in November 2026, based on {data['bill_count']} saved bills."
    return {"answer": text, "figures": [amount], "bill_ids": [b["bill_id"] for b in bills], "tools_used": [tool]}


def ask(chat_id: str, question: str, person_id: str | None, caller_id: str, today: str | None,
        complete=None) -> dict:
    """Answers once per chat id: asked again (a retried step), the saved answer comes back."""
    caller = _caller(caller_id, person_id)
    with db.session() as conn:
        saved = conn.execute("select * from chats where id = ?", (chat_id,)).fetchone()
        if saved:
            ids = json.loads(saved["bill_ids"])
            result = {"answer": saved["answer"], "figures": dollars_in(saved["answer"]), "tools_used": []}
            return payload(chat_id, result, _bills(conn, ids, caller))
        people = _people(conn, caller)
        if person_id and not any(p["id"] == person_id for p in people):
            raise Refused("person_not_found", 404)
    trace: list[dict] = []
    question = check_question(question)
    prompt = re.fullmatch(r"Summarize reconciliation for (\d{4}-(?:0[1-9]|1[0-2]))\.", question)
    month = prompt.group(1) if prompt else None
    if not month:
        named = re.fullmatch(r"Summarize reconciliation for ([A-Za-z]+) ([0-9]{4})\.", question)
        if named and named[1] in calendar.month_name[1:] and int(named[2]) > 0:
            month = f"{named[2]}-{list(calendar.month_name).index(named[1]):02}"
    allowed = caller.may("reconcile:read")
    if month and person_id and allowed:
        summary = lookups.Ledger(caller.people).reconciliation_status(person_id, month)
        name = next(p["name"] for p in people if p["id"] == person_id)
        text = (f"{name}, {month_label(month)}: {summary['matched']} of {summary['lines']} statement lines matched. "
                f"Open flags: {summary['open_flag_count']}." if summary["lines"] or summary["open_flag_count"]
                else f"No statement lines or open flags for {name} in {month_label(month)}.")
        result = {"answer": text, "figures": [], "tools_used": ["reconciliation_status"],
                  "bill_ids": list(dict.fromkeys(f["bill_id"] for f in summary["flags"] if f["bill_id"]))}
        trace.append({"name": "reconciliation_status", "arguments": {"person_id": person_id, "month": month}})
    else:
        result = turn.answer(question, lookups.tools(caller.people, reconciliation=allowed),
                             person_id=person_id, today=today, people=people,
                             complete=complete or partial(turn.gateway_complete, session=chat_id), trace=trace)
    names = {p["id"]: p["name"] for p in people}
    if result["answer"] == turn.NOT_ON and person_id and caller.may("receipts:read"):
        result = offline_example(question, person_id, names[person_id], caller.people, trace) or result
    with db.session() as conn:
        bills = _bills(conn, result["bill_ids"], caller)
        conn.execute("insert into chats (id, question, answer, bill_ids, created_at) values (?, ?, ?, ?, ?)",
                     (chat_id, question.strip(), result["answer"], json.dumps([b["bill_id"] for b in bills]),
                      db.now()))
    return payload(chat_id, result, bills, [step_text(step, names) for step in trace])
