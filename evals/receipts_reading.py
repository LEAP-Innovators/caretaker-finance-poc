"""Receipt reading evals (E4): fictional receipts and the draft a person should see for each.

    python -m evals.receipts_reading           each case's stored reader answer -> draft (no reading, no model; runs
                                               in the tests)
    python -m evals.receipts_reading --live    each case's printed lines drawn as a photo and read on this machine; the
                                               model picks the fields when one is set in .env

Offline, every field of every draft must match: it checks how a reading becomes a draft (picking, the checks on the
model's picks, cents, flags, refusals). Live checks the reader itself, field by field, and fails under --min. The
receipts are fictional and the output names fields, never their values.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from app.receipts import reading
from app.receipts.printed import photo  # the live cases are drawn the same way as the seed

CASES = json.loads((Path(__file__).parent / "receipts_cases.json").read_text(encoding="utf-8"))
#: What a photo read live is compared on. Confidence flags depend on the photo, so they are left to the offline set.
LIVE = ("merchant", "date", "total_cents", "tax_cents", "payment_method", "card_last_four", "items")


def offline(case: dict) -> list[tuple[str, bool]]:
    """(field, right) for one case's stored reader answer."""
    want = case["expect"]
    try:
        draft = reading.draft_fields(case["answer"], case.get("vendors"))
    except reading.ScanFailure as failure:
        return [("refused", failure.reason == want.get("refused"))]
    if "refused" in want:
        return [("refused", False)]
    got = dict(draft["fields"], needs_review=sorted(draft["needs_review"]), by=draft["by"])
    if "places" in want:  # where each value sits on the photo, for the cases that check it
        got["places"] = draft["places"]
    return [(key, key in want and key in got and got[key] == want[key]) for key in sorted(set(got) | set(want))]


def same(key: str, got, want) -> bool:
    if key == "merchant":
        plain = lambda text: re.sub(r"[^\w]", "", (text or "").casefold())  # noqa: E731
        return bool(got) and plain(got) == plain(want)
    if key == "items":
        return len(got or []) == len(want)
    return got == want


def live(case: dict, reader, pick: bool = False) -> list[tuple[str, bool]]:
    """(field, right) for one case's photo, drawn and read here."""
    want = case["expect"]
    try:
        answer = reader.analyze(reading.normalized_image(photo(case["printed"])), pick=pick)
        draft = reading.draft_fields(answer)
    except reading.ScanFailure as failure:
        return [("refused", failure.reason == want.get("refused"))]
    if "refused" in want:
        return [("refused", False)]
    fields, places = draft["fields"], draft["places"]
    marks = [(key, same(key, fields.get(key), want[key])) for key in LIVE]
    # The reader always sizes the photo: every shop name and total read can be found on it.
    marks.append(("places", all(places.get(key) for key in ("merchant", "total_cents") if fields.get(key) is not None)))
    return marks


def main(argv: list[str] | None = None, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="read each printed receipt with the reader on this machine")
    parser.add_argument("--min", type=float, default=0.9, help="lowest live score that passes (0 to 1)")
    args = parser.parse_args(argv)
    reader, pick = None, False
    if args.live:
        from app import env, llm
        env.load()
        reader = reading.reader_from_env()
        if reader is None:
            out("The reader is not installed: pip install -r requirements.txt")
            return 2
        pick = llm.on()
    totals: dict[str, list[int]] = {}
    for case in CASES:
        if args.live and case["answer"].get("picked") and not pick:
            out(f"skip {case['name']}: needs the model")  # its draft is the model's, not the words'
            continue
        marks = live(case, reader, pick) if args.live else offline(case)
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
    out(f"score {score:.2f} ({right}/{count} fields){' live' if args.live else ''}"
        + (" (the model picked)" if pick else " (the words picked)" if args.live else ""))
    return 0 if count and (score >= args.min if args.live else right == count) else 1


if __name__ == "__main__":
    sys.exit(main())
