"""Reading a card statement: a CSV with exactly the columns date, description, amount, for one month.

Everything is checked before a line is kept: the size, the columns, every date inside the month, every amount a plain
dollar figure. Runs of 5 or more digits in a description (card and account numbers) are covered before anything is
stored or shown.
"""
from __future__ import annotations

import calendar
import csv
import io
import re
from datetime import date
from decimal import Decimal

MAX_BYTES = 1_000_000
MAX_ROWS = 5000
COLUMNS = ["date", "description", "amount"]
# An amount as printed: a sign before or after an optional dollar sign, thousands grouped by commas in threes (or none),
# up to two decimals. "12,34" (a decimal comma) or "1,2,3" is refused, never read as 1234 or 123.
AMOUNT = re.compile(r"(?:[+-]\$?|\$[+-]?)?(?:\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.\d{1,2})?")
# A card number (12 or more digits, spaced or not) is always covered. A shorter run is covered only after a word that
# says it is an account, card or reference number ("ACCT 12345", "REF 98-76-54-32"): a store number stays, as the bank
# prints it ("TARGET 00021847", "CVS/PHARMACY #08812"), so a person can tell which shop it was.
CARD_DIGITS = re.compile(r"(?<!\d)(?:\d[ -]?){11,}\d(?!\d)")
NAMED_DIGITS = re.compile(r"(?i)\b(acct|account|a/c|card|ref|reference|member|mbr|id|routing|iban|ending|no|nbr|number)"
                          r"(\.?\s*[#:]?\s*(?:x+|\*+)?)(?:\d[ -]?){4,}\d(?!\d)")
MONTH = re.compile(r"20\d{2}-(0[1-9]|1[0-2])")


class Refused(Exception):
    """A statement that cannot be read. `reason` is the API's detail code."""

    def __init__(self, reason: str, status: int = 422):
        self.reason, self.status = reason, status
        super().__init__(reason)


def insist(condition: bool, reason: str) -> None:
    if not condition:
        raise Refused(reason)


COVER = "••••"  # every digit hidden, the last four too, as banks show a covered number


def covered(text: str) -> str:
    """The description with card and account numbers covered; store numbers stay."""
    text = CARD_DIGITS.sub(COVER, " ".join(text.split()))
    return NAMED_DIGITS.sub(lambda m: m.group(1) + m.group(2) + COVER, text)[:200]


# Until 8 Dec 2026 every run of five or more digits was covered, a store number too. Lines kept then (and in backups
# from then) read "CVS/PHARMACY #••••", and the digits are gone for good.
EVERY_LONG_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){4,}\d(?!\d)")


def compared(description: str) -> str:
    """A kept description as two uploads of one transaction are compared: with every long number covered, so a line
    kept under the earlier rule and the same line uploaded now are one transaction, not two."""
    return EVERY_LONG_NUMBER.sub(COVER, description)


def read(csv_text: str, month: str) -> list[dict]:
    """The statement's lines, in file order: {"position", "line_date", "description", "amount_cents"}.
    Money out is negative, as in the file."""
    insist(isinstance(month, str) and MONTH.fullmatch(month) is not None, "invalid_month")
    year, number = int(month[:4]), int(month[5:])
    insist(year >= 1, "invalid_month")
    first, last = date(year, number, 1), date(year, number, calendar.monthrange(year, number)[1])
    insist(isinstance(csv_text, str) and "\0" not in csv_text, "invalid_statement_format")
    try:
        size = len(csv_text.encode("utf-8"))
    except UnicodeError:
        raise Refused("invalid_statement_format") from None
    insist(size <= MAX_BYTES, "statement_too_large")
    lines = []
    try:
        reader = csv.DictReader(io.StringIO(csv_text.lstrip("﻿")), strict=True)
        insist([name.strip().lower() for name in reader.fieldnames or []] == COLUMNS, "invalid_statement_columns")
        reader.fieldnames = COLUMNS
        for position, row in enumerate(reader, 1):
            insist(position <= MAX_ROWS, "statement_too_many_rows")
            insist(None not in row and all(row[name] is not None for name in COLUMNS), "invalid_statement_format")
            try:
                on = date.fromisoformat(row["date"].strip())
            except ValueError:
                raise Refused("invalid_statement_date") from None
            insist(first <= on <= last, "statement_row_outside_month")
            amount = row["amount"].strip()
            insist(AMOUNT.fullmatch(amount) is not None, "invalid_statement_amount")
            amount = amount.replace("$", "").replace(",", "")
            cents = int(Decimal(amount) * 100)
            insist(cents != 0, "invalid_statement_amount")
            lines.append({"position": position, "line_date": on.isoformat(), "description": covered(row["description"]),
                          "amount_cents": cents})
    except csv.Error:
        raise Refused("invalid_statement_format") from None
    insist(bool(lines), "statement_empty")
    return lines
