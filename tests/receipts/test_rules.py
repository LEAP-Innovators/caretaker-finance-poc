"""Shop keys, duplicate checks and item categories: plain functions, no reader, no database."""
import pytest

from app.receipts import categories, duplicates
from app.receipts.names import shop_key


@pytest.mark.parametrize("text,key", [
    ("WALMART #5521", "walmart"),
    ("Wal-Mart Supercenter", "walmart supercenter"),
    ("SQ *ACE HDWE #1234 03/11", "ace hdwe"),
    ("CVS/pharmacy 08812", "cvs pharmacy"),
    ("POS PURCHASE GREAT CLIPS", "great clips"),
    ("", None),
    ("#12345", None),
])
def test_shop_key_drops_what_changes_between_payments(text, key):
    assert shop_key(text) == key


def bill(**changes):
    base = {"id": "b1", "person_id": "p1", "shop": "Walmart", "bill_date": "2026-11-14", "total_cents": 8642}
    return {**base, **changes}


def test_same_person_shop_total_and_day_is_a_copy():
    assert duplicates.reason(bill(id="new", shop="WALMART #5521"), bill()) == "same_total_same_day"


def test_three_days_apart_is_a_copy_four_is_not():
    assert duplicates.reason(bill(id="new", bill_date="2026-11-17"), bill()) == "same_total_close_day"
    assert duplicates.reason(bill(id="new", bill_date="2026-11-18"), bill()) is None


@pytest.mark.parametrize("change", [{"person_id": "p2"}, {"shop": "Target"}, {"total_cents": 8643}, {"id": "b1"}])
def test_another_person_shop_or_total_or_itself_is_never_a_copy(change):
    assert duplicates.reason(bill(**{"id": "new", **change}), bill()) is None


def test_same_reference_is_a_copy_whatever_the_dates():
    new = bill(id="new", bill_date="2026-11-30", reference="TC# 4471 0021")
    assert duplicates.reason(new, bill(reference="tc# 4471 0021 ")) == "same_reference"


def test_possible_copies_lists_newest_first_with_reasons():
    saved = [bill(id="a", bill_date="2026-11-12"), bill(id="b", bill_date="2026-11-14"), bill(id="c", shop="CVS")]
    found = duplicates.possible_copies(bill(id="new"), saved)
    assert [(row["id"], row["why"]) for row in found] == [("b", "same_total_same_day"), ("a", "same_total_close_day")]


def test_a_mixed_walmart_bill_gets_a_category_per_item():
    items = [{"description": "Whole Milk 1 gal"}, {"description": "Ibuprofen 200mg 100ct"},
             {"description": "Paper Towels 6 roll"}, {"description": "GV Snack Mix"}]
    got = categories.categorize(items, "Walmart", saved_items=[])
    assert [(row["category"], row["method"], row["needs_check"]) for row in got] == [
        ("groceries", "words", False), ("pharmacy", "words", False), ("household", "words", False),
        (None, "none", True)]


def test_words_of_two_categories_are_left_for_a_person():
    assert categories.suggest("Vitamin water", "Walmart", [])["needs_check"] is True


def test_a_one_kind_shop_fills_items_the_words_do_not_know():
    assert categories.suggest("Service", "GREAT CLIPS #0421", [])["category"] == "personal care"


def test_history_wins_once_people_agree_three_times_and_the_last_agrees():
    saved = [{"id": str(n), "description": "GV Snack Mix", "category": "groceries", "bill_date": f"2026-11-0{n}"}
             for n in range(1, 4)]
    got = categories.suggest("GV SNACK MIX", "Walmart", saved)
    assert (got["category"], got["method"], got["basis"]) == ("groceries", "history", "3 of 3 earlier items")
    changed = saved + [{"id": "4", "description": "GV Snack Mix", "category": "other", "bill_date": "2026-11-05"}]
    assert categories.suggest("GV Snack Mix", "Walmart", changed)["method"] != "history"


def test_history_waits_when_the_latest_pick_disagrees_even_with_a_high_share():
    saved = [{"id": f"{n:02}", "description": "GV Snack Mix", "category": "groceries", "bill_date": f"2026-10-{n:02}"}
             for n in range(1, 11)]
    saved.append({"id": "11", "description": "GV Snack Mix", "category": "other", "bill_date": "2026-11-20"})
    assert categories.suggest("GV Snack Mix", "Walmart", saved)["method"] == "none"  # 10 of 11 agree, the last does not


def test_the_model_answer_is_always_checked_and_must_be_a_known_category():
    got = categories.suggest("GV Snack Mix", "Walmart", [], ask_model=lambda description, shop: "groceries")
    assert (got["category"], got["method"], got["needs_check"]) == ("groceries", "model", True)
    unknown = categories.suggest("GV Snack Mix", "Walmart", [], ask_model=lambda description, shop: "snacks")
    assert unknown["category"] is None and unknown["needs_check"] is True


def test_lower_bound_grows_with_more_agreeing_items():
    assert 4300 < categories.lower_bound_bp(3, 3) < 4500
    assert categories.lower_bound_bp(30, 30) > 8800
    assert categories.lower_bound_bp(0, 0) == 0
