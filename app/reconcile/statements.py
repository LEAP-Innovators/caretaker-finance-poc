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
AMOUNT = re.compile(r"[+-]?\d{1,9}(?:\.\d{1,2})?")
LONG_DIGITS = re.compile(r"(?<!\d)(?:\d[ -]?){4,}\d(?!\d)")
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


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
    """The description with card and account numbers covered."""
    return LONG_DIGITS.sub(COVER, " ".join(text.split()))[:200]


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
            amount = row["amount"].strip().replace("$", "").replace(",", "")
            insist(AMOUNT.fullmatch(amount) is not None, "invalid_statement_amount")
            cents = int(Decimal(amount) * 100)
            insist(cents != 0, "invalid_statement_amount")
            lines.append({"position": position, "line_date": on.isoformat(), "description": covered(row["description"]),
                          "amount_cents": cents})
    except csv.Error:
        raise Refused("invalid_statement_format") from None
    insist(bool(lines), "statement_empty")
    return lines
