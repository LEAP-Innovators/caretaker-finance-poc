"""Matching card lines to saved bills, and the flags a person has to look at. Pure functions: no database.

For one card line of money out, the candidates are the person's saved bills, not matched yet, with the same amount,
dated 0 to 5 days before the line (a card often settles a day or more after the shop prints the bill).

    exactly one candidate     match it (method auto) when the merchants agree (same_shop); when the card line names
                              another merchant, choose_match with that one receipt: a person confirms it
    two or three              choose_match: a person picks; never guess
    more than three           leave it for a person, no flag, no match
    none                      amount_mismatch when a bill from the same shop and day differs by under $5
                              (tax or tip), never matched; otherwise missing_receipt

Lines are taken in date order and a matched bill leaves the pool, so a bill is never matched twice. Money coming in
(refunds) is left alone.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from ..receipts.names import shop_key

MATCH_DAYS = 5
CHOOSE_MAX = 3
MISMATCH_UNDER_CENTS = 500


@dataclass
class Decision:
    line: dict
    outcome: str                      # match | choose_match | leave | amount_mismatch | missing_receipt | money_in
    bills: list[dict] = field(default_factory=list)

    @property
    def flag(self) -> str | None:
        return self.outcome if self.outcome in ("choose_match", "amount_mismatch", "missing_receipt") else None


def days_before(bill: dict, line: dict) -> int:
    return (date.fromisoformat(line["line_date"]) - date.fromisoformat(bill["bill_date"])).days


def candidates(line: dict, bills: list[dict]) -> list[dict]:
    """Bills this card line could be: same amount, 0 to 5 days before it. Nearest first."""
    found = [b for b in bills if b["total_cents"] == -line["amount_cents"] and 0 <= days_before(b, line) <= MATCH_DAYS]
    return sorted(found, key=lambda b: (days_before(b, line), b["id"]))


# Words that name no shop by themselves, so sharing one is not agreement.
COMMON = {"the", "and", "inc", "llc", "ltd", "co", "store", "stores", "shop", "market", "mkt", "online", "www", "com",
          "us", "usa", "pharmacy", "clinic", "center", "services", "service"}


def same_shop(description: str | None, shop: str | None) -> bool:
    """True unless the card line and the receipt clearly name different merchants: they share no naming word, and
    neither's name, run together, holds the other's first word. Either one unreadable counts as agreeing (the amount
    and day still have to agree)."""
    line_key, bill_key = shop_key(description), shop_key(shop)
    if not line_key or not bill_key:
        return True
    line_words, bill_words = line_key.split(), bill_key.split()
    if {w for w in line_words if len(w) > 1 and w not in COMMON} & {w for w in bill_words if len(w) > 1 and w not in COMMON}:
        return True
    return bill_words[0] in "".join(line_words) or line_words[0] in "".join(bill_words)


def mismatch(line: dict, bills: list[dict]) -> dict | None:
    """A bill from the same shop on the same day whose total is under $5 away from the card line."""
    key = shop_key(line["description"])
    for bill in bills:
        if (key and shop_key(bill["shop"]) == key and bill["bill_date"] == line["line_date"]
                and 0 < abs(bill["total_cents"] + line["amount_cents"]) < MISMATCH_UNDER_CENTS):
            return bill
    return None


def decide(line: dict, bills: list[dict]) -> Decision:
    """What to do with one card line, given the bills still free to match."""
    if line["amount_cents"] >= 0:
        return Decision(line, "money_in")
    found = candidates(line, bills)
    if len(found) == 1:
        return Decision(line, "match" if same_shop(line["description"], found[0]["shop"]) else "choose_match", found)
    if 2 <= len(found) <= CHOOSE_MAX:
        return Decision(line, "choose_match", found)
    if found:
        return Decision(line, "leave", found)
    near = mismatch(line, bills)
    if near:
        return Decision(line, "amount_mismatch", [near])
    return Decision(line, "missing_receipt")


def run(lines: list[dict], bills: list[dict]) -> list[Decision]:
    """Every line of a statement, in date order. `bills`: the person's saved bills that no card line has yet."""
    free = list(bills)
    decisions = []
    for line in sorted(lines, key=lambda l: (l["line_date"], l.get("position", 0))):
        decision = decide(line, free)
        if decision.outcome == "match":
            free.remove(decision.bills[0])
        decisions.append(decision)
    return decisions


def money(cents: int) -> str:
    return f"${abs(cents) / 100:,.2f}"


def day(iso: str) -> str:
    on = date.fromisoformat(iso)
    return f"{on:%b} {on.day}"


def detail(decision: Decision) -> str:
    """The flag's words for a caretaker: shop, day and amount, never an id."""
    line = decision.line
    paid = f"{money(line['amount_cents'])} on {day(line['line_date'])}"
    if decision.outcome == "choose_match" and len(decision.bills) == 1:
        bill = decision.bills[0]
        if same_shop(line["description"], bill["shop"]):  # the other receipts it could have been are taken now
            return (f"The transaction of {paid} fits the {bill['shop']} receipt from {day(bill['bill_date'])}. "
                    "Confirm it is that receipt.")
        return (f"The transaction of {paid} has the same amount as the {bill['shop']} receipt from "
                f"{day(bill['bill_date'])}, but the merchant on the statement is different. Confirm it is that receipt.")
    if decision.outcome == "choose_match":
        by_date = sorted(decision.bills, key=lambda b: b["bill_date"])
        options = ", ".join(f"{b['shop']} {day(b['bill_date'])}" for b in by_date)
        return f"The transaction of {paid} could be any of these receipts: {options}. Pick the right one."
    if decision.outcome == "amount_mismatch":
        bill = decision.bills[0]
        return (f"The transaction is {paid}, but the {bill['shop']} receipt that day says {money(bill['total_cents'])}. "
                "Often tax or a tip. Review the receipt.")
    if decision.outcome == "missing_receipt":
        return f"The transaction of {paid} has no receipt. Upload the receipt if you have it."
    return ""
