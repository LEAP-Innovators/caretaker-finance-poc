"""Reading a bill photo on this machine, and keeping the photo private.

The photo is read here, on the CPU: PaddleOCR's PP-OCRv6 small models (text finding and text reading), run by
RapidOCR on ONNX Runtime (all Apache-2.0 or MIT; no GPU, nothing sent out, no charge per photo). What it reads, line
by line with each line's place and confidence, is the reader's answer, kept by photo hash (app/receipts/service.py).

The bill's fields are picked from those lines when the draft is made (draft_fields):
    by the model, when one is set (app/llm.py): it names the line each value is on, and a value is kept only when it
        is found, as printed, on the line it names;
    by the words alone, for whatever the model did not give or gave wrong, and for everything when no model is set.
Either way a value is the paper's own: never reworded, never computed. Payment method and card last four are read by
pattern, so they are always shown for a look. Reading never saves a bill: it returns a draft that a person checks, and
app/receipts saves it. A full card number never leaves this module: it is blacked out on the photo, never sent to the
model, and never a field.
"""

from __future__ import annotations

import io
import json
import os
import re
import threading
from datetime import date
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 4_000_000
MAX_PIXELS = 25_000_000

#: The most receipt lines a draft carries.
MAX_ITEMS = 50
#: The most printed lines a reading keeps.
MAX_LINES = 400
# Conservative: even a non-Luhn 13-19 digit sequence must not survive in an image.
PAN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
LAST4 = re.compile(r"(?:ending(?:\s+in)?|last\s*(?:four|4)|[*xX•]{2,})[\s:*-]*(\d{4})(?!\d)", re.I)

#: The name each reading carries, so a cached answer says which reader made it.
READER = "PP-OCRv6 small (RapidOCR, ONNX Runtime)"
#: A value read with less confidence than this is flagged for a person to check.
SURE = 0.85


class ScanFailure(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class Reader(Protocol):
    def analyze(self, image: bytes) -> dict: ...


class Images(Protocol):
    def put(self, key: str, image: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


def normalized_image(data: bytes) -> bytes:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ScanFailure("receipt_too_large")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG"} or getattr(image, "n_frames", 1) != 1:
                raise ScanFailure("receipt_image_only")
            if image.width * image.height > MAX_PIXELS or min(image.size) < 50:
                raise ScanFailure("receipt_dimensions")
            clean = ImageOps.exif_transpose(image).convert("RGB")
            # A fresh encode discards EXIF/GPS and other embedded metadata.
            buffer = io.BytesIO()
            clean.save(buffer, "JPEG", quality=90)
            if buffer.tell() > MAX_IMAGE_BYTES:
                raise ScanFailure("receipt_too_large")
            return buffer.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ScanFailure("receipt_image_only") from error


# ---------------------------------------------------------------------------------------------------- the lines

def rows(boxes: list, texts: list, scores: list) -> list[dict]:
    """The reader's text boxes as printed lines: boxes side by side (a name on the left, its price on the right) are
    one line, left to right, two spaces apart. Each line: its text, its box [left, top, right, bottom] in pixels and
    the lowest confidence of its parts."""
    parts = []
    for box, text, score in zip(boxes, texts, scores):
        text = " ".join(str(text).split())
        try:
            xs, ys = [float(p[0]) for p in box], [float(p[1]) for p in box]
            confidence = float(score)
        except (TypeError, ValueError, IndexError):
            continue
        if text and xs and ys:
            parts.append({"text": text, "box": [min(xs), min(ys), max(xs), max(ys)], "confidence": confidence})
    parts.sort(key=lambda part: (part["box"][1] + part["box"][3]) / 2)
    lines: list[list[dict]] = []
    for part in parts:
        line = _row_of(part, lines[-3:])  # only the last few lines can share a row with a box lower down
        if line is None:
            lines.append([part])
        else:
            line.append(part)
    out = []
    for line in lines[:MAX_LINES]:
        line.sort(key=lambda p: p["box"][0])
        out.append({"text": "  ".join(p["text"] for p in line),
                    "box": [round(min(p["box"][0] for p in line)), round(min(p["box"][1] for p in line)),
                            round(max(p["box"][2] for p in line)), round(max(p["box"][3] for p in line))],
                    "confidence": round(min(p["confidence"] for p in line), 3)})
    return out


def _row_of(part: dict, lines: list[list[dict]]) -> list[dict] | None:
    """The line [part] is printed on, or None. Two boxes of one printed row never overlap sideways, and a box sits at
    the height of its nearest neighbour in the row: on a tilted photo the row slopes, so the whole line's height is no
    guide (it grows with each box, and the line would swallow the rows below it)."""
    left, top, right, bottom = part["box"]
    middle, best = (top + bottom) / 2, None
    for line in lines:
        if any(min(right, p["box"][2]) - max(left, p["box"][0]) > 0.2 * min(right - left, p["box"][2] - p["box"][0])
               for p in line):
            continue
        near = min(line, key=lambda p: max(p["box"][0] - right, left - p["box"][2], 0))
        near_top, near_bottom = near["box"][1], near["box"][3]
        overlap = min(bottom, near_bottom) - max(top, near_top)
        if near_top <= middle <= near_bottom and overlap >= 0.5 * min(bottom - top, near_bottom - near_top):
            off = abs(middle - (near_top + near_bottom) / 2)
            if best is None or off < best[0]:
                best = (off, line)
    return best[1] if best else None


def content(result: dict) -> str:
    return "\n".join(str(line.get("text", "")) for line in result.get("lines") or [])


# ---------------------------------------------------------------------------------------------------- amounts, dates

# A US amount as printed: 52.73, $1,250.50, -1.00, or whole dollars with the dollar sign ($25: without the sign a whole
# number is a count, a lane or a code). Three decimals or a digit after the cents is not an amount. A letter right
# before it is allowed: the reader sometimes drops the space ("TAX2.26").
MONEY = re.compile(r"(?<![\d.,])(-?)(?:\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?![\d,]|\.\d)"
                   r"|\$?\s?(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?![\d])(?!,\d))")
MONTHS = {name: number for number, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")), 1) for name in names}
NUMERIC_DATE = re.compile(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2}(?!\d))")  # US order: month first
# A date may run into the time after it ("Nov 02, 202611:20"): the reader sometimes drops that space.
TIME_NEXT = r"(?!\d)|(?=\d{1,2}:\d{2})"
ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?:" + TIME_NEXT + ")")
NAMED_DATE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})(?:" + TIME_NEXT + ")")
CURRENCY = re.compile(r"(?<![A-Za-z])(USD|CAD|EUR|GBP|MXN|AUD|INR|JPY|CNY)(?![A-Za-z])")


