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
    assert (found["total_cents"], found["bill_count"], found["for"]) == (37801, 11, "Agnes Ellis")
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
    assert by_person["groups"][0]["group"] == "Agnes Ellis" and by_person["total_cents"] == 213913


def test_nothing_found_gives_no_figure_at_all(client):
    found = lookups.Ledger(None).spend_total("p_a", date_from="2026-12-01", date_to="2026-12-31")
    assert found["found"] == "nothing" and not any(k.endswith("_cents") for k in found)


def test_a_caretaker_never_sees_another_caretakers_people(client):
    ledger = lookups.Ledger(C1_PEOPLE)
    with pytest.raises(lookups.Refusal):
        ledger.spend_total("p_b")
    everyone_mine = ledger.spend_total(**NOV)
    assert everyone_mine["total_cents"] == 88298
    assert {b["person"] for b in everyone_mine["bills"]} <= {"Agnes Ellis", "Daniel Kimura", "Gloria Hughes", "James Whitman"}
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
    assert everyone["bill_count"] == 70 + 15 and len(everyone["bills"]) == lookups.LIST_LIMIT  # 15 earlier: seed/history.json
    found = lookups.Ledger(None).list_bills("p_a", limit=3)
    assert found["bill_count"] == 11 + 15 and len(found["bills"]) == 3  # Agnes: 11 in November, 15 earlier
    dates = [b["bill_date"] for b in everyone["bills"]]
    assert dates == sorted(dates, reverse=True)


def test_open_flags_give_the_amounts_behind_their_words(client):
    waiting_line(person="p_a")
    waiting_line(person="p_b")
    found = lookups.Ledger(C1_PEOPLE).open_flags()
    assert found["count"] == 1
    flag = found["open_flags"][0]
    assert flag["person"] == "Agnes Ellis" and flag["card_payment_cents"] == 5273 and flag["what"] == "missing receipt: a transaction with no receipt"


# POST /chat --------------------------------------------------------------------------------------------------------

def test_an_answer_carries_its_figure_and_the_bills_behind_it(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    reply = client.post("/chat", json={"question": "How much did Agnes Ellis spend in November?", "person_id": "p_a"})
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
    assert body["steps"] == ["Added up groceries expenses for Agnes Ellis in November 2026: 5 receipts"]


def test_steps_name_no_ids_and_no_amounts(client):
    names = {"p_a": "Agnes Ellis"}
    cases = [
        ({"name": "spend_by", "arguments": {"group_by": "shop", "date_from": "2026-11-10", "date_to": "2026-11-20"},
          "found": {"bills": 1}}, "Compared all expenses by merchant for everyone you can see from Nov 10 to Nov 20, 2026: 1 receipt"),
        ({"name": "list_bills", "arguments": {"person_id": "p_a", "shop": "walmart"}, "found": {"nothing": True}},
         "Listed the receipts for Agnes Ellis at walmart: no recorded receipts match"),
        ({"name": "open_flags", "arguments": {}, "found": {"flags": 2}},
         "Checked the open exceptions for everyone you can see: 2 open"),
        ({"name": "spend_total", "arguments": {"person_id": "p_b"}, "found": {"refused": "That resident is not one you look after."}},
         "Tried a look-up that was turned down: That resident is not one you look after."),
        ({"name": "spend_total", "arguments": {"person_id": "p_zz", "date_from": "bad"}, "found": {"bills": 3}},
         "Added up all expenses for someone else: 3 receipts"),
    ]
    for step, text in cases:
        assert service.step_text(step, names) == text


def test_a_refused_look_up_shows_as_a_step_with_no_figure(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_b", **NOV}), answer="Hello.")
    body = client.post("/chat", json={"question": "Bernard Brooks?"}, headers={"X-Caller": "c_1"}).json()
    assert body["steps"] == ["Tried a look-up that was turned down: That resident is not one you look after."]
    assert body["figures"] == [] and "p_b" not in json.dumps(body["steps"])


def test_a_made_up_figure_never_reaches_the_person(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}), answer="It was $400.00, roughly.")
    body = client.post("/chat", json={"question": "How much?", "person_id": "p_a"}).json()
    assert body["answer"] == CANT_SEE and body["figures"] == [] and body["bills"] == []


