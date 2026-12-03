"""POST /chat and the look-ups over the seed ledger, with a scripted model: no network, no keys.

Expected figures were worked out by hand from seed/seed.json (evals/chat_golden.json has twenty more).
"""
import json

import pytest

from app import db
from app.summarizer import lookups, service, turn
from app.summarizer.guards import CANT_SEE
from app.summarizer.turn import Call, Reply

from ..test_flows import waiting_line

NOV = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
C1_PEOPLE = frozenset({"p_a", "p_d", "p_g", "p_j"})


def model(call=None, answer="It comes to {figure}.", read="total"):
    """Makes `call` (name, args), then answers with the figure it was shown at `read`."""
    def complete(messages, specs):
        if call and messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", call[0], json.dumps(call[1]))])
        shown = json.loads(messages[-1]["content"]) if messages[-1]["role"] == "tool" else {}
        value = shown
        for part in read.split("."):
            value = value[int(part)] if part.isdigit() and isinstance(value, list) else value.get(part, "") \
                if isinstance(value, dict) else ""
        return Reply(answer.format(figure=value))
    return complete


@pytest.fixture
def scripted(monkeypatch):
    """Every /chat call in the test answers with this model."""
    holder = {}
    monkeypatch.setattr(turn, "gateway_complete", lambda messages, specs, session=None: holder["model"](messages, specs))
    return holder


# Look-ups -----------------------------------------------------------------------------------------------------------

def test_spend_total_is_the_ledger_total_with_its_bills(client):
    ledger = lookups.Ledger(None)
    found = ledger.spend_total("p_a", **NOV)
    assert (found["total_cents"], found["bill_count"], found["for"]) == (37801, 11, "Resident A")
    assert len(found["bills"]) == 11 and all(b["bill_id"].startswith("b_") for b in found["bills"])
    assert sum(b["amount_cents"] for b in found["bills"]) == 37801


def test_a_category_total_adds_up_its_items_and_says_tax_is_apart(client):
    found = lookups.Ledger(None).spend_total("p_a", category="groceries", **NOV)
    assert (found["total_cents"], found["bill_count"]) == (5938, 5) and "tax" in found["note"]


def test_shop_names_match_loosely(client):
    ledger = lookups.Ledger(None)
    assert ledger.spend_total("p_a", shop="walmart")["total_cents"] == 6246
    assert ledger.spend_total("p_e", shop="CVS")["total_cents"] == 4754


def test_spend_by_groups_biggest_first(client):
    by_category = lookups.Ledger(None).spend_by("category", "p_a", **NOV)
    assert by_category["groups"][0] == {"group": "medical", "total_cents": 17499, "bill_count": 2}
    by_person = lookups.Ledger(None).spend_by("person", **NOV)
    assert by_person["groups"][0]["group"] == "Resident A" and by_person["total_cents"] == 213913


def test_nothing_found_gives_no_figure_at_all(client):
    found = lookups.Ledger(None).spend_total("p_a", date_from="2026-12-01", date_to="2026-12-31")
    assert found["found"] == "nothing" and not any(k.endswith("_cents") for k in found)


def test_a_caretaker_never_sees_another_caretakers_people(client):
    ledger = lookups.Ledger(C1_PEOPLE)
    with pytest.raises(lookups.Refusal):
        ledger.spend_total("p_b")
    everyone_mine = ledger.spend_total(**NOV)
    assert everyone_mine["total_cents"] == 88298
    assert {b["person"] for b in everyone_mine["bills"]} <= {"Resident A", "Resident D", "Resident G", "Resident J"}
    [tool] = [t for t in lookups.tools(C1_PEOPLE) if t.name == "spend_total"]
    assert tool.run(person_id="p_b") == {"refused": "That resident is not one you look after."}


def test_bad_fields_are_refused_in_plain_words(client):
    ledger = lookups.Ledger(None)
    for call in (lambda: ledger.spend_total(category="toys"), lambda: ledger.spend_total(date_from="Nov 1"),
                 lambda: ledger.spend_by("caretaker"), lambda: ledger.list_bills(limit="many")):
        with pytest.raises(lookups.Refusal):
            call()