GLUED = re.compile(r"(\.\d{2})(?=\$?\d{1,3}(?:,\d{3})*\.\d{2}(?!\d))")


def spaced(text: str) -> str:
    """Two amounts the reader ran together ("13.4926.98") set apart again: an amount's two cents digits followed at
    once by another whole amount can only be two amounts."""
    return GLUED.sub(r"\1 ", text)


def amounts(text: str) -> list[tuple[str, int | None]]:
    """Every amount on a line, as printed, with its cents (None for a negative one: never a bill amount)."""
    found = []
    for match in MONEY.finditer(spaced(text)):
        sign, dollars, whole, part = match.groups()
        value = int((dollars or whole).replace(",", "")) * 100 + int(part or 0)
        found.append((match.group().strip(), None if sign or value > 10**11 else value))
    return found


def cents_of(printed: str) -> int | None:
    """The cents of one amount as printed ("$1,250.50" -> 125050); None for anything else."""
    found = amounts(str(printed or ""))
    return found[0][1] if len(found) == 1 and found[0][0].replace(" ", "") == str(printed).strip().replace(" ", "") else None


def day_of(text: str) -> str | None:
    """The first real date in the text, as YYYY-MM-DD; a date that does not exist (02/30) is no date."""
    candidates = []
    for match in ISO_DATE.finditer(text):
        candidates.append((match.start(), int(match[1]), int(match[2]), int(match[3])))
    for match in NUMERIC_DATE.finditer(text):
        year = int(match[3]) + (2000 if len(match[3]) == 2 else 0)
        candidates.append((match.start(), year, int(match[1]), int(match[2])))
    for match in NAMED_DATE.finditer(text):
        month = MONTHS.get(match[1].casefold())
        if month:
            candidates.append((match.start(), int(match[3]), month, int(match[2])))
    for _, year, month, day in sorted(candidates):
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None  # the paper's date does not exist: never guess another
    return None


