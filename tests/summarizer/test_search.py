"""Search receipt items by meaning, then follow them to their transaction and exceptions (summarizer/search.py).
The embedding model is a stand-in that knows a few ideas (bathing, pain, hair, wounds), so no network and no keys."""
import json
import re
import zlib

import pytest

from app import db, graph, llm
from app.summarizer import lookups, search
from app.summarizer.turn import Call, Reply

from ..conftest import checked, scan
from ..test_anomalies import statement
from .test_chat import C1_PEOPLE, scripted  # noqa: F401 - the fixture

IDEAS = {"bathing": {"shower", "chair", "bathe", "bathing", "bathroom"},
         "pain": {"ibuprofen", "acetaminophen", "pain", "painkiller", "ache"},
         "hair": {"shampoo", "haircut", "hair"},
         "wounds": {"bandages", "wound", "cut"}}


@pytest.fixture
def embedder(monkeypatch):
    """llm.embed, standing in: a text points along each idea it mentions. `calls` keeps what was embedded."""
    calls = []

    def embed(texts, *, purpose, **_):
        calls.append(list(texts))
        out = []
        for text in texts:
            words = re.findall(r"[a-z]+", text.lower())
            vector = [3.0 * sum(word in idea for word in words) for idea in IDEAS.values()] + [0.0] * 512
            for word in words:  # every other word points its own way, a little
                vector[len(IDEAS) + zlib.crc32(word.encode()) % 512] += 0.2
            out.append(vector)
        return out
    monkeypatch.setattr(llm, "embed", embed)
    return calls


def names(found):
    return [i["item"] for i in found.get("items", [])]


def test_an_item_is_found_by_what_it_is_for_and_followed_to_its_transaction_and_exception(client, embedder):
    statement(client)
    found = lookups.Ledger(C1_PEOPLE).search_items("something to help her bathe safely", "p_a")
    assert names(found) == ["Shower Chair"] and found["count"] == 1 and found["total_cents"] == 14999
    [item] = found["items"]
    assert (item["shop"], item["bill_date"], item["amount_cents"], item["bill_id"]) == (
        "Millbrook Medical Supply", "2026-11-18", 14999, "b_0903")
    assert (item["transaction_date"], item["transaction_cents"]) == ("2026-11-18", 14999)  # what paid for it
    assert item["open_exceptions"] == ["unusual amount"]
    assert found["via"] == "ledger"  # no graph in this test: the same connections, read from the ledger


def test_several_items_come_back_closest_first_with_their_total(client, embedder):
    found = lookups.Ledger(C1_PEOPLE).search_items("pain medicine", "p_a")
    assert sorted(names(found)) == ["Acetaminophen 500mg", "Ibuprofen 200mg 100ct"]
    assert found["total_cents"] == 897 + 1147
    assert all(i["transaction"] == "none reconciled with this receipt" for i in found["items"])  # no statement yet
    november = lookups.Ledger(C1_PEOPLE).search_items("pain medicine", "p_a", date_from="2026-11-10")
    assert names(november) == ["Acetaminophen 500mg"]  # the Nov 7 receipt is before the dates asked for
    assert lookups.Ledger(C1_PEOPLE).search_items("a kite", "p_a") == {  # searched, and nothing: an answer
        "query": "a kite", "count": 0, "items": [], "note": "No recorded receipt item is about that."}


def test_only_the_callers_residents_are_searched(client, embedder):
    assert "Bandages 30ct" in names(lookups.Ledger(None).search_items("something for a wound"))  # an admin: everyone
    mine = lookups.Ledger(C1_PEOPLE).search_items("something for a wound")  # Bernard Brooks is not this caretaker's
    assert "Bandages 30ct" not in names(mine)
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["search_items"].run(query="hair", person_id="p_d") == {"refused": lookups.PICKED_ONLY}
    assert {i["person"] for i in tools["search_items"].run(query="washing her hair")["items"]} == {"Agnes Ellis"}
    assert tools["search_items"].run(query="  ") == {"refused": "Say what to look for, in a few words."}
    assert tools["search_items"].run(query="hair", date_from="soon") == {"refused": "date_from must be a date like 2026-11-30"}


def test_each_item_is_embedded_once_and_a_new_receipt_is_found_too(client, embedder):
    ledger = lookups.Ledger(C1_PEOPLE)
    ledger.search_items("washing her hair", "p_a")
    with db.session() as conn:
        indexed = conn.execute("select count(*) as n from item_vectors").fetchone()["n"]
    assert indexed == sum(len(batch) for batch in embedder[:-1]) > 20 and embedder[-1] == ["washing her hair"]
    del embedder[:]
    ledger.search_items("pain medicine", "p_a")
    assert embedder == [["pain medicine"]]  # nothing embedded again
    draft = scan(client).json()
    body = checked(draft)
    body["items"] = [{**body["items"][0], "description": "Bath Mat"}] + body["items"][1:]
    client.post(f"/receipts/{draft['draft_id']}/save", json=body)
    del embedder[:]
    assert "Bath Mat" not in names(ledger.search_items("pain medicine", "p_a"))
    assert any("Bath Mat" in text for batch in embedder for text in batch)  # the new receipt's items only
    assert sum(len(batch) for batch in embedder) == len(body["items"]) + 1


