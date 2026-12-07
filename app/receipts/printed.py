"""The demo receipts as they were printed: the lines on the paper and the photo of it (black text on white).

The seed (seed/make_seed.py) draws its photos with these, and a demo receipt saved without a photo gets the same
picture of its own printed lines the first time someone opens it (seed_loader.demo_photo). Real receipts keep the
photo that was scanned; nothing here is used for them.
"""
from __future__ import annotations

import io
from datetime import date


def _money(cents: int) -> str:
    return f"{cents / 100:.2f}"


def lines(bill: dict, card_last_four: str = "4417") -> list[str]:
    """What the paper says: shop, town, day and time, each item, subtotal, tax, total and the card."""
    day = date.fromisoformat(bill["bill_date"])
    out = [bill["shop"].upper(), "Millbrook", f"{day:%m/%d/%Y}  10:42", ""]
    for item in bill["items"]:
        quantity = int(item["quantity"])
        unit = item["total_cents"] // quantity
        middle = f"  {quantity} x {_money(unit)}" if quantity > 1 else ""
        out.append(f"{item['description']}{middle}   {_money(item['total_cents'])}")
    subtotal = bill["total_cents"] - bill["tax_cents"]
    out += ["", f"SUBTOTAL   {_money(subtotal)}", f"TAX   {_money(bill['tax_cents'])}",
            f"TOTAL   {_money(bill['total_cents'])}", f"VISA ending in {card_last_four}"]
    return out


def photo(printed_lines: list[str]) -> bytes:
    """A plain receipt photo: black text on white, one printed line per row (JPEG)."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=30)
    image = Image.new("RGB", (900, 80 + 44 * len(printed_lines)), "white")
    draw = ImageDraw.Draw(image)
    for row, text in enumerate(printed_lines):
        draw.text((60, 40 + 44 * row), text, fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=92)
    return buffer.getvalue()