#: A count at the end of an item's name, as the reader sometimes runs it in: "Cough drops2x", "Oats 2.5 lb @".
TRAILING_COUNT = re.compile(r"\s*(?<![\d.])\d+(?:\.\d+)?\s*(?:lbs?|kg|oz|g)?\s*[x×@]\s*$", re.I)


def quantity_of(text: str) -> tuple[str | None, int | None]:
    """"2 x 19.00" or "2.5 lb @ 3.50" on an item line: the quantity as printed and where it starts. A zero is none."""
    match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:lbs?|kg|oz|g)?\s*[x×@]\s*(?:\$?\d+\.\d{2}|\$\d+)(?!\d)", text,
                      re.I)
    if not match:
        return None, None
    number = match[1].rstrip("0").rstrip(".") if "." in match[1] else match[1].lstrip("0") or "0"
    return (None if float(number) == 0 else number), match.start()


# ---------------------------------------------------------------------------------------------------- by the words

def _words(*words: str) -> re.Pattern:
    """Any of [words], not inside a longer word: letters may not touch it, a number may ("TAX2.26": the reader
    sometimes drops the space)."""
    return re.compile(r"(?<![A-Za-z])(?:" + "|".join(words) + r")(?![A-Za-z])", re.I)


# Where the items end: the first subtotal, tax or total line. Payment lines come after it.
SUMMARY = _words(r"sub\s*-?\s*total", "total", "tax", "gst", "hst", "pst", "vat", r"amount\s+due", r"balance\s+due")
TOTAL = _words(r"grand\s+total", "total", r"amount\s+due", r"balance\s+due")
NOT_TOTAL = _words(r"sub\s*-?\s*total", r"total\s+(?:savings?|saved|discounts?|items?|qty|quantity|tax)",
                   r"items?\s+total")
SUBTOTAL = _words(r"sub\s*-?\s*total")
#: Money taken off, never an item, on a line between two subtotals.
TAKEN_OFF = _words("coupons?", "savings?", "saved", "discounts?", "promo", "promotion", "rebate")
TAX = _words("tax", "gst", "hst", "pst", "vat")
TOTAL_TAX = _words(r"total\s+tax", r"tax\s+total")
NOT_SHOP = _words("receipt", "welcome", "thank", r"store\s*#", "tel", "phone", r"www\.", r"\.com")
CARD = _words("card", "visa", r"master\s*card", "mcard", "amex", r"american\s+express", "discover", "debit", "credit")
CASH = _words("cash")


def _line(lines: list[dict], index: int, value) -> dict:
    return {"value": value, "line": index, "confidence": float(lines[index].get("confidence") or 0)}


def _letters(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text))


#: A product code printed before or after an item's name ("SW FIGURES 065356920144", "212-04-0123 TIDE"): seven or
#: more digits, dashes allowed. Shorter numbers are part of the name ("Vitamin D 1000").
PRODUCT_CODE = re.compile(r"^\d[\d-]{5,}\d(?=\s)|(?<=\s)\d[\d-]{5,}\d$")


def item_name(text: str) -> str:
    """An item's name as printed, without its product code and loose punctuation at the ends."""
    name = text.strip(" -:$")
    return PRODUCT_CODE.sub("", name).strip(" -:$") or name


def _name_before_amounts(text: str) -> str | None:
    """An item line's name: the words before its count or its first amount; None when there are no words there (an
    amounts-only line, "2.04 lb @ 0.59  1.20" or "x 3.00  3.00")."""
    at = quantity_of(text)[1]
    match = MONEY.search(text)
    cut = at if at is not None else match.start() if match else len(text)
    name = item_name(text[:cut])
    return name if _letters(name) >= 2 else None


def _name_only(text: str) -> bool:
    """A line that is a name alone: words, and no amount or date (the first line of an item over two lines)."""
    return _letters(text) >= 2 and not amounts(text) and not day_of(text) and not SUMMARY.search(text)


def _amount_below(texts: list[str], label: int) -> bool:
    """Line [label] has words and no amount, and the next line has amounts and no words: the label's amount."""
    return (label + 1 < len(texts) and _letters(texts[label]) >= 2 and not amounts(texts[label])
            and bool(amounts(texts[label + 1])) and _letters(texts[label + 1]) == 0)


