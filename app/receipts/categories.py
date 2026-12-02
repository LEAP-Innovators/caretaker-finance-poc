"""A category for each item on a bill, with how it was chosen. Suggest only: a person can change any of them before saving.

Order, first answer wins:
1. history: what people picked before for the same item words, when at least MIN_TIMES saved items agree at least
   MIN_SHARE_BP of the time and the last one agrees too ("3 of 3 since 2 Nov").
2. words: the fixed keyword list below ("ibuprofen" is pharmacy).
3. shop: a shop that sells one kind of thing (a barber is personal care).
4. model: an optional callable for items nothing above knows; its answer is always marked for a person to check.
5. none: no category; the item is marked for a person to check.
"""
from __future__ import annotations

import re
from math import sqrt
from typing import Callable

from .names import shop_key

CATEGORIES = ("groceries", "pharmacy", "medical", "personal care", "household", "clothing", "transport", "utilities",
              "other")

MIN_TIMES = 3
MIN_SHARE_BP = 9000
_Z = 1.96  # 95%

# Whole words or phrases, matched on the item's description. Reviewed list; keep each word in one category only.
WORDS = {
    "pharmacy": ("ibuprofen", "acetaminophen", "tylenol", "advil", "aspirin", "allergy", "antacid", "cough", "vitamin",
                 "vitamins", "bandage", "bandages", "prescription", "rx", "pharmacy", "thermometer", "insulin"),
    "medical": ("copay", "co-pay", "clinic", "consultation", "office visit", "lab", "x-ray", "dental", "dentist",
                "therapy", "physician", "urgent care", "eye exam"),
    "groceries": ("milk", "bread", "eggs", "egg", "banana", "bananas", "apples", "rice", "cereal", "chicken", "beef",
                  "cheese", "yogurt", "butter", "juice", "coffee", "tea", "pasta", "vegetables", "fruit", "flour",
                  "sugar", "oatmeal", "soup", "water"),
    "personal care": ("haircut", "barber", "shampoo", "conditioner", "toothpaste", "toothbrush", "soap", "deodorant",
                      "lotion", "razor", "shave", "body wash"),
    "household": ("detergent", "paper towel", "paper towels", "toilet paper", "tissue", "trash bags", "dish soap",
                  "cleaner", "bleach", "sponges", "light bulb", "batteries"),
    "clothing": ("shirt", "t-shirt", "socks", "pants", "jeans", "shoes", "jacket", "sweater", "underwear", "coat"),
    "transport": ("gas", "fuel", "unleaded", "parking", "bus pass", "uber", "lyft", "taxi", "toll"),
    "utilities": ("electric", "electricity", "water bill", "internet", "phone bill", "gas bill"),
}
_WORD_RULES = [(category, re.compile(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])"))
               for category, words in WORDS.items() for word in sorted(words, key=len, reverse=True)]

# Shops that sell one kind of thing, by shop key. Mixed stores (Walmart, Target, CVS) are never listed here.
SHOPS = {
    "great clips": "personal care", "supercuts": "personal care", "barber": "personal care",
    "barbershop": "personal care", "sport clips": "personal care",
    "shell": "transport", "chevron": "transport", "exxon": "transport",
}


def item_key(description: str | None) -> str | None:
    """The item's words, lower case, with store numbers and punctuation dropped: the same item reads the same way."""
    return shop_key(description)


def lower_bound_bp(times: int, of: int) -> int:
    """Wilson lower bound of times/of at 95%, in basis points: 3 of 3 is about 4,400, 30 of 30 about 8,900."""
    if not of:
        return 0
    share = times / of
    middle = share + _Z * _Z / (2 * of)
    spread = _Z * sqrt(share * (1 - share) / of + _Z * _Z / (4 * of * of))
    return int((middle - spread) / (1 + _Z * _Z / of) * 10000)


def from_history(description: str | None, saved_items: list[dict]) -> dict | None:
    """What people picked for these item words before. saved_items: dicts with description, category and bill_date,
    from saved bills only."""
    key = item_key(description)
    if not key:
        return None
    rows = [row for row in saved_items if row.get("category") in CATEGORIES and item_key(row.get("description")) == key]
    if not rows:
        return None
    times: dict[str, int] = {}
    for row in rows:
        times[row["category"]] = times.get(row["category"], 0) + 1
    top, top_times = sorted(times.items(), key=lambda item: (-item[1], item[0]))[0]
    last = max(rows, key=lambda row: (row.get("bill_date") or "", row.get("id") or ""))
    if top_times >= MIN_TIMES and top_times * 10000 >= MIN_SHARE_BP * len(rows) and last["category"] == top:
        return {"category": top, "method": "history", "confidence_bp": lower_bound_bp(top_times, len(rows)),
                "basis": f"{top_times} of {len(rows)} earlier items"}
    return None


def from_words(description: str | None) -> dict | None:
    text = (description or "").casefold()
    found = {category for category, rule in _WORD_RULES if rule.search(text)}
    if len(found) == 1:
        category = found.pop()
        return {"category": category, "method": "words", "confidence_bp": 10000, "basis": "keyword"}
    return None  # no word, or words of two categories: not this step's call


def from_shop(shop: str | None) -> dict | None:
    category = SHOPS.get(shop_key(shop) or "")
    return {"category": category, "method": "shop", "confidence_bp": 10000, "basis": "shop"} if category else None


def suggest(description: str | None, shop: str | None, saved_items: list[dict],
            ask_model: Callable[[str, str], str | None] | None = None) -> dict:
    """The category for one item, how it was chosen, and whether a person should look (needs_check)."""
    for answer in (from_history(description, saved_items), from_words(description), from_shop(shop)):
        if answer:
            return {**answer, "needs_check": False}
    if ask_model and description:
        category = ask_model(description, shop or "")
        if category in CATEGORIES:
            return {"category": category, "method": "model", "confidence_bp": 0, "basis": "model", "needs_check": True}
    return {"category": None, "method": "none", "confidence_bp": 0, "basis": "", "needs_check": True}


def categorize(draft_items: list[dict], shop: str | None, saved_items: list[dict],
               ask_model: Callable[[str, str], str | None] | None = None) -> list[dict]:
    """Each draft item with its suggested category added."""
    return [{**item, **suggest(item.get("description"), shop, saved_items, ask_model)} for item in draft_items]
