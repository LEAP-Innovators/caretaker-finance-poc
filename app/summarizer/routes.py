"""Summarizer endpoints (spec 4 and 5.3). Questions run as the AnswerQuestion workflow on Temporal (workflows.py).

    POST /chat              {"question", "person_id"?, "conversation_id"?, "month"? (the one on screen)} in;
                            {"conversation_id", "chat_id", "answer", "figures", "bill_ids", "tools_used",
                             "bills", "steps"} out (service.py)
    GET  /chats?person_id=  that resident's conversations for the caller (title = first question), newest first
    GET  /chats/{id}        one conversation with its turns, bills and steps (owner only)
    DELETE /chats/{id}      deletes it for good, with its answers and their feedback (owner only)

Built and tested (tests/summarizer, evals E9-E12 and E14):
    lookups.py     spend_total, spend_by, list_bills, open_flags, policies (SAFE), graph look-ups
    turn.py        the question loop: at most 4 look-ups, history from the conversation, the guarded answer
    guards.py      the answer rules and the guards (figures from this turn or earlier in the conversation)
    guardrails     off-topic questions get one fixed line; with a resident picked, only their data is read (E14)
    service.py     conversations + turns; each turn saved under its chat id
    Page           app/web/chat.js: New chat, past chats, reopen with bills and steps

Next (Pranathi):
    GraphRAG       llm.embed for vectors over the graph when indexing time allows
    MCP            the ask tool calls this endpoint with the caller's X-Caller
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from .. import access, db, temporal
from ..receipts import service as receipts
from . import service
from .steps import answer_request
from .workflows import TASK_QUEUE, AnswerQuestion, ChatRequest

router = APIRouter(tags=["summarizer"])
ASK = access.require("summarizer:ask")
WAIT = timedelta(seconds=150)


@router.post("/chat")
async def chat(body: dict = Body(...), caller: access.Caller = Depends(ASK)):
    person_id = body.get("person_id") or None
    conversation_id = body.get("conversation_id") or None
    try:
        question = service.check_question(body.get("question"))
        if person_id is not None:
            if not isinstance(person_id, str):
                raise service.Refused("invalid_person", 422)
            await run_in_threadpool(receipts.check_person, person_id)
        if conversation_id is not None and not isinstance(conversation_id, str):
            raise service.Refused("invalid_conversation", 422)
        caller.check_person(person_id)
        month = body.get("month")  # the month on the person's screen; anything else is ignored
        month = month if isinstance(month, str) and service.MONTH.fullmatch(month) else None
        request = ChatRequest(db.new_id("ch"), question, person_id, caller.id, date.today().isoformat(),
                              conversation_id, month)
        if not temporal.on():  # tests and offline evals only
            return await run_in_threadpool(answer_request, request)
        return await temporal.run(AnswerQuestion.run, request, workflow_id=f"chat-{request.chat_id}",
                                  task_queue=temporal.queue(TASK_QUEUE), wait=WAIT,
                                  summary=f"Answer a question about {await run_in_threadpool(db.person_name, person_id)}")
    except (service.Refused, receipts.Refused, temporal.Refused) as error:
        raise HTTPException(error.status, error.reason) from None


@router.get("/chats")
async def chats(person_id: str | None = None, caller: access.Caller = Depends(ASK)):
    try:
        if person_id is not None:
            await run_in_threadpool(receipts.check_person, person_id)
            caller.check_person(person_id)
        return await run_in_threadpool(service.list_conversations, caller.id, person_id)
    except (service.Refused, receipts.Refused) as error:
        raise HTTPException(error.status, error.reason) from None


@router.post("/chats/note")
async def save_note(body: dict = Body(...), caller: access.Caller = Depends(ASK)):
    """A scanned bill, a matched statement, a list of what waits, or a report, kept as a chat (service.note)."""
    try:
        return await run_in_threadpool(service.note, caller.id, body)
    except service.Refused as error:
        raise HTTPException(error.status, error.reason) from None


@router.get("/chats/{conversation_id}")
async def open_chat(conversation_id: str, caller: access.Caller = Depends(ASK)):
    try:
        return await run_in_threadpool(service.get_conversation, conversation_id, caller.id)
    except service.Refused as error:
        raise HTTPException(error.status, error.reason) from None


@router.delete("/chats/{conversation_id}")
async def delete_chat(conversation_id: str, caller: access.Caller = Depends(ASK)):
    try:
        return await run_in_threadpool(service.delete_conversation, conversation_id, caller.id)
    except service.Refused as error:
        raise HTTPException(error.status, error.reason) from None
