"""A2UI v1.0 (https://a2ui.org/specification/v1.0-a2ui/): every chat answer as one declarative UI surface.

The agent never sends HTML or code. It sends one `createSurface` message: a flat list of components from the A2UI
basic catalog and the data they show. Any A2UI renderer can draw it (the page's own is app/web/a2ui.js; MCP clients
get the same message from the ask tool), and the renderer decides how it looks.

    {"version": "1.0", "createSurface": {"surfaceId": "chat-<chat id>", "catalogId": BASIC_CATALOG,
                                         "components": [...], "dataModel": {"answer", "steps", "bills"}}}

    root (Column)
      answer (Text)                         the guarded answer, bound to /answer
      steps_box (Column) > steps (List)     "How I worked this out": one Text per step, from /steps
      summary (Card)                        the picture of what the look-ups found, from /summary (visual.py):
                                            tiles, a meter, bars, what waits for a look, links (open_page)
      bills_box (Column) > bills (List)     one Row per bill from /bills: date, shop, amount, a "See bill" Button
                                            (inside the summary Card when there is one)

The Button's action is an event, `open_bill`, whose context carries the bill's id, resident, date, merchant and total. The
renderer sends it back as an A2UI `action` message; the page shows that receipt's original photo.

`@metadata` hints are optional (other renderers may ignore them): role "answer" (the reply text), tone "muted" (an
answer with no figure), disclosure {"title", "open"} (a section that can fold), ordered (a numbered list) and
numeric (a money figure). Every value shown comes from the guarded payload: no figure is added here.
"""
from __future__ import annotations

from datetime import date

VERSION = "1.0"
BASIC_CATALOG = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
# Components this module may emit: all from the basic catalog.
COMPONENTS = frozenset({"Text", "Column", "Row", "List", "Button", "Card"})
OPEN_BILLS = 3  # a list of up to 3 bills starts open


def _day(iso: str) -> str:
    try:
        when = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or ""
    return f"{when:%b} {when.day}"


def _money(cents: int | None) -> str:
    return "" if cents is None else f"${cents / 100:,.2f}"


def answer_surface(chat_id: str, answer: str, bills: list[dict], steps: list[str], figures: list,
                   summary: dict | None = None) -> dict:
    """The A2UI message for one answer. `bills` are the payload's bills ({bill_id, person_id, shop, bill_date,
    total_cents}); `steps` its plain-words steps; `figures` only decide the muted tone (no figure, no bills);
    `summary` the picture of what the look-ups found (visual.py), drawn as a Card with the bills inside it."""
    data = {
        "answer": answer,
        "steps": [{"text": step} for step in steps],
        "bills": [{"bill_id": b["bill_id"], "person_id": b["person_id"], "bill_date": b["bill_date"],
                   "when": _day(b["bill_date"]), "shop": b["shop"], "amount": _money(b.get("total_cents")),
                   "total_cents": b.get("total_cents")}
                  for b in bills],
    }
    answer_meta = {"role": "answer", **({"tone": "muted"} if not figures and not bills else {})}
    components = [{"id": "answer", "component": "Text", "text": {"@path": "/answer"}, "variant": "body",
                   "@metadata": answer_meta, "@accessibility": {"live": "polite"}}]
    children = ["answer"]
    # The ids inside the summary Card, in order; a picture with nothing to draw (a report being made: only its "go")
    # gets no Card.
    drawn = summary and any(summary.get(key) for key in ("tiles", "meter", "bars", "flags", "links"))
    card = _summary(summary, components) if drawn else None
    if card is not None:
        data["summary"] = summary
        children.append("summary")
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
        title = "The receipt behind this answer" if len(bills) == 1 else f"The {len(bills)} receipts behind this answer"
        (card if card is not None else children).append("bills_box")
        components += [
            {"id": "bills_box", "component": "Column", "children": ["bills"],
             "@metadata": {"disclosure": {"title": title, "open": len(bills) <= OPEN_BILLS}}},
            {"id": "bills", "component": "List", "children": {"path": "/bills", "componentId": "bill_row"}},
            {"id": "bill_row", "component": "Row", "align": "center",
             "children": ["bill_when", "bill_shop", "bill_amount", "bill_open"]},
            {"id": "bill_when", "component": "Text", "text": {"@path": "when"}, "variant": "caption"},
            {"id": "bill_shop", "component": "Text", "text": {"@path": "shop"}, "weight": 1},
            {"id": "bill_amount", "component": "Text", "text": {"@path": "amount"}, "@metadata": {"numeric": True}},
            {"id": "bill_open_label", "component": "Text", "text": "See receipt"},
            {"id": "bill_open", "component": "Button", "variant": "borderless", "child": "bill_open_label",
             "action": {"event": {"name": "open_bill", "context": {
                 "bill_id": {"@path": "bill_id"}, "person_id": {"@path": "person_id"},
                 "bill_date": {"@path": "bill_date"}, "shop": {"@path": "shop"},
                 "total_cents": {"@path": "total_cents"}}}}},
        ]
    if card is not None:
        if summary.get("links"):
            card.append("links")
        components += [{"id": "summary", "component": "Card", "child": "summary_body", "@metadata": {"part": "summary"}},
                       {"id": "summary_body", "component": "Column", "children": card}]
    components.insert(0, {"id": "root", "component": "Column", "children": children})
    return {"version": VERSION, "createSurface": {"surfaceId": f"chat-{chat_id}", "catalogId": BASIC_CATALOG,
                                                  "components": components, "dataModel": data}}


