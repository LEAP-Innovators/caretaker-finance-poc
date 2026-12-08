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
GROUPS = {"category": "By category", "shop": "By merchant", "month": "By month", "person": "By resident"}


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


def _bill_row(bill: dict, category: str | None) -> tuple[int | None, dict]:
    """One receipt's bar: (its cents, the row). Asked about one category, the bar is that category's part of the
    receipt and says what the whole receipt came to, so it never shows a figure the answer does not add up."""
    items = bill.get("items", [])
    cents = bill.get("total_cents")
    whole = ""
    if category:
        part = [i for i in items if i.get("category") == category and i.get("amount_cents") is not None]
        if part:
            items = part
            cents = sum(i["amount_cents"] for i in part)
            if bill.get("total_cents") is not None and bill["total_cents"] != cents:
                whole = f"of {_money(bill['total_cents'])}"
    note = " · ".join(p for p in (_day(bill.get("bill_date")), ", ".join(i["item"] for i in items[:3]), whole) if p)
    return cents, {"name": bill["shop"], "value": _money(cents) if cents is not None else "Not known yet", "note": note}


def build(trace: list[dict], names: dict[str, str]) -> dict | None:
    """The picture for one answer from its look-ups (`trace` entries with the result under "seen")."""
    tiles: list[dict] = []
    bars = meter = None
    flags: list[dict] = []
    pages: dict[str, str | None] = {}
    title_month = title_person = None
    months: dict[tuple, dict] = {}  # a total asked for more than one month (a comparison): month -> its total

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
        if name in ("spend_total", "spend_by") and month and "total_cents" in seen:
            months[(month, arguments.get("category") or "", arguments.get("shop") or "")] = {
                "cents": seen["total_cents"], "receipts": seen.get("bill_count", len(seen.get("bills", []))
                                                             + seen.get("bills_not_listed", 0))}
        if name == "spend_total":
            label = f"Expenses: {arguments['category']}" if arguments.get("category") else "Expenses"
            tile(label, _money(seen["total_cents"]) if "total_cents" in seen else "Not known yet")
            tile("Receipts", str(seen.get("bill_count", 0)))
            pages.setdefault("receipts", month)
        elif name == "spend_by" and seen.get("groups") and bars is None:
            group_by = seen.get("group_by", "")
            known = [g.get("total_cents") or 0 for g in seen["groups"]]
            top = max(known) or 1
            bars = {"title": GROUPS.get(group_by, "Breakdown"), "rows": [
                {"name": _group_name(group_by, g["group"]),
                 "value": _money(g["total_cents"]) if "total_cents" in g else "Not known yet",
                 "note": _count(g.get("bill_count", 0), "receipt", "receipts"),
                 "share": round((g.get("total_cents") or 0) / top, 3)} for g in seen["groups"][:MAX_BARS]]}
            if len(seen["groups"]) > MAX_BARS:
                bars["more"] = f"and {len(seen['groups']) - MAX_BARS} more"
            if "total_cents" in seen:
                tile("Expenses", _money(seen["total_cents"]))
            tile("Receipts", str(len(seen.get("bills", [])) + seen.get("bills_not_listed", 0)))
            pages.setdefault("receipts", month)
        elif name == "list_bills" and seen.get("bills"):
            tile("Receipts", str(seen.get("bill_count", len(seen["bills"]))))
            if bars is None:
                rows = [_bill_row(b, arguments.get("category")) for b in seen["bills"][:MAX_BARS]]
                top = max([cents or 0 for cents, _ in rows] + [1])
                bars = {"title": "Receipts", "rows": [
                    {**row, "share": round((cents or 0) / top, 3)} for cents, row in rows]}
            pages.setdefault("receipts", month)
        elif name == "compare_spending" and "first" in seen:
            both = [seen["first"], seen["second"]]
            top = max([m.get("total_cents") or 0 for m in both] + [1])
            bars = {"title": "By month", "rows": [
                {"name": m["month_name"], "value": _money(m["total_cents"]) if "total_cents" in m else "Not known yet",
                 "note": _count(m["receipt_count"], "receipt", "receipts"),
                 "share": round((m.get("total_cents") or 0) / top, 3)} for m in both]}
            for m in both:
                tile(m["month_name"], _money(m["total_cents"]) if "total_cents" in m else "Not known yet")
            if "change_cents" in seen:
                tile("Change", ("+" if seen["direction"] == "up" else "-" if seen["direction"] == "down" else "")
                     + _money(seen["change_cents"]))
            title_month = None
            pages["receipts"] = seen["second"]["month"]
        elif name == "month_summary" and "expenses" in seen:
            spent = seen["expenses"]
            tile("Expenses", _money(spent["total_cents"]) if "total_cents" in spent else "Not known yet")
            moved = seen.get("transactions")
            if moved and moved.get("count"):
                tile("Transactions", _money(moved["money_out_cents"]))
                meter = {"label": "Transactions reconciled", "value": f"{moved['reconciled']} of {moved['count']}",
                         "share": round(moved["reconciled"] / moved["count"], 3)}
                tile("Exceptions", str(moved.get("open_exceptions", 0)))
                pages["reconcile"] = month
            if spent.get("biggest_categories") and bars is None:
                rows = spent["biggest_categories"]
                top = max(r["total_cents"] for r in rows) or 1
                bars = {"title": "By category", "rows": [
                    {"name": _group_name("category", r["category"]), "value": _money(r["total_cents"]), "note": "",
                     "share": round(r["total_cents"] / top, 3)} for r in rows]}
            pages.setdefault("receipts", month)
        elif name == "reconciliation_status":
            lines, done = seen.get("lines", 0), seen.get("reconciled", 0)
            if lines:
                meter = {"label": "Transactions reconciled", "value": f"{done} of {lines}",
                         "share": round(done / lines, 3)}
            tile("Exceptions", str(seen.get("open_flag_count", 0)))
            flags += [{"what": f["kind"][:1].upper() + f["kind"][1:], "detail": f.get("detail") or "",
                       "bill_id": f.get("bill_id")} for f in seen.get("flags", [])]
            pages["reconcile"] = month
        elif name == "search_items" and seen.get("items"):
            found = seen["items"]
            if bars is None:
                top = max([i.get("amount_cents") or 0 for i in found] + [1])
                shown = min(len(found), MAX_BARS)
                bars = {"title": "Items found" + (f" · closest {shown} of {seen['count']}"
                                                  if seen.get("count", 0) > shown else ""), "rows": [
                    {"name": i["item"], "value": _money(i["amount_cents"]) if "amount_cents" in i else "Not known yet",
                     "note": " · ".join(p for p in (i.get("shop"), _day(i.get("bill_date"))) if p),
                     "share": round((i.get("amount_cents") or 0) / top, 3)} for i in found[:MAX_BARS]]}
            tile("Items found", str(seen.get("count", len(found))))
            if "total_cents" in seen:
                tile("Their total", _money(seen["total_cents"]))
            pages.setdefault("receipts", month)
        elif name == "account_balance" and seen.get("balances"):
            rows = seen["balances"]
            top = max(r["balance_cents"] for r in rows) or 1
            bars = bars or {"title": "Funds balance, lowest first", "rows": [
                {"name": r["person"], "value": _money(r["balance_cents"]), "note": f"as of {r['as_of_day']}",
                 "share": round(max(r["balance_cents"], 0) / top, 3)} for r in rows[:MAX_BARS]]}
            tile("Residents", str(len(rows)))
            pages.setdefault("reconcile", None)
        elif name == "account_balance" and "balance_cents" in seen:
            tile("Balance", _money(seen["balance_cents"]))
            tile("Opening balance", _money(seen["opening_cents"]))
            tile("Money out", _money(seen["money_out_cents"]))
            title_month = title_month or (seen.get("as_of") or "")[:7] or None
            pages.setdefault("reconcile", (seen.get("as_of") or "")[:7] or None)
        elif name == "spending_variances":
            found = seen.get("variances") or []
            if found and bars is None:
                top = max(v["this_month_cents"] for v in found) or 1
                bars = {"title": "Spending variances", "rows": [
                    {"name": _group_name("category", v["category"]), "value": _money(v["this_month_cents"]),
                     "note": f"usually {_money(v['usual_month_cents'])}",
                     "share": round(v["this_month_cents"] / top, 3)} for v in found[:MAX_BARS]]}
            tile("Spending variances", str(seen.get("count", 0)))
            pages.setdefault("receipts", month)
        elif name == "open_flags":
            tile("Exceptions", str(seen.get("count", 0)))
            flags += [{"what": f["what"][:1].upper() + f["what"][1:], "detail": f.get("detail") or "",
                       "bill_id": f.get("bill_id")} for f in seen.get("open_flags", [])]
            pages.setdefault("reconcile", None)
    if len({key[0] for key in months}) > 1 and len({key[1:] for key in months}) == 1:
        # The same total for several months: each month side by side, never only the first one asked for.
        ordered = sorted(months.items())[-MAX_BARS:]
        top = max(m["cents"] for _key, m in ordered) or 1
        tiles = [{"label": _month_name(key[0]), "value": _money(m["cents"])} for key, m in ordered[-3:]]
        bars = {"title": "By month", "rows": [
            {"name": _month_name(key[0]), "value": _money(m["cents"]), "note": _count(m["receipts"], "receipt", "receipts"),
             "share": round(m["cents"] / top, 3)} for key, m in ordered]}
        title_month = None
        pages["receipts"] = ordered[-1][0][0]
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
            out["flags_more"] = f"and {len(unique) - MAX_FLAGS} more in Reconciliation"
    labels = {"receipts": "All receipts", "reconcile": "Reconciliation"}
    out["links"] = [{"label": labels[page], "page": page, "month": month or ""} for page, month in pages.items()]
    return out


