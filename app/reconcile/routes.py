"""Reconciliation endpoints (owner: Tanuj). See spec section 5.2 for the rules and section 4 for the payloads.

To build here:
    POST /reconcile/statements            CSV (date, description, amount) and person_id in; lines, matches, flags out
    GET  /reconcile/flags                 open flags, filter by person_id
    POST /reconcile/flags/{id}/choose     a person picks the bill for a choose_match flag
Write only to statements, card_lines, matches and flags. Use app.db.session() for the database and
app.receipts.names.shop_key() to compare shop names on bills and card lines.
"""
from fastapi import APIRouter

router = APIRouter(tags=["reconcile"])
