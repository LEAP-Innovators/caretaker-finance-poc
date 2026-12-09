"""The look-ups a manager's questions need (lookups.py): two months compared, a month summed up, receipts by amount
and with their items, every resident's balance, and one expenses total everywhere (tax as its own group)."""
import json

from app import db
from app.summarizer import lookups, service, visual
from app.summarizer.guards import CANT_SEE
from app.summarizer.turn import Call, Reply

from ..test_anomalies import statement
from .test_chat import C1_PEOPLE, scripted  # noqa: F401 - the fixture

OCT = {"date_from": "2026-10-01", "date_to": "2026-10-31"}
NOV = {"date_from": "2026-11-01", "date_to": "2026-11-30"}


def ledger(picked=None):
    return lookups.Ledger(C1_PEOPLE, picked)


def test_two_months_compared_give_both_totals_and_the_change_worked_out_by_code(client):
    found = ledger().compare_spending("2026-10", "2026-11", "p_a", category="groceries")
    october = ledger().spend_total("p_a", "groceries", **OCT)["total_cents"]
    november = ledger().spend_total("p_a", "groceries", **NOV)["total_cents"]
    assert (found["first"]["total_cents"], found["second"]["total_cents"]) == (october, november)
    assert found["change_cents"] == abs(november - october)
    assert found["direction"] == ("up" if november > october else "down" if november < october else "no change")
    assert found["first"]["month_name"] == "October 2026" and found["second"]["month_name"] == "November 2026"
    assert ledger().compare_spending("2026-01", "2026-02", "p_a") == {"found": "nothing", "note": lookups.NOTHING}
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["compare_spending"].run(first_month="October", second_month="2026-11") == {
        "refused": "first_month must be a month like 2026-11"}
    picture = visual.build([{"name": "compare_spending", "arguments": {}, "seen": found}], {})
    assert [t["label"] for t in picture["tiles"]] == ["October 2026", "November 2026", "Change"]
    step = {"name": "compare_spending", "arguments": {"person_id": "p_a", "category": "groceries",
                                                      "first_month": "2026-10", "second_month": "2026-11"},
            "found": {"bills": 3}}
    assert service.step_text(step, {"p_a": "Agnes Ellis"}) == \
        "Compared groceries expenses for Agnes Ellis in October 2026 and November 2026: 3 receipts"


def test_a_comparison_question_gets_its_change_as_an_allowed_figure(client, scripted):  # noqa: F811
    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "compare_spending", json.dumps(
                {"person_id": "p_a", "category": "groceries", "first_month": "2026-10", "second_month": "2026-11"}))])
        seen = json.loads(messages[-1]["content"])
        return Reply(f"Agnes Ellis's groceries went {seen['direction']} by {seen['change']}.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Groceries compared to last month?", "person_id": "p_a"}).json()
    found = ledger().compare_spending("2026-10", "2026-11", "p_a", category="groceries")
    assert reply["answer"] == f"Agnes Ellis's groceries went {found['direction']} by ${found['change_cents'] / 100:,.2f}."
    assert reply["figures"] and reply["bill_ids"]


def test_a_breakdown_by_category_adds_up_to_the_receipts_so_every_screen_gives_one_total(client):
    by = ledger().spend_by("category", "p_a", **NOV)
    whole = ledger().spend_total("p_a", **NOV)["total_cents"]
    assert by["total_cents"] == whole == sum(g["total_cents"] for g in by["groups"])
    assert lookups.TAX_GROUP in {g["group"] for g in by["groups"]}  # the seed's receipts carry tax
    only = ledger().spend_by("category", "p_a", category="groceries", **NOV)
    assert lookups.TAX_GROUP not in {g["group"] for g in only["groups"]}  # one category: items only, before tax