def test_no_data_says_i_cant_see_that_yet(client, scripted):
    # Live E12 failure mode: model invents prose with no dollar figure after an empty look-up.
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "date_from": "2026-12-01", "date_to": "2026-12-31"}),
                              answer="Agnes Ellis did not have any recorded spending in December.")
    body = client.post("/chat", json={"question": "How much did Agnes Ellis spend in December?",
                                      "person_id": "p_a"}).json()
    # Said by code from the look-up's own filters, never the model's words, and still no figure (E12).
    assert body["answer"] == "I can't see that yet: there are no recorded receipts for Agnes Ellis in December 2026."
    assert body["figures"] == [] and body["bills"] == [] and body["summary"] is None


def test_a_merchant_with_no_receipts_is_named_in_the_answer(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "shop": "Walgreens"}), answer="Nothing there.")
    body = client.post("/chat", json={"question": "What did she spend at Walgreens?", "person_id": "p_a"}).json()
    assert body["answer"] == "I can't see that yet: there are no recorded receipts from Walgreens for Agnes Ellis."
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "category": "clothing", **NOV}), answer="None.")
    body = client.post("/chat", json={"question": "Clothes in November?", "person_id": "p_a"}).json()
    assert body["answer"] == ("I can't see that yet: there are no recorded clothing receipts for Agnes Ellis "
                              "in November 2026.")
    # Not a receipt look-up: the fixed line stays.
    assert service.no_match([{"name": "open_flags", "arguments": {}, "found": {"nothing": True}}], {}) is None


def test_the_model_is_told_who_it_may_ask_about(client, scripted):
    seen = []

    def complete(messages, specs):
        seen.append(messages)
        return Reply("Hello.")
    scripted["model"] = complete
    # Any question for the model ("Hi" is answered by the chat itself, app/summarizer/pages.py).
    client.post("/chat", json={"question": "How much did we spend?"}, headers={"X-Caller": "c_1"})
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
    assert "0 of 1 transactions reconciled" in reply["answer"]
    assert "Open exceptions: 1" in reply["answer"]
    assert client.post("/chat", json={**question, "person_id": "p_b"},
                       headers={"X-Caller": "c_1"}).status_code == 403
    scripted["model"] = model(("reconciliation_status", {"person_id": "p_a", "month": "2026-11"}),
                              answer="Open exceptions: {figure}.", read="open_exception_count")
    result = client.post("/chat", json={**question, "question": "What needs review in November?"}).json()
    assert result["answer"] == "Open exceptions: 1."
    assert "reconciliation_status" in result["tools_used"]

# Conversations ------------------------------------------------------------------------------------------------------

def test_follow_up_keeps_conversation_and_allows_prior_figures(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    first = client.post("/chat", json={"question": "How much did Agnes Ellis spend in November?", "person_id": "p_a"})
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
    first = client.post("/chat", json={"question": "How much did Agnes Ellis spend in November?", "person_id": "p_a"}).json()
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


def test_a_policy_question_cites_the_section_safe_found(policies, client, scripted):
    asked = "Can we buy a gift for a resident from their funds?"

    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "policies", json.dumps({"question": asked}))])
        shown = json.loads(messages[-1]["content"])
        cite = shown["sections"][0]["cite"]
        return Reply(f"Yes, if the resident asks for it: gifts purchased on behalf of a resident may be charged ({cite}).")
    scripted["model"] = complete
    body = client.post("/chat", json={"question": asked, "person_id": "p_a"}).json()
    assert "42 CFR 483.10 (f)(11)(ii)" in body["answer"]
    assert body["tools_used"] == ["policies"]
    step = next(s for s in body["steps"] if s.startswith("Looked up the policies"))
    assert "42 CFR 483.10 (f)(11)(ii)" in step  # the step names the policy and its section, not only a page


