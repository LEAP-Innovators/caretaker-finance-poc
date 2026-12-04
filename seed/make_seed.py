"""Makes all seed data, the same every run (fixed random seed). Everything here is made up: no real people or bills.

    .venv/Scripts/python -m seed.make_seed

Writes:
    seed/seed.json                 3 caretakers, 10 people, about 60 saved bills with items (November 2026)
    seed/statements/<person>.csv   one card statement per person for November 2026 (date, description, amount)
    seed/statements/planted.json   the cases planted in Agnes Ellis's statement, for the Reconciliation evals
    seed/photos/*.jpg              the demo bill and 30 labelled bills, drawn as photos
    seed/drafts/<sha256>.json      the reader's answer for each photo, so the demo and evals run without Azure
    seed/labelled.json             what a person reads on each labelled photo (E1, E2)
    seed/fund_rules.pdf            a made-up fund rule document, text PDF, for PageIndex
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import shutil
from datetime import date, timedelta
from pathlib import Path

from evals.receipts_reading import photo

HERE = Path(__file__).resolve().parent
MONTH = "2026-11"

CARETAKERS = [{"id": "c_1", "name": "Maya Chen"}, {"id": "c_2", "name": "David Reyes"},
              {"id": "c_3", "name": "Aisha Thompson"}]
# Made-up names only: never a real resident's or staff member's name.
NAMES = ["Agnes Ellis", "Bernard Brooks", "Carmen Delgado", "Daniel Kimura", "Evelyn Carter", "Francis Okafor",
         "Gloria Hughes", "Henry Novak", "Irene Patel", "James Whitman"]
PEOPLE = [{"id": f"p_{letter.lower()}", "name": NAMES[n], "caretaker_id": f"c_{n % 3 + 1}",
           "fund_type": "Government fund" if n % 4 else "Family support"} for n, letter in enumerate("ABCDEFGHIJ")]

# (description, unit cents, expected category). Some items are deliberately unknown to the keyword list.
CATALOG = {
    "groceries": [("Whole Milk 1 gal", 349), ("Wheat Bread", 279), ("Large Eggs 12ct", 419), ("Bananas 2 lb", 118),
                  ("Chicken Breast 2 lb", 899), ("Rice 5 lb", 549), ("Cereal", 429), ("Apple Juice", 329),
                  ("Cheddar Cheese", 399), ("Yogurt 4pk", 289), ("Pasta", 149), ("Ground Coffee", 799),
                  ("GV Snack Mix", 298), ("Frozen Pizza", 499)],
    "pharmacy": [("Ibuprofen 200mg 100ct", 1147), ("Acetaminophen 500mg", 897), ("Vitamin D 1000 IU", 999),
                 ("Allergy Relief 24hr", 1599), ("Bandages 30ct", 449), ("Cough Syrup", 879), ("Rx Refill", 1500)],
    "household": [("Paper Towels 6 roll", 1297), ("Laundry Detergent", 1199), ("Toilet Paper 12 roll", 1349),
                  ("Dish Soap", 249), ("Trash Bags 30ct", 899)],
    "personal care": [("Shampoo", 549), ("Toothpaste", 329), ("Body Wash", 699), ("Deodorant", 479)],
    "clothing": [("Cotton Socks 6pk", 1099), ("T-Shirt", 799), ("Walking Shoes", 3999)],
}
# shop name on the bill, name on the card statement, what it sells (categories), taxed
SHOPS = {
    "Walmart": ("WAL-MART #5521", ["groceries", "pharmacy", "household", "personal care"], True),
    "Kroger": ("KROGER #0417", ["groceries"], False),
    "CVS Pharmacy": ("CVS/PHARMACY #08812", ["pharmacy", "personal care"], True),
    "Walgreens": ("WALGREENS #3310", ["pharmacy", "household"], True),
    "Target": ("TARGET 00021847", ["clothing", "household", "groceries"], True),
}
SERVICES = {  # one-line bills
    "Great Clips": ("GREAT CLIPS #0421", [("Haircut", 1800, "personal care"), ("Haircut and Shave", 2500, "personal care")]),
    "Brookside Clinic": ("BROOKSIDE CLINIC", [("Office Visit Copay", 2500, "medical"), ("Lab Work", 4500, "medical")]),
    "Riverside Dental": ("RIVERSIDE DENTAL", [("Dental Cleaning", 9500, "medical")]),
    "Shell": ("SHELL OIL 57442", [("Unleaded Fuel", 3800, "transport")]),
}
TAX_RATE = 0.06


def money(cents: int) -> str:
    return f"{cents / 100:.2f}"


def make_bill(rng: random.Random, number: int, person: dict, day: int, shop: str | None = None) -> dict:
    shop = shop or rng.choice(list(SHOPS) * 3 + list(SERVICES))
    bill_date = f"{MONTH}-{day:02d}"
    if shop in SERVICES:
        description, cents, category = rng.choice(SERVICES[shop][1])
        items = [{"description": description, "quantity": "1", "total_cents": cents, "category": category}]
        tax = 0
    else:
        kinds = SHOPS[shop][1]
        items = []
        for kind in rng.sample(kinds, k=min(len(kinds), rng.randint(1, 3))):
            for description, cents in rng.sample(CATALOG[kind], k=rng.randint(1, 2)):
                quantity = rng.choice([1, 1, 1, 2])
                items.append({"description": description, "quantity": str(quantity), "total_cents": cents * quantity,
                              "category": kind})
        taxed = sum(i["total_cents"] for i in items if i["category"] != "groceries") if SHOPS[shop][2] else 0
        tax = round(taxed * TAX_RATE)
    total = sum(i["total_cents"] for i in items) + tax
    return {"id": f"b_{number:04d}", "person_id": person["id"], "caretaker_id": person["caretaker_id"], "shop": shop,
            "bill_date": bill_date, "total_cents": total, "tax_cents": tax, "items": items}


def card_name(shop: str) -> str:
    return SHOPS[shop][0] if shop in SHOPS else SERVICES[shop][0]


def printed(bill: dict, card_last_four: str = "4417") -> list[str]:
    day = date.fromisoformat(bill["bill_date"])
    lines = [bill["shop"].upper(), "Millbrook", f"{day:%m/%d/%Y}  10:42", ""]
    for item in bill["items"]:
        quantity = int(item["quantity"])
        unit = item["total_cents"] // quantity
        middle = f"  {quantity} x {money(unit)}" if quantity > 1 else ""
        lines.append(f"{item['description']}{middle}   {money(item['total_cents'])}")
    subtotal = bill["total_cents"] - bill["tax_cents"]
    lines += ["", f"SUBTOTAL   {money(subtotal)}", f"TAX   {money(bill['tax_cents'])}",
              f"TOTAL   {money(bill['total_cents'])}", f"VISA ending in {card_last_four}"]
    return lines


def reader_answer(bill: dict, lines: list[str]) -> dict:
    """The answer the Azure receipt model gives for this photo, in its own shape (fields the app reads)."""
    def amount(cents):
        return {"type": "currency", "valueCurrency": {"amount": cents / 100, "currencyCode": "USD"}, "confidence": 0.97}
    items = [{"type": "object", "valueObject": {
        "Description": {"type": "string", "valueString": item["description"], "confidence": 0.95},
        "Quantity": {"type": "number", "valueNumber": int(item["quantity"]), "confidence": 0.93},
        "TotalPrice": {"type": "currency", "valueCurrency": {"amount": item["total_cents"] / 100}, "confidence": 0.95}}}
        for item in bill["items"]]
    return {"content": "\n".join(lines), "pages": [{"pageNumber": 1, "width": 900, "height": 80 + 44 * len(lines),
                                                     "lines": []}],
            "documents": [{"docType": "receipt.retailMeal", "fields": {
                "MerchantName": {"type": "string", "valueString": bill["shop"], "confidence": 0.97},
                "TransactionDate": {"type": "date", "valueDate": bill["bill_date"], "confidence": 0.96},
                "Total": amount(bill["total_cents"]), "TotalTax": amount(bill["tax_cents"]),
                "Payments": {"type": "array", "valueArray": [
                    {"type": "object", "valueObject": {"Method": {"type": "string", "valueString": "Visa"}}}]},
                "Items": {"type": "array", "valueArray": items}}}]}


def write_photo(bill: dict, name: str) -> str:
    lines = printed(bill)
    image = photo(lines)
    (HERE / "photos" / f"{name}.jpg").write_bytes(image)
    key = hashlib.sha256(image).hexdigest()
    (HERE / "drafts" / f"{key}.json").write_text(json.dumps(reader_answer(bill, lines), indent=1), encoding="utf-8")
    return key


def pdf(pages: list[list[str]]) -> bytes:
    """A plain text PDF (Helvetica), so tools that read text PDFs can read it."""
    def escape(text):
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        body = ["BT", "/F1 11 Tf", "15 TL", "72 740 Td"]
        for line in lines:
            if line.startswith("# "):
                body += ["/F1 15 Tf", f"({escape(line[2:])}) Tj T*", "/F1 11 Tf"]
            else:
                body.append(f"({escape(line)}) Tj T*")
        body.append("ET")
        stream = "\n".join(body).encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        content = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >>"
                       f" /Contents {content} 0 R >>")
        kids.append(len(objects))
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1"))
    return out.getvalue()


FUND_RULES = [
    ["# Community Living Support Fund (made-up, for the PoC)", "Spending rules for people supported by the fund",
     "", "# 1. Purpose", "The fund pays for daily living costs of the person it supports.",
     "A caretaker spends the money and uploads a bill for every purchase.", "",
     "# 2. Allowed spending", "2.1 Groceries and household supplies: allowed, no monthly limit.",
     "2.2 Pharmacy items, over the counter or prescribed: allowed.",
     "2.3 Medical and dental copays, lab work and clinic visits: allowed.",
     "2.4 Personal care, including barber or hair salon visits: allowed up to $60 per month.",
     "2.5 Clothing and shoes: allowed up to $100 per month.",
     "2.6 Transport, fuel or fares, for medical visits and shopping: allowed.",
     "2.7 Utilities in the person's name: allowed.", "",
     "# 3. Not allowed", "3.1 Alcohol, tobacco and vaping products.", "3.2 Lottery tickets and gambling.",
     "3.3 Gift cards and cash back.", "3.4 Spending for anyone other than the person supported."],
    ["# 4. Receipts", "4.1 A bill is needed for every purchase of $25 or more.",
     "4.2 A purchase under $25 without a bill must be explained in a note.",
     "4.3 Bills must be uploaded within 30 days of the purchase.", "",
     "# 5. Monthly check", "5.1 Each month the card statement is matched to the bills.",
     "5.2 A card payment with no bill is followed up with the caretaker.",
     "5.3 Spending above a limit in section 2 needs a written reason.", "",
     "# 6. Questions", "Questions about these rules go to the fund office."],
]


def main() -> None:
    rng = random.Random(20261204)
    for folder in ("photos", "drafts", "statements"):
        shutil.rmtree(HERE / folder, ignore_errors=True)
        (HERE / folder).mkdir()
    bills, number = [], 0
    for person in PEOPLE:
        for day in sorted(rng.sample(range(1, 29), k=rng.randint(5, 7))):
            number += 1
            # Re-roll until the bill plants nothing by chance: under $100 (no first-time large spend), and no other
            # bill of this person with the same total within 6 days (no accidental copy or two-candidate match).
            while True:
                bill = make_bill(rng, number, person, day)
                close = [b for b in bills if b["person_id"] == person["id"] and b["total_cents"] == bill["total_cents"]
                         and abs(date.fromisoformat(b["bill_date"]).day - day) <= 6]
                planted_totals = (1800, 4562, 4762, 2310, 14999) if person["id"] == "p_a" else ()
                if bill["total_cents"] < 10000 and not close and bill["total_cents"] not in planted_totals:
                    break
            bills.append(bill)
    person_a = PEOPLE[0]
    planted_bills = [  # Agnes Ellis: two same-price haircuts close together, and a first-time shop at over $100
        {**make_bill(rng, 901, person_a, 10, "Great Clips"), "items": [
            {"description": "Haircut", "quantity": "1", "total_cents": 1800, "category": "personal care"}],
         "total_cents": 1800, "tax_cents": 0},
        {**make_bill(rng, 902, person_a, 12, "Great Clips"), "items": [
            {"description": "Haircut", "quantity": "1", "total_cents": 1800, "category": "personal care"}],
         "total_cents": 1800, "tax_cents": 0},
        {"id": "b_0903", "person_id": "p_a", "caretaker_id": person_a["caretaker_id"], "shop": "Millbrook Medical Supply",
         "bill_date": f"{MONTH}-18", "total_cents": 14999, "tax_cents": 0,
         "items": [{"description": "Shower Chair", "quantity": "1", "total_cents": 14999, "category": "medical"}]},
        {"id": "b_0904", "person_id": "p_a", "caretaker_id": person_a["caretaker_id"], "shop": "Kroger",
         "bill_date": f"{MONTH}-21", "total_cents": 4562, "tax_cents": 0,
         "items": [{"description": "Chicken Breast 2 lb", "quantity": "2", "total_cents": 1798, "category": "groceries"},
                   {"description": "Ground Coffee", "quantity": "2", "total_cents": 1598, "category": "groceries"},
                   {"description": "Rice 5 lb", "quantity": "2", "total_cents": 1098, "category": "groceries"},
                   {"description": "Bananas 2 lb", "quantity": "1", "total_cents": 68, "category": "groceries"}]},
    ]
    bills += planted_bills
    # The demo bill: a mixed Walmart bill for Agnes Ellis. Its photo is uploaded in the demo, so it is not saved here.
    demo = {"id": "demo", "person_id": "p_a", "caretaker_id": person_a["caretaker_id"], "shop": "Walmart",
            "bill_date": f"{MONTH}-14", "items": [
                {"description": "Whole Milk 1 gal", "quantity": "2", "total_cents": 698, "category": "groceries"},
                {"description": "Wheat Bread", "quantity": "1", "total_cents": 279, "category": "groceries"},
                {"description": "Ibuprofen 200mg 100ct", "quantity": "1", "total_cents": 1147, "category": "pharmacy"},
                {"description": "Vitamin D 1000 IU", "quantity": "1", "total_cents": 999, "category": "pharmacy"},
                {"description": "Paper Towels 6 roll", "quantity": "1", "total_cents": 1297, "category": "household"},
                {"description": "Toothpaste", "quantity": "1", "total_cents": 329, "category": "personal care"},
                {"description": "GV Snack Mix", "quantity": "1", "total_cents": 298, "category": "groceries"}]}
    demo["tax_cents"] = round(sum(i["total_cents"] for i in demo["items"] if i["category"] != "groceries") * TAX_RATE)
    demo["total_cents"] = sum(i["total_cents"] for i in demo["items"]) + demo["tax_cents"]
    write_photo(demo, "demo_walmart_person_a")

    # Card statements: one line per bill, 0 to 2 days after it, plus the planted cases for Agnes Ellis.
    planted = {"person_id": "p_a", "month": MONTH, "cases": []}
    for person in PEOPLE:
        rows = []
        for bill in [b for b in bills if b["person_id"] == person["id"]] + ([demo] if person is person_a else []):
            day = date.fromisoformat(bill["bill_date"]) + timedelta(days=rng.randint(0, 2))
            if bill["id"] in ("b_0901", "b_0902"):  # both card lines after both haircuts: two candidates each
                day = date(2026, 11, 12) if bill["id"] == "b_0901" else date(2026, 11, 13)
            amount = -bill["total_cents"]
            if bill["id"] == "b_0904":
                day, amount = date.fromisoformat(bill["bill_date"]), -(bill["total_cents"] + 200)
            rows.append({"date": min(day, date(2026, 11, 30)).isoformat(), "description": card_name(bill["shop"])
                         if bill["shop"] in SHOPS or bill["shop"] in SERVICES else bill["shop"].upper(),
                         "amount": money(amount)})
        if person is person_a:
            rows.append({"date": f"{MONTH}-20", "description": "CVS/PHARMACY #08812", "amount": "-23.10"})
            planted["cases"] = [
                {"expect": "missing_receipt", "line": {"date": f"{MONTH}-20", "amount": "-23.10"},
                 "why": "A card payment with no bill."},
                {"expect": "amount_mismatch", "bill_id": "b_0904", "why": "Same shop and day, card is $2.00 more."},
                {"expect": "choose_match", "bill_ids": ["b_0901", "b_0902"],
                 "why": "Two $18.00 haircuts two days apart: each card line has two candidates."},
                {"expect": "unusual_amount", "bill_id": "b_0903", "why": "First bill from this shop, $149.99."},
                {"expect": "auto", "bill_id": "demo", "why": "Matches once the demo bill is uploaded and saved."}]
        rows.sort(key=lambda row: (row["date"], row["description"]))
        with open(HERE / "statements" / f"{person['id']}_{MONTH}.csv", "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=["date", "description", "amount"])
            writer.writeheader()
            writer.writerows(rows)
    (HERE / "statements" / "planted.json").write_text(json.dumps(planted, indent=1), encoding="utf-8")

    # 30 labelled bills for the reading evals: photos of saved seed bills, and what a person reads on each.
    labelled = []
    for bill in rng.sample([b for b in bills if not b["id"].startswith("b_09")], k=30):
        key = write_photo(bill, f"labelled_{bill['id']}")
        labelled.append({"photo": f"labelled_{bill['id']}.jpg", "sha256": key, "shop": bill["shop"],
                         "bill_date": bill["bill_date"], "total_cents": bill["total_cents"],
                         "tax_cents": bill["tax_cents"], "items": bill["items"]})
    (HERE / "labelled.json").write_text(json.dumps(labelled, indent=1), encoding="utf-8")
    (HERE / "seed.json").write_text(json.dumps({"caretakers": CARETAKERS, "people": PEOPLE, "bills": bills},
                                               indent=1), encoding="utf-8")
    (HERE / "fund_rules.pdf").write_bytes(pdf(FUND_RULES))
    print(f"{len(PEOPLE)} people, {len(bills)} bills, {len(labelled)} labelled photos, demo total "
          f"{money(demo['total_cents'])}")


if __name__ == "__main__":
    main()
