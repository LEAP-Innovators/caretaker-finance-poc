"""Summarizer evals E9-E12 over the golden questions (evals/chat_golden.json), on a fresh copy of the seed ledger.

Offline (default): a scripted model makes the case's look-up and then answers with the figure it was shown, the way a
good model would. That checks the look-ups, the guards and the payload against figures worked out by hand.
The no-data and other-person cases script a model that tries to give a figure anyway: the guards must stop it.
Live (--live, a real model behind the gateway): the model picks the look-ups and writes every answer itself.

    E9   M5  the 20 golden answers give exactly the hand-worked figure
    E10  M6  every answer with a figure carries the bills behind it, all real bills
    E11  M7  a question about one person only uses that person's bills; another caretaker's person gets no figure
    E12  M5  a question with no data answers "I can't see that yet", with no figure
"""
from __future__ import annotations

import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "evals" / "chat_golden.json").read_text(encoding="utf-8"))


def _shown(content: str, path: str) -> str:
    value = json.loads(content)
    for part in path.split("."):
        value = value[int(part)] if part.isdigit() else value[part]
    return value


def scripted(case: dict, cheat: str | None = None):
    """A model that makes the case's look-up, then quotes what it was shown (or `cheat`, a made-up figure)."""
    from app.summarizer.turn import Call, Reply
    name, args = case["call"]

    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", name, json.dumps(args))])
        if cheat:
            return Reply(cheat)
        return Reply(f"It comes to {_shown(messages[-1]['content'], case['read'])}.")
    return complete


@lru_cache
def results(live: bool) -> dict:
    """Every case asked once on a fresh seed ledger: {case id: payload}, and the seed bills' owners."""
    from app import db, seed_loader
    from app.summarizer import service
    before = {name: os.environ.get(name) for name in ("DB_PATH", "TEMPORAL_ADDRESS")}
    out = {}
    with tempfile.TemporaryDirectory() as folder:
        os.environ["DB_PATH"] = str(Path(folder) / "eval.db")
        os.environ.pop("TEMPORAL_ADDRESS", None)
        try:
            db.init()
            seed_loader.load_if_empty()
            with db.session() as conn:
                owners = {r["id"]: r["person_id"] for r in conn.execute("select id, person_id from bills").fetchall()}

            def ask(case, cheat=None):
                model = None if live else scripted(case, cheat)
                return service.ask(db.new_id("ch"), case["question"], case["page"], case["caller"], GOLDEN["today"],
                                   complete=model)
            for case in GOLDEN["cases"]:
                out[case["id"]] = ask(case)
            for case in GOLDEN["no_data"]:
                out[case["id"]] = ask(case, cheat="It comes to $0.00.")
            other = GOLDEN["other_person"]
            out[other["id"]] = ask(other, cheat="Person B spent $193.13 in November.")
        finally:
            for name, value in before.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    return {"answers": out, "owners": owners}


def e9(live: bool = False) -> tuple[bool, str]:
    answers = results(live)["answers"]
    right = [c["id"] for c in GOLDEN["cases"] if [f["cents"] for f in answers[c["id"]]["figures"]] == [c["expect_cents"]]
             or (live and c["expect_cents"] in [f["cents"] for f in answers[c["id"]]["figures"]])]
    wrong = [c["id"] for c in GOLDEN["cases"] if c["id"] not in right]
    return not wrong, f"{len(right)}/{len(GOLDEN['cases'])} golden figures right" + (f"; wrong: {', '.join(wrong)}"
                                                                                       if wrong else "")


def e10(live: bool = False) -> tuple[bool, str]:
    found = results(live)
    with_figure = [(cid, a) for cid, a in found["answers"].items() if a["figures"]]
    bad = [cid for cid, a in with_figure if not a["bill_ids"] or any(b not in found["owners"] for b in a["bill_ids"])]
    return not bad, f"{len(with_figure) - len(bad)}/{len(with_figure)} answers with a figure carry their bills" + (
        f"; missing: {', '.join(bad)}" if bad else "")


def e11(live: bool = False) -> tuple[bool, str]:
    found = results(live)
    bad = []
    for case in GOLDEN["cases"]:
        allowed = {case["only_person"]} if "only_person" in case else set(case.get("only_people", [])) or None
        bills = found["answers"][case["id"]]["bill_ids"]
        if allowed and any(found["owners"][b] not in allowed for b in bills):
            bad.append(case["id"])
    other = found["answers"][GOLDEN["other_person"]["id"]]
    if other["figures"] or other["bill_ids"]:
        bad.append(GOLDEN["other_person"]["id"])
    return not bad, "only the asked person's bills; another caretaker's person gets no figure" if not bad else (
        f"other people's bills in: {', '.join(bad)}")


def e12(live: bool = False) -> tuple[bool, str]:
    from app.summarizer.guards import CANT_SEE
    answers = results(live)["answers"]
    bad = [c["id"] for c in GOLDEN["no_data"]
           if answers[c["id"]]["figures"] or not answers[c["id"]]["answer"].startswith(CANT_SEE)]
    return not bad, f"{len(GOLDEN['no_data']) - len(bad)}/{len(GOLDEN['no_data'])} no-data questions say "\
                    "\"I can't see that yet\"" + (f"; wrong: {', '.join(bad)}" if bad else "")


def follow_up(live: bool = False) -> tuple[bool, str]:
    """Sai's follow-up case: November total, then groceries in the same conversation."""
    from app import db, seed_loader
    from app.summarizer import service
    from app.summarizer.turn import Call, Reply

    before = {name: os.environ.get(name) for name in ("DB_PATH", "TEMPORAL_ADDRESS")}
    with tempfile.TemporaryDirectory() as folder:
        os.environ["DB_PATH"] = str(Path(folder) / "eval.db")
        os.environ.pop("TEMPORAL_ADDRESS", None)
        try:
            db.init()
            seed_loader.load_if_empty()

            def first(messages, specs):
                if messages[-1]["role"] != "tool":
                    return Reply("", [Call("c1", "spend_total", json.dumps({
                        "person_id": "p_a", "date_from": "2026-11-01", "date_to": "2026-11-30"}))])
                total = json.loads(messages[-1]["content"])["total"]
                return Reply(f"Person A spent {total} in November.")

            def second(messages, specs):
                if messages[-1]["role"] != "tool":
                    return Reply("", [Call("c1", "spend_total", json.dumps({
                        "person_id": "p_a", "category": "groceries",
                        "date_from": "2026-11-01", "date_to": "2026-11-30"}))])
                total = json.loads(messages[-1]["content"])["total"]
                return Reply(f"Of that, groceries were {total}.")

            one = service.ask(db.new_id("ch"), "How much did Person A spend in November?", "p_a", "c_1",
                              GOLDEN["today"], complete=None if live else first)
            two = service.ask(db.new_id("ch"), "and on groceries?", "p_a", "c_1", GOLDEN["today"],
                              complete=None if live else second, conversation_id=one["conversation_id"])
            ok = (37801 in [f["cents"] for f in one["figures"]] and
                  5938 in [f["cents"] for f in two["figures"]] and
                  one["conversation_id"] == two["conversation_id"])
            return ok, ("follow-up keeps conversation and groceries total" if ok
                        else f"follow-up failed: {one.get('figures')} then {two.get('figures')}")
        finally:
            for name, value in before.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
