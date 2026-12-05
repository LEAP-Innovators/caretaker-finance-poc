"""POST /chat: one question in a conversation, one guarded answer out (spec 4 and 5.3).

    {"conversation_id", "chat_id", "answer", "figures": [{"label", "cents"}], "bill_ids", "tools_used",
     "bills": [...], "steps": [str], "a2ui": {A2UI v1.0 createSurface message, a2ui.py}}

A conversation holds many turns. The page sends conversation_id with every question; omit it (or "New chat") to
start a new one. The last HISTORY turns go to the model; figures from earlier answers in the same conversation are
allowed by the guards. Each turn still has its own chat_id so a Temporal retry returns the same saved answer.

GET /chats?person_id=… lists that resident's conversations for the caller; GET /chats/{id} opens one.

Guardrails: with a resident picked on the page, the model hears of that resident only and the look-ups read only
their data; a question naming another resident gets a fixed reply before any model call. A question that is not about
the residents' money gets a fixed reply too (turn.py).
"""
from __future__ import annotations

import calendar
import json
import re
from datetime import date
from functools import partial

from fastapi import HTTPException

from .. import access, db
from . import a2ui, lookups, turn, visual
from .guards import CANT_SEE, NO_CHANGE, dollars_in, off_topic, other_resident

MAX_QUESTION = 500
HISTORY = 6  # earlier Q&A pairs sent with the new question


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


def names_other_resident(conn, question: str, person_id: str) -> bool:
    """True when the question names any resident other than the one picked on the page (theirs or not), by full name
    or by a first or last name ("Bernard", "Mrs. Hughes"). The picked resident's own name is taken out first, so "Ann"
    is not found inside "Ann Lee", and a name part the picked resident shares does not count."""
    word = lambda name: rf"(?<!\w){re.escape(name)}(?!\w)"
    rows = conn.execute("select id, name from people").fetchall()
    picked = next((r["name"] or "" for r in rows if r["id"] == person_id), "")
    rest = re.sub(word(picked), " ", question, flags=re.I) if picked else question
    own = {part.casefold() for part in picked.split()}
    for row in rows:
        if row["id"] == person_id or not row["name"]:
            continue
        parts = [row["name"]] + [p for p in row["name"].split() if len(p) >= 3 and p.casefold() not in own]
        if any(re.search(word(part), rest, re.I) for part in parts):
            return True
    return False


def _figure_labels(cents_list: list[int]) -> list[dict]:
    return [{"label": money_text(cents), "cents": cents} for cents in cents_list]


def payload(conversation_id: str, chat_id: str, result: dict, bills: list[dict],
            steps: list[str] | None = None, summary: dict | None = None) -> dict:
    return {"conversation_id": conversation_id, "chat_id": chat_id, "answer": result["answer"],
            "figures": _figure_labels(result["figures"]),
            "bill_ids": [b["bill_id"] for b in bills], "tools_used": result["tools_used"], "bills": bills,
            "steps": steps or [], "summary": summary,
            "a2ui": a2ui.answer_surface(chat_id, result["answer"], bills, steps or [], result["figures"], summary)}


FIXED = {CANT_SEE, NO_CHANGE, turn.NOT_ON}


def _picture(result: dict, trace: list[dict], names: dict[str, str], person_id: str | None = None,
             caller: access.Caller | None = None) -> dict | None:
    """The picture beside an answer (visual.py), only for a real answer: a fixed line (can't see, not on, another
    resident, off topic, no change) gets none, so a picture never stands beside a refusal."""
    text = result["answer"]
    if not result["tools_used"] or text in FIXED or text.startswith((CANT_SEE, "I can only answer about",
                                                                     "I can only help with")):
        return None
    summary = visual.build(trace, names)
    if summary and summary.get("flags") and person_id and caller and caller.sees(person_id):
        # What waits for a look, as it stands now, with what the caller may do about it right in the chat.
        month = summary["flags"][0]["month"] or None
        with db.session() as conn:
            rows = lookups.reconcile.list_flags(conn, person_id)
        items, more = visual.tasks(rows, month, caller.may("reconcile:write"))
        if items:
            summary["flags"] = items
            summary.pop("flags_more", None)
            if more:
                summary["flags_more"] = more
    return summary


def _saved_picture(row) -> dict | None:
    try:
        value = json.loads(row["visual"] or "null")
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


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
    elif step["name"] == "fund_rules":
        pages = found.get("pages") or []
        if found.get("nothing") or not pages:
            return "Looked up the fund rules: no matching section"
        page = pages[0]
        return f"Looked up the fund rules: cited page {page}"
    elif step["name"] in ("graph_shops", "graph_flags"):
        count = found.get("bills", found.get("flags", 0))
        label = "shops" if step["name"] == "graph_shops" else "flags"
        return f"Followed the graph for {who}: {count} {label}" if count else f"Followed the graph for {who}: nothing"
    else:
        text = f"Looked at saved bills for {who}"
    text += _when(arguments)
    if found.get("nothing"):
        return text + ": no saved bills match"
    count = found.get("bills", 0)
    return text + (": 1 bill" if count == 1 else f": {count} bills")


