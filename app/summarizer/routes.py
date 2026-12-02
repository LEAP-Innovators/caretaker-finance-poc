"""Summarizer endpoints (owner: Pranathi). See spec section 5.3 for the tools and guards and section 4 for the payload.

To build here:
    POST /chat     {"question": ..., "person_id": optional} in; {"answer", "figures", "bill_ids", "tools_used"} out
Read only from the database (app.db.session()); write only to chats. Numbers come from the query tools, never from
the model.

Ready to use (tested in tests/summarizer):
    turn.answer(question, tools, person_id=...)   the question loop: at most 4 look-ups, guarded answer, payload above
    turn.Tool(name, description, parameters, fn)  one look-up; return amounts in keys ending _cents
    guards.py                                     the answer rules and the guards
"""
from fastapi import APIRouter

router = APIRouter(tags=["summarizer"])