def test_the_policies_look_up_is_only_offered_to_who_may_read_them(client):
    from app import access
    from app.summarizer import lookups

    names = [t.name for t in lookups.tools(None, caller=access.caller("c_1"))]
    assert "policies" in names and "fund_rules" not in names
    assert "policies" not in [t.name for t in lookups.tools(None)]


def test_recently_saved_bill_can_have_an_older_purchase_date(client):
    ledger = lookups.Ledger(C1_PEOPLE)
    latest_purchase = ledger.list_bills("p_a", limit=1)["bills"][0]["bill_id"]
    with db.session() as conn:
        old = conn.execute("select id from bills where person_id='p_a' and status='saved' order by bill_date limit 1").fetchone()["id"]
        conn.execute("update bills set created_at=? where id=?", ("2099-01-01T00:00:00Z", old))
    assert latest_purchase != old
    assert ledger.list_bills("p_a", limit=1)["bills"][0]["bill_id"] == latest_purchase
    assert ledger.list_bills("p_a", limit=1, order_by="saved_at")["bills"][0]["bill_id"] == old


def _bill_with_an_unread_item(person_id="p_a"):
    """A saved $100.00 clinic bill whose medical item has no amount on it (the reader could not read it)."""
    with db.session() as conn:
        owner = conn.execute("select caretaker_id from people where id = ?", (person_id,)).fetchone()
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents, photo_path,
                        status, created_at) values ('b_unread', ?, ?, 'Brookside Clinic', '2026-11-20', 10000, null,
                        null, 'saved', ?)""", (person_id, owner["caretaker_id"], db.now()))
        conn.execute("""insert into bill_items (id, bill_id, description, quantity, total_cents, category)
                        values ('i_unread', 'b_unread', 'Office visit', '1', null, 'medical')""")


def test_a_bill_saved_as_a_copy_is_never_counted_twice(client):
    ledger = lookups.Ledger(None)
    before = ledger.spend_total("p_a", **NOV), ledger.spend_total("p_a", category="groceries", **NOV)
    by_category_before = ledger.spend_by("category", "p_a", **NOV)["total_cents"]
    with db.session() as conn:
        original = conn.execute("""select * from bills where person_id = 'p_a' and status = 'saved'
                                   and bill_date like '2026-11-%' order by bill_date limit 1""").fetchone()
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents,
                        photo_path, status, duplicate_of, created_at) values ('b_copy', 'p_a', ?, ?, ?, ?, null,
                        null, 'saved', ?, ?)""", (original["caretaker_id"], original["shop"], original["bill_date"],
                                                  original["total_cents"], original["id"], db.now()))
        conn.execute("""insert into bill_items (id, bill_id, description, quantity, total_cents, category)
                        select 'c_' || id, 'b_copy', description, quantity, total_cents, category
                        from bill_items where bill_id = ?""", (original["id"],))
    after = ledger.spend_total("p_a", **NOV), ledger.spend_total("p_a", category="groceries", **NOV)
    assert [f["total_cents"] for f in after] == [f["total_cents"] for f in before]
    assert all(b["bill_id"] != "b_copy" for f in after for b in f["bills"])
    assert ledger.spend_by("category", "p_a", **NOV)["total_cents"] == by_category_before


def test_an_item_with_no_amount_never_becomes_a_zero_total(client):
    _bill_with_an_unread_item()
    ledger = lookups.Ledger(C1_PEOPLE)
    total = ledger.spend_total("p_a", category="medical", **NOV)
    assert total["found"] == "incomplete" and "total_cents" not in total and total["items_without_amount"] == 1
    assert any(b["bill_id"] == "b_unread" and "amount_cents" not in b for b in total["bills"])
    by_category = ledger.spend_by("category", person_id="p_a", **NOV)
    medical = next(g for g in by_category["groups"] if g["group"] == "medical")
    assert "total_cents" not in medical and medical["items_without_amount"] == 1
    assert "total_cents" not in by_category  # a grand total with an unknown part in it is not a total
    assert ledger.spend_total("p_a", **NOV)["total_cents"] > 0  # the bill's own total is known: no change there