def _whole_tax(texts: list[str], index: int) -> bool:
    """Line [index] is the receipt's whole tax: its total tax line, or its only tax line. One of several tax lines
    (state and city, "TAX 1" and "TAX 3") is never the bill's tax."""
    taxes, whole = [], []
    for i, text in enumerate(texts):
        if not TAX.search(text) or (TOTAL.search(text) and not TOTAL_TAX.search(text)):
            continue
        # A tax line's amount is on it, or alone on the next line ("TAX" / "0.54").
        at = i if amounts(text) else i + 1 if _amount_below(texts, i) else None
        if at is not None:
            taxes.append(at)
            if TOTAL_TAX.search(text):
                whole.append(at)
    return index in whole if whole else taxes == [index]


def _two_lines(texts: list[str], name: int, priced: int) -> bool:
    """[name] and [priced] are one item over two lines: the name alone, then its amounts alone on the next line."""
    return (priced == name + 1 and _name_only(texts[name]) and bool(amounts(texts[priced]))
            and _name_before_amounts(texts[priced]) is None)


def by_words(lines: list[dict]) -> dict:
    """The fields the words alone find: {key: {"value", "line", "confidence"} | None, "items": [...]}"""
    texts = [spaced(str(line.get("text", ""))) for line in lines]
    found: dict = {}

    totals = [(i, cents) for i, text in enumerate(texts) if TOTAL.search(text) and not NOT_TOTAL.search(text)
              for _, cents in amounts(text)[-1:] if cents is not None]
    # "TOTAL" alone, its amount alone on the next line.
    totals += [(i + 1, cents) for i, text in enumerate(texts) if TOTAL.search(text) and not NOT_TOTAL.search(text)
               and _amount_below(texts, i) for _, cents in amounts(texts[i + 1])[-1:] if cents is not None]
    found["total_cents"] = _line(lines, *max(totals, key=lambda t: t[1])) if totals else None

    taxes = [(i, cents) for i, text in enumerate(texts) if TAX.search(text) and (TOTAL_TAX.search(text) or
             not TOTAL.search(text)) for _, cents in amounts(text)[-1:]]
    whole = [t for t in taxes if TOTAL_TAX.search(texts[t[0]])]
    taxes = whole or taxes
    found["tax_cents"] = (_line(lines, *taxes[0]) if len(taxes) == 1 and taxes[0][1] is not None else None)

    dates = [(i, day) for i, text in enumerate(texts) if (day := day_of(text))]
    found["date"] = _line(lines, *dates[0]) if dates else None

    shop = next((i for i, text in enumerate(texts[:4]) if len(re.findall(r"[A-Za-z]", text)) >= 3
                 and not amounts(text) and not day_of(text) and not NOT_SHOP.search(text)
                 and not re.match(r"\s*\d", text)), None)
    found["merchant"] = _line(lines, shop, texts[shop].strip()) if shop is not None else None

    summary = next((i for i, text in enumerate(texts) if SUMMARY.search(text)), len(texts))
    # Some shops print a subtotal part-way through the items (Walmart: two items, SUBTOTAL, one more, SUBTOTAL, TAX):
    # the items then go on to the last subtotal before the tax or total.
    closing = next((i for i, text in enumerate(texts) if SUMMARY.search(text) and not SUBTOTAL.search(text)),
                   len(texts))
    subtotals = [i for i in range(summary, closing) if SUBTOTAL.search(texts[i])]
    end = subtotals[-1] if len(subtotals) > 1 else summary
    start = max([shop if shop is not None else -1] + [i for i, _ in dates if i < summary]) + 1
    items = []
    for i in range(start, end):
        text = texts[i]
        priced = amounts(text)
        if not priced or (i >= summary and (SUMMARY.search(text) or TAKEN_OFF.search(text))):
            continue
        quantity, _ = quantity_of(text)
        description, line = _name_before_amounts(text), i
        if description is None:
            # An item over two lines: its name alone on the line above, its amounts alone on this one.
            if i - 1 < start or not _name_only(texts[i - 1]):
                continue
            description, line = item_name(texts[i - 1]), i - 1
        items.append({"description": description, "total_cents": priced[-1][1], "quantity": quantity, "line": line})
    found["items"] = items[:MAX_ITEMS]
    found["summary"] = end  # payment words count only from here on: "Greeting card" is an item, not a payment

    # Two receipts in one photo: two different totals and two different days.
    found["receipts"] = 2 if len({c for _, c in totals}) > 1 and len({d for _, d in dates}) > 1 else 1
    return found


