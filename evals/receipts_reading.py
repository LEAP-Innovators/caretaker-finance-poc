"""Receipt reading evals (E1): fictional receipts and the draft a person should see for each.

    python -m evals.receipts_reading           the reader's answer stored in each case -> draft (no network; runs in the tests)
    python -m evals.receipts_reading --live    each case's printed lines drawn as a photo and read by Azure Document Intelligence,
                                  with AZURE_DI_ENDPOINT and AZURE_DI_KEY from the environment

Offline, every field of every draft must match: it checks how a reading becomes a draft (cents, flags, redaction,
refusals). Live checks the reader itself, field by field, and fails under --min. The receipts are fictional and
the output names fields, never their values.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

from app.receipts import reading

CASES = json.loads((Path(__file__).parent / "receipts_cases.json").read_text(encoding="utf-8"))
#: What a photo read live is compared on. Confidence flags depend on the reader, so they are left to the offline set.
LIVE = ("merchant", "date", "total_cents", "tax_cents", "payment_method", "card_last_four", "items")


def offline(case: dict) -> list[tuple[str, bool]]:
    """(field, right) for one case's stored reader answer."""
    want = case["expect"]
    try:
        draft = reading.draft_fields(case["provider"], case.get("vendors"))
    except reading.ScanFailure as failure:
        return [("refused", failure.reason == want.get("refused"))]
    if "refused" in want:
        return [("refused", False)]
    got = dict(draft["fields"], needs_review=sorted(draft["needs_review"]))
    if "places" in want:  # where each value sits on the photo, for the cases that give the reader's boxes
        got["places"] = draft["places"]
    return [(key, key in want and key in got and got[key] == want[key]) for key in sorted(set(got) | set(want))]


def photo(lines: list[str]) -> bytes:
    """A plain receipt photo: black text on white, one printed line per row."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=30)
    image = Image.new("RGB", (900, 80 + 44 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    for row, text in enumerate(lines):
        draw.text((60, 40 + 44 * row), text, fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


def same(key: str, got, want) -> bool:
    if key == "merchant":
        plain = lambda text: re.sub(r"[^\w]", "", (text or "").casefold())  # noqa: E731
        return bool(got) and plain(got) == plain(want)
    if key == "items":
        return len(got or []) == len(want)
    return got == want


def live(case: dict, reader) -> list[tuple[str, bool]]:
    answer = reader.analyze(reading.normalized_image(photo(case["printed"])))
    draft = reading.draft_fields(answer)
    fields, places = draft["fields"], draft["places"]
    marks = [(key, same(key, fields.get(key), case["expect"][key])) for key in LIVE]
    if answer.get("pages"):  # the real reader always sizes the page: every store name and total read can be found on it
        marks.append(("places", all(places.get(key) for key in ("merchant", "total_cents") if fields.get(key) is not None)))
    return marks


def main(argv: list[str] | None = None, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="read each printed receipt with the real reader")
    parser.add_argument("--min", type=float, default=0.9, help="lowest live score that passes (0 to 1)")
    args = parser.parse_args(argv)
    reader = None
    if args.live:
        endpoint = os.environ.get("AZURE_DI_ENDPOINT", "").strip()
        key = os.environ.get("AZURE_DI_KEY", "")
        if not endpoint or not key:
            out("Set AZURE_DI_ENDPOINT and AZURE_DI_KEY to read live.")
            return 2
        reader = reading.AzureReader(endpoint, key)
    totals: dict[str, list[int]] = {}
    for case in CASES:
        if args.live and not case.get("printed"):
            continue
        try:
            marks = live(case, reader) if args.live else offline(case)
        except reading.ScanFailure as failure:
            marks = [(f"read ({failure.reason})", False)]
        for key, right in marks:
            total = totals.setdefault(key, [0, 0])
            total[0] += right
            total[1] += 1
        missed = [key for key, right in marks if not right]
        out(f"{'ok  ' if not missed else 'MISS'} {case['name']}" + (f": {', '.join(missed)}" if missed else ""))
    right = sum(r for r, _ in totals.values())
    count = sum(n for _, n in totals.values())
    for key, (r, n) in sorted(totals.items()):
        out(f"  {key:<16} {r}/{n}")
    score = right / count if count else 0.0
    out(f"score {score:.2f} ({right}/{count} fields){' live' if args.live else ''}")
    return 0 if count and (score >= args.min if args.live else right == count) else 1


if __name__ == "__main__":
    sys.exit(main())