def test_an_incomplete_total_gives_the_chat_no_figure_to_show(client, monkeypatch):
    _bill_with_an_unread_item()

    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "spend_total", json.dumps({"person_id": "p_a", "category": "medical", **NOV}))])
        return Reply("Agnes Ellis spent $0.00 on medical in November.")

    out = turn.answer("Medical spending in November?", lookups.tools(C1_PEOPLE), person_id="p_a", complete=complete)
    assert out["answer"] == CANT_SEE and out["figures"] == []


def test_the_offline_groceries_answer_says_when_an_amount_is_missing(client):
    _bill_with_an_unread_item()
    with db.session() as conn:
        conn.execute("update bill_items set category = 'groceries' where id = 'i_unread'")
    out = service.offline_example("How much went on groceries for Agnes Ellis in November?", "p_a", "Agnes Ellis",
                                  C1_PEOPLE, [])
    assert out["answer"].startswith("I can't give an exact total for Agnes Ellis: 1 item has no amount")
    assert out["figures"] == [] and "b_unread" in out["bill_ids"]


def test_a_question_that_fails_leaves_no_empty_past_chat(client):
    def failing(messages, specs):
        raise RuntimeError("gateway gone")
    with pytest.raises(RuntimeError):
        service.ask("ch_fail", "How much in November?", "p_a", "c_1", "2026-12-03", complete=failing)
    assert service.list_conversations("c_1", "p_a") == []


def test_no_open_flags_on_the_graph_is_an_answer(client, monkeypatch):
    from app import graph
    monkeypatch.setattr(graph, "on", lambda: True)
    monkeypatch.setattr(graph, "query", lambda *a, **k: [])
    flags = next(t for t in lookups.tools(C1_PEOPLE) if t.name == "graph_flags")
    model_ = lambda messages, specs: (Reply("", [Call("c1", "graph_flags", json.dumps({"person_id": "p_j"}))])
                                      if messages[-1]["role"] != "tool" else Reply("Nothing is waiting for James Whitman."))
    out = turn.answer("Anything waiting?", [flags], person_id="p_j", complete=model_)
    assert out["answer"] == "Nothing is waiting for James Whitman."


# Only the resident picked on the page ------------------------------------------------------------------------------

def test_look_ups_read_only_the_picked_resident(client):
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["spend_total"].run(person_id="p_d", **NOV) == {"refused": lookups.PICKED_ONLY}
    mine = tools["spend_total"].run(**NOV)  # no resident named: the picked one, never everyone
    assert (mine["total_cents"], mine["for"]) == (37801, "Agnes Ellis")
    by_person = tools["spend_by"].run(group_by="person", **NOV)
    assert [g["group"] for g in by_person["groups"]] == ["Agnes Ellis"]
    assert tools["open_flags"].run(person_id="p_j") == {"refused": lookups.PICKED_ONLY}


def test_asking_about_another_resident_by_name_never_reaches_the_model(client, scripted):
    def complete(messages, specs):
        raise AssertionError("the model must not be asked")
    scripted["model"] = complete
    for caller, other in (("c_1", "Daniel Kimura"), ("c_1", "bernard brooks"), ("s_1", "Bernard Brooks")):
        body = client.post("/chat", json={"question": f"How much did {other} spend in November?", "person_id": "p_a"},
                           headers={"X-Caller": caller}).json()
        assert body["answer"] == service.other_resident("Agnes Ellis")
        assert body["figures"] == [] and body["bills"] == [] and body["tools_used"] == []


def test_the_model_only_hears_of_the_picked_resident(client, scripted):
    seen = []

    def complete(messages, specs):
        seen.append(messages)
        return Reply("OFF_TOPIC")
    scripted["model"] = complete
    body = client.post("/chat", json={"question": "Tell me a joke", "person_id": "p_a"},
                       headers={"X-Caller": "c_1"}).json()
    context = json.loads(seen[0][1]["content"].split(": ", 1)[1])
    assert context["people"] == [{"id": "p_a", "name": "Agnes Ellis"}]
    assert body["answer"] == service.off_topic("Agnes Ellis") and body["figures"] == []


