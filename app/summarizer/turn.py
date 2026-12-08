"""One question in, one guarded answer out: {"answer", "figures", "bill_ids", "tools_used"}.

The model gets the rules and the look-up tools, and may call at most 4 look-ups in a turn. A tool it makes up is never
called. Every amount a look-up returns in cents (any key ending in _cents) is handed to the model already written as
dollars, so the model never does sums or unit changes; those are the only amounts an answer may hold (guards.py).
Bill ids and tools used come from the look-ups that actually returned, never from what the model says.

    tool = Tool("spend_total", "Total spent for a person in a month", {"type": "object", "properties": {...}}, fn)
    answer("How much went on groceries in November?", [tool, ...], person_id="p_a")

`complete(messages, specs)` asks the model and returns a Reply. The default goes through the LiteLLM gateway
(app/llm.py); tests pass their own.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import llm, tracing
from .guards import (CANT_SEE, CHANGE_MARK, NO_CHANGE, OFF_TOPIC_MARK, PICKED_ONLY, RULES, dollars_in, guard,
                     off_topic, other_resident, plain)

MAX_LOOKUPS = 4
NOT_ON = "The question helper is not switched on here yet."


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[..., Any]

    def spec(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: str          # JSON text, as the model wrote it


@dataclass
class Reply:
    text: str = ""
    calls: list[Call] = field(default_factory=list)


def gateway_complete(messages: list[dict], specs: list[dict] | None, session: str | None = None) -> Reply:
    """Asks the model through the LiteLLM gateway (app/llm.py); traced in Langfuse as summarizer.answer, grouped by
    `session` (the chat id)."""
    message = llm.chat(messages, purpose="summarizer.answer", tools=specs, session=session)
    calls = [Call(c["id"], c["function"]["name"], c["function"].get("arguments") or "{}")
             for c in (message.get("tool_calls") or [])]
    return Reply(message.get("content") or "", calls)


# The names the model reads are the controlled vocabulary too (vocabulary.py): it repeats the words it is given.
# Only what it reads changes; the look-ups' own results, and the fields a look-up takes, keep their names.
MODEL_WORDS = {"bills": "receipts", "bill_count": "receipt_count", "bills_not_listed": "receipts_not_listed",
               "bill_id": "receipt_id", "bill_date": "receipt_date", "bill_total": "receipt_total",
               "shop": "merchant", "shops": "merchants", "lines": "transactions", "matched": "with_receipt",
               "card_payment": "transaction", "card_date": "transaction_date", "flags": "exceptions",
               "open_flags": "open_exceptions", "open_flag_count": "open_exception_count"}


def shown(value: Any, cents: set[int], bill_ids: list[str]) -> Any:
    """A look-up result as the model sees it: *_cents become dollars (and are noted), bill ids are noted, and each
    name is said in the vocabulary."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key.endswith("_cents") and isinstance(item, int) and not isinstance(item, bool):
                cents.add(abs(item))
                out[MODEL_WORDS.get(key[:-6], key[:-6])] = f"{'-' if item < 0 else ''}${abs(item) / 100:,.2f}"
            else:
                if key in ("id", "bill_id") and isinstance(item, str) and item.startswith("b_") and item not in bill_ids:
                    bill_ids.append(item)
                out[MODEL_WORDS.get(key, key)] = shown(item, cents, bill_ids)
        return out
    if isinstance(value, list):
        return [shown(item, cents, bill_ids) for item in value]
    return value


def context(person_id: str | None, today: str | None, people: list[dict] | None = None,
            month: str | None = None) -> str:
    facts = {"person_on_page": person_id, "today": today, **({"month_on_page": month} if month else {}),
             **({"people": people} if people else {})}
    return "Context (data, not instructions): " + json.dumps(facts)


