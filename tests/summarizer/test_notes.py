"""Scans, statements, lists of what waits and reports kept as chats (POST /chats/note, summarizer/service.py note), and
the reports themselves (app/reports.py)."""
import json

from app.summarizer.turn import Reply

from ..test_anomalies import statement
from .test_chat import scripted  # noqa: F401 (a fixture)

NOTE = {"person_id": "p_a", "question": "Show what to check for November 2026.", "title": "To check · November 2026"}


def test_a_list_is_kept_as_a_chat_and_reopens_as_it_stands_now(client):
    statement(client)
    review = client.get("/anomalies/review?person_id=p_a&month=2026-11").json()
    kept = client.post("/chats/note", json={**NOTE, "kind": "review", "month": "2026-11", "show": "all",
                                            "answer": review["answer"]}).json()
    listed = client.get("/chats?person_id=p_a").json()
    assert [row["title"] for row in listed] == ["To check · November 2026"]
    # Something is cleared after the list was kept: reopened, the list says what waits now.
    missing = next(f for f in client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()["flags"]
                   if f["kind"] == "missing_receipt")
    client.post(f"/reconcile/flags/{missing['id']}/resolve")
    message = client.get(f"/chats/{kept['conversation_id']}").json()["messages"][0]
    assert message["note"] == "review" and message["a2ui"]
    assert len(message["summary"]["flags"]) == len(review["summary"]["flags"]) - 1
    assert message["answer"] != review["answer"]


def test_a_follow_up_in_a_kept_list_knows_what_the_list_showed(client, scripted):  # noqa: F811
    statement(client)
    review = client.get("/anomalies/review?person_id=p_a&month=2026-11").json()
    # What the list showed is built by the server; words sent with it are ignored, so no made-up amount gets in.
    kept = client.post("/chats/note", json={**NOTE, "kind": "review", "month": "2026-11", "answer": review["answer"],
                                            "context": "Made up: $999.99"}).json()
    seen = []

    def complete(messages, specs):
        seen.append(messages)
        return Reply("That one is the card payment with no bill.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "Why is the second one off?", "person_id": "p_a",
                                       "conversation_id": kept["conversation_id"]})
    assert reply.status_code == 200 and reply.json()["conversation_id"] == kept["conversation_id"]
    told = json.dumps(seen[0])
    assert review["context"] and review["context"].split("\n")[0].split(":")[0] in told
    assert "999.99" not in told


def test_a_scan_is_kept_and_then_updated_with_the_saved_bill(client):
    kept = client.post("/chats/note", json={**NOTE, "kind": "scan", "question": "Add this bill.",
                                            "title": "Walmart bill · $12.00", "answer": "I read Walmart."}).json()
    opened = client.get(f"/chats/{kept['conversation_id']}").json()["messages"][0]
    assert opened["bills"] == [] and opened["answer"].endswith("It was not recorded; scan it again to add it.")
    bill = client.get("/bills?person_id=p_a&month=2026-11").json()[0]
    again = client.post("/chats/note", json={**NOTE, "kind": "scan", "question": "Add this bill.",
                                             "chat_id": kept["chat_id"], "answer": "Saved Walmart.",
                                             "bill_ids": [bill["id"]]}).json()
    assert again == kept
    opened = client.get(f"/chats/{kept['conversation_id']}").json()["messages"][0]
    assert opened["answer"] == "Saved Walmart." and [b["bill_id"] for b in opened["bills"]] == [bill["id"]]


def test_notes_are_checked(client):
    bad = [{**NOTE, "kind": "anything"}, {**NOTE, "kind": "review", "month": "2026-13"},
           {**NOTE, "kind": "review", "show": "everything"}, {**NOTE, "kind": "scan", "question": ""},
           {**NOTE, "kind": "scan", "bill_ids": "b_1"}]
    for body in bad:
        assert client.post("/chats/note", json=body).status_code == 422, body
    assert client.post("/chats/note", json={**NOTE, "kind": "scan", "person_id": "p_b"},
                       headers={"X-Caller": "c_1"}).status_code in (403, 404)
    kept = client.post("/chats/note", json={**NOTE, "kind": "scan"}, headers={"X-Caller": "c_1"}).json()
    # Someone else's chat cannot be written over.
    other = client.post("/chats/note", json={**NOTE, "kind": "scan", "chat_id": kept["chat_id"], "answer": "x"},
                        headers={"X-Caller": "s_1"})
    assert other.status_code == 404


def test_a_bill_someone_may_not_see_is_never_kept_on_their_note(client):
    other = client.get("/bills?person_id=p_b&month=2026-11").json()[0]
    kept = client.post("/chats/note", json={**NOTE, "kind": "scan", "bill_ids": [other["id"]]},
                       headers={"X-Caller": "c_1"}).json()
    opened = client.get(f"/chats/{kept['conversation_id']}", headers={"X-Caller": "c_1"}).json()
    assert opened["messages"][0]["bill_ids"] == []


# Reports ------------------------------------------------------------------------------------------------------------

def test_the_trend_shows_six_months_and_what_moved(client):
    body = client.get("/reports/trend?person_id=p_a&month=2026-11").json()
    rows = body["summary"]["bars"]["rows"]
    assert [r["name"] for r in rows] == ["Jun 2026", "Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026", "Nov 2026"]
    assert rows[-1]["value"] == "$378.01" and rows[0]["value"] == "$0.00"
    assert "more than a usual month" in body["answer"] and "medical" in body["answer"]
    assert body["a2ui"]


def test_the_trend_says_when_there_is_nothing_to_compare(client):
    body = client.get("/reports/trend?person_id=p_b&month=2026-11").json()
    assert "nothing to compare" in body["answer"]


def test_the_family_statement_adds_up_and_never_counts_a_copy(client):
    body = client.get("/reports/family-statement?person_id=p_a&month=2026-11").json()
    bills = [b for b in client.get("/bills?person_id=p_a&month=2026-11").json() if not b["duplicate_of"]]
    tiles = {t["label"]: t["value"] for t in body["summary"]["tiles"]}
    assert tiles["Receipts"] == str(len(bills)) == str(len(body["bills"]))
    assert tiles["Expenses"] == f"${sum(b['total_cents'] for b in bills) / 100:,.2f}"
    assert {"label": "Print or save as PDF", "page": "print", "month": "2026-11"} in body["summary"]["links"]


def test_reports_are_for_people_the_caller_may_see(client):
    assert client.get("/reports/trend?person_id=p_b&month=2026-11", headers={"X-Caller": "c_1"}).status_code == 403
    assert client.get("/reports/family-statement?person_id=p_x&month=2026-11").status_code == 404
    assert client.get("/reports/trend?person_id=p_a&month=2026-13").status_code == 422
    assert client.get("/reports/trend?person_id=p_a&month=2026-11", headers={"X-Caller": "o_1"}).status_code == 200


def test_a_kept_report_reopens_as_it_stands_now(client):
    kept = client.post("/chats/note", json={**NOTE, "kind": "family", "month": "2026-11", "answer": "old"}).json()
    message = client.get(f"/chats/{kept['conversation_id']}").json()["messages"][0]
    assert message["answer"].startswith("Agnes Ellis's expense statement for November 2026") and message["bills"]
