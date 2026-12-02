"""Unusual amounts: a bill worth a second look, judged only against the same person's earlier saved bills.

    first time at this shop       flag at $100 or more
    4 or more earlier bills       flag when the amount is above the median plus three times the median absolute
                                  deviation (MAD) of those bills
    1 to 3 earlier bills          too little history: no flag

Exact cents throughout: amounts are doubled so the median and MAD of an even count stay whole numbers.
"""
from __future__ import annotations

from statistics import median

from ..receipts.names import shop_key
from .matching import day, money

FIRST_SHOP_FLOOR_CENTS = 10000
MIN_HISTORY = 4


def unusual(bill: dict, saved: list[dict]) -> dict | None:
    """{"why": "first_shop" | "above_usual", "detail": ...} for an unusual bill, else None. `saved`: the person's saved
    bills; only those from the same shop, dated before this bill, count."""
    key = shop_key(bill["shop"])
    if not key:
        return None
    earlier = [b for b in saved if b["id"] != bill["id"] and shop_key(b["shop"]) == key
               and b["bill_date"] < bill["bill_date"]]
    amount = bill["total_cents"]
    if not earlier:
        if amount >= FIRST_SHOP_FLOOR_CENTS:
            return {"why": "first_shop", "detail": f"First bill from {bill['shop']}, and it is {money(amount)} "
                                                   f"({day(bill['bill_date'])}). Check it is right."}
        return None
    if len(earlier) < MIN_HISTORY:
        return None
    amounts = sorted(b["total_cents"] for b in earlier)
    middle = int(median([2 * n for n in amounts]))
    spread = int(median([abs(2 * n - middle) for n in amounts]))
    if 2 * amount <= middle + 3 * spread:
        return None
    return {"why": "above_usual", "detail": f"{money(amount)} at {bill['shop']} on {day(bill['bill_date'])} is more than "
                                            f"usual: the last {len(amounts)} bills there were {money(amounts[0])} to "
                                            f"{money(amounts[-1])}."}
