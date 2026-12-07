"""Makes seed/history.json: three earlier months of made-up bills for Agnes Ellis (August to October 2026), so the
spending trend and the Anomaly Detector's spending spikes have months to compare November with.

    .venv/Scripts/python -m seed.make_history

Everything here is made up. Only Agnes Ellis (p_a) gets history, and only at shops she does not use in November, so
nothing November is judged on changes: the evals' golden figures without dates are all other residents, and the
unusual-amount check (reconcile/checks.py) compares a bill only with earlier bills from the same shop. Amounts are
fixed (no randomness), and every bill is dated before the 21st, far from November's card payments.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

# (day, shop, [(description, quantity, cents, category)]) for each month; small changes month to month.
MONTH_BILLS = [
    (4, "Aldi", [("Whole Milk 1 gal", "1", 329, "groceries"), ("Wheat Bread", "1", 249, "groceries"),
                 ("Large Eggs 12ct", "1", 389, "groceries"), ("Bananas 2 lb", "1", 112, "groceries"),
                 ("Apples 3 lb", "1", 479, "groceries"), ("Chicken Breast 2 lb", "1", 899, "groceries"),
                 ("Oatmeal 42 oz", "1", 449, "groceries"), ("Orange Juice 52 oz", "1", 399, "groceries"),
                 ("Cheddar Cheese 8 oz", "1", 289, "groceries"), ("Frozen Vegetables", "2", 498, "groceries"),
                 ("Yogurt 32 oz", "1", 379, "groceries"), ("Rice 2 lb", "1", 229, "groceries")]),
    (9, "Rite Aid", [("Vitamin D3", "1", 899, "pharmacy"), ("Lip Balm", "1", 249, "personal care"),
                     ("Body Lotion", "1", 699, "personal care"), ("Toothpaste", "1", 449, "personal care"),
                     ("Shampoo", "1", 599, "personal care")]),
    (12, "Riverside Family Clinic", [("Office Visit Copay", "1", 2500, "medical")]),
    (15, "Dollar General", [("Paper Towels", "1", 399, "household"), ("Dish Soap", "1", 229, "household")]),
    (18, "Speedway", [("Unleaded Fuel", "1", 3100, "transport")]),
]
NUDGE = {"2026-08": 0, "2026-09": 37, "2026-10": -21}  # cents added to the first item, so months differ a little


def bills() -> list[dict]:
    out, n = [], 0
    for month, nudge in NUDGE.items():
        for day, shop, items in MONTH_BILLS:
            n += 1
            lines = [{"description": d, "quantity": q, "total_cents": c + (nudge if i == 0 else 0), "category": cat}
                     for i, (d, q, c, cat) in enumerate(items)]
            out.append({"id": f"h_{n:04}", "person_id": "p_a", "caretaker_id": "c_1", "shop": shop,
                        "bill_date": f"{month}-{day:02}", "total_cents": sum(l["total_cents"] for l in lines),
                        "tax_cents": 0, "items": lines})
    return out


if __name__ == "__main__":
    (HERE / "history.json").write_text(json.dumps({"bills": bills()}, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(bills())} bills to seed/history.json")