# ---------------------------------------------------------------------------------------------------- by the model

PICK = """You read the printed lines of a purchase receipt; each line starts with its number.
Reply with one JSON object only, no other text:
{"receipts": how many separate receipts these lines are,
 "merchant": {"line": n, "text": "the merchant's name, exactly as printed"},
 "date": {"line": n, "text": "the purchase date, exactly as printed"},
 "total": {"line": n, "amount": "the amount paid in total, exactly as printed"},
 "tax": {"line": n, "amount": "the tax amount, exactly as printed"},
 "items": [{"line": n, "description": "the item, exactly as printed", "quantity": "the count bought, a number only (2 for '2 x 3.49'), or null",
            "amount": "the line's own amount (its last one, not a unit price), exactly as printed"}]}
Use null for anything the receipt does not print. Give text and amounts exactly as printed: never compute, round,
convert or reword them. Subtotal, tax, total, tender (cash or card) and change lines are not items, but items may go
on after a subtotal line: list every item. When several tax lines print and none is their total, tax is null."""


def picked_by_model(lines: list[dict]) -> dict | None:
    """The model's picks for these lines, as it gave them (checked later, in draft_fields), or None without a model.
    Full card numbers are blacked out before the lines are sent."""
    from .. import llm

    if not llm.on() or not lines:
        return None
    listed = "\n".join(f"{n}: {PAN.sub('[redacted]', str(line.get('text', '')))}" for n, line in enumerate(lines))
    try:
        reply = llm.chat([{"role": "system", "content": PICK}, {"role": "user", "content": listed}],
                         purpose="receipts.read", max_tokens=1200, timeout=30)
    except llm.ModelOff:
        return None
    text = reply.get("content") or ""
    start, end = text.find("{"), text.rfind("}")
    try:
        picked = json.loads(text[start:end + 1]) if start >= 0 < end else None
    except ValueError:
        return None
    return picked if isinstance(picked, dict) else None


def _printed_on(lines: list[dict], pick, key: str) -> tuple[int, str] | None:
    """(line, the printed text) when the pick names a real line and its text is on that line, as printed."""
    if not isinstance(pick, dict) or not isinstance(pick.get("line"), int) or isinstance(pick.get("line"), bool):
        return None
    index, said = pick["line"], pick.get(key)
    if not 0 <= index < len(lines) or not isinstance(said, str) or not said.strip():
        return None
    # The printed form, not the model's: the same characters cut from the line (spaces made single).
    printed = " ".join(str(lines[index].get("text", "")).split())
    wanted = " ".join(said.split())
    at = printed.lower().find(wanted.lower()) if len(printed.lower()) == len(printed) else printed.find(wanted)
    if at < 0:
        return None
    hit = printed[at:at + len(wanted)]
    if key == "amount":
        if at > 0 and printed[at - 1] == "$" and not hit.startswith("$"):
            hit = "$" + hit  # "$25" printed, "25" said: the sign is part of the amount
        # A whole amount as printed, never a piece of one ("2.50" out of "12.50", "$1" out of "$10").
        if re.sub(r"[\s$]", "", hit) not in {re.sub(r"[\s$]", "", shown) for shown, _ in amounts(printed)}:
            return None
    return index, hit