def test_a_month_summary_has_expenses_transactions_exceptions_and_the_balance_that_the_screens_show(client):
    statement(client)
    found = ledger().month_summary("p_a", "2026-11")
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    balance = client.get("/balance?person_id=p_a").json()
    assert found["expenses"]["total_cents"] == ledger().spend_total("p_a", **NOV)["total_cents"]
    assert found["expenses"]["biggest_categories"][0]["total_cents"] >= found["expenses"]["biggest_categories"][-1]["total_cents"]
    moved = found["transactions"]
    assert (moved["count"], moved["money_out_cents"], moved["reconciled"]) == (
        space["lines"], space["card_cents"], space["reconciled"])
    assert moved["open_exceptions"] == sum(moved["open_by_kind"].values()) > 0
    assert found["funds_balance"]["balance_cents"] == balance["balance_cents"]
    plain = ledger().month_summary("p_a", "2026-11", reconciliation=False)
    assert "transactions" not in plain and "funds_balance" not in plain  # a caller without reconciliation
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, reconciliation=False, picked="p_a")}
    assert "transactions" not in tools["month_summary"].run(person_id="p_a", month="2026-11")
    assert ledger().month_summary("p_a", "2025-01") == {"found": "nothing", "note": lookups.NOTHING}
    picture = visual.build([{"name": "month_summary", "arguments": {"person_id": "p_a", "month": "2026-11"},
                             "seen": found}], {"p_a": "Agnes Ellis"})
    assert [t["label"] for t in picture["tiles"]] == ["Expenses", "Transactions", "Exceptions"]
    assert picture["meter"]["value"] == f"{space['reconciled']} of {space['lines']}"


def test_receipts_by_amount_with_their_items_and_whether_a_transaction_paid_them(client):
    statement(client)
    big = ledger().list_bills("p_a", min_total=50, limit=20)
    assert big["bills"] and all(b["total_cents"] >= 5000 for b in big["bills"])
    with db.session() as conn:
        count = conn.execute("""select count(*) as n from bills where person_id = 'p_a' and status = 'saved'
                                and duplicate_of is null and total_cents >= 5000""").fetchone()["n"]
    assert big["bill_count"] == count
    assert all(b["items"] and all("item" in i for i in b["items"]) for b in big["bills"])
    small = ledger().list_bills("p_a", max_total="$20.00", limit=20)
    assert small["bills"] and all(b["total_cents"] <= 2000 for b in small["bills"])
    states = {b["transaction"] for b in ledger().list_bills("p_a", limit=20)["bills"]}
    assert "reconciled with a transaction" in states and "no transactions imported for that month" in states
    loose = ledger().list_bills("p_a", without_transaction=True, limit=20, **NOV)
    assert all(b["transaction"] != "reconciled with a transaction" for b in loose.get("bills", []))
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["list_bills"].run(min_total="lots") == {"refused": "min_total must be a dollar amount like 50"}
    step = {"name": "list_bills", "arguments": {"person_id": "p_a", "min_total": 50}, "found": {"bills": 2}}
    assert service.step_text(step, {"p_a": "Agnes Ellis"}) == "Listed the receipts for Agnes Ellis of at least $50: 2 receipts"


def test_every_residents_balance_comes_in_one_look_up_lowest_first(client):
    statement(client)
    every = ledger().account_balance()
    with db.session() as conn:
        names = {r["name"] for r in conn.execute(
            f"select name from people where id in ({', '.join('?' * len(C1_PEOPLE))})", sorted(C1_PEOPLE))}
    assert {b["person"] for b in every["balances"]} == names and every["count"] == len(names)
    cents = [b["balance_cents"] for b in every["balances"]]
    assert cents == sorted(cents)
    agnes = next(b for b in every["balances"] if b["person"] == "Agnes Ellis")
    assert agnes["balance_cents"] == client.get("/balance?person_id=p_a").json()["balance_cents"]
    assert "balances" not in ledger("p_a").account_balance()  # a resident picked: theirs only
    step = {"name": "account_balance", "arguments": {}, "found": {"people": 4}}
    assert service.step_text(step, {}) == "Took the balances of the 4 residents you look after"