def _load_history(conn, conversation_id: str) -> tuple[list[dict], set[int]]:
    """Earlier turns in this conversation (oldest first), capped to HISTORY, plus every figure they used."""
    rows = conn.execute(
        """select question, answer, figures from chats where conversation_id = ?
           order by created_at asc, rowid asc""", (conversation_id,)).fetchall()
    prior_cents: set[int] = set()
    for row in rows:
        try:
            prior_cents.update(int(c) for c in json.loads(row["figures"] or "[]"))
        except (TypeError, ValueError):
            prior_cents.update(dollars_in(row["answer"]))
    recent = rows[-HISTORY:] if rows else []
    return [{"question": r["question"], "answer": r["answer"]} for r in recent], prior_cents


def _get_conversation(conn, conversation_id: str | None, caller_id: str, person_id: str | None,
                      title: str) -> tuple[str, bool]:
    """Return (conversation_id, created_new). Missing/blank id starts a new conversation; ask() writes it together
    with its first answer, so a question that fails leaves no empty past chat."""
    if conversation_id in (None, ""):
        return db.new_id("cv"), True
    if not isinstance(conversation_id, str):
        raise Refused("invalid_conversation", 422)
    row = conn.execute("select * from conversations where id = ?", (conversation_id,)).fetchone()
    if not row or row["caller_id"] != caller_id:
        raise Refused("conversation_not_found", 404)
    if (row["person_id"] or None) != (person_id or None):
        raise Refused("conversation_person_mismatch", 409)
    return conversation_id, False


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
    trace.append({"name": tool, "arguments": arguments, "found": turn.found(data), "seen": data})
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
        complete=None, conversation_id: str | None = None) -> dict:
    """Answers once per chat id (Temporal retry-safe). conversation_id ties turns together for follow-ups."""
    caller = _caller(caller_id, person_id)
    question = check_question(question)
    with db.session() as conn:
        saved = conn.execute("select * from chats where id = ?", (chat_id,)).fetchone()
        if saved:
            ids = json.loads(saved["bill_ids"] or "[]")
            try:
                figures = [int(c) for c in json.loads(saved["figures"] or "[]")]
            except (TypeError, ValueError):
                figures = dollars_in(saved["answer"])
            result = {"answer": saved["answer"], "figures": figures, "tools_used": json.loads(saved["tools_used"] or "[]")}
            # Temporal retry of the same turn: same answer, no steps (the first response already had them).
            return payload(saved["conversation_id"] or "", chat_id, result, _bills(conn, ids, caller), [],
                           _saved_picture(saved))

        people = _people(conn, caller)
        if person_id and not any(p["id"] == person_id for p in people):
            raise Refused("person_not_found", 404)
        conversation_id, new = _get_conversation(conn, conversation_id, caller_id, person_id, question)
        history, prior_cents = _load_history(conn, conversation_id)
        elsewhere = bool(person_id) and names_other_resident(conn, question, person_id)

    trace: list[dict] = []
    prompt = re.fullmatch(r"Summarize reconciliation for (\d{4}-(?:0[1-9]|1[0-2]))\.", question)
    month = prompt.group(1) if prompt else None
    if not month:
        named = re.fullmatch(r"Summarize reconciliation for ([A-Za-z]+) ([0-9]{4})\.", question)
        if named and named[1] in calendar.month_name[1:] and int(named[2]) > 0:
            month = f"{named[2]}-{list(calendar.month_name).index(named[1]):02}"
    allowed = caller.may("reconcile:read")
    names = {p["id"]: p["name"] for p in people}
    if elsewhere:  # another resident by name: one fixed line, and the model is never asked
        result = {"answer": other_resident(names[person_id]), "figures": [], "tools_used": [], "bill_ids": []}
    elif month and person_id and allowed:
        summary = lookups.Ledger(caller.people).reconciliation_status(person_id, month)
        name = next(p["name"] for p in people if p["id"] == person_id)
        text = (f"{name}, {month_label(month)}: {summary['matched']} of {summary['lines']} statement lines matched. "
                f"Open flags: {summary['open_flag_count']}." if summary["lines"] or summary["open_flag_count"]
                else f"No statement lines or open flags for {name} in {month_label(month)}.")
        result = {"answer": text, "figures": [], "tools_used": ["reconciliation_status"],
                  "bill_ids": list(dict.fromkeys(f["bill_id"] for f in summary["flags"] if f["bill_id"]))}
        trace.append({"name": "reconciliation_status", "arguments": {"person_id": person_id, "month": month},
                      "seen": summary})
    else:
        result = turn.answer(question, lookups.tools(caller.people, reconciliation=allowed, picked=person_id),
                             person_id=person_id, today=today,
                             people=[p for p in people if p["id"] == person_id] if person_id else people,
                             complete=complete or partial(turn.gateway_complete, session=conversation_id),
                             trace=trace, history=history, prior_cents=prior_cents)
    if result["answer"] == turn.NOT_ON and person_id and caller.may("receipts:read"):
        result = offline_example(question, person_id, names[person_id], caller.people, trace) or result
    steps = [step_text(step, names) for step in trace]
    summary = _picture(result, trace, names, person_id, caller)
    with db.session() as conn:
        bills = _bills(conn, result["bill_ids"], caller)
        bill_ids = [b["bill_id"] for b in bills]
        now = db.now()
        if new:
            conn.execute("""insert into conversations (id, caller_id, person_id, title, created_at, updated_at)
                            values (?, ?, ?, ?, ?, ?)""", (conversation_id, caller_id, person_id, question[:200], now, now))
        conn.execute(
            """insert into chats
               (id, conversation_id, question, answer, bill_ids, figures, steps, tools_used, visual, created_at)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (chat_id, conversation_id, question, result["answer"], json.dumps(bill_ids),
             json.dumps(result["figures"]), json.dumps(steps), json.dumps(result["tools_used"]),
             json.dumps(summary), now))
        conn.execute("update conversations set updated_at = ? where id = ?", (now, conversation_id))
    return payload(conversation_id, chat_id, result, bills, steps, summary)


def list_conversations(caller_id: str, person_id: str | None = None) -> list[dict]:
    """The caller's past chats for one resident (or chats with no resident if person_id is omitted), newest first,
    each with how many questions it has and its latest answer, short."""
    caller = _caller(caller_id, person_id)
    with db.session() as conn:
        if person_id:
            rows = conn.execute(
                """select c.id, c.person_id, c.title, c.created_at, c.updated_at,
                          (select count(*) from chats t where t.conversation_id = c.id) as turns,
                          (select t.answer from chats t where t.conversation_id = c.id
                           order by t.created_at desc, t.rowid desc limit 1) as last
                   from conversations c
                   where c.caller_id = ? and c.person_id = ?
                   order by c.updated_at desc,
                            (select max(t.rowid) from chats t where t.conversation_id = c.id) desc""",
                (caller.id, person_id)).fetchall()
        else:
            rows = conn.execute(
                """select c.id, c.person_id, c.title, c.created_at, c.updated_at,
                          (select count(*) from chats t where t.conversation_id = c.id) as turns,
                          (select t.answer from chats t where t.conversation_id = c.id
                           order by t.created_at desc, t.rowid desc limit 1) as last
                   from conversations c
                   where c.caller_id = ? and c.person_id is null
                   order by c.updated_at desc,
                            (select max(t.rowid) from chats t where t.conversation_id = c.id) desc""",
                (caller.id,)).fetchall()
    # turns: questions asked in it; last: its latest answer, cut short (a reminder of where it stopped).
    return [{"conversation_id": r["id"], "person_id": r["person_id"], "title": r["title"],
             "created_at": r["created_at"], "updated_at": r["updated_at"], "turns": r["turns"],
             "last": _short(r["last"])} for r in rows]


def _short(text: str | None, limit: int = 120) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def get_conversation(conversation_id: str, caller_id: str) -> dict:
    """One conversation with every turn, bills and steps. Only the owner may open it."""
    caller = _caller(caller_id, None)
    with db.session() as conn:
        row = conn.execute("select * from conversations where id = ?", (conversation_id,)).fetchone()
        if not row or row["caller_id"] != caller.id:
            raise Refused("conversation_not_found", 404)
        turns = conn.execute(
            """select * from chats where conversation_id = ? order by created_at asc, rowid asc""",
            (conversation_id,)).fetchall()
        messages = []
        for turn_row in turns:
            ids = json.loads(turn_row["bill_ids"] or "[]")
            try:
                figures = [int(c) for c in json.loads(turn_row["figures"] or "[]")]
            except (TypeError, ValueError):
                figures = dollars_in(turn_row["answer"])
            bills, steps = _bills(conn, ids, caller), json.loads(turn_row["steps"] or "[]")
            summary = _saved_picture(turn_row)
            messages.append({
                "chat_id": turn_row["id"], "question": turn_row["question"], "answer": turn_row["answer"],
                "figures": _figure_labels(figures), "bill_ids": ids,
                "bills": bills,
                "steps": steps, "summary": summary,
                "a2ui": a2ui.answer_surface(turn_row["id"], turn_row["answer"], bills, steps, figures, summary),
                "tools_used": json.loads(turn_row["tools_used"] or "[]"),
                "created_at": turn_row["created_at"],
            })
    return {"conversation_id": row["id"], "person_id": row["person_id"], "title": row["title"],
            "created_at": row["created_at"], "updated_at": row["updated_at"], "messages": messages}