def checked(lines: list[dict], picked: dict | None) -> dict:
    """The model's picks that hold up against the lines, in by_words' shape; anything else is left out."""
    if not isinstance(picked, dict):
        return {}
    found: dict = {}
    if (hit := _printed_on(lines, picked.get("merchant"), "text")) and len(re.findall(r"[A-Za-z]", hit[1])) >= 2:
        found["merchant"] = _line(lines, hit[0], hit[1])
    if (hit := _printed_on(lines, picked.get("date"), "text")) and (day := day_of(hit[1])):
        found["date"] = _line(lines, hit[0], day)
    texts = [spaced(str(line.get("text", ""))) for line in lines]
    for key, name in (("total_cents", "total"), ("tax_cents", "tax")):
        pick = picked.get(name)
        hit = _printed_on(lines, pick, "amount")
        if not hit and isinstance(pick, dict) and isinstance(pick.get("line"), int) and not isinstance(
                pick.get("line"), bool) and 0 <= pick["line"] < len(lines) and _amount_below(texts, pick["line"]):
            hit = _printed_on(lines, {**pick, "line": pick["line"] + 1}, "amount")  # named the label's line
        if hit and key == "tax_cents" and not _whole_tax(texts, hit[0]):
            continue
        if hit and (value := cents_of(hit[1])) is not None:
            found[key] = _line(lines, hit[0], value)
    items = []
    picks = picked.get("items") if isinstance(picked.get("items"), list) else []
    held = 0  # picks that hold up: kept, or the same printed item named again
    for pick in picks:
        described = _printed_on(lines, pick, "description")
        priced = _printed_on(lines, pick, "amount")
        if described and not priced and isinstance(pick, dict):
            # An item over two lines: the model names the name's line; its amount is on the next one.
            priced = _printed_on(lines, {**pick, "line": described[0] + 1}, "amount")
        elif priced and not described and isinstance(pick, dict) and priced[0] > 0:
            # ... or names the amount's line; the name is then on the line before.
            described = _printed_on(lines, {**pick, "line": priced[0] - 1}, "description")
        if not described or not priced or _letters(described[1]) < 2:  # "x" is not an item's name
            continue
        if described[0] != priced[0] and not _two_lines(texts, described[0], priced[0]):
            continue
        # The line's own amount is its last one: "2 @ 8.99  17.98" costs 17.98, never the unit price.
        last = amounts(texts[priced[0]])[-1:]
        # A unit price given for it means the model misread the line: its pick is dropped, never mended (E4), so a
        # reply that does not hold up leaves the draft to the words.
        if not last or re.sub(r"[\s$]", "", last[0][0]) != re.sub(r"[\s$]", "", priced[1]):
            continue
        text = " ".join(str(lines[n].get("text", "")) for n in sorted({described[0], priced[0]}))
        quantity = pick.get("quantity")
        quantity = str(quantity).strip() if isinstance(quantity, (str, int, float)) and not isinstance(quantity, bool) else None
        if quantity is not None:
            quantity = re.sub(r"\s*[x×@]$", "", quantity, flags=re.I)  # "2x": the count is 2
            try:
                quantity = quantity if 0 < float(quantity) < 10**9 and quantity in text else None
            except ValueError:
                quantity = None
        # The count as the words read it on this line, when the model gave none it could stand by.
        quantity = quantity or quantity_of(spaced(text))[0]
        # A count run into the name ("Cough drops2x") is the count, not part of the name.
        # The count and unit price given with the name ("T-Shirt 2x 7.99") are not part of the name either.
        description = _name_before_amounts(described[1]) or item_name(described[1])
        description = TRAILING_COUNT.sub("", description) or description
        held += 1
        if any(item["line"] == described[0] for item in items):
            continue  # one printed item is one item, however often the model names it
        items.append({"description": description, "total_cents": cents_of(priced[1]), "quantity": quantity,
                      "line": described[0]})
    # One pick that does not hold up and the model's list is not used: kept, it would leave that item out of the
    # draft without a word. The words' items stand instead.
    if items and held == len(picks):
        found["items"] = items[:MAX_ITEMS]
    if isinstance(picked.get("receipts"), int) and not isinstance(picked.get("receipts"), bool):
        found["receipts"] = picked["receipts"]
    return found


# ---------------------------------------------------------------------------------------------------- the draft

#: The values a person may want to find on the photo. Card details are left out: their line may be blacked out, and a
#: box would only point at it.
PLACED = ("merchant", "date", "total_cents", "tax_cents")


def place(result: dict, index: int | None) -> list[float] | None:
    """Where line [index] sits on the photo: [left, top, width, height] as parts of the photo (0 to 1). None when
    there is no usable box, so the screen shows none rather than a wrong one."""
    lines = result.get("lines") or []
    try:
        width, height = float(result.get("width", 0)), float(result.get("height", 0))
        left, top, right, bottom = (float(n) for n in lines[index]["box"])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if width <= 0 or height <= 0:
        return None
    left, top, right, bottom = left / width, top / height, right / width, bottom / height
    # A box may stray a hair past the edge; further than that it is not this photo.
    if min(left, top) < -0.01 or max(right, bottom) > 1.01 or right <= left or bottom <= top:
        return None
    left, top, right, bottom = max(left, 0.0), max(top, 0.0), min(right, 1.0), min(bottom, 1.0)
    return [round(left, 4), round(top, 4), round(right - left, 4), round(bottom - top, 4)]


