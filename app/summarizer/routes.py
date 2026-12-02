"""Summarizer endpoints (owner: Pranathi). See spec section 5.3 for the tools and guards and section 4 for the payload.

To build here:
    POST /chat     {"question": ..., "person_id": optional} in; {"answer", "figures", "bill_ids", "tools_used"} out
Read only from the database (app.db.session()); write only to chats. Numbers come from the query tools, never from
the model.

How it runs (copy app/receipts: workflows.py, steps.py, routes.py):
    workflows.py   AnswerQuestion(chat_id, question, person_id): one step summarizer.answer, called by name
    steps.py       the step calls turn.answer(...); the model call goes through LiteLLM and shows in Langfuse as
                   summarizer.answer. Add the module to app/worker.py PARTS
    routes.py      temporal.run(...) with workflow id chat-<chat id>; Depends(access.require("summarizer:ask")) and
                   caller.check_person(person_id); look-ups only over caller.people (None means everyone)
    Fund rules     GraphRAG and PageIndex over seed/fund_rules.pdf, as their own steps, also through LiteLLM

Ready to use (tested in tests/summarizer):
    turn.answer(question, tools, person_id=...)   the question loop: at most 4 look-ups, guarded answer, payload above
    turn.Tool(name, description, parameters, fn)  one look-up; return amounts in keys ending _cents
    guards.py                                     the answer rules and the guards

Already joined up with the other parts:
    graph.query(cypher, people=caller.people)     read-only Neo4j queries for questions that follow links (app/graph.py
                                                  lists the nodes); every query keeps to $people
    llm.embed(texts, purpose="summarizer.index")  vectors through the gateway's poc-embed model, for GraphRAG
    Page                                          link each bill in bill_ids with app.billLink(bill, "See the bill")
    MCP                                           the ask tool calls POST /chat with the caller's X-Caller, so it works
                                                  as soon as the endpoint above answers with the payload above
"""
from fastapi import APIRouter

router = APIRouter(tags=["summarizer"])
