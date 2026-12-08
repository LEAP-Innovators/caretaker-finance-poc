"""Changes typed in the NDC Assist chat to a bill card before it is saved (app/web/changes.js), run in Node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CHANGES = Path(__file__).resolve().parents[1] / "app" / "web" / "changes.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

DRAFT = {
    "shop": "Walmart", "bill_date": "2026-11-14", "total_cents": 5273, "tax_cents": 226, "needs_check": ["total_cents"],
    "items": [
        {"description": "GV Snack Mix", "total_cents": 298, "category": "groceries", "needs_check": True},
        {"description": "Equate Ibuprofen 200mg", "total_cents": 897, "category": "pharmacy", "needs_check": False},
        {"description": "Great Value Paper Towels", "total_cents": 1247, "category": "household", "needs_check": False},
    ],
}
CATEGORIES = ["groceries", "pharmacy", "medical", "personal care", "household", "clothing", "transport", "utilities", "other"]


def run(text: str, draft: dict = DRAFT) -> dict:
    script = (f"const c = require({json.dumps(str(CHANGES))});"
              f"const d = {json.dumps(draft)}; const r = c.parse({json.dumps(text)}, d, {json.dumps(CATEGORIES)});"
              "console.log(JSON.stringify({...r, asks: c.asksForChange(" + json.dumps(text) + "), after: c.apply(d, r)}));")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20, check=True)
    return json.loads(done.stdout)


def fields(result: dict) -> dict:
    return {change["field"]: change["value"] for change in result["fields"]}


def test_amounts_dates_and_shops_are_read_from_plain_words():
    assert fields(run("change the total to $52.37")) == {"total_cents": 5237}
    assert fields(run("Amount should be 1,450.00")) == {"total_cents": 145000}
    assert fields(run("the tax is 2.62")) == {"tax_cents": 262}
    assert fields(run("date is Nov 15")) == {"bill_date": "2026-11-15"}
    assert fields(run("change the date to 11/15")) == {"bill_date": "2026-11-15"}
    assert fields(run("it was on 15th November 2026")) == {"bill_date": "2026-11-15"}
    assert fields(run("shop is Target")) == {"shop": "Target"}
    assert fields(run("it's from walgreens")) == {"shop": "Walgreens"}


def test_several_changes_in_one_message():
    result = run("total is 52.37, date is Nov. 15, 2026 and the shop is Kroger")
    assert fields(result) == {"total_cents": 5237, "bill_date": "2026-11-15", "shop": "Kroger"}


def test_a_changed_field_is_no_longer_marked_to_check():
    after = run("change the total to 52.37")["after"]
    assert after["total_cents"] == 5237 and after["needs_check"] == []


def test_an_item_is_found_by_its_name_and_given_its_category():
    result = run("GV Snack Mix is personal care")
    assert result["items"] == [{"index": 0, "category": "personal care"}]
    assert result["after"]["items"][0] == {**DRAFT["items"][0], "category": "personal care", "needs_check": False}
    assert run("move the ibuprofen to medical")["items"] == [{"index": 1, "category": "medical"}]
    assert run("make all items household")["items"] == [{"index": n, "category": "household"} for n in range(3)]


def test_a_category_with_no_clear_item_asks_which_one():
    two_unsure = {**DRAFT, "items": [{**item, "needs_check": True} for item in DRAFT["items"]]}
    result = run("make it groceries", two_unsure)
    assert result["items"] == [] and result["unclear"].startswith("Which item should be groceries?")
    assert run("make it groceries")["items"] == [{"index": 0, "category": "groceries"}]  # the one item to check


def test_a_question_is_never_read_as_a_change():
    for question in ("How much did Agnes spend on groceries in November?", "What was the total on Nov 15?",
                     "Is the snack mix groceries", "show bills from Target"):
        result = run(question)
        assert (result["fields"], result["items"], result["unclear"], result["asks"]) == ([], [], None, False), question


def test_a_card_payment_date_is_not_read_as_an_amount():
    assert fields(run("paid by card on Nov 15")) == {"bill_date": "2026-11-15"}


def test_a_change_not_understood_is_still_known_as_a_change():
    result = run("change something")
    assert (result["fields"], result["items"], result["asks"]) == ([], [], True)


def picked(picks: list, draft: dict = DRAFT) -> list:
    script = (f"const c = require({json.dumps(str(CHANGES))});"
              f"console.log(JSON.stringify(c.picked({json.dumps(picks)}, {json.dumps(draft)})));")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20, check=True)
    return json.loads(done.stdout)


def test_a_guess_left_as_it_was_is_not_taken_as_checked():
    # The card's picker starts on the model's guess: leaving it there is not a person's check, so a typed change to
    # the total keeps the item marked for review; only a category the person changed carries over as checked.
    shown = [{"index": 0, "category": ["groceries"]}]
    assert picked(shown) == []
    changed = [{"index": 0, "category": ["household"]}]
    assert picked(changed) == [{"index": 0, "category": "household"}]
    unread = {**DRAFT, "items": [{**DRAFT["items"][0], "category": None}, *DRAFT["items"][1:]]}
    assert picked([{"index": 0, "category": ["groceries"]}], unread) == [{"index": 0, "category": "groceries"}]
    assert picked([{"index": 0, "category": []}]) == []


def test_a_merchant_name_with_and_in_it_is_kept_whole():
    """Review 8 Dec: preserve merchant names (a name holding "and" was cut at it)."""
    assert fields(run("merchant is Barnes and Noble")) == {"shop": "Barnes and Noble"}
    assert fields(run("the shop is Bed Bath and Beyond")) == {"shop": "Bed Bath and Beyond"}
    assert fields(run("merchant is Barnes and Noble and the total is $5")) == {"shop": "Barnes and Noble", "total_cents": 500}
    assert fields(run("shop is Target, total $12.50")) == {"shop": "Target", "total_cents": 1250}


def test_an_amount_with_more_digits_than_cents_is_not_read_in_part():
    """Review 8 Dec: reject partial amount edits ("$52.735" was read as $52.73)."""
    assert fields(run("change the total to $52.735")) == {}
    assert fields(run("tax is 2,2")) == {}
    assert fields(run("the total is $52.73.")) == {"total_cents": 5273}
