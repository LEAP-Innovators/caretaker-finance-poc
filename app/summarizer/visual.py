"""The picture beside an answer: what the look-ups found, as figures, bars and links (drawn as A2UI by a2ui.py).

Built by code from the look-up results (never from the model's words), so every number on it is one the ledger gave.
It is kept with the chat (chats.visual), so a reopened chat shows the same picture.

    {"title": "November 2026 · Agnes Ellis",
     "tiles": [{"label": "Spent", "value": "$123.45"}, {"label": "Bills", "value": "4"}],
     "bars":  {"title": "By shop", "rows": [{"name": "Walmart", "value": "$52.73", "note": "2 bills", "share": 1.0}]},
     "meter": {"label": "Card payments matched to a bill", "value": "8 of 13", "share": 0.62},
     "flags": [{"what": "Missing bill", "detail": "...", "bill_id": "b_1" | None, "month": "2026-11",
                "actions": [{"label": "Review", "do": "review", ...}]}],   (see ACTION and tasks())
     "links": [{"label": "All bills", "page": "receipts", "month": "2026-11"}]}

Empty parts are left out; nothing found at all gives None (no picture).
"""
from __future__ import annotations

import calendar
from datetime import date

MAX_BARS = 8
MAX_FLAGS = 4
GROUPS = {"category": "By category", "shop": "By shop", "month": "By month", "person": "By resident"}


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _month_name(month: str | None) -> str:
    try:
        return date.fromisoformat(f"{month}-01").strftime("%B %Y")
    except (TypeError, ValueError):
        return month or ""


def _month_of(arguments: dict) -> str | None:
    """The one calendar month the look-up asked about, or None (no dates, or a span that is not one month)."""
    if arguments.get("month"):
        return str(arguments["month"])[:7]
    start, end = arguments.get("date_from"), arguments.get("date_to")
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        return None
    if first.day == 1 and (first.year, first.month) == (last.year, last.month) \
            and last.day == calendar.monthrange(last.year, last.month)[1]:
        return start[:7]
    return None


def _group_name(group_by: str, name: str) -> str:
    if group_by == "month":
        return _month_name(name)
    return name[:1].upper() + name[1:] if group_by == "category" else name


def build(trace: list[dict], names: dict[str, str]) -> dict | None:
    """The picture for one answer from its look-ups (`trace` entries with the result under "seen")."""
    tiles: list[dict] = []
    bars = meter = None
    flags: list[dict] = []
    pages: dict[str, str | None] = {}
    title_month = title_person = None

    def tile(label: str, value: str):
        if not any(t["label"] == label for t in tiles):
            tiles.append({"label": label, "value": value})

    for step in trace:
        seen, arguments = step.get("seen"), step.get("arguments") or {}
        if not isinstance(seen, dict) or "refused" in seen or seen.get("found") == "nothing":
            continue
        name = step.get("name")
        month = _month_of(arguments)
        title_month = title_month or month
        title_person = title_person or names.get(arguments.get("person_id") or "")
        if name == "spend_total":
            label = f"Spent on {arguments['category']}" if arguments.get("category") else "Spent"
            tile(label, _money(seen["total_cents"]) if "total_cents" in seen else "Not known yet")
            tile("Bills", str(seen.get("bill_count", 0)))
            pages.setdefault("receipts", month)
        elif name == "spend_by" and seen.get("groups") and bars is None:
            group_by = seen.get("group_by", "")
            known = [g.get("total_cents") or 0 for g in seen["groups"]]
            top = max(known) or 1
            bars = {"title": GROUPS.get(group_by, "Breakdown"), "rows": [
                {"name": _group_name(group_by, g["group"]),
                 "value": _money(g["total_cents"]) if "total_cents" in g else "Not known yet",
                 "note": _count(g.get("bill_count", 0), "bill", "bills"),
                 "share": round((g.get("total_cents") or 0) / top, 3)} for g in seen["groups"][:MAX_BARS]]}
            if len(seen["groups"]) > MAX_BARS:
                bars["more"] = f"and {len(seen['groups']) - MAX_BARS} more"
            if "total_cents" in seen:
                tile("Spent", _money(seen["total_cents"]))
            tile("Bills", str(len(seen.get("bills", [])) + seen.get("bills_not_listed", 0)))
            pages.setdefault("receipts", month)
        elif name == "list_bills" and seen.get("bills"):
            tile("Bills", str(seen.get("bill_count", len(seen["bills"]))))
            pages.setdefault("receipts", month)
        elif name == "reconciliation_status":
            lines, matched = seen.get("lines", 0), seen.get("matched", 0)
            if lines:
                meter = {"label": "Card payments matched to a bill", "value": f"{matched} of {lines}",
                         "share": round(matched / lines, 3)}
            tile("To check", str(seen.get("open_flag_count", 0)))
            flags += [{"what": f["kind"][:1].upper() + f["kind"][1:], "detail": f.get("detail") or "",
                       "bill_id": f.get("bill_id")} for f in seen.get("flags", [])]
            pages["reconcile"] = month
        elif name == "open_flags":
            tile("To check", str(seen.get("count", 0)))
            flags += [{"what": f["what"][:1].upper() + f["what"][1:], "detail": f.get("detail") or "",
                       "bill_id": f.get("bill_id")} for f in seen.get("open_flags", [])]
            pages.setdefault("reconcile", None)
    if not (tiles or bars or meter or flags):
        return None
    out: dict = {"title": " · ".join(p for p in (_month_name(title_month) if title_month else None, title_person) if p)
                 or "What I found"}
    if tiles:
        out["tiles"] = tiles[:3]
    if bars:
        out["bars"] = bars
    if meter:
        out["meter"] = meter
    if flags:
        unique = list({(f["what"], f["detail"], f["bill_id"]): f for f in flags}.values())
        review_month = pages.get("reconcile") or ""
        out["flags"] = [{**f, "month": review_month, "actions": [action("Review", "review", month=review_month)]}
                        for f in unique[:MAX_FLAGS]]
        if len(unique) > MAX_FLAGS:
            out["flags_more"] = f"and {len(unique) - MAX_FLAGS} more on Card statements"
    labels = {"receipts": "All bills", "reconcile": "Card statements"}
    out["links"] = [{"label": labels[page], "page": page, "month": month or ""} for page, month in pages.items()]
    return out


