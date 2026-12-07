"""All PoC evals in one run (spec section 12). Prints each case, then the section 1.1 numbers, and exits 1 if a Must fails.

    .venv/Scripts/python -m evals.run          offline: the reader's saved answers, no Azure, no model
    .venv/Scripts/python -m evals.run --live   E1 reads the 30 labelled photos with Azure (AZURE_DI_ENDPOINT, AZURE_DI_KEY),
                                               and E9-E12 and E14 ask the real model behind the gateway (evals/summarizer_eval.py),
                                               and E15-E16 let it read and answer the policies (evals/safe_eval.py)

Each part adds its cases to CHECKS: Receipts E1-E4 and E13 (Pushkar), Reconciliation E5-E8 (Tanuj), Summarizer E9-E12
(Pranathi), SAFE E15-E16 (Pushkar). A check returns (passed, detail). Expected answers come from seed/labelled.json and seed/statements/planted.json,
written before the code, never from the app's own output.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from evals import database, reconcile_eval, safe_eval, summarizer_eval

ROOT = Path(__file__).resolve().parent.parent
LABELLED = json.loads((ROOT / "seed" / "labelled.json").read_text(encoding="utf-8"))


def e1_reading(live: bool) -> tuple[bool, str]:
    """Shop, date and total read right on the 30 labelled bills: 95% or more (M1)."""
    from app.receipts import reading, service
    from app.receipts.names import shop_key
    reader = reading.reader_from_env() if live else None
    if live and reader is None:
        return False, "set AZURE_DI_ENDPOINT and AZURE_DI_KEY for --live"
    right = count = unread = 0
    for label in LABELLED:
        photo = (ROOT / "seed" / "photos" / label["photo"]).read_bytes()
        try:
            if live:
                result = read_live(reader, reading, photo)
            else:
                result = json.loads((ROOT / "seed" / "drafts" / f"{label['sha256']}.json").read_text(encoding="utf-8"))
            fields = reading.draft_fields(result)["fields"]
        except (reading.ScanFailure, service.Refused):
            fields = {}
            unread += 1
        got = (shop_key(fields.get("merchant")), fields.get("date"), fields.get("total_cents"))
        want = (shop_key(label["shop"]), label["bill_date"], label["total_cents"])
        right += sum(g == w for g, w in zip(got, want))
        count += 3
    share = right / count
    return share >= 0.95, (f"{right}/{count} fields ({share:.0%}), {'read live by Azure' if live else 'saved reader answers'}"
                           + (f"; {unread} photos not read" if unread else ""))


LIVE_TRIES, LIVE_WAIT = 4, 20  # Azure's free tier takes about 20 requests a minute; a busy answer is tried again


def read_live(reader, reading, photo: bytes) -> dict:
    """One photo read by Azure. "Busy" means slow down, not a wrong reading: wait and try again."""
    import time
    for attempt in range(LIVE_TRIES):
        try:
            return reader.analyze(reading.normalized_image(photo))
        except reading.ScanFailure as failure:
            if failure.reason != "receipt_reader_unavailable" or attempt == LIVE_TRIES - 1:
                raise
            time.sleep(LIVE_WAIT)


def e2_categories() -> tuple[bool, str]:
    """Item categories without history or model, on the labelled items: 90% or more scores 4 on S1 (scored, not Must)."""
    from app.receipts import categories
    items = [(item, label["shop"]) for label in LABELLED for item in label["items"]]
    right = sum(categories.suggest(item["description"], shop, [])["category"] == item["category"] for item, shop in items)
    share = right / len(items)
    return True, f"{right}/{len(items)} items ({share:.0%}); S1 target 90%, the rest go to a person or the model"


def e3_duplicates() -> tuple[bool, str]:
    """Saving 5 seeded bills again raises duplicate_bill each time (M2)."""
    from app import db, seed_loader
    from app.receipts import service
    seed = json.loads((ROOT / "seed" / "seed.json").read_text(encoding="utf-8"))
    flagged = 0
    with db.scratch_schema("eval"):
        db.init()
        seed_loader.load_if_empty()
        for bill in seed["bills"][:5]:
            draft_id = db.new_id("d")
            with db.session() as conn:
                conn.execute("insert into drafts (id, person_id, body, created_at) values (?, ?, '{}', ?)",
                             (draft_id, bill["person_id"], db.now()))
            saved = service.save(draft_id, {key: bill[key] for key in ("shop", "bill_date", "total_cents",
                                                                        "tax_cents", "items")})
            flagged += [f["kind"] for f in saved["flags"]] == ["duplicate_bill"]
    return flagged == 5, f"{flagged}/5 copies flagged"


def e4_reader_regressions() -> tuple[bool, str]:
    """The reader's tricky cases (card numbers, foreign currency, two bills in one photo) still give the right draft."""
    from evals import receipts_reading
    lines: list[str] = []
    ok = receipts_reading.main([], out=lines.append) == 0
    return ok, lines[-1]