def draft_fields(result: dict, vendors: list[dict] | None = None) -> dict:
    """The draft a person checks. With [vendors] (a list of known shops), a merchant that matches exactly one of them
    is suggested as vendor_id; without, the draft carries no vendor_id and does not flag it."""
    lines = result.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ScanFailure("receipt_unreadable")
    words, model = by_words(lines), checked(lines, result.get("picked"))
    receipts = model["receipts"] if model.get("receipts", 0) > 0 else words["receipts"]
    if receipts > 1:
        raise ScanFailure("receipt_one_at_a_time")
    picks = {key: model.get(key) or words.get(key) for key in PLACED}
    items = model.get("items") or words["items"]
    if model.get("items"):
        # An item the model left out is still on the paper: the words' item on a line no model item names goes in, in
        # its place (seen on live: a Walmart item printed after a subtotal).
        taken = {item["line"] for item in items}
        items = sorted(items + [item for item in words["items"] if item["line"] not in taken],
                       key=lambda item: item["line"])[:MAX_ITEMS]
    values: dict = {key: (pick["value"] if pick else None) for key, pick in picks.items()}
    confidence = {key: (round(pick["confidence"], 3) if pick else 0) for key, pick in picks.items()}
    if isinstance(values["merchant"], str):
        # A logo's star between letters is no part of the name: "WAL*MART" is Walmart, not "Wal Mart".
        values["merchant"] = re.sub(r"(?<=[A-Za-z])[*★☆](?=[A-Za-z])", "", values["merchant"])
        values["merchant"] = PAN.sub("[redacted]", values["merchant"])[:200]
    text = PAN.sub("[redacted]", content(result))
    codes = set(CURRENCY.findall(text))
    # The app records USD only. A symbol alone is not enough to infer USD; no code is not invented.
    currency = next(iter(codes)) if len(codes) == 1 else None
    values["currency"] = currency
    plain = PAN.sub("[redacted]", "\n".join(str(line.get("text", "")) for line in lines[words["summary"]:])).casefold()
    card, cash = CARD.search(plain) is not None, CASH.search(plain) is not None
    method = "card" if card and not cash else "cash" if cash and not card else None
    values["payment_method"] = method
    values["items"] = [{"description": PAN.sub("[redacted]", item["description"])[:120] if item["description"] else None,
                        "total_cents": item["total_cents"], "quantity": item["quantity"]} for item in items]
    # Last four is a pattern-derived suggestion, never the reader's confidence.
    matches = set(LAST4.findall(plain))
    values["card_last_four"] = next(iter(matches)) if method == "card" and len(matches) == 1 else None

    def normalize(name):
        return re.sub(r"[^\w]", "", (name or "").casefold())

    if vendors is not None:
        matched = [vendor for vendor in vendors
                   if values["merchant"] and normalize(vendor["name"]) == normalize(values["merchant"])]
        values["vendor_id"] = str(matched[0]["id"]) if len(matched) == 1 else None
    # Only what was read with doubt is flagged, so a flag still means something: a field left empty is plain to see,
    # not uncertain.
    uncertain = [key for key in PLACED if values[key] is not None and confidence[key] < SURE]
    # Read by pattern: worth a look when suggested.
    uncertain.extend(key for key in ("payment_method", "card_last_four") if values[key])
    if vendors is not None and values["merchant"] and values["vendor_id"] is None:
        uncertain.append("vendor_id")
    # US only: no currency code reads as dollars; a foreign one needs a person's check.
    if currency not in (None, "USD"):
        uncertain.append("currency")
    places = {key: box for key in PLACED if values[key] is not None and (box := place(result, picks[key]["line"]))}
    lines_placed = [place(result, item.get("line")) for item in items]
    if any(lines_placed):
        places["items"] = lines_placed
    return {"fields": values, "confidence": confidence, "needs_review": uncertain, "places": places,
            "by": "model" if any(model.get(key) for key in (*PLACED, "items")) else "words"}