# Every action on a waiting item has the same keys, so one A2UI Button template reads any of them. "do" says what the
# page does: review (open Card statements at the month), choose (match this bill to the card payment), resolve (close
# it as checked), scan (scan the missing bill in the chat, the card payment named), open (open the bill it is about),
# not_copy (a possible copy that is its own bill: it counts again; app/anomalies.py).
ACTION = {"label": "", "do": "", "flag_id": "", "bill_id": "", "person_id": "", "line_date": "", "amount_cents": 0,
          "description": "", "month": "", "bill_date": ""}
LINE_KINDS = {"missing_receipt", "amount_mismatch", "choose_match"}  # about a card payment: Review opens its page
MAX_OPTIONS = 3


def action(label: str, do: str, **values) -> dict:
    return {**ACTION, "label": label, "do": do, **{k: v for k, v in values.items() if v is not None}}


def _day(iso: str | None) -> str:
    try:
        when = date.fromisoformat(iso or "")
    except ValueError:
        return ""
    return f"{when:%b} {when.day}"


def tasks(rows: list[dict], month: str | None, writable: bool, limit: int = MAX_FLAGS) -> tuple[list[dict], str | None]:
    """The resident's open flags (reconcile.steps.list_flags rows) as items a person can act on in the chat, for one
    month (or all when None): up to `limit`, and the "and N more" line. Every item about a bill can open that bill; a
    caller who may not change anything gets only the ways to look (Open bill, Review)."""
    rows = [r for r in rows if not month or (r.get("line_date") or r.get("bill_date") or "").startswith(month + "-")]
    review_month = month or ""
    items = []
    for row in rows[:limit]:
        kind = row.get("kind")
        what = KINDS.get(kind, kind or "Flag")
        acts = []
        if writable:
            flag = {"flag_id": row["id"]}
            if kind == "choose_match":
                acts += [action(f"Match {o['shop']} · {_day(o['bill_date'])} · {_money(o['total_cents'] or 0)}", "choose",
                                bill_id=o["bill_id"], **flag) for o in (row.get("options") or [])[:MAX_OPTIONS]]
            elif kind == "missing_receipt":
                acts += [action("Scan the bill", "scan", person_id=row.get("person_id"), line_date=row.get("line_date"),
                                amount_cents=row.get("amount_cents") or 0, description=row.get("description") or "", **flag),
                         action("Close without a bill", "resolve", **flag)]
            elif kind == "amount_mismatch":
                acts.append(action("Same purchase, match it", "resolve", **flag))
            elif kind == "duplicate_bill":
                acts += [action("It is a copy, clear it", "resolve", **flag),
                         action("Not a copy, count it", "not_copy", **flag)]
            else:
                acts.append(action("Checked, it is right", "resolve", **flag))
        if row.get("bill_id") and kind != "choose_match":
            acts.append(action("Open bill", "open", bill_id=row["bill_id"], person_id=row.get("person_id"),
                               bill_date=row.get("bill_date"), month=(row.get("bill_date") or "")[:7] or None))
        if kind in LINE_KINDS or kind not in KINDS:
            acts.append(action("Review", "review", month=review_month))
        items.append({"what": what, "detail": row.get("detail") or "", "bill_id": row.get("bill_id"),
                      "month": review_month, "actions": acts})
    more = f"and {len(rows) - limit} more on Card statements" if len(rows) > limit else None
    return items, more


KINDS = {"duplicate_bill": "Possible copy of another bill", "missing_receipt": "Missing bill",
         "amount_mismatch": "Card payment and bill differ a little", "unusual_amount": "Unusual amount",
         "choose_match": "Card payment that could be one of several bills",
         "unclear_bill": "Unclear bill, needs a person to check"}
