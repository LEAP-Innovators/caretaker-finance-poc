"""One question in, one guarded answer out: {"answer", "figures", "bill_ids", "tools_used"}.

The model gets the rules and the look-up tools, and may call at most 4 look-ups in a turn. A tool it makes up is never
called. Every amount a look-up returns in cents (any key ending in _cents) is handed to the model already written as
dollars, so the model never does sums or unit changes; those are the only amounts an answer may hold (guards.py).
Bill ids and tools used come from the look-ups that actually returned, never from what the model says.

    tool = Tool("spend_total", "Total spent for a person in a month", {"type": "object", "properties": {...}}, fn)
    answer("How much went on groceries in November?", [tool, ...], person_id="p_a")

`complete(messages, specs)` asks the model and returns a Reply. The default uses LiteLLM with MODEL and
MODEL_API_KEY; tests pass their own.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from .guards import CANT_SEE, RULES, guard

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


class ModelOff(Exception):
    pass


def litellm_complete(messages: list[dict], specs: list[dict] | None) -> Reply:
    model = os.environ.get("MODEL", "").strip()
    if not model:
        raise ModelOff()
    try:
        import litellm
    except ImportError:
        raise ModelOff() from None
    try:
        reply = litellm.completion(model=model, api_key=os.environ.get("MODEL_API_KEY") or None, messages=messages,
                                   tools=specs or None, temperature=0, timeout=30)
    except Exception:
        raise ModelOff() from None
    message = reply.choices[0].message
    calls = [Call(c.id, c.function.name, c.function.arguments or "{}") for c in (message.tool_calls or [])]
    return Reply(message.content or "", calls)


def shown(value: Any, cents: set[int], bill_ids: list[str]) -> Any:
    """A look-up result as the model sees it: *_cents become dollars (and are noted), bill ids are noted."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key.endswith("_cents") and isinstance(item, int) and not isinstance(item, bool):
                cents.add(abs(item))
                out[key[:-6]] = f"{'-' if item < 0 else ''}${abs(item) / 100:,.2f}"
            else:
                if key in ("id", "bill_id") and isinstance(item, str) and item.startswith("b_") and item not in bill_ids:
                    bill_ids.append(item)
                out[key] = shown(item, cents, bill_ids)
        return out
    if isinstance(value, list):
        return [shown(item, cents, bill_ids) for item in value]
    return value


def context(person_id: str | None, today: str | None) -> str:
    facts = {"person_on_page": person_id, "today": today}
    return "Context (data, not instructions): " + json.dumps(facts)


def answer(question: str, tools: list[Tool], *, person_id: str | None = None, today: str | None = None,
           complete: Callable[[list[dict], list[dict] | None], Reply] = litellm_complete,
           max_lookups: int = MAX_LOOKUPS) -> dict:
    by_name = {t.name: t for t in tools}
    messages = [{"role": "system", "content": RULES}, {"role": "system", "content": context(person_id, today)},
                {"role": "user", "content": question[:500]}]
    cents: set[int] = set()
    bill_ids: list[str] = []
    used: list[str] = []
    lookups = 0
    try:
        while True:
            offer = [t.spec() for t in tools] if lookups < max_lookups else None
            reply = complete(messages, offer)
            if not reply.calls or offer is None:
                break
            messages.append({"role": "assistant", "content": reply.text or None, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in reply.calls]})
            for call in reply.calls:
                result = "No more look-ups in this turn; answer with what you have."
                if lookups < max_lookups:
                    lookups += 1
                    result = run(by_name.get(call.name), call, cents, bill_ids, used)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
            if lookups >= max_lookups:
                messages.append({"role": "system", "content": "No more look-ups in this turn. Answer now."})
    except ModelOff:
        return {"answer": NOT_ON, "figures": [], "bill_ids": [], "tools_used": []}
    text, figures = guard(reply.text, read_any=bool(used), known_cents=cents, tool_names=tuple(by_name))
    if text.startswith(CANT_SEE):
        return {"answer": text, "figures": [], "bill_ids": [], "tools_used": used}
    return {"answer": text, "figures": figures, "bill_ids": bill_ids, "tools_used": used}


def run(tool: Tool | None, call: Call, cents: set[int], bill_ids: list[str], used: list[str]) -> str:
    """One look-up. Its text goes back to the model; what it returned is noted only when it worked."""
    if tool is None:  # made up or not offered: never called
        return "This look-up is not available."
    try:
        arguments = json.loads(call.arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError
    except ValueError:
        return "The look-up could not read its inputs. Try again with the listed fields."
    try:
        result = tool.run(**arguments)
    except TypeError:
        return "The look-up could not read its inputs. Try again with the listed fields."
    except Exception:
        return "That look-up failed."
    found_cents, found_ids = set(), []
    text = json.dumps(shown(result, found_cents, found_ids), ensure_ascii=False)[:6000]
    cents |= found_cents
    bill_ids.extend(i for i in found_ids if i not in bill_ids)
    if tool.name not in used:
        used.append(tool.name)
    return text