def test_list_bills_is_newest_first_and_capped(client):
    everyone = lookups.Ledger(None).list_bills(limit=50)
    assert everyone["bill_count"] == 70 and len(everyone["bills"]) == lookups.LIST_LIMIT
    found = lookups.Ledger(None).list_bills("p_a", limit=3)
    assert found["bill_count"] == 11 and len(found["bills"]) == 3
    dates = [b["bill_date"] for b in everyone["bills"]]
    assert dates == sorted(dates, reverse=True)


def test_open_flags_give_the_amounts_behind_their_words(client):
    waiting_line(person="p_a")
    waiting_line(person="p_b")
    found = lookups.Ledger(C1_PEOPLE).open_flags()
    assert found["count"] == 1
    flag = found["open_flags"][0]
    assert flag["person"] == "Resident A" and flag["card_payment_cents"] == 5273 and flag["what"] == "card payment with no bill"


# POST /chat --------------------------------------------------------------------------------------------------------

def test_an_answer_carries_its_figure_and_the_bills_behind_it(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    reply = client.post("/chat", json={"question": "How much did Resident A spend in November?", "person_id": "p_a"})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["answer"] == "It comes to $378.01."
    assert body["figures"] == [{"label": "$378.01", "cents": 37801}]
    assert body["tools_used"] == ["spend_total"] and len(body["bill_ids"]) == 11
    assert [b["bill_id"] for b in body["bills"]] == body["bill_ids"]
    assert {b["person_id"] for b in body["bills"]} == {"p_a"}
    with db.session() as conn:
        saved = conn.execute("select * from chats where id = ?", (body["chat_id"],)).fetchone()
    assert saved["answer"] == body["answer"] and json.loads(saved["bill_ids"]) == body["bill_ids"]


def test_the_answer_says_how_it_was_worked_out_in_plain_words(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "category": "groceries", **NOV}))
    body = client.post("/chat", json={"question": "Groceries?", "person_id": "p_a"}).json()
    assert body["steps"] == ["Added up groceries spending for Resident A in November 2026: 5 bills"]


def test_steps_name_no_ids_and_no_amounts(client):
    names = {"p_a": "Resident A"}
    cases = [
        ({"name": "spend_by", "arguments": {"group_by": "shop", "date_from": "2026-11-10", "date_to": "2026-11-20"},
          "found": {"bills": 1}}, "Compared all spending by shop for everyone you can see from Nov 10 to Nov 20, 2026: 1 bill"),
        ({"name": "list_bills", "arguments": {"person_id": "p_a", "shop": "walmart"}, "found": {"nothing": True}},
         "Listed the bills for Resident A at walmart: no saved bills match"),
        ({"name": "open_flags", "arguments": {}, "found": {"flags": 2}},
         "Checked what is waiting for a look for everyone you can see: 2 open"),
        ({"name": "spend_total", "arguments": {"person_id": "p_b"}, "found": {"refused": "That resident is not one you look after."}},
         "Tried a look-up that was turned down: That resident is not one you look after."),
        ({"name": "spend_total", "arguments": {"person_id": "p_zz", "date_from": "bad"}, "found": {"bills": 3}},
         "Added up all spending for someone else: 3 bills"),
    ]
    for step, text in cases:
        assert service.step_text(step, names) == text


def test_a_refused_look_up_shows_as_a_step_with_no_figure(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_b", **NOV}), answer="Hello.")
    body = client.post("/chat", json={"question": "Resident B?"}, headers={"X-Caller": "c_1"}).json()
    assert body["steps"] == ["Tried a look-up that was turned down: That resident is not one you look after."]
    assert body["figures"] == [] and "p_b" not in json.dumps(body["steps"])


def test_a_made_up_figure_never_reaches_the_person(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}), answer="It was $400.00, roughly.")
    body = client.post("/chat", json={"question": "How much?", "person_id": "p_a"}).json()
    assert body["answer"] == CANT_SEE and body["figures"] == [] and body["bills"] == []


