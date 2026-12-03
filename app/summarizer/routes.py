"""Summarizer endpoints (spec 4 and 5.3). Questions run as the AnswerQuestion workflow on Temporal (workflows.py).

    POST /chat     {"question": ..., "person_id": optional} in;
                   {"chat_id", "answer", "figures", "bill_ids", "tools_used", "bills", "steps"} out (service.py)
Reads the ledger only and writes only to chats. Numbers come from the look-ups (lookups.py), never from the model.

Built and tested (tests/summarizer, evals E9-E12):
    lookups.py     spend_total, spend_by, list_bills, open_flags: fixed SQL with parameters, the caller's people only
    turn.py        the question loop: at most 4 look-ups, the guarded answer
    guards.py      the answer rules and the guards
    service.py     one chat: the caller checked again, the answer saved under its chat id
    Page           app/web/chat.js: the chat behind the floating button on every tab; each answer with the
                   look-ups it made ("steps") and the bills behind it as links (app.billLink)

Next (Pranathi):
    Fund rules     PageIndex over seed/fund_rules.pdf as a fund_rules(question) look-up that cites the page, and the
                   fund-rule check; as their own steps in workflows.py, model calls through LiteLLM
    GraphRAG       over the graph (graph.query(cypher, people=caller.people) reads Neo4j, every query keeps to
                   $people; app/graph.py lists the nodes) and llm.embed(texts, purpose="summarizer.index") for vectors
    MCP            the ask tool calls this endpoint with the caller's X-Caller, so it follows every change here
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
    try:
        question = service.check_question(body.get("question"))
        if person_id is not None:
            if not isinstance(person_id, str):
                raise service.Refused("invalid_person", 422)
            await run_in_threadpool(receipts.check_person, person_id)
        caller.check_person(person_id)
        request = ChatRequest(db.new_id("ch"), question, person_id, caller.id, date.today().isoformat())
        if not temporal.on():  # tests and offline evals only
            return await run_in_threadpool(answer_request, request)
        return await temporal.run(AnswerQuestion.run, request, workflow_id=f"chat-{request.chat_id}",
                                  task_queue=temporal.queue(TASK_QUEUE), wait=WAIT,
                                  summary=f"Answer a question about {await run_in_threadpool(db.person_name, person_id)}")
    except (service.Refused, receipts.Refused, temporal.Refused) as error:
        raise HTTPException(error.status, error.reason) from None
