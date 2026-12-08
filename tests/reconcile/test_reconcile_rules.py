"""Statement reading, matching and unusual amounts, checked against Agnes Ellis's seeded November statement."""
import json
from pathlib import Path

import pytest

from app.reconcile import checks, matching, statements

ROOT = Path(__file__).resolve().parents[2]
SEED = json.loads((ROOT / "seed" / "seed.json").read_text(encoding="utf-8"))
STATEMENT = (ROOT / "seed" / "statements" / "p_a_2026-11.csv").read_text(encoding="utf-8")
PLANTED = json.loads((ROOT / "seed" / "statements" / "planted.json").read_text(encoding="utf-8"))
DEMO_BILL = {"id": "b_demo", "shop": "Walmart", "bill_date": "2026-11-14", "total_cents": 5273}


def person_a_bills():
    return [b for b in SEED["bills"] if b["person_id"] == "p_a"]


def refused(text, month="2026-11"):
    with pytest.raises(statements.Refused) as caught:
        statements.read(text, month)
    return caught.value.reason


# Reading -----------------------------------------------------------------------------------------------------------

def test_reads_the_seeded_statement():
    lines = statements.read(STATEMENT, "2026-11")
    assert len(lines) == 13
    assert lines[0] == {"position": 1, "line_date": "2026-11-03", "description": "BROOKSIDE CLINIC", "amount_cents": -2500}
    assert lines[2]["description"] == "SHELL OIL 57442"  # a store number, shown as the bank prints it


@pytest.mark.parametrize("text, reason", [
    ("day,description,amount\n2026-11-03,X,-1.00\n", "invalid_statement_columns"),
    ("date,description,amount,extra\n2026-11-03,X,-1.00,1\n", "invalid_statement_columns"),
    ("date,description,amount\n2026-10-31,X,-1.00\n", "statement_row_outside_month"),
    ("date,description,amount\n11/03/2026,X,-1.00\n", "invalid_statement_date"),
    ("date,description,amount\n2026-11-03,X,ten\n", "invalid_statement_amount"),
    ("date,description,amount\n2026-11-03,X,0.00\n", "invalid_statement_amount"),
    ("date,description,amount\n2026-11-03,X,-1.005\n", "invalid_statement_amount"),
    ("date,description,amount\n2026-11-03,X\n", "invalid_statement_format"),
    ("date,description,amount\n", "statement_empty"),
])
def test_refuses_a_broken_statement(text, reason):
    assert refused(text) == reason


def test_refuses_a_bad_month_and_too_much():
    assert refused(STATEMENT, "2026-13") == "invalid_month"
    assert refused("date,description,amount\n" + "2026-11-03,X,-1.00\n" * 5001) == "statement_too_many_rows"
    assert refused("date,description,amount\n2026-11-03," + "x" * 1_000_001 + ",-1.00\n") == "statement_too_large"


def test_header_case_and_money_signs_are_fine():
    lines = statements.read("Date, Description ,AMOUNT\n2026-11-03,X,\"-$1,204.50\"\n2026-11-04,Refund,3\n", "2026-11")
    assert [l["amount_cents"] for l in lines] == [-120450, 300]


@pytest.mark.parametrize("text", ["CARD 4111 1111 1111 1111", "ACCT 12345", "REF 98-76-54-32", "PAYMENT 4111111111111111",
                                  "ACCOUNT #123456789", "Member ID: 55512345"])
def test_card_and_account_numbers_are_covered(text):
    shown = statements.covered(text)
    assert statements.COVER in shown and not any(run in shown for run in ("1111", "12345", "98-76"))


@pytest.mark.parametrize("text", ["KROGER #0417", "TARGET 00021847", "CVS/PHARMACY #08812", "SHELL OIL 57442",
                                  "WALGREENS #3310 PHONE 800-555-1234"])
def test_store_numbers_stay(text):
    assert statements.covered(text) == text


# Matching ----------------------------------------------------------------------------------------------------------

def outcomes(bills):
    decisions = matching.run(statements.read(STATEMENT, "2026-11"), bills)
    return {(d.line["line_date"], d.line["amount_cents"]): d for d in decisions}


def test_person_a_before_the_demo_bill():
    found = outcomes(person_a_bills())
    matched = {key: d.bills[0]["id"] for key, d in found.items() if d.outcome == "match"}
    assert matched == {
        ("2026-11-03", -2500): "b_0001", ("2026-11-05", -549): "b_0002", ("2026-11-06", -3800): "b_0003",
        ("2026-11-07", -2974): "b_0004", ("2026-11-08", -1216): "b_0005", ("2026-11-12", -329): "b_0006",
        ("2026-11-18", -14999): "b_0903", ("2026-11-18", -3272): "b_0007",
    }
    for day in ("2026-11-12", "2026-11-13"):
        assert found[(day, -1800)].flag == "choose_match"
        assert {b["id"] for b in found[(day, -1800)].bills} == {"b_0901", "b_0902"}
    assert found[("2026-11-15", -5273)].flag == "missing_receipt"
    assert found[("2026-11-20", -2310)].flag == "missing_receipt"
    assert found[("2026-11-21", -4762)].flag == "amount_mismatch"
    assert found[("2026-11-21", -4762)].bills[0]["id"] == "b_0904"


