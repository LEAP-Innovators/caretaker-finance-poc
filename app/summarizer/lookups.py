"""The Summarizer's look-ups (spec 5.3): fixed questions over the ledger, plain SQL with parameters. The model picks a
look-up and fills its fields; it never writes SQL and never sees anything the caller may not see.

    spend_total(person_id?, category?, shop?, date_from?, date_to?)     one total and the bills behind it
    spend_by(group_by, person_id?, category?, shop?, date_from?, date_to?)   totals per person, category, shop or month
    list_bills(person_id?, category?, shop?, date_from?, date_to?, limit?)   the bills themselves, newest first
    open_flags(person_id?)                                               what a person still has to look at

Money: a bill's total includes tax. A category total adds up the items in that category, so tax is in no category and
category totals can add up to less than the bills' totals; the look-ups say so in a note. Amounts are whole cents in
keys ending _cents (turn.py shows them to the model as dollars) and every result carries the bills behind its numbers,
so the answer can link to them.

`tools(people)` gives the look-ups for one caller: `people` is the caller's people (None: everyone). A person the
caller does not look after is answered with a refusal, never with their numbers.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from .. import db
from ..reconcile import steps as reconcile
from ..receipts.categories import CATEGORIES
from ..receipts.names import shop_key
from .turn import Tool

MAX_BILLS = 40           # bills listed behind a total (all of them count; the rest are only not listed)
LIST_LIMIT = 20
TAX_NOTE = "Category amounts add up the items in that category; tax is not in any category."
INCOMPLETE = ("Some items in these bills have no amount on the bill, so there is no exact total. Say the total can't be "
              "given because of that, how many items have no amount, and that the bill can be checked on the Receipts tab.")
NOTHING = ("No saved bills match these filters, so there is no figure to give. Answer: I can't see that yet, "
           "and suggest another person, month or shop.")
KINDS = {"duplicate_bill": "possible copy of another bill", "missing_receipt": "card payment with no bill",
         "amount_mismatch": "card payment and bill differ a little", "unusual_amount": "unusual amount",
         "choose_match": "card payment that could be one of several bills"}


class Refusal(Exception):
    """A look-up the caller may not make, or fields it cannot use. The model is told why, in plain words."""


def _day(value: Any, name: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise Refusal(f"{name} must be a date like 2026-11-30") from None


class Ledger:
    """The ledger as one caller may see it."""

    def __init__(self, people: frozenset[str] | None):
        self.people = people

    def _person(self, person_id: str | None) -> str | None:
        if person_id in (None, ""):
            return None
        if self.people is not None and person_id not in self.people:
            raise Refusal("That resident is not one you look after.")
        return person_id

    def bills(self, person_id=None, category=None, shop=None, date_from=None, date_to=None) -> list[dict]:
        """Saved bills that pass the filters, each with its items, and the amount that counts for the question."""
        person_id = self._person(person_id)
        if category not in (None, "") and category not in CATEGORIES:
            raise Refusal(f"category must be one of: {', '.join(CATEGORIES)}")
        start, end = _day(date_from, "date_from"), _day(date_to, "date_to")
        where, args = ["b.status = 'saved'"], []
        if person_id:
            where.append("b.person_id = ?")
            args.append(person_id)
        if self.people is not None:
            where.append(f"b.person_id in ({', '.join('?' * len(self.people)) or 'null'})")
            args.extend(sorted(self.people))
        if start:
            where.append("b.bill_date >= ?")
            args.append(start)
        if end:
            where.append("b.bill_date <= ?")
            args.append(end)
        with db.session() as conn:
            rows = conn.execute(f"""select b.id, b.person_id, p.name as person, b.shop, b.bill_date, b.total_cents, b.created_at, b.rowid as save_sequence
                                    from bills b join people p on p.id = b.person_id where {' and '.join(where)}
                                    order by b.bill_date desc, b.created_at desc, b.rowid desc""", args).fetchall()
            items = conn.execute(f"""select i.bill_id, i.category, i.total_cents from bill_items i
                                     join bills b on b.id = i.bill_id where {' and '.join(where)}""", args).fetchall()
        by_bill: dict[str, list[dict]] = {}
        for item in items:
            by_bill.setdefault(item["bill_id"], []).append(item)
        wanted = shop_key(shop) or (shop or "").strip().lower() if shop else None
        found = []
        for row in rows:
            if wanted and not any(wanted in name for name in (shop_key(row["shop"]) or "", row["shop"].lower())):
                continue
            row["items"] = by_bill.get(row["id"], [])
            if category:
                inside = [i for i in row["items"] if i["category"] == category]
                if not inside:
                    continue
                unread = sum(i["total_cents"] is None for i in inside)  # no amount on the bill: unknown, never 0
                row["amount_cents"] = None if unread else sum(i["total_cents"] for i in inside)
                row["items_without_amount"] = unread
            else:
                row["amount_cents"] = row["total_cents"]
                row["items_without_amount"] = 0
            found.append(row)
        return found

    @staticmethod
    def behind(bills: list[dict]) -> dict:
        listed = [{"bill_id": b["id"], "person": b["person"], "shop": b["shop"], "bill_date": b["bill_date"],
                   **({"amount_cents": b["amount_cents"]} if b["amount_cents"] is not None
                      else {"amount": "not known: an item has no amount on the bill"})} for b in bills[:MAX_BILLS]]
        return {"bills": listed, **({"bills_not_listed": len(bills) - MAX_BILLS} if len(bills) > MAX_BILLS else {})}

    def spend_total(self, person_id=None, category=None, shop=None, date_from=None, date_to=None) -> dict:
        bills = self.bills(person_id, category, shop, date_from, date_to)
        if not bills:
            return {"found": "nothing", "note": NOTHING}
        out = {"for": self._who(person_id), "category": category or "all", "shop": shop or "all",
               "date_from": date_from, "date_to": date_to, "bill_count": len(bills), **self.behind(bills)}
        unread = sum(b["items_without_amount"] for b in bills)
        if unread:  # a total with an unknown part is not a total: no figure, and the model is told why
            return {"found": "incomplete", **out, "items_without_amount": unread, "note": INCOMPLETE}
        out["total_cents"] = sum(b["amount_cents"] for b in bills)
        return {**out, "note": TAX_NOTE} if category else out

    def spend_by(self, group_by, person_id=None, category=None, shop=None, date_from=None, date_to=None) -> dict:
        if group_by not in ("person", "category", "shop", "month"):
            raise Refusal("group_by must be person, category, shop or month")
        bills = self.bills(person_id, category, shop, date_from, date_to)
        groups: dict[str, dict] = {}

        def add(name: str, cents: int | None, bill_id: str, unread: int = 0):
            group = groups.setdefault(name, {"group": name, "total_cents": 0, "bills": set(), "unread": 0})
            group["total_cents"] += cents or 0
            group["unread"] += unread + (cents is None and not unread)
            group["bills"].add(bill_id)

        for bill in bills:
            if group_by == "category":
                for item in bill["items"]:
                    if not category or item["category"] == category:
                        add(item["category"], item["total_cents"], bill["id"])
            else:
                name = {"person": bill["person"], "shop": bill["shop"], "month": bill["bill_date"][:7]}[group_by]
                add(name, bill["amount_cents"], bill["id"], bill["items_without_amount"])
        ordered = sorted(groups.values(), key=lambda g: (-g["total_cents"], g["group"]))
        if not ordered:
            return {"found": "nothing", "note": NOTHING}
        unread = sum(g["unread"] for g in ordered)
        out = {"group_by": group_by, "for": self._who(person_id),
               "groups": [{"group": g["group"], "bill_count": len(g["bills"]),
                           **({"items_without_amount": g["unread"]} if g["unread"] else {"total_cents": g["total_cents"]})}
                          for g in ordered], **self.behind(bills)}
        if unread:  # a group with an unknown part has no total, and so has the whole
            return {**out, "items_without_amount": unread, "note": INCOMPLETE}
        out["total_cents"] = sum(g["total_cents"] for g in ordered)
        return {**out, "note": TAX_NOTE} if group_by == "category" or category else out

    def list_bills(self, person_id=None, category=None, shop=None, date_from=None, date_to=None, limit=10, order_by='bill_date') -> dict:
        try:
            limit = max(1, min(int(limit), LIST_LIMIT))
        except (TypeError, ValueError):
            raise Refusal("limit must be a number from 1 to 20") from None
        bills = self.bills(person_id, category, shop, date_from, date_to)
        if order_by == "saved_at":
            bills.sort(key=lambda b: (b["created_at"], b["save_sequence"]), reverse=True)
        elif order_by != "bill_date":
            raise Refusal("Choose bill_date or saved_at for the order.")
        if not bills:
            return {"found": "nothing", "note": NOTHING}
        return {"bills": [{"bill_id": b["id"], "person": b["person"], "shop": b["shop"], "bill_date": b["bill_date"],
                           "total_cents": b["total_cents"],
                           "categories": sorted({i["category"] for i in b["items"]})} for b in bills[:limit]],
                "bill_count": len(bills)}

    def open_flags(self, person_id=None) -> dict:
        person_id = self._person(person_id)
        where, args = ["f.status = 'open'"], []
        if person_id:
            where.append("coalesce(b.person_id, l.person_id) = ?")
            args.append(person_id)
        if self.people is not None:
            where.append(f"coalesce(b.person_id, l.person_id) in ({', '.join('?' * len(self.people)) or 'null'})")
            args.extend(sorted(self.people))
        with db.session() as conn:
            rows = conn.execute(f"""select f.kind, f.detail, f.bill_id, b.total_cents as bill_total_cents,
                                    l.amount_cents as card_cents, l.line_date, p.name as person
                                    from flags f left join bills b on b.id = f.bill_id
                                    left join card_lines l on l.id = f.card_line_id
                                    join people p on p.id = coalesce(b.person_id, l.person_id)
                                    where {' and '.join(where)} order by f.created_at desc, f.id limit 50""",
                                args).fetchall()
        flags = []
        for row in rows:
            flag = {"what": KINDS.get(row["kind"], row["kind"]), "person": row["person"], "detail": row["detail"]}
            if row["bill_id"]:
                flag.update(bill_id=row["bill_id"], bill_total_cents=row["bill_total_cents"])
            if row["card_cents"] is not None:
                flag.update(card_payment_cents=abs(row["card_cents"]), card_date=row["line_date"])
            flags.append(flag)
        return {"open_flags": flags, "count": len(flags)}

    def reconciliation_status(self, person_id, month):
        if not self._person(person_id):
            raise Refusal("Choose one resident for reconciliation.")
        if not isinstance(month, str) or len(month) != 7:
            raise Refusal("Choose a month in YYYY-MM format.")
        _day(month + "-01", "month")
        with db.session() as conn:
            counts, flags = reconcile.month_review(conn, person_id, month)
        return {**counts, "month": month, "open_flag_count": len(flags),
                "flags": [{"kind": KINDS.get(f["kind"], f["kind"]), "detail": f["detail"],
                           "bill_id": f["bill_id"], "card_payment_cents": abs(f["amount_cents"] or 0)
                           if f["amount_cents"] is not None else None} for f in flags[:20]]}

    def _who(self, person_id: str | None) -> str:
        if not person_id:
            return "everyone you can see"
        with db.session() as conn:
            row = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
        return row["name"] if row else person_id


FILTERS = {
    "person_id": {"type": "string", "description": "One resident's id, from the residents in the context. Leave out for "
                                                   "every resident you look after."},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "shop": {"type": "string", "description": "Shop name, for example Walmart"},
    "date_from": {"type": "string", "description": "First day, YYYY-MM-DD"},
    "date_to": {"type": "string", "description": "Last day, YYYY-MM-DD, included"},
}


def _schema(extra: dict | None = None, required: list[str] | None = None, only: tuple[str, ...] | None = None) -> dict:
    props = {k: v for k, v in FILTERS.items() if only is None or k in only}
    return {"type": "object", "properties": {**props, **(extra or {})}, "required": required or [],
            "additionalProperties": False}


def _safe(fn):
    def run(**arguments):
        try:
            return fn(**arguments)
        except Refusal as refused:
            return {"refused": str(refused)}
    return run


def tools(people: frozenset[str] | None, *, reconciliation=True) -> list[Tool]:
    ledger = Ledger(people)
    return [
        Tool("spend_total", "Total spent, with the bills behind it. Filter by resident, category, shop and dates.",
             _schema(), _safe(ledger.spend_total)),
        Tool("spend_by", "Totals per resident (group_by person), category, shop or month, biggest first, with the bills behind them.",
             _schema({"group_by": {"type": "string", "enum": ["person", "category", "shop", "month"]}},
                     required=["group_by"]), _safe(ledger.spend_by)),
        Tool("list_bills", "List saved bills. For recently added, uploaded or saved bills use order_by=saved_at; leave purchase-date filters empty unless requested. For latest purchases use bill_date.",
             _schema({"limit": {"type": "integer", "minimum": 1, "maximum": LIST_LIMIT},
                      "order_by": {"type": "string", "enum": ["bill_date", "saved_at"]}}), _safe(ledger.list_bills)),
    ] + ([
        Tool("reconciliation_status", "Monthly statement lines, matched bills and open review issues for one resident.",
             _schema({"month": {"type": "string", "description": "YYYY-MM"}},
                     required=["person_id", "month"], only=("person_id",)), _safe(ledger.reconciliation_status)),
        Tool("open_flags", "Things still to look at: possible copies, card payments with no bill, amounts that differ.",
             _schema(only=("person_id",)), _safe(ledger.open_flags)),
    ] if reconciliation else [])