def test_no_data_says_i_cant_see_that_yet(client, scripted):
    # Live E12 failure mode: model invents prose with no dollar figure after an empty look-up.
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "date_from": "2026-12-01", "date_to": "2026-12-31"}),
                              answer="Resident A did not have any recorded spending in December.")
    body = client.post("/chat", json={"question": "How much did Resident A spend in December?",
                                      "person_id": "p_a"}).json()
    assert body["answer"] == CANT_SEE and body["figures"] == [] and body["bills"] == []


def test_the_model_is_told_who_it_may_ask_about(client, scripted):
    seen = []

    def complete(messages, specs):
        seen.append(messages)
        return Reply("Hello.")
    scripted["model"] = complete
    client.post("/chat", json={"question": "Hi"}, headers={"X-Caller": "c_1"})
    context = json.loads(seen[0][1]["content"].split(": ", 1)[1])
    assert {p["id"] for p in context["people"]} == set(C1_PEOPLE)


def test_permissions_on_chat(client, scripted):
    scripted["model"] = model()
    assert client.post("/chat", json={"question": "x", "person_id": "p_b"}, headers={"X-Caller": "c_1"}).status_code == 403
    assert client.post("/chat", json={"question": "x", "person_id": "p_b"}, headers={"X-Caller": "o_1"}).status_code == 200
    assert client.post("/chat", json={"question": "x"}, headers={"X-Caller": ""}).status_code == 401
    assert client.post("/chat", json={"question": "x", "person_id": "p_zz"}).status_code == 404
    assert client.post("/chat", json={"question": "  "}).status_code == 422
    assert client.post("/chat", json={"question": "x" * 501}).status_code == 422


def test_no_model_says_so_plainly(client):
    body = client.post("/chat", json={"question": "How much?", "person_id": "p_a"}).json()
    assert body["answer"] == turn.NOT_ON and body["figures"] == [] and body["bills"] == []


def test_asking_again_under_the_same_chat_id_returns_the_saved_answer(client):
    first = service.ask("ch_same", "How much?", "p_a", "c_1", "2026-12-03",
                        complete=model(("spend_total", {"person_id": "p_a", **NOV})))
    again = service.ask("ch_same", "How much?", "p_a", "c_1", "2026-12-03", complete=model(answer="Other."))
    assert again["answer"] == first["answer"] and again["bill_ids"] == first["bill_ids"]
    assert again["figures"] == first["figures"]
    assert first["steps"] and again["steps"] == []


def test_the_worker_rechecks_the_caller(client):
    with pytest.raises(service.Refused) as refused:
        service.ask("ch_x", "How much?", "p_b", "c_1", None, complete=model())
    assert refused.value.reason == "person_not_allowed"

def test_reconciliation_chat_uses_selected_person_and_month(client, scripted):
    waiting_line()
    waiting_line(person="p_b")
    waiting_line(line_date="2026-10-20")
    question = {"question": "Summarize reconciliation for 2026-11.", "person_id": "p_a"}
    reply = client.post("/chat", json=question).json()
    assert reply["tools_used"] == ["reconciliation_status"]
    assert "0 of 1 statement lines matched" in reply["answer"]
    assert "Open flags: 1" in reply["answer"]
    assert client.post("/chat", json={**question, "person_id": "p_b"},
                       headers={"X-Caller": "c_1"}).status_code == 403
    scripted["model"] = model(("reconciliation_status", {"person_id": "p_a", "month": "2026-11"}),
                              answer="Open flags: {figure}.", read="open_flag_count")
    result = client.post("/chat", json={**question, "question": "What needs review in November?"}).json()
    assert result["answer"] == "Open flags: 1."
    assert "reconciliation_status" in result["tools_used"]

# Conversations ------------------------------------------------------------------------------------------------------

