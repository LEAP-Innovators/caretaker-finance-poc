"""Summarizer endpoints (owner: Pranathi). See spec section 5.3 for the tools and guards and section 4 for the payload.

To build here:
    POST /chat     {"question": ..., "person_id": optional} in; {"answer", "figures", "bill_ids", "tools_used"} out
Read only from the database (app.db.session()); write only to chats. Numbers come from the query tools, never from
the model.
"""
from fastapi import APIRouter

router = APIRouter(tags=["summarizer"])
