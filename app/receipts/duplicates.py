"""Possible copies of a bill. A copy raises a `duplicate_bill` flag and never blocks the save: a person decides.

Two bills are possible copies when they are for the same person and the same shop (by shop key) and have the same
total, and either their dates are within 3 days or both carry the same receipt reference. Two different shops, two
different people or two different totals are never copies.
"""
from __future__ import annotations

from datetime import date

from .names import shop_key

CLOSE_DAYS = 3


def reason(bill: dict, other: dict) -> str | None:
    """Why [other] may be a copy of [bill], or None. Bills are dicts with id, person_id, shop, bill_date, total_cents
    and, when read, reference."""
    if other.get("id") == bill.get("id") or other.get("status") == "removed":
        return None
    if other.get("person_id") != bill.get("person_id"):
        return None
    key = shop_key(bill.get("shop"))
    if not key or key != shop_key(other.get("shop")):
        return None
    if other.get("total_cents") != bill.get("total_cents"):
        return None
    reference = (bill.get("reference") or "").strip().casefold()
    if reference and reference == (other.get("reference") or "").strip().casefold():
        return "same_reference"
    try:
        distance = abs((date.fromisoformat(other["bill_date"]) - date.fromisoformat(bill["bill_date"])).days)
    except (KeyError, TypeError, ValueError):
        return None
    if distance == 0:
        return "same_total_same_day"
    return "same_total_close_day" if distance <= CLOSE_DAYS else None


def possible_copies(bill: dict, saved: list[dict]) -> list[dict]:
    """The saved bills that may be copies of [bill], newest first, each with its reason."""
    found = [{"id": other["id"], "shop": other.get("shop"), "bill_date": other["bill_date"],
              "total_cents": other["total_cents"], "why": why}
             for other in saved if (why := reason(bill, other))]
    return sorted(found, key=lambda row: (row["bill_date"], row["id"]), reverse=True)
