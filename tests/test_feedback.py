"""Feedback on answers (app/feedback.py): a thumbs up or down and an optional note, kept with who gave it, one per person
per answer, and only on answers that person was given."""
from app import db

QUESTION = "How much did Agnes Ellis spend in November?"


def answer(client, caller="s_1"):
    return client.post("/chat", json={"question": QUESTION, "person_id": "p_a"}, headers={"X-Caller": caller}).json()


def test_a_rating_is_kept_with_who_gave_it_and_a_second_one_replaces_it(client):
    reply = answer(client)
    given = client.post("/feedback", json={"chat_id": reply["chat_id"], "rating": "up"})
    assert given.status_code == 200 and given.json() == {"chat_id": reply["chat_id"], "rating": "up", "note": ""}
    again = client.post("/feedback", json={"chat_id": reply["chat_id"], "rating": "down",
                                           "note": "  It left out the  pharmacy receipt. "}).json()
    assert again["note"] == "It left out the pharmacy receipt."
    with db.session() as conn:
        rows = conn.execute("select caller_id, person_id, rating, note from feedback").fetchall()
    assert rows == [{"caller_id": "s_1", "person_id": "p_a", "rating": "down", "note": "It left out the pharmacy receipt."}]
    opened = client.get(f"/chats/{reply['conversation_id']}").json()
    assert opened["messages"][0]["feedback"] == {"rating": "down", "note": "It left out the pharmacy receipt."}


def test_a_read_only_fund_officer_may_rate_the_answers_they_were_given(client):
    reply = answer(client, "o_1")
    sent = client.post("/feedback", json={"chat_id": reply["chat_id"], "rating": "up"}, headers={"X-Caller": "o_1"})
    assert sent.status_code == 200
    opened = client.get(f"/chats/{reply['conversation_id']}", headers={"X-Caller": "o_1"}).json()
    assert opened["messages"][0]["feedback"]["rating"] == "up"


def test_only_your_own_answers_and_only_up_or_down_with_a_short_note(client):
    reply = answer(client)
    chat = reply["chat_id"]
    assert client.post("/feedback", json={"chat_id": chat, "rating": "up"}, headers={"X-Caller": "o_1"}).status_code == 404
    assert client.post("/feedback", json={"chat_id": "ch_nope", "rating": "up"}).status_code == 404
    assert client.post("/feedback", json={"chat_id": chat, "rating": "meh"}).json()["detail"] == "invalid_rating"
    assert client.post("/feedback", json={"chat_id": chat, "rating": "up", "note": "x" * 501}).status_code == 422
    assert client.post("/feedback", json={"chat_id": chat, "rating": "up", "note": 5}).status_code == 422
    assert client.post("/feedback", json={"rating": "up"}).json()["detail"] == "invalid_chat"
    with db.session() as conn:
        assert conn.execute("select count(*) as n from feedback").fetchone()["n"] == 0
    opened = client.get(f"/chats/{reply['conversation_id']}").json()
    assert opened["messages"][0]["feedback"] is None