def test_follow_up_keeps_conversation_and_allows_prior_figures(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    first = client.post("/chat", json={"question": "How much did Resident A spend in November?", "person_id": "p_a"})
    assert first.status_code == 200
    body = first.json()
    assert body["conversation_id"].startswith("cv_")
    conversation_id = body["conversation_id"]

    # Follow-up: model restates the earlier total without a new look-up.
    scripted["model"] = model(answer="Still $378.01 for November.")
    second = client.post("/chat", json={
        "question": "and what was that again?", "person_id": "p_a", "conversation_id": conversation_id,
    })
    assert second.status_code == 200
    again = second.json()
    assert again["conversation_id"] == conversation_id
    assert again["chat_id"] != body["chat_id"]
    assert again["answer"] == "Still $378.01 for November."
    assert again["figures"] == [{"label": "$378.01", "cents": 37801}]

    listed = client.get("/chats?person_id=p_a").json()
    assert any(row["conversation_id"] == conversation_id and "November" in row["title"] for row in listed)
    assert all(row["person_id"] == "p_a" for row in listed)
    assert client.get("/chats?person_id=p_d").json() == []
    opened = client.get(f"/chats/{conversation_id}").json()
    assert len(opened["messages"]) == 2
    assert opened["messages"][0]["answer"] == body["answer"]
    assert opened["messages"][1]["steps"] == []


def test_past_chats_are_scoped_to_the_selected_resident(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    a = client.post("/chat", json={"question": "November for A?", "person_id": "p_a"}).json()
    scripted["model"] = model(("spend_total", {"person_id": "p_d", **NOV}))
    d = client.post("/chat", json={"question": "November for D?", "person_id": "p_d"}).json()
    only_a = client.get("/chats?person_id=p_a").json()
    only_d = client.get("/chats?person_id=p_d").json()
    assert [row["conversation_id"] for row in only_a] == [a["conversation_id"]]
    assert [row["conversation_id"] for row in only_d] == [d["conversation_id"]]
    assert client.get("/chats?person_id=p_b", headers={"X-Caller": "c_1"}).status_code == 403


def test_follow_up_look_up_for_groceries(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    first = client.post("/chat", json={"question": "How much did Resident A spend in November?", "person_id": "p_a"}).json()
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "category": "groceries", **NOV}))
    follow = client.post("/chat", json={
        "question": "and on groceries?", "person_id": "p_a", "conversation_id": first["conversation_id"],
    }).json()
    assert follow["answer"] == "It comes to $59.38."
    assert follow["figures"] == [{"label": "$59.38", "cents": 5938}]
    assert follow["tools_used"] == ["spend_total"]


def test_conversation_belongs_to_caller_and_person(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    body = client.post("/chat", json={"question": "November total?", "person_id": "p_a"},
                       headers={"X-Caller": "c_1"}).json()
    assert client.get(f"/chats/{body['conversation_id']}", headers={"X-Caller": "c_2"}).status_code == 404
    assert client.post("/chat", json={
        "question": "again?", "person_id": "p_d", "conversation_id": body["conversation_id"],
    }, headers={"X-Caller": "c_1"}).status_code == 409


def test_fund_rules_cite_gift_cards_page(client, scripted):
    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "fund_rules", json.dumps({"question": "Can the fund pay for gift cards?"}))])
        shown = json.loads(messages[-1]["content"])
        page = shown["sections"][0]["page"]
        return Reply(f"No. Gift cards and cash back are not allowed (section 3.3, page {page}).")
    scripted["model"] = complete
    body = client.post("/chat", json={"question": "Can the fund pay for gift cards?", "person_id": "p_a"}).json()
    assert "gift" in body["answer"].casefold()
    assert "page 1" in body["answer"].casefold()
    assert body["tools_used"] == ["fund_rules"]
    assert any("fund rules" in step.casefold() for step in body["steps"])


def test_recently_saved_bill_can_have_an_older_purchase_date(client):
    ledger = lookups.Ledger(C1_PEOPLE)
    latest_purchase = ledger.list_bills("p_a", limit=1)["bills"][0]["bill_id"]
    with db.session() as conn:
        old = conn.execute("select id from bills where person_id='p_a' and status='saved' order by bill_date limit 1").fetchone()["id"]
        conn.execute("update bills set created_at=? where id=?", ("2099-01-01T00:00:00Z", old))
    assert latest_purchase != old
    assert ledger.list_bills("p_a", limit=1)["bills"][0]["bill_id"] == latest_purchase
    assert ledger.list_bills("p_a", limit=1, order_by="saved_at")["bills"][0]["bill_id"] == old