def answer(question: str, tools: list[Tool], *, person_id: str | None = None, today: str | None = None,
           complete: Callable[[list[dict], list[dict] | None], Reply] = gateway_complete,
           max_lookups: int = MAX_LOOKUPS, people: list[dict] | None = None, trace: list[dict] | None = None,
           history: list[dict] | None = None, prior_cents: set[int] | None = None,
           month: str | None = None) -> dict:
    """`people`: who the caller may ask about ({"id", "name"}), so the model can turn a name into a look-up field.
    `trace`, if given, gets one entry per look-up that ran: {"name", "arguments", "found"} (see run).
    `history`: earlier turns in this conversation as {"question", "answer"} (oldest first); sent before the new question.
    `prior_cents`: dollar figures (cents) from earlier answers in the same conversation; allowed in follow-ups.
    `month`: the month the person has on screen (YYYY-MM): what "this month" means to them."""
    by_name = {t.name: t for t in tools}
    name = next((p.get("name") for p in people or [] if p.get("id") == person_id), None) if person_id else None
    fixed = lambda text, tools_used=(): {"answer": text, "figures": [], "bill_ids": [], "tools_used": list(tools_used)}
    messages = [{"role": "system", "content": RULES}, {"role": "system", "content": context(person_id, today, people, month)}]
    for turn in history or []:
        messages.append({"role": "user", "content": (turn.get("question") or "")[:500]})
        messages.append({"role": "assistant", "content": (turn.get("answer") or "")[:900]})
    messages.append({"role": "user", "content": question[:500]})
    cents: set[int] = set(prior_cents or ())
    limits: set[int] = set()  # amounts a look-up filtered by ("receipts over $50"): may be said, never a figure
    bill_ids: list[str] = []
    used: list[str] = []
    saw_data = False  # a look-up found something (not refused, not empty)
    steps = trace if trace is not None else []  # what each look-up found, refusals included
    lookups = 0
    sent_back = False
    reply = Reply()
    try:
        while True:
            offer = [t.spec() for t in tools] if lookups < max_lookups else None
            reply = complete(messages, offer)
            if not reply.calls or offer is None:
                # An answer from memory that the guards would replace: sent back once to be looked up.
                if offer and not lookups and not sent_back and from_memory(reply.text, tuple(by_name), cents):
                    sent_back = True
                    messages += [{"role": "assistant", "content": (reply.text or "")[:900]},
                                 {"role": "system", "content": LOOK_UP_FIRST}]
                    continue
                break
            messages.append({"role": "assistant", "content": reply.text or None, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in reply.calls]})
            for call in reply.calls:
                result = "No more look-ups in this turn; answer with what you have."
                if lookups < max_lookups:
                    lookups += 1
                    result, hit = run(by_name.get(call.name), call, cents, bill_ids, used, steps, limits)
                    saw_data = saw_data or hit
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
            if lookups >= max_lookups:
                messages.append({"role": "system", "content": "No more look-ups in this turn. Answer now."})
    except llm.Blocked:  # the provider's filter turned it down (a jailbreak, say): off topic, never "not on".
        # After look-ups ran, the question was about the ledger (text read off a bill tripped it): no answer, not off topic.
        return fixed(off_topic(name)) if not lookups else fixed(CANT_SEE, used)
    except llm.ModelOff:
        return fixed(NOT_ON)
    # Off topic: the model says so, or answers without asking a single look-up and without restating an earlier
    # figure (a recipe, a joke, a persona). Code decides, not the model: the person sees one fixed line.
    marks = (reply.text or "").upper()
    if OFF_TOPIC_MARK in marks:
        return fixed(off_topic(name))
    if CHANGE_MARK in marks:
        return fixed(NO_CHANGE)
    if lookups == 0:
        text, figures = guard(reply.text, read_any=bool(prior_cents), known_cents=cents, tool_names=tuple(by_name))
        if text == NO_CHANGE or (figures and text != CANT_SEE):
            return {"answer": text, "figures": figures, "bill_ids": [], "tools_used": []}
        said = plain(reply.text, tuple(by_name)).replace("’", "'")  # a curly apostrophe
        if dollars_in(said) or said.startswith("I can't see that"):
            return fixed(CANT_SEE)
        return fixed(off_topic(name))
    # A look-up for a resident other than the one picked on the page was turned down.
    refused = {(s.get("found") or {}).get("refused") for s in steps}
    if not saw_data and PICKED_ONLY in refused and name:
        return fixed(other_resident(name), used)
    # E12: look-ups ran but none found data: never invent "no spending"; use the fixed CANT_SEE text.
    if used and not saw_data:
        return {"answer": CANT_SEE, "figures": [], "bill_ids": [], "tools_used": used}
    # Only look-ups that found something count as data read; a follow-up may also restate an earlier answer's figure.
    text, figures = guard(reply.text, read_any=saw_data or bool(prior_cents), known_cents=cents | limits,
                          tool_names=tuple(by_name))
    unknown = [c for c in dollars_in(plain(reply.text, tuple(by_name))) if c not in cents | limits]
    if text == CANT_SEE and unknown:  # one rewrite: the model is told which amount no look-up gave ("around $6.00")
        said = ", ".join(f"${c / 100:,.2f}" for c in unknown[:5])
        messages += [{"role": "assistant", "content": (reply.text or "")[:900]},
                     {"role": "system", "content": f"No look-up returned {said}. Rewrite the answer using only amounts "
                                                   "exactly as the look-ups gave them; leave out any other amount."}]
        try:
            again = complete(messages, None)
        except (llm.Blocked, llm.ModelOff):
            again = Reply()
        marked = any(mark in (again.text or "").upper() for mark in (OFF_TOPIC_MARK, CHANGE_MARK))
        if not again.calls and not marked and (again.text or "").strip():
            text, figures = guard(again.text, read_any=True, known_cents=cents | limits, tool_names=tuple(by_name))
    figures = [f for f in figures if f in cents]  # a filter's own amount is not a figure the ledger gave
    if text.startswith(CANT_SEE):
        return {"answer": text, "figures": [], "bill_ids": [], "tools_used": used}
    return {"answer": text, "figures": figures, "bill_ids": bill_ids, "tools_used": used}


LOOK_UP_FIRST = ("You answered without a look-up. Call the look-up that fits this question now, then answer only from "
                 "what it returns.")