SECRET = re.compile(r"\b(AZURE_DI_KEY|LITELLM_KEY|[A-Z_]*(?:API_KEY|SECRET_KEY|PASSWORD|_SECRET|_SALT|ENCRYPTION_KEY))"
                    r"[\"']?[ \t]*[=:][ \t]*(?![$\"'{])\S{8,}"
                    r"|sk-[A-Za-z0-9]{20,}|(?<![0-9a-fA-F])[0-9a-f]{32}(?![0-9a-fA-F])")
SKIP = {".venv", "data", "__pycache__", ".pytest_cache", "drafts", ".worktrees"}  # .worktrees: local copies of the repo


def e13_repo_scan() -> tuple[bool, str]:
    """No key, no .env and no photo outside seed/photos in the repo (M8). Real names cannot be found by a scan:
    the seed uses made-up names only (NAMES in seed/make_seed.py)."""
    problems = []
    if (ROOT / ".env").exists() and ".env" not in (ROOT / ".gitignore").read_text(encoding="utf-8").split():
        problems.append(".env is not git-ignored")
    for path in ROOT.rglob("*"):
        if not path.is_file() or SKIP & set(path.relative_to(ROOT).parts) or path.name == ".env":
            continue
        relative = path.relative_to(ROOT).as_posix()
        if path.suffix.lower() in {".jpg", ".jpeg", ".png"} and not relative.startswith("seed/photos/"):
            problems.append(f"photo outside seed/photos: {relative}")
        if path.suffix in {".py", ".json", ".md", ".txt", ".csv", ".html", ".js", ".css", ".example", ".ini", ".sql", ".yml", ".yaml", ".toml", ".cfg"}:
            if SECRET.search(path.read_text(encoding="utf-8", errors="ignore")):
                problems.append(f"possible key in {relative}")
    return not problems, "clean" if not problems else "; ".join(problems[:5])


# (id, owner, rubric, is a Must, check). Tanuj and Pranathi add their cases here.
CHECKS = [
    ("E1", "Pushkar", "M1", True, None),  # filled in main(): needs --live
    ("E2", "Pushkar", "S1", False, e2_categories),
    ("E3", "Pushkar", "M2", True, e3_duplicates),
    ("E4", "Pushkar", "S1", True, e4_reader_regressions),
    ("E5", "Tanuj", "M4", True, lambda: reconcile_eval.evaluate("E5")),
    ("E6", "Tanuj", "M3", True, lambda: reconcile_eval.evaluate("E6")),
    ("E7", "Tanuj", "S4", True, lambda: reconcile_eval.evaluate("E7")),
    ("E8", "Tanuj", "M4", True, lambda: reconcile_eval.evaluate("E8")),
    ("E9", "Pranathi", "M5", True, summarizer_eval.e9),
    ("E10", "Pranathi", "M6", True, summarizer_eval.e10),
    ("E11", "Pranathi", "M7", True, summarizer_eval.e11),
    ("E12", "Pranathi", "M5", True, summarizer_eval.e12),
    ("E13", "Pushkar", "M8", True, e13_repo_scan),
    ("E14", "Pushkar", "M7", True, summarizer_eval.e14),
    ("E15", "Pushkar", "M9", True, safe_eval.e15),
    ("E16", "Pushkar", "M9", True, safe_eval.e16),
]
LIVE = {"E1": e1_reading, "E9": summarizer_eval.e9, "E10": summarizer_eval.e10, "E11": summarizer_eval.e11,
        "E12": summarizer_eval.e12, "E14": summarizer_eval.e14, "E15": safe_eval.e15, "E16": safe_eval.e16}


def main(argv: list[str] | None = None, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="E1 reads the labelled photos with Azure")
    args = parser.parse_args(argv)
    database.ensure()  # every eval reads a fresh ledger in a schema of its own
    if args.live:
        from app import env
        env.load()
    failed_must = 0
    for case, owner, rubric, must, check in CHECKS:
        passed, detail = LIVE[case](args.live) if case in LIVE else check()
        failed_must += must and not passed
        out(f"{'ok  ' if passed else 'FAIL'} {case:<4} {rubric:<3} {owner:<9} {detail}")
    out("all Musts pass" if not failed_must else f"{failed_must} Must check(s) failed")
    return 0 if not failed_must else 1


if __name__ == "__main__":
    sys.exit(main())
