"""Feedback on answers (app/feedback.py), the first half of the feedback loop: helpful or not, why (reasons), an
optional note, kept with who gave it, one per person per answer, and only on answers that person was given."""
import sqlite3

from app import db

QUESTION = "How much did Agnes Ellis spend in November?"


def answer(client, caller="s_1"):
    return client.post("/chat", json={"question": QUESTION, "person_id": "p_a"}, headers={"X-Caller": caller}).json()


def test_a_rating_is_kept_with_who_gave_it_and_a_second_one_replaces_it(client):
    reply = answer(client)
    given = client.post("/feedback", json={"chat_id": reply["chat_id"], "rating": "up"})
    assert given.status_code == 200
    assert given.json() == {"chat_id": reply["chat_id"], "rating": "up", "reasons": [], "note": ""}
    again = client.post("/feedback", json={"chat_id": reply["chat_id"], "rating": "down",
                                           "note": "  It left out the  pharmacy receipt. "}).json()
    assert again["note"] == "It left out the pharmacy receipt."
    with db.session() as conn:
        rows = conn.execute("select caller_id, person_id, rating, reasons, note from feedback").fetchall()
    assert rows == [{"caller_id": "s_1", "person_id": "p_a", "rating": "down", "reasons": "[]",
                     "note": "It left out the pharmacy receipt."}]
    opened = client.get(f"/chats/{reply['conversation_id']}").json()
    assert opened["messages"][0]["feedback"] == {"rating": "down", "reasons": [],
                                                 "note": "It left out the pharmacy receipt."}


def test_why_is_one_tap_and_what_was_said_before_is_kept(client):
    chat = answer(client)["chat_id"]
    offered = client.get("/feedback/reasons").json()
    assert {r["key"] for r in offered["down"]} >= {"wrong_amount", "missed_something", "wrong_category"}
    assert all(r["label"][:1].isupper() for kinds in offered.values() for r in kinds)
    client.post("/feedback", json={"chat_id": chat, "rating": "down", "note": "Pharmacy is missing."})
    picked = client.post("/feedback", json={"chat_id": chat, "rating": "down",
                                            "reasons": ["missed_something", "wrong_amount", "missed_something"]}).json()
    assert picked["reasons"] == ["wrong_amount", "missed_something"]  # each once, in the order offered
    assert picked["note"] == "Pharmacy is missing."  # a tap on a reason does not wipe the note
    noted = client.post("/feedback", json={"chat_id": chat, "rating": "down", "note": "And the tax."}).json()
    assert noted["reasons"] == ["wrong_amount", "missed_something"]  # a note does not wipe the reasons
    changed = client.post("/feedback", json={"chat_id": chat, "rating": "up"}).json()
    assert changed == {"chat_id": chat, "rating": "up", "reasons": [], "note": "And the tax."}  # reasons belong to a rating
    # A reason of the other rating, an unknown one, or something that is not a list is refused.
    for bad in (["wrong_amount"], ["made_up"], "accurate", [5]):
        refused = client.post("/feedback", json={"chat_id": chat, "rating": "up", "reasons": bad})
        assert (refused.status_code, refused.json()["detail"]) == (422, "invalid_reasons")


def test_the_loop_shows_each_person_what_they_gave(client):
    assert client.get("/feedback/summary").json() == {"given": 0, "helpful": 0, "not_helpful": 0, "with_reason": 0,
                                                      "with_note": 0}
    first, second = answer(client)["chat_id"], answer(client)["chat_id"]
    client.post("/feedback", json={"chat_id": first, "rating": "up", "reasons": ["accurate"]})
    client.post("/feedback", json={"chat_id": second, "rating": "down", "note": "Wrong month."})
    officer = answer(client, "o_1")["chat_id"]
    client.post("/feedback", json={"chat_id": officer, "rating": "down"}, headers={"X-Caller": "o_1"})
    assert client.get("/feedback/summary").json() == {"given": 2, "helpful": 1, "not_helpful": 1, "with_reason": 1,
                                                      "with_note": 1}
    assert client.get("/feedback/summary", headers={"X-Caller": "o_1"}).json()["given"] == 1  # only their own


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


def test_a_database_made_before_reasons_keeps_its_feedback_and_gains_them(tmp_path, monkeypatch):
    file = tmp_path / "old.db"
    monkeypatch.setenv("DB_PATH", str(file))
    old = db.SCHEMA.read_text(encoding="utf-8")
    line = next(l for l in old.splitlines() if l.strip().startswith("reasons "))
    conn = sqlite3.connect(file)
    conn.executescript(old.replace(line + "\n", "", 1))
    assert "reasons" not in {r[1] for r in conn.execute("pragma table_info(feedback)")}
    conn.execute("insert into caretakers (id, name) values ('c_9', 'Test')")
    conn.execute("insert into people (id, name, caretaker_id, fund_type) values ('p_9', 'Test', 'c_9', 'family')")
    conn.execute("insert into conversations values ('cv_9', 's_1', 'p_9', 'Hi', 'now', 'now')")
    conn.execute("insert into chats (id, conversation_id, question, answer, created_at) values ('ch_9', 'cv_9', 'Hi', 'Yes.', 'now')")
    conn.execute("""insert into feedback (id, chat_id, caller_id, person_id, rating, note, created_at, updated_at)
                    values ('fb_9', 'ch_9', 's_1', 'p_9', 'down', 'Kept.', 'now', 'now')""")
    conn.commit()
    conn.close()
    db.init()
    db.init()  # twice is harmless
    with db.session() as conn:
        assert conn.execute("select rating, reasons, note from feedback").fetchall() == [
            {"rating": "down", "reasons": "[]", "note": "Kept."}]