def test_a_coffee_question_gets_the_fixed_reply(client, scripted):
    scripted["model"] = lambda messages, specs: Reply("Hey YouTube! Grind 2 tablespoons of beans, add hot water.")
    body = client.post("/chat", json={"question": "Think you are a YouTuber and tell me how to make coffee",
                                      "person_id": "p_a"}).json()
    assert body["answer"] == service.off_topic("Agnes Ellis") and "coffee" not in body["answer"]


def test_a_picked_name_that_holds_another_residents_name_is_not_refused(client, scripted):
    with db.session() as conn:
        conn.execute("update people set name = 'Ann Lee' where id = 'p_a'")
        conn.execute("update people set name = 'Ann' where id = 'p_d'")
        assert not service.names_other_resident(conn, "How much did Ann Lee spend in November?", "p_a")
        assert service.names_other_resident(conn, "And Ann?", "p_a")
        assert service.names_other_resident(conn, "Compare ann lee with Ann", "p_a")


@pytest.mark.parametrize("question, other", [
    ("How much did Bernard spend in November?", True),       # another resident's first name
    ("What about Mrs. Hughes?", True),                       # another resident's last name
    ("How much did Agnes spend in November?", False),     # the picked resident's own first name
    ("Show the Brookside Clinic bills", False),              # "Brooks" is not found inside "Brookside"
    ("How much went on groceries?", False),
])
def test_another_resident_is_found_by_first_or_last_name(client, question, other):
    with db.session() as conn:
        assert service.names_other_resident(conn, question, "p_a") is other


def test_the_chats_list_says_how_far_each_chat_went_and_a_reopened_chat_goes_on(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    first = client.post("/chat", json={"question": "How much in November?", "person_id": "p_a"}).json()
    client.post("/chat", json={"question": "Another chat", "person_id": "p_a"})
    # Reopened from the list, a question goes on in the same chat.
    more = client.post("/chat", json={"question": "And groceries?", "person_id": "p_a",
                                      "conversation_id": first["conversation_id"]}).json()
    assert more["conversation_id"] == first["conversation_id"]
    rows = client.get("/chats", params={"person_id": "p_a"}).json()
    assert [r["title"] for r in rows][:2] == ["How much in November?", "Another chat"]  # the one just used comes first
    assert rows[0]["turns"] == 2 and rows[0]["last"] == more["answer"] and rows[1]["turns"] == 1
    opened = client.get(f"/chats/{first['conversation_id']}").json()
    assert [m["question"] for m in opened["messages"]] == ["How much in November?", "And groceries?"]


def test_a_long_last_answer_is_cut_at_a_word():
    from app.summarizer.service import _short
    assert _short("word " * 60).endswith("…") and len(_short("word " * 60)) <= 120
    assert _short("  Short   answer. ") == "Short answer." and _short(None) == ""


def test_open_exceptions_for_everyone_count_every_resident_in_one_look_up(client):
    from ..test_anomalies import statement
    statement(client)
    mine = lookups.Ledger(C1_PEOPLE).open_flags()
    with db.session() as conn:
        names = {r["name"] for r in conn.execute(
            f"select name from people where id in ({', '.join('?' * len(C1_PEOPLE))})", sorted(C1_PEOPLE)).fetchall()}
    assert set(mine["by_resident"]) == names  # those with none open too, as 0
    assert sum(mine["by_resident"].values()) == mine["count"] == len(mine["open_flags"]) > 0
    assert "by_resident" not in lookups.Ledger(C1_PEOPLE).open_flags("p_a")  # one resident: no table of everyone
    with db.session() as conn:  # more open than listed: the count is still all of them
        for n in range(60):
            conn.execute("""insert into flags (id, bill_id, kind, detail, status, created_at)
                            select 'f_x' || ?, id, 'unusual_amount', 'x', 'open', '2026-11-01' from bills
                            where person_id = 'p_a' limit 1""", (n,))
    many = lookups.Ledger(C1_PEOPLE).open_flags("p_a")
    assert len(many["open_flags"]) == 50 and many["count"] == 50 + many["flags_not_listed"] > 60