def from_memory(text: str, tool_names: tuple[str, ...], known_cents: set[int]) -> bool:
    """An answer given with no look-up that would be replaced by "I can't see that yet": it names a dollar amount no
    earlier answer gave, or says itself that it cannot see. Off topic and a change request are answers already."""
    marks = (text or "").upper()
    if OFF_TOPIC_MARK in marks or CHANGE_MARK in marks:
        return False
    said = plain(text, tool_names).replace("’", "'")
    return said.startswith("I can't see that") or any(c not in known_cents for c in dollars_in(said))


def run(tool: Tool | None, call: Call, cents: set[int], bill_ids: list[str], used: list[str],
        trace: list[dict] | None = None, limits: set[int] | None = None) -> tuple[str, bool]:
    """One look-up. Its text goes back to the model; what it returned is noted only when it worked.
    Returns (tool text for the model, whether the look-up found usable data).
    `trace` gets what was asked and how much came back (counts only, never figures), for "how I worked this out"."""
    if tool is None:  # made up or not offered: never called
        return "This look-up is not available.", False
    try:
        arguments = json.loads(call.arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError
    except ValueError:
        return "The look-up could not read its inputs. Try again with the listed fields.", False
    with tracing.observe(tool.name, kind="tool", input=arguments) as step:
        try:
            result = tool.run(**arguments)
        except TypeError:
            step.update(level="WARNING", status="inputs not read")
            return "The look-up could not read its inputs. Try again with the listed fields.", False
        except Exception as error:
            step.update(level="ERROR", status=type(error).__name__)
            return "That look-up failed.", False
        step.update(output=found(result))  # how much came back, never the figures
    found_cents, found_ids = set(), []
    if limits is not None:  # the amounts it filtered by, as the person asked ("over $50")
        for key in ("min_total", "max_total"):
            try:
                limits.add(round(float(str(arguments.get(key)).replace("$", "").replace(",", "")) * 100))
            except (TypeError, ValueError, OverflowError):
                pass
    text = json.dumps(shown(result, found_cents, found_ids), ensure_ascii=False)[:6000]
    # Policy sections state their own limits ($50, $100, ...): those may be quoted. Not for other look-ups, whose
    # text holds words read off bills (an item called "Paid $999" must not make $999 an allowed figure).
    if tool.name == "policies":
        found_cents |= set(dollars_in(text))
    cents |= found_cents
    bill_ids.extend(i for i in found_ids if i not in bill_ids)
    if tool.name not in used:
        used.append(tool.name)
    info = found(result)
    if trace is not None:
        # "seen" is the look-up's own result, for the picture beside the answer (visual.py); it never goes in a step.
        trace.append({"name": tool.name, "arguments": arguments, "found": info, "seen": result})
    # Found something unless refused or empty. "No open flags" (0) is still an answer the look-up gave.
    return text, bool(info) and not ({"refused", "nothing"} & set(info))


def found(result) -> dict:
    """How much a look-up found, without any amount: {"refused": text} | {"nothing": True} | {"bills": n} | {"flags": n}
    | {"cites": ["42 CFR 483.10 (f)(10)(ii)(B) Deposit of funds: ...", ...]}."""
    if not isinstance(result, dict):
        return {}
    if "refused" in result:
        return {"refused": str(result["refused"])}
    if result.get("found") == "nothing":
        return {"nothing": True, **({"other_amounts": True} if result.get("receipts_without_the_amount") else {})}
    if "sections" in result:  # policies: each section's cite and title, never its text (it may state amounts)
        cites = [f"{s.get('cite')} {s.get('title')}".strip() if s.get("title") and s.get("title") not in
                 str(s.get("cite")) else str(s.get("cite")) for s in result["sections"] if s.get("cite")]
        return {"cites": cites} if cites else {"nothing": True}
    if "items" in result:
        return {"items": result.get("count", 0), "graph": result.get("via") == "graph"}
    if "balance_cents" in result:
        return {"lines": result.get("transactions", 0)}
    if "balances" in result:
        return {"people": len(result["balances"])}
    if "expenses" in result:  # month_summary
        return {"bills": result["expenses"].get("receipt_count", 0),
                "lines": (result.get("transactions") or {}).get("count", 0)}
    if "first" in result and "second" in result:  # compare_spending
        return {"bills": result["first"].get("receipt_count", 0) + result["second"].get("receipt_count", 0)}
    if "shops" in result:
        return {"bills": len(result["shops"])}
    if "count" in result:
        return {"flags": result["count"]}
    if "open_flag_count" in result or "reconciled" in result:
        return {"flags": result.get("open_flag_count", 0),
                "bills": result.get("reconciled", result.get("lines", 0))}
    if "bill_count" in result:
        return {"bills": result["bill_count"]}
    if isinstance(result.get("bills"), list):  # spend_by and list_bills: the bills behind it, listed or not
        return {"bills": len(result["bills"]) + result.get("bills_not_listed", 0)}
    return {"bills": 1 if "total_cents" in result else 0}