def test_the_demo_bill_turns_the_walmart_line_into_a_match():
    found = outcomes(person_a_bills() + [DEMO_BILL])
    assert found[("2026-11-15", -5273)].outcome == "match"
    assert found[("2026-11-15", -5273)].bills == [DEMO_BILL]
    assert sum(d.outcome == "match" for d in found.values()) == 9


def test_planted_cases_hold():
    found = outcomes(person_a_bills())
    flags = {d.flag for d in found.values()}
    for case in PLANTED["cases"]:
        if case["expect"] in ("missing_receipt", "amount_mismatch", "choose_match"):
            assert case["expect"] in flags


def test_a_bill_is_never_matched_twice():
    bill = {"id": "b_1", "shop": "Kroger", "bill_date": "2026-11-03", "total_cents": 500}
    lines = [{"line_date": "2026-11-04", "description": "KROGER", "amount_cents": -500, "position": 1},
             {"line_date": "2026-11-05", "description": "KROGER", "amount_cents": -500, "position": 2}]
    first, second = matching.run(lines, [bill])
    assert first.outcome == "match" and second.outcome == "missing_receipt"


def line(amount_cents, on="2026-11-10", text="KROGER #1"):
    return {"line_date": on, "description": text, "amount_cents": amount_cents}


def bill(n, on, total=500, shop="Kroger"):
    return {"id": f"b_{n}", "shop": shop, "bill_date": on, "total_cents": total}


@pytest.mark.parametrize("on, matches", [("2026-11-10", True), ("2026-11-05", True), ("2026-11-04", False),
                                         ("2026-11-11", False)])
def test_window_is_zero_to_five_days_before(on, matches):
    assert (matching.decide(line(-500), [bill(1, on)]).outcome == "match") is matches


def test_more_than_three_candidates_are_left_for_a_person():
    decision = matching.decide(line(-500), [bill(n, f"2026-11-0{5 + n}") for n in range(4)])
    assert decision.outcome == "leave" and decision.flag is None


def test_mismatch_needs_same_shop_same_day_and_under_five_dollars():
    assert matching.decide(line(-1000), [bill(1, "2026-11-10", 500)]).outcome == "missing_receipt"  # $5.00 off
    assert matching.decide(line(-999), [bill(1, "2026-11-10", 500)]).outcome == "amount_mismatch"   # $4.99 off
    assert matching.decide(line(-700), [bill(1, "2026-11-09", 500)]).outcome == "missing_receipt"   # other day
    assert matching.decide(line(-700), [bill(1, "2026-11-10", 500, "Walmart")]).outcome == "missing_receipt"


def test_money_in_is_left_alone():
    assert matching.decide(line(500), [bill(1, "2026-11-10")]).outcome == "money_in"


def test_flag_words_name_shop_day_and_amount_never_an_id():
    found = outcomes(person_a_bills())
    words = [matching.detail(d) for d in found.values() if d.flag]
    assert "The transaction is $47.62 on Nov 21, but the Kroger receipt that day says $45.62." in " ".join(words)
    assert "Great Clips Nov 10, Great Clips Nov 12" in " ".join(words)
    assert not any("b_0" in w for w in words)


# Unusual amounts ---------------------------------------------------------------------------------------------------

def test_first_time_shop_over_a_hundred_dollars():
    bills = person_a_bills()
    millbrook = next(b for b in bills if b["id"] == "b_0903")
    assert checks.unusual(millbrook, bills)["why"] == "first_shop"
    assert checks.unusual({**millbrook, "total_cents": 9999}, bills) is None


def test_no_other_person_a_bill_is_unusual():
    bills = person_a_bills()
    assert [b["id"] for b in bills if checks.unusual(b, bills)] == ["b_0903"]


def kroger_history(*cents):
    return [bill(n, f"2026-11-0{n + 1}", c) for n, c in enumerate(cents)]


def test_above_usual_needs_four_earlier_bills():
    late = bill(9, "2026-11-20", 9000)
    assert checks.unusual(late, kroger_history(1000, 1100, 1200)) is None
    flagged = checks.unusual(late, kroger_history(1000, 1100, 1200, 1300))
    assert flagged["why"] == "above_usual" and "$10.00 to $13.00" in flagged["detail"]


def test_within_the_usual_spread_is_fine():
    # median 1150, MAD 100: the line is 1150 + 3 x 100 = 1450
    history = kroger_history(1000, 1100, 1200, 1300)
    assert checks.unusual(bill(9, "2026-11-20", 1450), history) is None
    assert checks.unusual(bill(9, "2026-11-20", 1451), history) is not None


def test_later_bills_do_not_count_as_history():
    later = [bill(n, f"2026-11-2{n}", 1000) for n in range(4)]
    assert checks.unusual(bill(9, "2026-11-10", 5000), later) is None
