"""SAFE evals (evals/safe_golden.json, questions and their sections picked by hand from the published texts).

    E15  M9  cited answers: each golden question is answered from the right section, cites it, and states what the
             section states; a question no policy covers says so. Offline: the words alone pick the section.
             --live: the real model writes the answer; its cites must include the right section and every figure
             it gives must be in a cited section.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "evals" / "safe_golden.json").read_text(encoding="utf-8"))
KEPT = ("TEMPORAL_ADDRESS", "SAFE_DIR", "SAFE_SEED", "SAFE_CONTAINER_URL")
OFFLINE = ("LITELLM_URL", "MODEL", "EMBED_MODEL", "UPSTREAM_MODEL", "UPSTREAM_EMBED_MODEL")


@lru_cache
def results(live: bool) -> dict:
    from app import access, db, seed_loader
    from app.safe import service

    before = {name: os.environ.get(name) for name in (*KEPT, *OFFLINE)}
    out: dict = {}
    with tempfile.TemporaryDirectory() as folder, db.scratch_schema("eval"):
        os.environ.pop("TEMPORAL_ADDRESS", None)
        os.environ.pop("SAFE_CONTAINER_URL", None)
        os.environ["SAFE_DIR"] = folder
        os.environ["SAFE_SEED"] = "1"
        if not live:
            for name in OFFLINE:
                os.environ.pop(name, None)
        try:
            db.init()
            seed_loader.load_if_empty()
            for document_id in service.load_seed():
                service.ingest(document_id)
            admin = access.caller("s_1")
            for case in GOLDEN["cases"] + GOLDEN["uncovered"]:
                out[case["id"]] = service.ask(admin, case["question"])
        finally:
            for name, value in before.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    return out


def _figures(text: str) -> set[str]:
    return {m.replace(",", "").removesuffix(".00") for m in re.findall(r"\$\d[\d,]*(?:\.\d{2})?", text)}


def e15(live: bool = False) -> tuple[bool, str]:
    found = results(live)
    right, wrong = 0, []
    for case in GOLDEN["cases"]:
        body = found[case["id"]]
        cites = [s["cite"] for s in body["sources"]]
        quoted = " ".join(s["quote"] for s in body["sources"])
        if live:
            ok = case["cite"] in cites and _figures(body["answer"]) <= _figures(quoted) and "[" in body["answer"]
        else:
            ok = cites[:1] == [case["cite"]] and case["says"].casefold() in body["answer"].casefold()
        right += ok
        if not ok:
            wrong.append(case["id"])
    silent = [c["id"] for c in GOLDEN["uncovered"] if found[c["id"]]["sources"]
              or not found[c["id"]]["answer"].startswith("The policies do not say")]
    passed = right == len(GOLDEN["cases"]) and not silent
    return passed, (f"{right}/{len(GOLDEN['cases'])} answers cite the right section"
                    + (" (the real model wrote them)" if live else "")
                    + (f"; wrong: {', '.join(wrong)}" if wrong else "")
                    + (f"; answered what no policy covers: {', '.join(silent)}" if silent else
                       f"; {len(GOLDEN['uncovered'])}/{len(GOLDEN['uncovered'])} uncovered questions say so"))
