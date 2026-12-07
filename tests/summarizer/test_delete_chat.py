"""Deleting a chat (DELETE /chats/{id}): only its owner may, and it goes for good with its answers and the feedback on
them. The receipts it showed stay."""
from app import db

QUESTION = "How much did Agnes Ellis spend in November?"


def test_the_owner_deletes_a_chat_with_its_answers_and_feedback(client):
    first = client.post("/chat", json={"question": QUESTION, "person_id": "p_a"}).json()
    conversation = first["conversation_id"]
    client.post("/chat", json={"question": "And groceries?", "person_id": "p_a", "conversation_id": conversation})
    client.post("/feedback", json={"chat_id": first["chat_id"], "rating": "up"})
    with db.session() as conn:
        receipts = conn.execute("select count(*) as n from bills").fetchone()["n"]
    assert client.delete(f"/chats/{conversation}").json() == {"deleted": conversation}
    assert client.get(f"/chats/{conversation}").status_code == 404
    assert all(row["conversation_id"] != conversation for row in client.get("/chats?person_id=p_a").json())
    with db.session() as conn:
        assert conn.execute("select count(*) as n from chats where conversation_id = ?", (conversation,)).fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from feedback").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from bills").fetchone()["n"] == receipts
    assert client.delete(f"/chats/{conversation}").status_code == 404  # already gone


def test_nobody_else_can_delete_it_and_a_follow_up_to_a_deleted_chat_is_refused(client):
    reply = client.post("/chat", json={"question": QUESTION, "person_id": "p_a"}).json()
    conversation = reply["conversation_id"]
    assert client.delete(f"/chats/{conversation}", headers={"X-Caller": "o_1"}).status_code == 404
    assert client.delete(f"/chats/{conversation}", headers={"X-Caller": "c_1"}).status_code == 404
    assert client.get(f"/chats/{conversation}").status_code == 200  # still there for its owner
    client.delete(f"/chats/{conversation}")
    late = client.post("/chat", json={"question": "And groceries?", "person_id": "p_a", "conversation_id": conversation})
    assert late.status_code == 404 and late.json()["detail"] == "conversation_not_found"


def test_a_chat_deleted_while_its_answer_is_worked_out_is_not_brought_back(client, monkeypatch):
    from app.summarizer import service
    reply = client.post("/chat", json={"question": QUESTION, "person_id": "p_a"}).json()
    conversation = reply["conversation_id"]
    real = service.offline_example

    def slow(*args, **kwargs):  # the chat is deleted while the model works
        service.delete_conversation(conversation, "s_1")
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "offline_example", slow)
    late = client.post("/chat", json={"question": QUESTION, "person_id": "p_a", "conversation_id": conversation})
    assert late.status_code == 404
    with db.session() as conn:
        assert conn.execute("select count(*) as n from conversations where id = ?", (conversation,)).fetchone()["n"] == 0