def test_with_no_embedding_model_nothing_is_guessed(client):
    off = lookups.Ledger(C1_PEOPLE).search_items("pain medicine", "p_a")
    assert off == {"found": "nothing", "note": "Search by meaning is not switched on. Use the merchant or category filters."}
    with db.session() as conn:
        assert conn.execute("select count(*) as n from item_vectors").fetchone()["n"] == 0
    assert client.get("/health").json()["search"] == "off"


def test_the_connections_come_from_the_graph_when_it_answers_and_from_the_ledger_when_it_does_not(client, embedder,
                                                                                                    monkeypatch):
    statement(client)
    asked = []

    def query(cypher, columns, *, people, **params):
        asked.append((cypher, people, params))
        if ":MATCHES" in cypher:
            return [{"bill_id": "b_0903", "date": "2026-11-18", "amount_cents": -14999}]
        return [{"bill_id": "b_0903", "kind": "unusual_amount"}, {"bill_id": "b_0903", "kind": "unusual_amount"}]
    monkeypatch.setattr(graph, "on", lambda: True)
    monkeypatch.setattr(graph, "query", query)
    found = lookups.Ledger(C1_PEOPLE).search_items("something to help her bathe safely", "p_a")
    assert found["via"] == "graph" and found["items"][0]["open_exceptions"] == ["unusual amount"]
    assert found["items"][0]["transaction_cents"] == 14999
    assert len(asked) == 2 and all("$people" in cypher and people == C1_PEOPLE and params == {"ids": ["b_0903"]}
                                   for cypher, people, params in asked)

    def down(cypher, *_, **__):
        raise graph.GraphOff("graph_unavailable")
    monkeypatch.setattr(graph, "query", down)
    again = lookups.Ledger(C1_PEOPLE).search_items("something to help her bathe safely", "p_a")
    assert again["via"] == "ledger" and again["items"] == found["items"]  # the same answer either way


def test_a_question_in_other_words_gets_an_answer_its_steps_its_receipts_and_a_picture(client, embedder, scripted):  # noqa: F811
    statement(client)

    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "search_items", json.dumps({"query": "help her bathe safely", "person_id": "p_a"}))])
        item = json.loads(messages[-1]["content"])["items"][0]
        assert set(item) >= {"item", "merchant", "receipt_date", "amount", "transaction", "open_exceptions"}  # said in the vocabulary
        return Reply(f"A {item['item']} from {item['merchant']} for {item['amount']}.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Did we buy anything to help her bathe safely?", "person_id": "p_a"},
                        headers={"X-Caller": "c_1"}).json()
    assert reply["answer"] == "A Shower Chair from Millbrook Medical Supply for $149.99."
    assert reply["bill_ids"] == ["b_0903"] and [f["cents"] for f in reply["figures"]] == [14999]
    assert reply["steps"] == ["Searched receipt items by meaning (“help her bathe safely”) for Agnes Ellis: 1 item"]
    assert reply["summary"]["bars"]["rows"] == [{"name": "Shower Chair", "value": "$149.99",
                                                 "note": "Millbrook Medical Supply · Nov 18", "share": 1.0}]
    assert {"label": "Items found", "value": "1"} in reply["summary"]["tiles"]


def test_the_model_keeps_only_the_items_that_are_that_kind_of_thing(client, embedder, monkeypatch):
    asked = []

    def chat(messages, *, purpose, **_):
        asked.append(messages[-1]["content"])
        listed = dict(re.findall(r"(\d+)\. (.+) \(", messages[-1]["content"]))
        keep = [n for n, words in listed.items() if words in ("ibuprofen 200mg 100ct", "acetaminophen 500mg")]
        return {"content": ", ".join(keep + ["99"])}  # a number that is no item is ignored
    monkeypatch.setattr(llm, "chat", chat)
    found = lookups.Ledger(C1_PEOPLE).search_items("pain", "p_a")
    assert sorted(names(found)) == ["Acetaminophen 500mg", "Ibuprofen 200mg 100ct"] and found["total_cents"] == 897 + 1147
    [prompt] = asked
    assert prompt.startswith("Subject: pain\nItems:\n1. ")
    lines = prompt.splitlines()[2:]
    assert len(lines) == len(set(lines)) <= search.CANDIDATES  # each kind of item once, however often it was bought
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "0"})
    assert lookups.Ledger(C1_PEOPLE).search_items("a kite", "p_a")["count"] == 0


def test_a_total_covers_every_item_found_not_only_the_ones_listed(client, embedder, monkeypatch):
    with db.session() as conn:
        every = [r["description"] for r in conn.execute(
            "select i.description from bill_items i join bills b on b.id = i.bill_id where b.person_id = 'p_a'")]
    monkeypatch.setattr(search, "_about", lambda query, scored: [row for _score, row in scored])  # every item is about it
    found = lookups.Ledger(C1_PEOPLE).search_items("anything", "p_a")
    assert len(found["items"]) == search.TOP and found["count"] == len(every) > search.TOP
    assert found["items_not_listed"] == len(every) - search.TOP
    with db.session() as conn:
        whole = conn.execute("""select sum(i.total_cents) as n from bill_items i join bills b on b.id = i.bill_id
                                where b.person_id = 'p_a' and b.status = 'saved' and b.duplicate_of is null""").fetchone()["n"]
    assert found["total_cents"] == whole