def without_card_numbers(result: dict) -> dict:
    """The reader's answer as it may be kept on disk: a line with a possible full card number keeps its place but not
    the number ("[redacted]"), and is marked card_number, so private_image still blacks it out on the photo."""
    lines = []
    for line in result.get("lines") or []:
        text = str(line.get("text", ""))
        if isinstance(line, dict) and (line.get("card_number") or PAN.search(text)):
            line = {**line, "text": PAN.sub("[redacted]", text), "card_number": True}
        lines.append(line)
    return {**result, "lines": lines}


def private_image(image: bytes, result: dict) -> bytes:
    """Black out lines with possible full card numbers, before the photo is stored.

    Fails closed if a line with sensitive text has no usable box. Detection depends on what was read: this does not
    prove every card number was found."""
    with Image.open(io.BytesIO(image)) as picture:
        draw = ImageDraw.Draw(picture)
        width, height = float(result.get("width") or 0), float(result.get("height") or 0)
        for line in result.get("lines") or []:
            if not (line.get("card_number") or PAN.search(str(line.get("text", "")))):
                continue
            try:
                left, top, right, bottom = (float(n) for n in line["box"])
            except (TypeError, ValueError, KeyError):
                raise ScanFailure("receipt_redaction_needed") from None
            if width <= 0 or height <= 0 or right <= left or bottom <= top:
                raise ScanFailure("receipt_redaction_needed")
            xs = [left / width * picture.width, right / width * picture.width]
            ys = [top / height * picture.height, bottom / height * picture.height]
            if min(xs) < -3 or max(xs) > picture.width + 3 or min(ys) < -3 or max(ys) > picture.height + 3:
                raise ScanFailure("receipt_redaction_needed")
            draw.rectangle((xs[0] - 3, ys[0] - 3, xs[1] + 3, ys[1] + 3), fill="black")
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=90)
        return buffer.getvalue()


# ---------------------------------------------------------------------------------------------------- the reader

class LocalReader:
    """Reads a photo on this machine (PP-OCRv6 small through RapidOCR). The models ship inside the rapidocr package:
    nothing is downloaded when reading. One engine per process, made the first time it is needed."""

    _engine = None
    _making = threading.Lock()
    _reading = threading.Lock()

    @classmethod
    def engine(cls):
        with cls._making:
            if cls._engine is None:
                import logging

                from rapidocr import RapidOCR

                cls._engine = RapidOCR()
                logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            return cls._engine

    def lines(self, image: bytes) -> tuple[int, int, list[dict]]:
        with Image.open(io.BytesIO(image)) as picture:
            width, height = picture.size
        try:
            engine = self.engine()
            with self._reading:
                found = engine(image)
        except ScanFailure:
            raise
        except Exception:  # the reader's own errors may hold text from the photo: never pass them on
            raise ScanFailure("receipt_reader_unavailable") from None
        return width, height, rows(found.boxes if found.boxes is not None else [], found.txts or [], found.scores or [])

    def analyze(self, image: bytes, pick: bool = True) -> dict:
        """The reader's answer: the printed lines, and the model's picks of the fields (None without a model, or
        with pick=False)."""
        width, height, lines = self.lines(image)
        if not lines:
            raise ScanFailure("receipt_unreadable")
        return {"reader": READER, "width": width, "height": height, "lines": lines,
                "picked": picked_by_model(lines) if pick else None}


def reader_from_env() -> LocalReader | None:
    """The reader on this machine, or None when the reading package is not installed (then only photos read before,
    such as the seed's in seed/drafts, can be read)."""
    try:
        import rapidocr  # noqa: F401
    except ImportError:
        return None
    return LocalReader()


class LocalImages:
    """Private photo storage on this machine, under data/photos (git-ignored). Keys are file names the app makes."""

    def __init__(self, folder: str | os.PathLike = "data/photos"):
        self.folder = Path(folder)

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
            raise ValueError("Not a photo key")
        return self.folder / f"{key}.jpg"

    def put(self, key: str, image: bytes) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        part = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
        part.write_bytes(image)  # written in full first, so a stopped write never leaves half a photo under the key
        try:
            os.link(part, path)  # never overwrite a kept photo
        except FileExistsError:
            if path.read_bytes() != image:  # the same step tried again writes the same photo: fine
                raise
        finally:
            part.unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
