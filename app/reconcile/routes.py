"""Reconciliation endpoints (owner: Tanuj). See spec section 5.2 for the rules and section 4 for the payloads.

To build here:
    POST /reconcile/statements            CSV (date, description, amount) and person_id in; lines, matches, flags out
    GET  /reconcile/flags                 open flags, filter by person_id
    POST /reconcile/flags/{id}/choose     a person picks the bill for a choose_match flag
Write only to statements, card_lines, matches and flags. Use app.db.session() for the database.

Ready to use (tested in tests/reconcile):
    statements.read(csv_text, month)   checks the file and returns the lines, card numbers covered; raises Refused
    matching.run(lines, bills)         match / choose_match / leave / amount_mismatch / missing_receipt per line
    matching.detail(decision)          the flag's words for a caretaker
    checks.unusual(bill, saved)        the unusual_amount check for one bill
"""
from fastapi import APIRouter

router = APIRouter(tags=["reconcile"])