def test_every_matching_receipt_is_counted_not_only_the_ones_listed(client):
    statement(client)
    every = ledger().list_bills("p_a", limit=2)
    assert every["bill_count"] > 2 and every["bills_not_listed"] == every["bill_count"] - 2
    assert sum(every["by_transaction"].values()) == every["bill_count"]
    loose = ledger().list_bills("p_a", without_transaction=True, limit=1)
    paid = sum(every["by_transaction"].get(state, 0) for state in ("reconciled with a transaction", lookups.WITH_EXCEPTION))
    assert loose["bill_count"] == every["bill_count"] - paid


def test_the_amount_a_look_up_filtered_by_may_be_said_back_but_is_not_a_figure(client, scripted):  # noqa: F811
    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "list_bills", json.dumps({"person_id": "p_a", "min_total": "$50"}))])
        seen = json.loads(messages[-1]["content"])
        return Reply(f"Agnes Ellis has {seen['receipt_count']} receipts over $50; the first is {seen['receipts'][0]['total']}.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Show me all receipts over $50", "person_id": "p_a"}).json()
    first = ledger().list_bills("p_a", min_total=50)["bills"][0]["total_cents"]
    assert "over $50;" in reply["answer"] and f"${first / 100:,.2f}" in reply["answer"]
    assert [f["cents"] for f in reply["figures"]] == [first]  # the filter's $50 is the person's, not the ledger's


def test_an_amount_the_person_typed_is_never_confirmed_unless_a_look_up_gave_it(client, scripted):  # noqa: F811
    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "list_bills", json.dumps({"person_id": "p_a"}))])
        return Reply("Yes, Agnes Ellis spent $400.00 at Walmart.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Was the Walmart receipt $400?", "person_id": "p_a"}).json()
    assert reply["answer"] == CANT_SEE and reply["figures"] == []


def test_an_estimated_amount_gets_one_rewrite_with_the_exact_amounts(client, scripted):  # noqa: F811
    asked = []

    def complete(messages, specs):
        if messages[-1]["role"] == "user":
            return Reply("", [Call("c1", "list_bills", json.dumps({"person_id": "p_a", "max_total": 20}))])
        seen = json.loads(next(m["content"] for m in messages if m["role"] == "tool"))
        if messages[-1]["role"] == "tool":
            return Reply(f"Agnes Ellis has {seen['receipt_count']} receipts under $20, one around $6.00.")
        asked.append(messages[-1]["content"])
        return Reply(f"Agnes Ellis has {seen['receipt_count']} receipts under $20; one is {seen['receipts'][0]['total']}.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Receipts under $20", "person_id": "p_a"}).json()
    first = ledger().list_bills("p_a", max_total=20)["bills"][0]["total_cents"]
    assert asked == ["No look-up returned $6.00. Rewrite the answer using only amounts exactly as the look-ups gave "
                     "them; leave out any other amount."]
    assert reply["answer"].endswith(f"one is ${first / 100:,.2f}.") and [f["cents"] for f in reply["figures"]] == [first]


def test_receipts_that_are_there_but_not_of_that_amount_are_never_called_none_recorded(client):
    walmart = ledger().list_bills("p_a", shop="Walmart")
    assert walmart["bill_count"] >= 1
    odd = ledger().list_bills("p_a", shop="Walmart", min_total=400, max_total=400)
    assert odd["found"] == "nothing" and odd["receipts_without_the_amount"] == walmart["bill_count"]
    step = {"name": "list_bills", "arguments": {"person_id": "p_a", "shop": "Walmart", "min_total": "$400",
                                                "max_total": 400}, "found": {"nothing": True, "other_amounts": True}}
    names = {"p_a": "Agnes Ellis"}
    assert service.no_match([step], names) == "I can't see that yet: no receipt from Walmart for Agnes Ellis is of exactly $400."
    assert service.step_text(step, names) == \
        "Listed the receipts for Agnes Ellis at Walmart of exactly $400: no recorded receipts match"
    assert service.step_text({"name": "open_flags", "arguments": {}, "found": {"flags": 6}}, names, "p_a").startswith(
        "Checked the open exceptions for Agnes Ellis")
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["list_bills"].run(min_total="1e400") == {"refused": "min_total must be a dollar amount like 50"}