# Every action on a waiting item has the same keys, so one A2UI Button template reads any of them. "do" says what the
# page does: review (open Card statements at the month), choose (match this bill to the card payment), resolve (close
# it as checked), scan (scan the missing bill in the chat, the card payment named), open (open the bill it is about),
# not_copy (a possible copy that is its own bill: it counts again; app/anomalies.py).
ACTION = {"label": "", "do": "", "flag_id": "", "bill_id": "", "person_id": "", "line_date": "", "amount_cents": 0,
          "description": "", "month": "", "bill_date": "", "shop": "", "total_cents": None}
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
        what = KINDS.get(kind, kind or "Exception")
        acts = []
        if writable:
            flag = {"flag_id": row["id"]}
            if kind == "choose_match":
                acts += [action(f"Reconcile with {o['shop']} · {_day(o['bill_date'])} · {_money(o['total_cents'] or 0)}", "choose",
                                bill_id=o["bill_id"], **flag) for o in (row.get("options") or [])[:MAX_OPTIONS]]
            elif kind == "missing_receipt":
                acts += [action("Scan the receipt", "scan", person_id=row.get("person_id"), line_date=row.get("line_date"),
                                amount_cents=row.get("amount_cents") or 0, description=row.get("description") or "", **flag),
                         action("Close without a receipt", "resolve", **flag)]
            elif kind == "amount_mismatch":
                acts.append(action("Same purchase, reconcile it", "resolve", **flag))
            elif kind == "duplicate_bill":
                acts += [action("Confirm duplicate", "resolve", **flag),
                         action("Not a duplicate, count it", "not_copy", **flag)]
            else:
                acts.append(action("Mark as reviewed", "resolve", **flag))
        if row.get("bill_id") and kind != "choose_match":
            acts.append(action("Open receipt", "open", bill_id=row["bill_id"], person_id=row.get("person_id"),
                               bill_date=row.get("bill_date"), month=(row.get("bill_date") or "")[:7] or None,
                               shop=row.get("shop"), total_cents=row.get("bill_total_cents")))
        if kind in LINE_KINDS or kind not in KINDS:
            acts.append(action("Review", "review", month=review_month))
        items.append({"what": what, "detail": _said(row), "bill_id": row.get("bill_id"),
                      "month": review_month, "actions": acts})
    more = f"and {len(rows) - limit} more in Reconciliation" if len(rows) > limit else None
    return items, more


NO_MERCHANT = "The transaction of "


def _said(row: dict) -> str:
    """The exception's words. A missing receipt's words name no merchant (there is no receipt to name it), so the
    merchant on the statement is put in: "The WAL-MART #5521 transaction of $52.73 on Nov 15 has no receipt." Done
    here, not where the words are stored, so exceptions kept earlier say it too."""
    detail, merchant = row.get("detail") or "", (row.get("description") or "").strip()
    if row.get("kind") == "missing_receipt" and merchant and detail.startswith(NO_MERCHANT):
        return f"The {merchant} transaction of {detail[len(NO_MERCHANT):]}"
    return detail


KINDS = {"duplicate_bill": "Possible duplicate", "missing_receipt": "Missing receipt",
         "amount_mismatch": "Amount mismatch", "unusual_amount": "Unusual amount",
         "choose_match": "Multiple possible receipts",
         "unclear_bill": "Unclear receipt, needs review"}
