"""Feedback on NDC Assist's answers: a thumbs up or down, an optional note, and who gave it.

    POST /feedback   {"chat_id", "rating": "up" | "down", "note"?} -> {"chat_id", "rating", "note"}

Anyone who may ask questions may rate the answers they were given (only their own chats: the same rule as opening a
chat). A second rating of the same answer replaces the first. Ratings come back with the chat (summarizer/service.py
get_conversation, "feedback"), so the thumbs stay pressed after a reload.

Collected now; using it to improve matching, expense categories and answers is the next step, shown in My helpers as
coming soon.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from . import access, db

router = APIRouter(tags=["feedback"])
ASK = access.require("summarizer:ask")
RATINGS = ("up", "down")
MAX_NOTE = 500


class Refused(Exception):
    def __init__(self, reason: str, status: int = 422):
        self.reason, self.status = reason, status
        super().__init__(reason)


def give(caller_id: str, body: dict) -> dict:
    chat_id, rating, note = body.get("chat_id"), body.get("rating"), body.get("note", "")
    if not isinstance(chat_id, str) or not chat_id:
        raise Refused("invalid_chat")
    if rating not in RATINGS:
        raise Refused("invalid_rating")
    if note is None:
        note = ""
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise Refused("invalid_note")
    note = " ".join(note.split())
    with db.session() as conn:
        chat = conn.execute("""select c.id, v.caller_id, v.person_id from chats c
            join conversations v on v.id = c.conversation_id where c.id = ?""", (chat_id,)).fetchone()
        if not chat or chat["caller_id"] != caller_id:
            raise Refused("chat_not_found", 404)
        stamp = db.now()
        conn.execute("""insert into feedback (id, chat_id, caller_id, person_id, rating, note, created_at, updated_at)
            values (?, ?, ?, ?, ?, ?, ?, ?)
            on conflict (chat_id, caller_id) do update set rating = excluded.rating, note = excluded.note,
                updated_at = excluded.updated_at""",
                     (db.new_id("fb"), chat_id, caller_id, chat["person_id"], rating, note, stamp, stamp))
    return {"chat_id": chat_id, "rating": rating, "note": note}


def given(conn, caller_id: str, chat_ids: list[str]) -> dict[str, dict]:
    """{chat_id: {"rating", "note"}} this caller gave, for the chats listed."""
    if not chat_ids:
        return {}
    marks = ",".join("?" * len(chat_ids))
    rows = conn.execute(f"select chat_id, rating, note from feedback where caller_id = ? and chat_id in ({marks})",
                        (caller_id, *chat_ids)).fetchall()
    return {r["chat_id"]: {"rating": r["rating"], "note": r["note"]} for r in rows}


@router.post("/feedback")
async def feedback(body: dict = Body(...), caller: access.Caller = Depends(ASK)):
    try:
        return await run_in_threadpool(give, caller.id, body)
    except Refused as error:
        raise HTTPException(error.status, error.reason) from None
