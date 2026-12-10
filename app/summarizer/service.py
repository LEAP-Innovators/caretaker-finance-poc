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

from .. import access, db, feedback, tracing
from . import a2ui, lookups, pages, turn, visual
from .guards import CANT_SEE, CANT_SEE_START, NO_CHANGE, dollars_in, off_topic, other_resident

MAX_QUESTION = 500
HISTORY = 6  # earlier Q&A pairs sent with the new question
MONTH = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])")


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
    if not result["tools_used"] or text in FIXED or text.startswith((CANT_SEE_START, "I can only answer about",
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


def _amounts(arguments: dict) -> str:
    """The amount filters of a receipt look-up in words: " of at least $50", " of exactly $400"."""
    def said(key):
        try:
            cents = lookups._dollars(arguments.get(key), key)
        except lookups.Refusal:
            return None
        return None if cents is None else f"${cents / 100:,.2f}".removesuffix(".00")
    least, most = said("min_total"), said("max_total")
    if least and least == most:
        return f" of exactly {least}"
    return (f" of at least {least}" if least else "") + (f" of at most {most}" if most else "")


def cited_first(step: dict, answer: str) -> dict:
    """A policies step names first the section the answer cites (the most exact one), not the first one found."""
    sections = [s for s in (step.get("seen") or {}).get("sections", []) if s.get("cite")]
    cites = (step.get("found") or {}).get("cites") or []
    if step.get("name") != "policies" or len(sections) != len(cites):
        return step
    order = sorted(range(len(cites)), key=lambda i: (sections[i]["cite"] not in answer, -len(sections[i]["cite"])
                                                     if sections[i]["cite"] in answer else 0))
    return {**step, "found": {**step["found"], "cites": [cites[i] for i in order]}}


def step_text(step: dict, names: dict[str, str], picked: str | None = None) -> str:
    """One look-up in plain words, with no ids and no amounts (the answer has those). `picked`: the resident on the
    page, whom every look-up reads when it names no one."""
    arguments, found = step.get("arguments") or {}, step.get("found") or {}
    if "refused" in found:
        return f"Tried a look-up that was turned down: {found['refused']}"
    person = arguments.get("person_id") or picked
    who = names.get(person, "someone else") if person else "everyone you can see"
    category, shop = arguments.get("category"), arguments.get("shop")
    what = f"{category} expenses" if category else f"expenses at {shop}" if shop else "all expenses"
    if step["name"] == "spend_total":
        text = f"Added up {what} for {who}"
    elif step["name"] == "spend_by":
        by = {"person": "resident", "category": "expense category", "shop": "merchant"}.get(
            arguments.get("group_by"), arguments.get("group_by") or "group")
        text = f"Compared {what} by {by} for {who}"
    elif step["name"] == "list_bills":
        text = f"Listed the receipts for {who}"
        text += f" ({category} only)" if category else f" at {shop}" if shop else ""
        text += _amounts(arguments)
        if arguments.get("without_transaction"):
            text += " with no transaction"
    elif step["name"] == "reconciliation_status":
        return f"Checked transactions, reconciliation and open exceptions for {who} in {month_label(arguments.get('month'))}."
    elif step["name"] == "open_flags":
        count = found.get("flags", 0)
        return f"Checked the open exceptions for {who}: " + (
            "nothing open" if not count else "1 open" if count == 1 else f"{count} open")
    elif step["name"] == "search_items":
        count = found.get("items", 0)
        query = " ".join(str(arguments.get("query") or "").split())[:60]  # which search, when there are several
        searched = f"Searched receipt items by meaning{f' ({chr(8220)}{query}{chr(8221)})' if query else ''} for {who}"
        if found.get("nothing") or not count:
            return f"{searched}: nothing about that"
        return (f"{searched}: {count} {'item' if count == 1 else 'items'}"
                + (", then followed the graph to their transactions and exceptions" if found.get("graph") else ""))
    elif step["name"] == "compare_spending":
        months = " and ".join(month_label(arguments.get(k)) for k in ("first_month", "second_month"))
        text = f"Compared {what} for {who} in {months}"
        return text + (": no recorded receipts match" if found.get("nothing") else
                       f": {found.get('bills', 0)} {'receipt' if found.get('bills') == 1 else 'receipts'}")
    elif step["name"] == "month_summary":
        if found.get("nothing"):
            return f"Summed up {month_label(arguments.get('month'))} for {who}: nothing recorded"
        bills, lines = found.get("bills", 0), found.get("lines", 0)
        return (f"Summed up {month_label(arguments.get('month'))} for {who}: "
                f"{bills} {'receipt' if bills == 1 else 'receipts'}"
                + (f", {lines} {'transaction' if lines == 1 else 'transactions'}" if lines else ""))
    elif step["name"] == "account_balance" and "people" in found:
        return f"Took the balances of the {found['people']} residents you look after"
    elif step["name"] == "account_balance":
        if found.get("nothing"):
            return f"Looked for an opening balance for {who}: none recorded"
        count = found.get("lines", 0)
        return (f"Took the opening balance for {who} and "
                + ("no transactions since" if not count else "1 transaction since" if count == 1
                   else f"the {count} transactions since"))
    elif step["name"] == "spending_variances":
        count = found.get("flags", 0)
        return (f"Compared {month_label(arguments.get('month'))} with a usual month for {who}: "
                + ("nothing far above usual" if not count else "1 spending variance" if count == 1
                   else f"{count} spending variances"))
    elif step["name"] == "policies":
        cites = found.get("cites") or []
        if found.get("nothing") or not cites:
            return "Looked up the policies: no section covers this"
        text = f"Looked up the policies: {cites[0]}"
        if len(cites) > 1:
            text += f" and {len(cites) - 1} more {'section' if len(cites) == 2 else 'sections'}"
        return text
    elif step["name"] in ("graph_shops", "graph_flags"):
        count = found.get("bills", found.get("flags", 0))
        label = "merchants" if step["name"] == "graph_shops" else "exceptions"
        return f"Followed the graph for {who}: {count} {label}" if count else f"Followed the graph for {who}: nothing"
    else:
        text = f"Looked at recorded receipts for {who}"
    text += _when(arguments)
    if found.get("nothing"):
        return text + ": no recorded receipts match"
    count = found.get("bills", 0)
    return text + (": 1 receipt" if count == 1 else f": {count} receipts")


def no_match(trace: list[dict], names: dict[str, str], picked: str | None = None) -> str | None:
    """A no-data answer that says what was looked for, made by code from the look-up's own filters ("I can't see that
    yet: there are no recorded receipts from Walgreens for Agnes Ellis."): never a figure, never the model's words.
    None when no receipt look-up came back empty (the fixed line stays)."""
    for step in reversed(trace):
        if step["name"] not in ("spend_total", "spend_by", "list_bills") or not (step.get("found") or {}).get("nothing"):
            continue
        arguments = step.get("arguments") or {}
        person = arguments.get("person_id") or picked
        if person and person not in names:
            return None
        category = str(arguments.get("category") or "").strip()[:40]
        shop = " ".join(str(arguments.get("shop") or "").split())[:60]
        if (step.get("found") or {}).get("other_amounts"):  # receipts there, none of that amount
            return (f"{CANT_SEE_START}: no {category + ' ' if category else ''}receipt{' from ' + shop if shop else ''}"
                    f"{' for ' + names[person] if person else ''}{_when(arguments)} is{_amounts(arguments)}.")
        return (f"{CANT_SEE_START}: there are no recorded {category + ' ' if category else ''}receipts"
                f"{' from ' + shop if shop else ''}{' for ' + names[person] if person else ''}{_when(arguments)}.")
    return None


def _load_history(conn, conversation_id: str) -> tuple[list[dict], set[int]]:
    """Earlier turns in this conversation (oldest first), capped to HISTORY, plus every figure they used."""
    rows = conn.execute(
        """select question, answer, figures, context from chats where conversation_id = ?
           order by created_at asc, seq asc""", (conversation_id,)).fetchall()
    prior_cents: set[int] = set()
    for row in rows:
        try:
            prior_cents.update(int(c) for c in json.loads(row["figures"] or "[]"))
        except (TypeError, ValueError):
            prior_cents.update(dollars_in(row["answer"]))
        prior_cents.update(dollars_in(row["context"] or ""))  # a saved list's figures may be talked about again
    recent = rows[-HISTORY:] if rows else []
    # A saved scan, statement or list carries what it showed (context), so "why is this one off?" has its subject.
    return [{"question": r["question"], "answer": f"{r['answer']}\n{r['context']}" if r["context"] else r["answer"]}
            for r in recent], prior_cents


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
        f"How much did {name} spend in November?": "total",  # vocabulary-ok: words people type
        f"How much went on groceries for {name} in November?": "groceries",
        f"Which shop cost the most for {name} in November?": "shop",  # vocabulary-ok: words people type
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
        return {"answer": f"No recorded receipts match this question for {name} in November 2026.",
                "bill_ids": [], "figures": [], "tools_used": [tool]}
    if data.get("found") == "incomplete" or "total_cents" not in data:  # an item with no amount: no exact figure
        count = data.get("items_without_amount", 1)
        return {"answer": f"I can't give an exact total for {name}: {count} {'item has' if count == 1 else 'items have'} "
                          "no amount on the receipt. You can review it on the Receipts tab.",
                "bill_ids": [b["bill_id"] for b in data.get("bills", [])], "figures": [], "tools_used": [tool]}
    bills = data["bills"]
    if kind == "shop":
        amount = data["groups"][0]["total_cents"]
        shops = [g["group"] for g in data["groups"] if g["total_cents"] == amount]
        text = f"Highest merchant expenses for {name} in November 2026: {', '.join(shops)} ({money_text(amount)}{' per merchant' if len(shops) > 1 else ''})."
        bills = [b for b in bills if b["shop"] in shops]
    else:
        amount = data["total_cents"]
        category = " for groceries before tax" if kind == "groceries" else ""
        text = f"{name}'s expenses were {money_text(amount)}{category} in November 2026, based on {data['bill_count']} recorded receipts."
    return {"answer": text, "figures": [amount], "bill_ids": [b["bill_id"] for b in bills], "tools_used": [tool]}


def ask(chat_id: str, question: str, person_id: str | None, caller_id: str, today: str | None,
        complete=None, conversation_id: str | None = None, screen_month: str | None = None) -> dict:
    """Answers once per chat id (Temporal retry-safe). conversation_id ties turns together for follow-ups.
    screen_month: the month the person has on screen, so "this month" is theirs and not today's."""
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

    # One trace per question in Langfuse (app/tracing.py): the conversation is its session, the caller its user.
    with tracing.trace("summarizer.ask", session=conversation_id, user=caller_id, input=question,
                       metadata={"resident_picked": bool(person_id), "follow_up": not new}) as asked:
        trace: list[dict] = []
        prompt = re.fullmatch(r"Summarize reconciliation for (\d{4}-(?:0[1-9]|1[0-2]))\.", question)
        month = prompt.group(1) if prompt else None
        if not month:
            named = re.fullmatch(r"Summarize reconciliation for ([A-Za-z]+) ([0-9]{4})\.", question)
            if named and named[1] in calendar.month_name[1:] and int(named[2]) > 0:
                month = f"{named[2]}-{list(calendar.month_name).index(named[1]):02}"
        allowed = caller.may("reconcile:read")
        names = {p["id"]: p["name"] for p in people}
        # A greeting, a page, a how-to or a report: the chat's own reply (pages.py), and the model is never asked.
        own = None if elsewhere else pages.respond(question, names.get(person_id), screen_month, caller.may,
                                                    earlier=bool(history),
                                                    last=history[-1]["answer"] if history else None)
        opened = own[1] if own else None  # its picture: links, and what to do as it arrives
        if elsewhere:  # another resident by name: one fixed line, and the model is never asked
            result = {"answer": other_resident(names[person_id]), "figures": [], "tools_used": [], "bill_ids": []}
        elif own:
            result = {"answer": own[0], "figures": [], "tools_used": [], "bill_ids": []}
        elif month and person_id and allowed:
            summary = lookups.Ledger(caller.people).reconciliation_status(person_id, month)
            name = next(p["name"] for p in people if p["id"] == person_id)
            text = (f"{name}, {month_label(month)}: {summary['reconciled']} of {summary['lines']} transactions reconciled. "
                    f"Open exceptions: {summary['open_flag_count']}." if summary["lines"] or summary["open_flag_count"]
                    else f"No transactions or open exceptions for {name} in {month_label(month)}.")
            result = {"answer": text, "figures": [], "tools_used": ["reconciliation_status"],
                      "bill_ids": list(dict.fromkeys(f["bill_id"] for f in summary["flags"] if f["bill_id"]))}
            trace.append({"name": "reconciliation_status", "arguments": {"person_id": person_id, "month": month},
                          "seen": summary})
        else:
            result = turn.answer(pages.for_model(question, bool(history)), lookups.tools(caller.people, reconciliation=allowed, picked=person_id,
                                                         caller=caller if caller.may("safe:read") else None),
                                 person_id=person_id, today=today,
                                 people=[p for p in people if p["id"] == person_id] if person_id else people,
                                 complete=complete or partial(turn.gateway_complete, session=conversation_id),
                                 trace=trace, history=history, prior_cents=prior_cents, month=screen_month)
        if result["answer"] == turn.NOT_ON and person_id and caller.may("receipts:read"):
            result = offline_example(question, person_id, names[person_id], caller.people, trace) or result
        if result["answer"] == CANT_SEE:
            result["answer"] = no_match(trace, names, person_id) or CANT_SEE
        refused = result["answer"] == NO_CHANGE or result["answer"].startswith("I can only help with")
        named = pages.named(question) if refused and not opened else None
        if named and pages.allowed(named, caller.may):
            # The model turned away "can I see the policies?" (off topic, or a change): it asks for the page.
            text, opened = pages.answer(named, screen_month)
            result = {"answer": text, "figures": [], "tools_used": [], "bill_ids": []}
        steps = [step_text(cited_first(step, result["answer"]), names, person_id) for step in trace]
        summary = opened or _picture(result, trace, names, person_id, caller)
        if result["answer"] == NO_CHANGE:
            # "Use the Receipts or Reconciliation page": pages the first screen has no tabs for. Their links.
            shown = [p for p in pages.CHANGE_LINKS if pages.allowed(p, caller.may)]
            summary = {"title": "Where to make a change", "links": pages.links(shown, screen_month)} if shown else None
        with db.session() as conn:
            bills = _bills(conn, result["bill_ids"], caller)
            bill_ids = [b["bill_id"] for b in bills]
            now = db.now()
            if new:
                conn.execute("""insert into conversations (id, caller_id, person_id, title, created_at, updated_at)
                                values (?, ?, ?, ?, ?, ?)""", (conversation_id, caller_id, person_id, question[:200], now, now))
            elif not conn.execute("select 1 from conversations where id = ?", (conversation_id,)).fetchone():
                raise Refused("conversation_not_found", 404)  # deleted while the answer was being worked out
            conn.execute(
                """insert into chats
                   (id, conversation_id, question, answer, bill_ids, figures, steps, tools_used, visual, created_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (chat_id, conversation_id, question, result["answer"], json.dumps(bill_ids),
                 json.dumps(result["figures"]), json.dumps(steps), json.dumps(result["tools_used"]),
                 json.dumps(summary), now))
            conn.execute("update conversations set updated_at = ? where id = ?", (now, conversation_id))
        asked.update(output=result["answer"], metadata={"looked_up": result["tools_used"], "steps": len(steps)})
        return payload(conversation_id, chat_id, result, bills, steps, summary)


# Saved chats that are not a question to the model: a scanned bill, a matched card statement, a list of what waits
# for a look, or a report. They are kept like any chat (the chats list, reopening, follow-ups), as "note:<kind>" in
# tools_used, with what to show again in visual {"note": {kind, month, show}}. A list, statement or report is shown
# again as it stands now when reopened (review_for, reports); a scan keeps its bill.
NOTE_KINDS = {"scan", "statement", "review", "trend", "family"}
LIVE_NOTES = {"statement", "review", "trend", "family"}
SHOWS = {"all", "anomaly", "no_bill"}


def note(caller_id: str, body: dict) -> dict:
    """Saves (or, with chat_id, updates) one such chat. {"conversation_id", "chat_id"}."""
    kind, person_id = body.get("kind"), body.get("person_id")
    if not isinstance(kind, str) or kind not in NOTE_KINDS or not isinstance(person_id, str):
        raise Refused("invalid_note", 422)
    caller = _caller(caller_id, person_id)
    question = check_question(body.get("question"))
    month = body.get("month")
    if month is not None and not (isinstance(month, str) and re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month)):
        raise Refused("invalid_month", 422)
    show = body.get("show") or "all"
    if not isinstance(show, str) or show not in SHOWS:
        raise Refused("invalid_note", 422)
    # Words and ids are text or left out: a number or a list is refused here, never stored or sent to the database.
    if any(body.get(name) is not None and not isinstance(body.get(name), str)
           for name in ("answer", "title", "chat_id", "conversation_id")):
        raise Refused("invalid_note", 422)
    answer = str(body.get("answer") or "")[:2000]
    title = str(body.get("title") or question)[:200]
    ids = body.get("bill_ids") or []
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise Refused("invalid_note", 422)
    # What a list or statement showed, for follow-ups, built here from the flags, never taken from the page: its
    # amounts become figures a later answer may repeat (_load_history), so they must be real ones.
    context = ""
    if kind in ("review", "statement") and month and caller.may("reconcile:read"):
        from .. import anomalies
        context = anomalies.review_for(caller, person_id, month, show)["context"]
    meta = {"note": {"kind": kind, "month": month, "show": show}}
    with db.session() as conn:
        people = _people(conn, caller)
        if not any(p["id"] == person_id for p in people):
            raise Refused("person_not_found", 404)
        bill_ids = [b["bill_id"] for b in _bills(conn, ids[:50], caller)]
        now = db.now()
        chat_id = body.get("chat_id")
        if chat_id:  # the same chat, now saved or changed: its words and bill change, nothing else
            row = conn.execute("""select t.id, t.conversation_id from chats t join conversations c
                on c.id = t.conversation_id where t.id = ? and c.caller_id = ? and c.person_id = ?""",
                               (chat_id, caller.id, person_id)).fetchone()
            if not row:
                raise Refused("conversation_not_found", 404)
            conn.execute("update chats set answer = ?, bill_ids = ?, context = ? where id = ?",
                         (answer, json.dumps(bill_ids), context, chat_id))
            conn.execute("update conversations set updated_at = ? where id = ?", (now, row["conversation_id"]))
            return {"conversation_id": row["conversation_id"], "chat_id": chat_id}
        conversation_id, new = _get_conversation(conn, body.get("conversation_id") or None, caller.id, person_id, title)
        if new:
            conn.execute("""insert into conversations (id, caller_id, person_id, title, created_at, updated_at)
                            values (?, ?, ?, ?, ?, ?)""", (conversation_id, caller.id, person_id, title, now, now))
        chat_id = db.new_id("ch")
        conn.execute("""insert into chats (id, conversation_id, question, answer, bill_ids, figures, steps, tools_used,
                        visual, context, created_at) values (?, ?, ?, ?, ?, '[]', '[]', ?, ?, ?, ?)""",
                     (chat_id, conversation_id, question, answer, json.dumps(bill_ids), json.dumps([f"note:{kind}"]),
                      json.dumps(meta), context, now))
        conn.execute("update conversations set updated_at = ? where id = ?", (now, conversation_id))
    return {"conversation_id": conversation_id, "chat_id": chat_id}


def _note_meta(row) -> dict | None:
    try:
        value = json.loads(row["visual"] or "null")
    except (TypeError, ValueError):
        return None
    return value.get("note") if isinstance(value, dict) and isinstance(value.get("note"), dict) else None


def _live_note(meta: dict, person_id: str, caller: access.Caller) -> dict | None:
    """A saved list, statement or report as it stands now: {"summary", "figures"} or None."""
    from .. import anomalies, reports

    month = meta.get("month")
    if not month or not person_id:
        return None
    if meta["kind"] in ("review", "statement"):
        if not caller.may("reconcile:read"):
            return None
        live = anomalies.review_for(caller, person_id, month, meta.get("show") or "all")
        # A list says what waits now; a statement keeps what it said when it was matched.
        return {"summary": live["summary"], "figures": live["summary"]["flags"],
                "answer": live["answer"] if meta["kind"] == "review" else None}
    if not caller.may("receipts:read"):
        return None
    built = reports.build(meta["kind"], person_id, month)
    if not built:
        return None
    return {"summary": built["summary"], "figures": [1], "answer": built["answer"], "bills": built["bills"]}


def delete_conversation(conversation_id: str, caller_id: str) -> dict:
    """Deletes one of the caller's chats for good: every question and answer in it and the feedback given on them.
    Only the owner may delete it (the same rule as opening it). Receipts, transactions and exceptions it showed are
    records of their own and stay."""
    caller = _caller(caller_id, None)
    with db.session() as conn:
        row = conn.execute("select caller_id from conversations where id = ?", (conversation_id,)).fetchone()
        if not row or row["caller_id"] != caller.id:
            raise Refused("conversation_not_found", 404)
        conn.execute("delete from feedback where chat_id in (select id from chats where conversation_id = ?)",
                     (conversation_id,))
        conn.execute("delete from chats where conversation_id = ?", (conversation_id,))
        conn.execute("delete from conversations where id = ?", (conversation_id,))
    return {"deleted": conversation_id}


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
                           order by t.created_at desc, t.seq desc limit 1) as last
                   from conversations c
                   where c.caller_id = ? and c.person_id = ?
                   order by c.updated_at desc,
                            (select max(t.seq) from chats t where t.conversation_id = c.id) desc""",
                (caller.id, person_id)).fetchall()
        else:
            rows = conn.execute(
                """select c.id, c.person_id, c.title, c.created_at, c.updated_at,
                          (select count(*) from chats t where t.conversation_id = c.id) as turns,
                          (select t.answer from chats t where t.conversation_id = c.id
                           order by t.created_at desc, t.seq desc limit 1) as last,
                          (select t.bill_ids from chats t where t.conversation_id = c.id
                           order by t.created_at desc, t.seq desc limit 1) as last_bills
                   from conversations c
                   where c.caller_id = ? and c.person_id is null
                   order by c.updated_at desc,
                            (select max(t.seq) from chats t where t.conversation_id = c.id) desc""",
                (caller.id,)).fetchall()
        # A chat about no one resident keeps no preview of an answer about someone the caller no longer looks after.
        held = {r["id"] for r in rows if (ids := json.loads(r.get("last_bills") or "[]")) and _about_others(conn, ids, caller)}
    # turns: questions asked in it; last: its latest answer, cut short (a reminder of where it stopped).
    return [{"conversation_id": r["id"], "person_id": r["person_id"], "title": r["title"],
             "created_at": r["created_at"], "updated_at": r["updated_at"], "turns": r["turns"],
             "last": _short(HELD_BACK if r["id"] in held else r["last"])} for r in rows]


def _short(text: str | None, limit: int = 120) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


HELD_BACK = "This answer was about a resident you no longer look after, so it is not shown."


def _about_others(conn, bill_ids: list[str], caller: access.Caller) -> bool:
    """True when any of these bills (still there) belongs to someone the caller does not look after now."""
    rows = conn.execute(f"select person_id from bills where id in ({', '.join('?' * len(bill_ids))})",
                        bill_ids).fetchall()
    return any(not caller.sees(r["person_id"]) for r in rows)


def get_conversation(conversation_id: str, caller_id: str) -> dict:
    """One conversation with every turn, bills and steps. Only the owner may open it, and only while they still look
    after its resident: a resident moved to another caretaker takes their chats' answers along. In a chat about no one
    resident, an answer that showed receipts of someone the caller no longer looks after is held back."""
    caller = _caller(caller_id, None)
    with db.session() as conn:
        row = conn.execute("select * from conversations where id = ?", (conversation_id,)).fetchone()
        if not row or row["caller_id"] != caller.id or (row["person_id"] and not caller.sees(row["person_id"])):
            raise Refused("conversation_not_found", 404)
        turns = conn.execute(
            """select * from chats where conversation_id = ? order by created_at asc, seq asc""",
            (conversation_id,)).fetchall()
        messages, pending = [], []
        for turn_row in turns:
            ids = json.loads(turn_row["bill_ids"] or "[]")
            try:
                figures = [int(c) for c in json.loads(turn_row["figures"] or "[]")]
            except (TypeError, ValueError):
                figures = dollars_in(turn_row["answer"])
            bills, steps = _bills(conn, ids, caller), json.loads(turn_row["steps"] or "[]")
            meta, answer, live = _note_meta(turn_row), turn_row["answer"], None
            summary = None if meta else _saved_picture(turn_row)
            if len(bills) < len(set(ids)) and _about_others(conn, ids, caller):
                answer, figures, steps, summary = HELD_BACK, [], [], None
            if meta and meta["kind"] == "scan" and not bills:
                answer = f"{answer} It was not recorded; scan it again to add it."
            pending.append((meta, row["person_id"]))
            messages.append({
                "chat_id": turn_row["id"], "question": turn_row["question"], "answer": answer,
                "figures": _figure_labels(figures), "bill_ids": ids,
                "bills": bills,
                "steps": steps, "summary": summary, "note": meta["kind"] if meta else None,
                "a2ui": a2ui.answer_surface(turn_row["id"], answer, bills, steps, figures or bills, summary),
                "tools_used": json.loads(turn_row["tools_used"] or "[]"),
                "created_at": turn_row["created_at"],
            })
        rated = feedback.given(conn, caller.id, [m["chat_id"] for m in messages])
        for message in messages:
            message["feedback"] = rated.get(message["chat_id"])
    # Saved lists, statements and reports are drawn again as they stand now (outside the read above: they read too).
    for message, (meta, person_id) in zip(messages, pending):
        if meta and meta["kind"] in LIVE_NOTES and (live := _live_note(meta, person_id, caller)):
            message["summary"] = live["summary"]
            message["answer"] = live["answer"] or message["answer"]
            message["bills"] = live.get("bills") or message["bills"]
            message["a2ui"] = a2ui.answer_surface(message["chat_id"], message["answer"], message["bills"], [],
                                                  live["figures"], live["summary"])
    return {"conversation_id": row["id"], "person_id": row["person_id"], "title": row["title"],
            "created_at": row["created_at"], "updated_at": row["updated_at"], "messages": messages}
