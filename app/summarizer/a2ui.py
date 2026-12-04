"""A2UI v1.0 (https://a2ui.org/specification/v1.0-a2ui/): every chat answer as one declarative UI surface.

The agent never sends HTML or code. It sends one `createSurface` message: a flat list of components from the A2UI
basic catalog and the data they show. Any A2UI renderer can draw it (the page's own is app/web/a2ui.js; MCP clients
get the same message from the ask tool), and the renderer decides how it looks.

    {"version": "1.0", "createSurface": {"surfaceId": "chat-<chat id>", "catalogId": BASIC_CATALOG,
                                         "components": [...], "dataModel": {"answer", "steps", "bills"}}}

    root (Column)
      answer (Text)                         the guarded answer, bound to /answer
      steps_box (Column) > steps (List)     "How I worked this out": one Text per step, from /steps
      bills_box (Column) > bills (List)     one Row per bill from /bills: date, shop, amount, a "See bill" Button

The Button's action is an event, `open_bill`, whose context carries the bill's id, resident and date. The renderer sends
it back as an A2UI `action` message; the page opens that bill on the Receipts tab.

`@metadata` hints are optional (other renderers may ignore them): role "answer" (the reply text), tone "muted" (an
answer with no figure), disclosure {"title", "open"} (a section that can fold), ordered (a numbered list) and
numeric (a money figure). Every value shown comes from the guarded payload: no figure is added here.
"""
from __future__ import annotations

from datetime import date

VERSION = "1.0"
BASIC_CATALOG = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
# Components this module may emit: all from the basic catalog.
COMPONENTS = frozenset({"Text", "Column", "Row", "List", "Button"})
OPEN_BILLS = 3  # a list of up to 3 bills starts open


def _day(iso: str) -> str:
    try:
        when = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or ""
    return f"{when:%b} {when.day}"


def _money(cents: int | None) -> str:
    return "" if cents is None else f"${cents / 100:,.2f}"


def answer_surface(chat_id: str, answer: str, bills: list[dict], steps: list[str], figures: list) -> dict:
    """The A2UI message for one answer. `bills` are the payload's bills ({bill_id, person_id, shop, bill_date,
    total_cents}); `steps` its plain-words steps; `figures` only decide the muted tone (no figure, no bills)."""
    data = {
        "answer": answer,
        "steps": [{"text": step} for step in steps],
        "bills": [{"bill_id": b["bill_id"], "person_id": b["person_id"], "bill_date": b["bill_date"],
                   "when": _day(b["bill_date"]), "shop": b["shop"], "amount": _money(b.get("total_cents"))}
                  for b in bills],
    }
    answer_meta = {"role": "answer", **({"tone": "muted"} if not figures and not bills else {})}
    components = [{"id": "answer", "component": "Text", "text": {"@path": "/answer"}, "variant": "body",
                   "@metadata": answer_meta, "@accessibility": {"live": "polite"}}]
    children = ["answer"]
    if steps:
        children.append("steps_box")
        components += [
            {"id": "steps_box", "component": "Column", "children": ["steps"],
             "@metadata": {"disclosure": {"title": "How I worked this out", "open": False}}},
            {"id": "steps", "component": "List", "children": {"path": "/steps", "componentId": "step"},
             "@metadata": {"ordered": True}},
            {"id": "step", "component": "Text", "text": {"@path": "text"}, "variant": "caption"},
        ]
    if bills:
        title = "The bill behind this answer" if len(bills) == 1 else f"The {len(bills)} bills behind this answer"
        children.append("bills_box")
        components += [
            {"id": "bills_box", "component": "Column", "children": ["bills"],
             "@metadata": {"disclosure": {"title": title, "open": len(bills) <= OPEN_BILLS}}},
            {"id": "bills", "component": "List", "children": {"path": "/bills", "componentId": "bill_row"}},
            {"id": "bill_row", "component": "Row", "align": "center",
             "children": ["bill_when", "bill_shop", "bill_amount", "bill_open"]},
            {"id": "bill_when", "component": "Text", "text": {"@path": "when"}, "variant": "caption"},
            {"id": "bill_shop", "component": "Text", "text": {"@path": "shop"}, "weight": 1},
            {"id": "bill_amount", "component": "Text", "text": {"@path": "amount"}, "@metadata": {"numeric": True}},
            {"id": "bill_open_label", "component": "Text", "text": "See bill"},
            {"id": "bill_open", "component": "Button", "variant": "borderless", "child": "bill_open_label",
             "action": {"event": {"name": "open_bill", "context": {
                 "bill_id": {"@path": "bill_id"}, "person_id": {"@path": "person_id"},
                 "bill_date": {"@path": "bill_date"}}}}},
        ]
    components.insert(0, {"id": "root", "component": "Column", "children": children})
    return {"version": VERSION, "createSurface": {"surfaceId": f"chat-{chat_id}", "catalogId": BASIC_CATALOG,
                                                  "components": components, "dataModel": data}}
