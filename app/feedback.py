"""Feedback on NDC Assist's answers: the first half of the feedback loop.

    POST /feedback          {"chat_id", "rating": "up" | "down", "reasons"?: [...], "note"?} ->
                            {"chat_id", "rating", "reasons", "note"}
    GET  /feedback/reasons  what a person can pick for each rating: {"up": [{"key", "label"}], "down": [...]}
    GET  /feedback/summary  the caller's own feedback so far: {"given", "helpful", "not_helpful", "with_reason",
                            "with_note"}

The loop: 1. a person rates an answer (helpful or not), says why (one tap on a reason) and may add a note;
2. it is kept with who gave it, the resident and the answer; 3. it is used to improve reconciliation, expense
categories and answers. Steps 1 and 2 are here. Step 3 is the next piece of work, and the screens say so ("coming
soon"): nothing here changes an answer yet.

Anyone who may ask questions may rate the answers they were given (only their own chats: the same rule as opening a
chat). One rating per person per answer: a later one replaces it. A field left out of a later call keeps what was
given before (the note; the reasons too, unless the rating changed, since reasons belong to a rating). Ratings come
back with the chat (summarizer/service.py get_conversation, "feedback"), so they are still shown after a reload.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from . import access, db

router = APIRouter(tags=["feedback"])
ASK = access.require("summarizer:ask")
RATINGS = ("up", "down")
MAX_NOTE = 500
# Why an answer was helpful or not: one tap each. What each points at is what the loop will improve.
REASONS: dict[str, dict[str, str]] = {
    "up": {"accurate": "Accurate figures", "clear": "Clear answer", "saved_time": "Saved me time"},
    "down": {"wrong_amount": "Wrong amount", "wrong_receipts": "Wrong receipts shown",
             "missed_something": "Missed something", "wrong_category": "Wrong expense category",
             "hard_to_follow": "Hard to follow"},
}


class Refused(Exception):
    def __init__(self, reason: str, status: int = 422):
        self.reason, self.status = reason, status
        super().__init__(reason)


def give(caller_id: str, body: dict) -> dict:
    chat_id, rating, note, reasons = body.get("chat_id"), body.get("rating"), body.get("note"), body.get("reasons")
    if not isinstance(chat_id, str) or not chat_id:
        raise Refused("invalid_chat")
    if rating not in RATINGS:
        raise Refused("invalid_rating")
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE):
        raise Refused("invalid_note")
    if reasons is not None and (not isinstance(reasons, list) or len(reasons) > len(REASONS[rating])
                                or not all(isinstance(r, str) and r in REASONS[rating] for r in reasons)):
        raise Refused("invalid_reasons")
    with db.session() as conn:
        chat = conn.execute("""select c.id, v.caller_id, v.person_id from chats c
            join conversations v on v.id = c.conversation_id where c.id = ?""", (chat_id,)).fetchone()
        if not chat or chat["caller_id"] != caller_id:
            raise Refused("chat_not_found", 404)
        before = conn.execute("select rating, reasons, note from feedback where chat_id = ? and caller_id = ?",
                              (chat_id, caller_id)).fetchone()
        if note is None:
            note = before["note"] if before else ""
        if reasons is None:  # reasons belong to a rating: a changed rating starts with none
            reasons = json.loads(before["reasons"] or "[]") if before and before["rating"] == rating else []
        note = " ".join(note.split())
        reasons = [key for key in REASONS[rating] if key in reasons]  # each once, in the order they are offered
        stamp = db.now()
        conn.execute("""insert into feedback (id, chat_id, caller_id, person_id, rating, reasons, note, created_at,
                                              updated_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            on conflict (chat_id, caller_id) do update set rating = excluded.rating, reasons = excluded.reasons,
                note = excluded.note, updated_at = excluded.updated_at""",
                     (db.new_id("fb"), chat_id, caller_id, chat["person_id"], rating, json.dumps(reasons), note,
                      stamp, stamp))
    return {"chat_id": chat_id, "rating": rating, "reasons": reasons, "note": note}


def given(conn, caller_id: str, chat_ids: list[str]) -> dict[str, dict]:
    """{chat_id: {"rating", "reasons", "note"}} this caller gave, for the chats listed."""
    if not chat_ids:
        return {}
    marks = ",".join("?" * len(chat_ids))
    rows = conn.execute(f"""select chat_id, rating, reasons, note from feedback
                            where caller_id = ? and chat_id in ({marks})""", (caller_id, *chat_ids)).fetchall()
    return {r["chat_id"]: {"rating": r["rating"], "reasons": json.loads(r["reasons"] or "[]"), "note": r["note"]}
            for r in rows}


def summary(caller_id: str) -> dict:
    """How much feedback this person has given: the loop's first two steps, as numbers they can see."""
    with db.session() as conn:
        row = conn.execute("""select count(*) as given,
                count(*) filter (where rating = 'up') as helpful, count(*) filter (where rating = 'down') as not_helpful,
                count(*) filter (where reasons != '[]') as with_reason, count(*) filter (where note != '') as with_note
            from feedback where caller_id = ?""", (caller_id,)).fetchone()
    return dict(row)


@router.post("/feedback")
async def feedback(body: dict = Body(...), caller: access.Caller = Depends(ASK)):
    try:
        return await run_in_threadpool(give, caller.id, body)
    except Refused as error:
        raise HTTPException(error.status, error.reason) from None


@router.get("/feedback/reasons")
def reasons(caller: access.Caller = Depends(ASK)):
    return {rating: [{"key": key, "label": label} for key, label in kinds.items()] for rating, kinds in REASONS.items()}


@router.get("/feedback/summary")
async def feedback_summary(caller: access.Caller = Depends(ASK)):
    return await run_in_threadpool(summary, caller.id)