def _summary(summary: dict, components: list[dict]) -> list[str]:
    """The picture of what the look-ups found (visual.py), bound to /summary: a title, up to three figure tiles, a meter
    (statement lines backed by a bill), bars (spend by shop, category or month), what is waiting for a look, and links
    to the full pages. Adds its components; returns the ids that go in the Card, in order. Bars and the meter carry
    `@metadata.style` "meter" with `fill` (0 to 1): a hint; a renderer without it still shows every name and figure."""
    ids = ["summary_title"]
    components.append({"id": "summary_title", "component": "Text", "text": {"@path": "/summary/title"},
                       "variant": "caption", "@metadata": {"style": "eyebrow"}})
    if summary.get("tiles"):
        ids.append("tiles")
        components += [
            {"id": "tiles", "component": "List", "children": {"path": "/summary/tiles", "componentId": "tile"},
             "direction": "horizontal", "@metadata": {"style": "tiles"}},
            {"id": "tile", "component": "Column", "children": ["tile_label", "tile_value"], "@metadata": {"style": "tile"}},
            {"id": "tile_label", "component": "Text", "text": {"@path": "label"}, "variant": "caption",
             "@metadata": {"style": "tile-label"}},
            {"id": "tile_value", "component": "Text", "text": {"@path": "value"}, "@metadata": {"style": "tile-value"}},
        ]
    if summary.get("meter"):
        ids.append("meter_box")
        components += [
            {"id": "meter_box", "component": "Column", "children": ["meter_head", "meter_bar"], "@metadata": {"style": "bar"}},
            {"id": "meter_head", "component": "Row", "children": ["meter_label", "meter_value"],
             "@metadata": {"style": "bar-head"}},
            {"id": "meter_label", "component": "Text", "text": {"@path": "/summary/meter/label"}, "weight": 1},
            {"id": "meter_value", "component": "Text", "text": {"@path": "/summary/meter/value"},
             "@metadata": {"numeric": True}},
            {"id": "meter_bar", "component": "Column", "children": [],
             "@metadata": {"style": "meter", "fill": {"@path": "/summary/meter/share"}}},
        ]
    if summary.get("bars"):
        ids.append("bars_box")
        more = ["bars_more"] if summary["bars"].get("more") else []
        components += [
            {"id": "bars_box", "component": "Column", "children": ["bars_title", "bars", *more], "@metadata": {"style": "bars"}},
            {"id": "bars_title", "component": "Text", "text": {"@path": "/summary/bars/title"}, "variant": "caption",
             "@metadata": {"style": "eyebrow"}},
            {"id": "bars", "component": "List", "children": {"path": "/summary/bars/rows", "componentId": "bar"},
             "@metadata": {"style": "plain"}},
            {"id": "bar", "component": "Column", "children": ["bar_head", "bar_meter"], "@metadata": {"style": "bar"}},
            {"id": "bar_head", "component": "Row", "children": ["bar_name", "bar_note", "bar_value"],
             "@metadata": {"style": "bar-head"}},
            {"id": "bar_name", "component": "Text", "text": {"@path": "name"}, "weight": 1},
            {"id": "bar_note", "component": "Text", "text": {"@path": "note"}, "variant": "caption"},
            {"id": "bar_value", "component": "Text", "text": {"@path": "value"}, "@metadata": {"numeric": True}},
            {"id": "bar_meter", "component": "Column", "children": [], "@metadata": {"style": "meter", "fill": {"@path": "share"}}},
            *([{"id": "bars_more", "component": "Text", "text": {"@path": "/summary/bars/more"}, "variant": "caption"}]
              if more else []),
        ]
    if summary.get("flags"):
        ids.append("flags_box")
        more = ["flags_more"] if summary.get("flags_more") else []
        components += [
            {"id": "flags_box", "component": "Column", "children": ["flags_title", "flags", *more], "@metadata": {"style": "bars"}},
            *([{"id": "flags_more", "component": "Text", "text": {"@path": "/summary/flags_more"}, "variant": "caption"}]
              if more else []),
            {"id": "flags_title", "component": "Text", "text": "To review", "variant": "caption",
             "@metadata": {"style": "eyebrow"}},
            {"id": "flags", "component": "List", "children": {"path": "/summary/flags", "componentId": "flag"},
             "@metadata": {"style": "plain"}},
            # One waiting item and what can be done about it here (visual.ACTION): match a bill, close it as checked,
            # scan the missing bill, or Review on Card statements. One event, "flag_action"; its "do" says which.
            {"id": "flag", "component": "Column", "children": ["flag_what", "flag_detail", "flag_actions"],
             "@metadata": {"style": "flag", "part": "flag"}},
            {"id": "flag_what", "component": "Text", "text": {"@path": "what"}},
            {"id": "flag_detail", "component": "Text", "text": {"@path": "detail"}, "variant": "caption"},
            {"id": "flag_actions", "component": "List", "children": {"path": "actions", "componentId": "flag_act"},
             "direction": "horizontal", "@metadata": {"style": "flag-actions", "part": "flag-actions"}},
            {"id": "flag_act_label", "component": "Text", "text": {"@path": "label"}},
            {"id": "flag_act", "component": "Button", "child": "flag_act_label", "action": {"event": {
                "name": "flag_action", "context": {key: {"@path": key} for key in (
                    "do", "flag_id", "bill_id", "person_id", "line_date", "amount_cents", "description", "month",
                    "bill_date", "shop", "total_cents")}}}},
        ]
    if summary.get("links"):
        components += [
            {"id": "links", "component": "List", "children": {"path": "/summary/links", "componentId": "link"},
             "direction": "horizontal", "@metadata": {"style": "links"}},
            {"id": "link_label", "component": "Text", "text": {"@path": "label"}},
            {"id": "link", "component": "Button", "child": "link_label", "action": {"event": {"name": "open_page", "context": {
                "page": {"@path": "page"}, "month": {"@path": "month"}}}}},
        ]
    return ids
