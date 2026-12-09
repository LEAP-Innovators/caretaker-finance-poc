"""The Summarizer's look-ups (spec 5.3): fixed questions over the ledger, plain SQL with parameters. The model picks a
look-up and fills its fields; it never writes SQL and never sees anything the caller may not see.

    spend_total(person_id?, category?, shop?, date_from?, date_to?)     one total and the bills behind it
    spend_by(group_by, person_id?, category?, shop?, date_from?, date_to?)   totals per person, category, shop or month
    list_bills(person_id?, category?, shop?, date_from?, date_to?, limit?)   the bills themselves, newest first
    open_flags(person_id?)                                               what a person still has to look at
    policies(question)                                                   SAFE (app/safe): the policy sections, cited
    graph_shops(person_id) / graph_flags(person_id)                       graph relationships when the graph is on

Money: a bill's total includes tax. A category total adds up the items in that category, so tax is in no category and
category totals can add up to less than the bills' totals; the look-ups say so in a note. Amounts are whole cents in
keys ending _cents (turn.py shows them to the model as dollars) and every result carries the bills behind its numbers,
so the answer can link to them. Policy answers cite the section SAFE found; they never invent a dollar figure.

`tools(people, picked=..., caller=...)` gives the look-ups for one caller: `people` is the caller's people (None:
everyone); `caller` (app/access.py) adds the policies look-up, which reads the company's policies. A
person the caller does not look after is answered with a refusal, never with their numbers. With a resident picked on
the page, the look-ups read only that resident: no resident named means the picked one, any other is refused.
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from .. import db, graph
from .guards import PICKED_ONLY
from ..reconcile import steps as reconcile
from ..receipts.categories import CATEGORIES
from ..receipts.names import shop_key
from . import search
from .turn import Tool

MAX_BILLS = 40           # bills listed behind a total (all of them count; the rest are only not listed)
LIST_LIMIT = 20
TAX_NOTE = ("Category amounts add up the items in that category, before tax. In a breakdown by category, "
            "'tax and other charges' is the rest of each receipt, so the groups add up to the receipt totals.")
TAX_GROUP = "tax and other charges"  # receipt total minus its items: tax, fees, discounts
# A category total is everything in the category. Asked for a kind of thing ("pain medicine"), it is the wrong
# figure (the prescription refill is in pharmacy too): the model is told so where it reads the total.
WHOLE_CATEGORY = ("This is the whole {category} category, every item in it. Give it only if the question asked "
                  "for the {category} category by name. If it asked about a kind of thing, do not use this "
                  "figure: call search_items for that thing.")
INCOMPLETE = ("Some items on these receipts have no amount, so there is no exact total. Say the total can't be "
              "given because of that, how many items have no amount, and that the receipt can be reviewed on the Receipts tab.")
WITH_EXCEPTION = "has a transaction and an open exception"  # not reconciled until the exception is closed
NOTHING = ("No recorded receipts match these filters, so there is no figure to give. Answer: I can't see that yet, "
           "and suggest another person, month or merchant.")
KINDS = {"duplicate_bill": "possible duplicate", "missing_receipt": "missing receipt: a transaction with no receipt",
         "amount_mismatch": "amount mismatch: the transaction and its receipt differ a little",
         "unusual_amount": "unusual amount",
         "choose_match": "multiple possible receipts for one transaction",
         "unclear_bill": "unclear receipt: read with low confidence, a person must review it against the photo"}


class Refusal(Exception):
    """A look-up the caller may not make, or fields it cannot use. The model is told why, in plain words."""


def _day(value: Any, name: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise Refusal(f"{name} must be a date like 2026-11-30") from None


def _dollars(value: Any, name: str) -> int | None:
    """A dollar amount the model gave (50, "50", "$50.00") as cents."""
    if value in (None, ""):
        return None
    try:
        return round(float(str(value).replace("$", "").replace(",", "")) * 100)
    except (ValueError, OverflowError):
        raise Refusal(f"{name} must be a dollar amount like 50") from None


def _month_days(month: Any, name: str) -> tuple[str, str]:
    """The first and last day of a YYYY-MM month."""
    if not isinstance(month, str) or not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month):
        raise Refusal(f"{name} must be a month like 2026-11")
    return f"{month}-01", f"{month}-{calendar.monthrange(int(month[:4]), int(month[5:]))[1]:02}"


def _month_said(month: str) -> str:
    return date.fromisoformat(month + "-01").strftime("%B %Y")


def _said(day: str) -> str:
    """2026-11-21 as "November 21, 2026"."""
    return f"{date.fromisoformat(day):%B} {int(day[8:])}, {day[:4]}"


class Ledger:
    """The ledger as one caller may see it."""

    def __init__(self, people: frozenset[str] | None, picked: str | None = None):
        self.picked = picked or None
        self.people = people if not self.picked else frozenset({self.picked}) & (
            people if people is not None else frozenset({self.picked}))

    def _person(self, person_id: str | None) -> str | None:
        if person_id in (None, ""):
            return self.picked
        if self.picked and person_id != self.picked:
            raise Refusal(PICKED_ONLY)
        if self.people is not None and person_id not in self.people:
            raise Refusal("That resident is not one you look after.")
        return person_id

    def bills(self, person_id=None, category=None, shop=None, date_from=None, date_to=None) -> list[dict]:
        """Saved bills that pass the filters, each with its items, and the amount that counts for the question."""
        person_id = self._person(person_id)
        if category not in (None, "") and category not in CATEGORIES:
            raise Refusal(f"category must be one of: {', '.join(CATEGORIES)}")
        start, end = _day(date_from, "date_from"), _day(date_to, "date_to")
        where, args = ["b.status = 'saved'", "b.duplicate_of is null"], []  # a bill saved as a copy is never counted twice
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
            rows = conn.execute(f"""select b.id, b.person_id, p.name as person, b.shop, b.bill_date, b.total_cents, b.created_at, b.seq as save_sequence
                                    from bills b join people p on p.id = b.person_id where {' and '.join(where)}
                                    order by b.bill_date desc, b.created_at desc, b.seq desc""", args).fetchall()
            items = conn.execute(f"""select i.bill_id, i.description, i.category, i.total_cents from bill_items i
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
                      else {"amount": "not known: an item has no amount on the receipt"})} for b in bills[:MAX_BILLS]]
        return {"bills": listed, **({"bills_not_listed": len(bills) - MAX_BILLS} if len(bills) > MAX_BILLS else {})}

    @staticmethod
    def covers(bills: list[dict]) -> dict:
        """The first and last month the receipts found are from: a page shows one month, a look-up with no dates
        counts every month, and the answer has to say which it is."""
        months = [b["bill_date"][:7] for b in bills]
        return {"first_month": min(months), "last_month": max(months)}

    @staticmethod
    def count_said(bills: list[dict]) -> str:
        """The count with its months, ready to say: "27 receipts from August 2026 to November 2026, 12 of them in
        November 2026". The Receipts page shows one month, so a bare "27" beside its "12" reads as a mistake."""
        months = sorted(b["bill_date"][:7] for b in bills)
        count = f"{len(bills)} {'receipt' if len(bills) == 1 else 'receipts'}"
        if months[0] == months[-1]:
            return f"{count} in {_month_said(months[0])}"
        return (f"{count} from {_month_said(months[0])} to {_month_said(months[-1])}, {months.count(months[-1])} of "
                f"them in {_month_said(months[-1])}")

    def spend_total(self, person_id=None, category=None, shop=None, date_from=None, date_to=None) -> dict:
        bills = self.bills(person_id, category, shop, date_from, date_to)
        if not bills:
            return {"found": "nothing", "note": NOTHING}
        out = {"for": self._who(person_id), "category": category or "all", "shop": shop or "all",
               "date_from": date_from, "date_to": date_to, "covers": self.covers(bills), "bill_count": len(bills),
               **self.behind(bills)}
        unread = sum(b["items_without_amount"] for b in bills)
        if unread:  # a total with an unknown part is not a total: no figure, and the model is told why
            return {"found": "incomplete", **out, "items_without_amount": unread, "note": INCOMPLETE}
        out["total_cents"] = sum(b["amount_cents"] for b in bills)
        return {**out, "note": WHOLE_CATEGORY.format(category=category) + " " + TAX_NOTE} if category else out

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
                known = [i["total_cents"] for i in bill["items"]]
                rest = bill["total_cents"] - sum(known) if None not in known and bill["total_cents"] is not None else 0
                if not category and rest:  # tax and fees: the whole receipt is counted, as on every other screen
                    add(TAX_GROUP, rest, bill["id"])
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

    def list_bills(self, person_id=None, category=None, shop=None, date_from=None, date_to=None, limit=10,
                   order_by='bill_date', min_total=None, max_total=None, without_transaction=False) -> dict:
        try:
            limit = max(1, min(int(limit), LIST_LIMIT))
        except (TypeError, ValueError):
            raise Refusal("limit must be a number from 1 to 20") from None
        least, most = _dollars(min_total, "min_total"), _dollars(max_total, "max_total")
        bills = self.bills(person_id, category, shop, date_from, date_to)
        if order_by == "saved_at":
            bills.sort(key=lambda b: (b["created_at"], b["save_sequence"]), reverse=True)
        elif order_by != "bill_date":
            raise Refusal("Choose bill_date or saved_at for the order.")
        before = len(bills)
        bills = [b for b in bills if (least is None or (b["total_cents"] or 0) >= least)
                 and (most is None or (b["total_cents"] or 0) <= most)]
        if before and not bills:  # the receipts are there, only not of that amount: never "none recorded"
            return {"found": "nothing", "receipts_without_the_amount": before,
                    "note": f"No receipt is of that amount, but {before} match without it. Look them up again "
                            "without min_total and max_total to give their totals."}
        with db.session() as conn:  # which receipts a transaction was reconciled with, and which months had any
            ids = [b["id"] for b in bills]
            paid = {r["bill_id"] for r in conn.execute(
                f"select bill_id from matches where bill_id in ({', '.join('?' * len(ids)) or 'null'})", ids)}
            # Reconciled as the Reconciliation page counts it: a transaction, and no open exception on either.
            unsettled = {r["bill_id"] for r in conn.execute(
                f"""select m.bill_id from matches m join card_lines l on l.id = m.card_line_id
                    where m.bill_id in ({', '.join('?' * len(ids)) or 'null'}) and not ({reconcile.RECONCILED})""", ids)}
            imported = {(r["person_id"], r["month"]) for r in conn.execute(
                "select distinct person_id, substr(line_date, 1, 7) as month from card_lines")}
        for b in bills:
            b["transaction"] = (WITH_EXCEPTION if b["id"] in unsettled
                                else "reconciled with a transaction" if b["id"] in paid
                                else "no transaction matched" if (b["person_id"], b["bill_date"][:7]) in imported
                                else "no transactions imported for that month")
        if without_transaction:
            bills = [b for b in bills if b["id"] not in paid]
        if not bills:
            return {"found": "nothing", "note": NOTHING}
        return {"bills": [{"bill_id": b["id"], "person": b["person"], "shop": b["shop"], "bill_date": b["bill_date"],
                           "total_cents": b["total_cents"], "transaction": b["transaction"],
                           "items": [{"item": " ".join((i["description"] or "").split()), "category": i["category"],
                                      **({"amount_cents": i["total_cents"]} if i["total_cents"] is not None else {})}
                                     for i in b["items"][:12]]} for b in bills[:limit]],
                "bill_count": len(bills), "count_said": self.count_said(bills), "covers": self.covers(bills),
                "by_month": {month: sum(b["bill_date"][:7] == month for b in bills)
                             for month in sorted({b["bill_date"][:7] for b in bills})},
                **({"bills_not_listed": len(bills) - limit} if len(bills) > limit else {}),
                "by_transaction": {state: sum(b["transaction"] == state for b in bills) for state in
                                   sorted({b["transaction"] for b in bills})},
                "note": "bill_count is the number of receipts that match, listed or not: give that number, never "
                        "the number listed, and say it with its months as count_said has it. covers gives the "
                        "first and last month they are from and by_month the number in each month. "
                        "by_transaction counts them by whether a transaction was reconciled "
                        "with them: reconciled means it has a transaction and no open exception, the count the "
                        "Reconciliation page shows. Each receipt lists the items bought."}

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
                                    l.amount_cents as card_cents, l.line_date, l.description as card_merchant,
                                    p.name as person
                                    from flags f left join bills b on b.id = f.bill_id
                                    left join card_lines l on l.id = f.card_line_id
                                    join people p on p.id = coalesce(b.person_id, l.person_id)
                                    where {' and '.join(where)} order by f.created_at desc, f.id limit 50""",
                                args).fetchall()
            # Counted over every open exception, not only the 50 listed; with no resident given, every resident the
            # caller sees is counted, those with none included, so "which residents have the most?" is one look-up.
            counted = conn.execute(f"""select f.kind, p.name as person, count(*) as n from flags f
                                       left join bills b on b.id = f.bill_id left join card_lines l on l.id = f.card_line_id
                                       join people p on p.id = coalesce(b.person_id, l.person_id)
                                       where {' and '.join(where)} group by f.kind, p.name""", args).fetchall()
            names = [] if person_id else [r["name"] for r in conn.execute(
                f"""select name from people {f"where id in ({', '.join('?' * len(self.people)) or 'null'})"
                                              if self.people is not None else ''} order by name""",
                sorted(self.people) if self.people is not None else []).fetchall()]
        flags = []
        for row in rows:
            flag = {"what": KINDS.get(row["kind"], row["kind"]), "person": row["person"], "detail": row["detail"]}
            if row["bill_id"]:
                flag.update(bill_id=row["bill_id"], bill_total_cents=row["bill_total_cents"])
            if row["card_cents"] is not None:
                flag.update(card_payment_cents=abs(row["card_cents"]), card_date=row["line_date"],
                            card_merchant=" ".join((row["card_merchant"] or "").split()))
            flags.append(flag)
        # How many of each kind are open, the kinds with none included: "any duplicates?" has its answer as a number,
        # so a kind that sounds alike (multiple possible receipts) is never taken for another (possible duplicate).
        by_kind = {name.split(":")[0]: sum(r["n"] for r in counted if r["kind"] == kind) for kind, name in KINDS.items()}
        out = {"open_flags": flags, "count": sum(r["n"] for r in counted), "by_kind": by_kind,
               "note": "by_kind counts every kind of exception; 0 means none of that kind is open."}
        if len(flags) < out["count"]:
            out["flags_not_listed"] = out["count"] - len(flags)
        if names:
            out["by_resident"] = {name: sum(r["n"] for r in counted if r["person"] == name) for name in names}
            out["note"] += " by_resident counts every resident; 0 means none open."
        return out

    def reconciliation_status(self, person_id, month):
        if not self._person(person_id):
            raise Refusal("Choose one resident for reconciliation.")
        if not isinstance(month, str) or len(month) != 7:
            raise Refusal("Choose a month in YYYY-MM format.")
        _day(month + "-01", "month")
        with db.session() as conn:
            counts, flags = reconcile.month_review(conn, person_id, month)
        return {**counts, "month": month, "open_flag_count": len(flags),
                "note": "reconciled = has a receipt and no open exception. Give the reconciled count.",
                "flags": [{"kind": KINDS.get(f["kind"], f["kind"]), "detail": f["detail"],
                           "bill_id": f["bill_id"], "card_payment_cents": abs(f["amount_cents"] or 0)
                           if f["amount_cents"] is not None else None} for f in flags[:20]]}

    def search_items(self, query=None, person_id=None, date_from=None, date_to=None):
        """Receipt items found by meaning, each followed to its transaction and exceptions (search.py)."""
        person_id = self._person(person_id)
        start, end = _day(date_from, "date_from"), _day(date_to, "date_to")
        if not isinstance(query, str) or not query.strip():
            raise Refusal("Say what to look for, in a few words.")
        return search.find(self.people, person_id, query, start, end,
                           {kind: name.split(":")[0] for kind, name in KINDS.items()})

    def account_balance(self, person_id=None):
        """The resident's funds balance (balances.py): opening balance, money in, money out, what is left. With no
        resident, every resident the caller sees, lowest first ("who has the least left?" is one look-up)."""
        person_id = self._person(person_id)
        from .. import balances
        if not person_id:
            with db.session() as conn:
                people = conn.execute(f"""select id, name from people {f"where id in ({', '.join('?' * len(self.people)) or 'null'})"
                                          if self.people is not None else ''}""",
                                      sorted(self.people) if self.people is not None else []).fetchall()
                found = [(p["name"], balances.of(conn, p["id"])) for p in people]
            listed = sorted(({"person": name, "balance_cents": b["balance_cents"], "as_of_day": _said(b["as_of"])}
                             for name, b in found if b), key=lambda b: (b["balance_cents"], b["person"]))
            if not listed:
                return {"found": "nothing", "note": "No opening balance is recorded for these residents."}
            return {"balances": listed, "count": len(listed),
                    **({"no_balance_recorded": [n for n, b in found if not b]} if any(not b for _n, b in found) else {}),
                    "note": "Every resident you look after, lowest balance first. Each balance is as of its own day."}
        with db.session() as conn:
            found = balances.of(conn, person_id)
        if found is None:
            return {"found": "nothing", "note": "No opening balance is recorded for this resident."}
        found.pop("person_id")
        found.update(as_of_day=_said(found["as_of"]), opening_day=_said(found["opening_date"]))
        return {**found, "note": "balance = opening balance + money in - money out. Money out is the transactions "
                                 "paid from the funds since the opening day, not expenses. Say the day as as_of_day "
                                 "writes it. It is the balance on that day, not a forecast."}

    def spending_variances(self, person_id, month):
        """Expense categories far above a usual month (anomalies.spikes): why a month is high."""
        person_id = self._person(person_id)
        if not person_id:
            raise Refusal("Choose one resident for spending variances.")
        if not isinstance(month, str) or len(month) != 7:
            raise Refusal("Choose a month in YYYY-MM format.")
        _day(month + "-01", "month")
        from .. import anomalies  # it draws with this package's cards, so it is loaded when asked for
        with db.session() as conn:
            found = anomalies.spikes(conn, person_id, month)
        return {"month": month, "count": len(found),
                "variances": [{"category": s["category"], "this_month_cents": s["cents"],
                               "usual_month_cents": s["usual_cents"]} for s in found],
                "note": ("usual month = the middle value of the three months before"
                         if found else "No expense category is far above a usual month.")}

    def compare_spending(self, first_month=None, second_month=None, person_id=None, category=None, shop=None):
        """Two months side by side, and the change from the first to the second, worked out here, not by the model."""
        months, behind = [], []
        for month, field in ((first_month, "first_month"), (second_month, "second_month")):
            start, end = _month_days(month, field)
            bills = self.bills(person_id, category, shop, start, end)
            entry = {"month": month, "month_name": _month_said(month), "receipt_count": len(bills)}
            if any(b["items_without_amount"] for b in bills):
                entry["total"] = "not known: an item has no amount on a receipt"
            else:
                entry["total_cents"] = sum(b["amount_cents"] for b in bills)
            months.append(entry)
            behind += bills
        if not behind:
            return {"found": "nothing", "note": NOTHING}
        out = {"for": self._who(person_id), "category": category or "all", "shop": shop or "all",
               "first": months[0], "second": months[1], **self.behind(behind)}
        if all("total_cents" in m for m in months):
            change = months[1]["total_cents"] - months[0]["total_cents"]
            out["change_cents"] = abs(change)
            out["direction"] = "up" if change > 0 else "down" if change < 0 else "no change"
            if months[0]["total_cents"]:
                out["change_percent"] = round(abs(change) * 100 / months[0]["total_cents"])
        out["note"] = ("change is the second month compared with the first. A month with receipt_count 0 has no "
                       "recorded receipts." + (" " + TAX_NOTE if category else ""))
        return out

    def month_summary(self, person_id=None, month=None, reconciliation=True):
        """One resident's month in one look-up: expenses (receipts, with tax) and the biggest categories, and, for a
        caller who may see reconciliation, transactions, how many are reconciled, open exceptions and the balance."""
        person_id = self._person(person_id)
        if not person_id:
            raise Refusal("Choose one resident for a month summary.")
        start, end = _month_days(month, "month")
        bills = self.bills(person_id, None, None, start, end)
        expenses: dict = {"receipt_count": len(bills)}
        if not any(b["items_without_amount"] for b in bills):
            expenses["total_cents"] = sum(b["amount_cents"] for b in bills)
            groups = self.spend_by("category", person_id, date_from=start, date_to=end).get("groups") or []
            expenses["biggest_categories"] = [{"category": g["group"], "total_cents": g["total_cents"]}
                                              for g in groups if "total_cents" in g][:4]
        out = {"for": self._who(person_id), "month": month, "month_name": _month_said(month), "expenses": expenses}
        lines = 0
        if reconciliation:
            from .. import balances
            with db.session() as conn:
                counts, flags = reconcile.month_review(conn, person_id, month)
                paid = conn.execute("""select coalesce(sum(-amount_cents), 0) as cents from card_lines
                    where person_id = ? and substr(line_date, 1, 7) = ? and amount_cents < 0""", (person_id, month)
                                    ).fetchone()["cents"]
                balance = balances.of(conn, person_id)
            lines = counts["lines"]
            kinds: dict[str, int] = {}
            for flag in flags:
                kinds[KINDS.get(flag["kind"], flag["kind"]).split(":")[0]] = kinds.get(
                    KINDS.get(flag["kind"], flag["kind"]).split(":")[0], 0) + 1
            out["transactions"] = {"count": lines, "money_out_cents": paid, "reconciled": counts["reconciled"],
                                   "open_exceptions": len(flags), "open_by_kind": kinds}
            if balance:
                out["funds_balance"] = {"balance_cents": balance["balance_cents"], "as_of_day": _said(balance["as_of"])}
        if not bills and not lines:
            return {"found": "nothing", "note": NOTHING}
        out.update(self.behind(bills))
        out["note"] = ("expenses = the recorded receipts, with tax. transactions = money paid out of the funds that "
                       "month; it differs from expenses when a transaction has no receipt or the amounts differ. Give "
                       "every part that is here, in a few short sentences.")
        return out

    def _who(self, person_id: str | None) -> str:
        person_id = person_id or self.picked
        if not person_id:
            return "everyone you can see"
        with db.session() as conn:
            row = conn.execute("select name from people where id = ?", (person_id,)).fetchone()
        return row["name"] if row else person_id


FILTERS = {
    "person_id": {"type": "string", "description": "One resident's id, from the residents in the context. Leave out for "
                                                   "every resident you look after."},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "shop": {"type": "string", "description": "Merchant name, for example Walmart"},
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


MAX_POLICY_SOURCES = 4
POLICY_TEXT = 1000


def policies(caller, question: str = "") -> dict:
    """The company policy sections SAFE finds for the question (app/safe), each with its citation and its own
    words."""
    from ..safe import service as safe

    if not " ".join(str(question or "").split()):
        raise Refusal("Ask a policy question, for example whether gifts may be bought from a resident's funds.")
    try:
        found = safe.search(caller, question)
    except safe.Refused as refused:
        raise Refusal(refused.detail) from None
    if not found["sources"]:
        return {"found": "nothing", "note": "No policy in SAFE covers that. Say the policies do not say."}
    # The sections' own words (their rules are sentences in them); short enough that the look-up's whole answer
    # reaches the model (turn.py passes at most 6,000 characters).
    return {"sections": [{"cite": safe.cite(s), "title": s["title"], "text": s["text"][:POLICY_TEXT]}
                         for s in found["sources"][:MAX_POLICY_SOURCES]],
            "note": "Quote the rule and give its cite exactly as written. Never add up or invent dollar figures from "
                    "the policies."}


def _graph_shops(people: frozenset[str] | None, person_id: str, picked: str | None = None) -> dict:
    ledger = Ledger(people, picked)
    people, person_id = ledger.people, ledger._person(person_id)
    if not person_id:
        raise Refusal("person_id is required")
    if not graph.on():
        return {"found": "nothing", "note": "The graph is not available right now."}
    cypher = """
    MATCH (p:Person)-[:HAS_BILL]->(b:Bill)-[:AT]->(s:Shop)
    WHERE ($people IS NULL OR p.id IN $people) AND p.id = $person_id
    WITH s.name AS shop, count(b) AS bill_count
    RETURN shop, bill_count ORDER BY bill_count DESC, shop
    """
    try:
        rows = graph.query(cypher, ("shop", "bill_count"), people=people, person_id=person_id)
    except graph.GraphOff:
        return {"found": "nothing", "note": "The graph is not available right now."}
    if not rows:
        return {"found": "nothing", "note": "No merchants on the graph for this resident yet."}
    return {"for": person_id, "shops": [{"shop": r["shop"], "bill_count": r["bill_count"]} for r in rows],
            "note": "Merchant names and counts only; dollar totals still come from spend_total or spend_by."}


def _graph_flags(people: frozenset[str] | None, person_id: str | None = None, picked: str | None = None) -> dict:
    ledger = Ledger(people, picked)
    people, person_id = ledger.people, ledger._person(person_id)
    if not graph.on():
        return {"found": "nothing", "note": "The graph is not available right now."}
    # Open exceptions on the resident's receipts, then on their transactions (one query each: AGE has no
    # alternative relationship types); counted once below when both reach the same exception.
    cypher = """
    MATCH (p:Person)-[:RELATION]->(x:LABEL)<-[:ON]-(flag:Flag)
    WHERE ($people IS NULL OR p.id IN $people) AND ($person_id IS NULL OR p.id = $person_id) AND flag.status = 'open'
    RETURN p.name AS person, flag.id AS id, flag.kind AS kind, flag.detail AS detail
    """
    try:
        rows = [row for relation, label in (("HAS_BILL", "Bill"), ("PAID", "CardLine"))  # vocabulary-ok: graph labels
                for row in graph.query(cypher.replace("RELATION", relation).replace("LABEL", label),
                                       ("person", "id", "kind", "detail"), people=people, person_id=person_id)]
        rows = sorted(rows, key=lambda r: (r["person"] or "", r["kind"] or ""))
    except graph.GraphOff:
        return {"found": "nothing", "note": "The graph is not available right now."}
    if not rows:
        return {"count": 0, "flags": [], "note": "No open exceptions on the graph for this resident."}  # an answer, not "nothing"
    # An exception on both a receipt and its transaction (an amount mismatch) is reached twice: counted once.
    once = list({r.get("id") or (r["person"], r["kind"], r["detail"]): r for r in rows}.values())[:40]
    return {"count": len(once), "flags": [{"person": r["person"], "kind": KINDS.get(r["kind"], r["kind"]),
                                          "detail": r["detail"]} for r in once],
            "note": "Exception details from the graph; amounts still come from ledger look-ups if needed."}


def tools(people: frozenset[str] | None, *, reconciliation=True, picked: str | None = None,
          caller=None) -> list[Tool]:
    ledger = Ledger(people, picked)
    out = [
        Tool("spend_total", "Total expenses, with the receipts behind them. Filter by resident, expense category, merchant and dates. "
                            "The category filter is only for a question that names one of the expense categories; for a "
                            "kind of thing (pain medicine, shampoo, something for her feet) use search_items.",
             _schema(), _safe(ledger.spend_total)),
        Tool("spend_by", "Expense totals per resident (group_by person), category, merchant (group_by shop) or month, biggest first, with the receipts behind them.",
             _schema({"group_by": {"type": "string", "enum": ["person", "category", "shop", "month"]}},
                     required=["group_by"]), _safe(ledger.spend_by)),
        Tool("list_bills",
             "List recorded receipts, each with the items bought and whether a transaction was reconciled with it. "
             "Use it for 'what did she buy', receipts over or under an amount (min_total, max_total) and receipts "
             "with no transaction (without_transaction). For recently added receipts use order_by=saved_at; leave "
             "purchase-date filters empty unless requested.",
             _schema({"limit": {"type": "integer", "minimum": 1, "maximum": LIST_LIMIT},
                      "order_by": {"type": "string", "enum": ["bill_date", "saved_at"]},
                      "min_total": {"type": "number", "description": "Only receipts of at least this many dollars"},
                      "max_total": {"type": "number", "description": "Only receipts of at most this many dollars"},
                      "without_transaction": {"type": "boolean",
                                              "description": "Only receipts no transaction was reconciled with. "
                                                             "The reverse, a transaction with no receipt, is "
                                                             "open_flags."}}),
             _safe(ledger.list_bills)),
        Tool("compare_spending",
             "Compare expenses in two months for a resident (or everyone), optionally one expense category or "
             "merchant: both totals and the change, worked out for you. Use it for any 'compared to last month' "
             "or 'more or less than' question.",
             _schema({"first_month": {"type": "string", "description": "The earlier month, YYYY-MM"},
                      "second_month": {"type": "string", "description": "The later month, YYYY-MM"}},
                     required=["first_month", "second_month"], only=("person_id", "category", "shop")),
             _safe(ledger.compare_spending)),
        Tool("month_summary",
             "A summary of one resident's month: expenses and the biggest expense categories"
             + (", transactions and how many are reconciled, open exceptions, and the funds balance" if reconciliation
                else "") + ". Use it for 'summary', 'overview' or 'how is she doing this month'.",
             _schema({"month": {"type": "string", "description": "YYYY-MM"}}, required=["person_id", "month"],
                     only=("person_id",)),
             _safe(lambda **arguments: ledger.month_summary(**arguments, reconciliation=reconciliation))),
*([Tool("policies",
                "Look up the facility's policies in SAFE (resident funds, deposits, what may be charged to a "
                "resident's funds, gifts, grooming, records, payee duties). Returns the matching sections with the "
                "cite to give.",
                {"type": "object",
                 "properties": {"question": {"type": "string",
                                             "description": "The policy question in plain words."}},
                 "required": ["question"], "additionalProperties": False},
                _safe(lambda question="": policies(caller, question)))] if caller is not None else []),
        Tool("search_items",
             "Find receipt items by meaning, when the question describes a thing in other words than a merchant or "
             "an expense category ('something for her feet', 'things for the bathroom'). Returns each item with "
             "its amount, its receipt, the transaction that paid it and its open exceptions.",
             _schema({"query": {"type": "string", "description": "What to look for, in a few plain words."}},
                     required=["query"], only=("person_id", "date_from", "date_to")), _safe(ledger.search_items)),
        Tool("graph_shops", "Which merchants a resident uses, from the graph (no dollar totals).",
             _schema(required=["person_id"], only=("person_id",)),
             _safe(lambda person_id=None, **_: _graph_shops(people, person_id, picked))),
        Tool("graph_flags", "How open exceptions connect to receipts and transactions in the graph. No amounts: "
                            "for which exceptions are open and their amounts, use open_flags.",
             _schema(only=("person_id",)),
             _safe(lambda person_id=None, **_: _graph_flags(people, person_id, picked))),
    ]
    if reconciliation:
        out.extend([
            Tool("reconciliation_status",
                 "Monthly transactions, how many are reconciled with receipts, and open exceptions for one resident.",
                 _schema({"month": {"type": "string", "description": "YYYY-MM"}},
                         required=["person_id", "month"], only=("person_id",)), _safe(ledger.reconciliation_status)),
            Tool("open_flags",
                 "Open exceptions to review, with their amounts: possible duplicates, missing receipts, amount mismatches, "
                 "unusual amounts, unclear receipts, multiple possible receipts. A kind that is not listed has none open. "
                 "A transaction with no receipt is a missing receipt: look it up here, with its merchant, day and amount. "
                 "Leave person_id out to count every resident at once (by_resident), for 'which residents have the most'.",
                 _schema(only=("person_id",)), _safe(ledger.open_flags)),
            Tool("account_balance",
                 "The balance left in a resident's funds: opening balance, money in, money out (transactions) and "
                 "the balance, with the day it is as of. Leave person_id out to get every resident's balance at "
                 "once, lowest first, for 'who has the least left'.",
                 _schema(only=("person_id",)), _safe(ledger.account_balance)),
            Tool("spending_variances",
                 "Why a month is high: the expense categories far above a usual month for one resident, with this "
                 "month's amount and the usual amount.",
                 _schema({"month": {"type": "string", "description": "YYYY-MM"}},
                         required=["person_id", "month"], only=("person_id",)), _safe(ledger.spending_variances)),
        ])
    return out
