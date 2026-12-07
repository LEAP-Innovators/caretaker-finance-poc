"""The controlled vocabulary: one accounting term for each idea, used the same way on every screen, in every chat answer
and A2UI card, and in the agent tools' descriptions. The first step of building the knowledge model (controlled
vocabulary, then metadata, taxonomy, thesaurus, ontology, knowledge graph): clean, single-meaning terms.

    TERMS          term -> (what it means, the everyday words it replaces)
    model_note()   the terms as one instruction for the model, so its answers use them too
    GET /vocabulary   the list, for agents and other clients

Only words people read change. Names inside the code and the API (bills table, bill_id, /bills, card_lines) stay as they
are: they are the contract between the parts. tests/test_vocabulary.py fails when a replaced word comes back into text a
person sees.
"""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()

TERMS: dict[str, tuple[str, list[str]]] = {
    "receipt": ("The supporting document for one purchase (a photo of the paper receipt), with its merchant, date, total "
                "and line items.", ["bill"]),
    "transaction": ("One line of money out of the resident's card or bank account, imported from the bank (CSV now, Plaid "
                    "later).", ["card payment", "payment", "statement line"]),
    "reconciliation": ("Checking every transaction against the receipts: each one is reconciled with a receipt or becomes "
                       "an exception.", ["card statements", "match a statement"]),
    "reconciled": ("A transaction backed by a receipt, with nothing that needs review.", ["backed by a bill",
                                                                                         "saved bill"]),
    "exception": ("Something a person must review before it goes into the books: a missing or unclear receipt, a possible "
                  "duplicate, an amount mismatch, an unusual amount, a spending variance.",
                  ["flag", "anomaly", "needs a look", "to check"]),
    "missing receipt": ("A transaction with no receipt. Nothing goes into the books without one.", ["no bill",
                                                                                                    "missing bill"]),
    "unclear receipt": ("A receipt read with low confidence (blurry, torn or faded), reviewed against the photo.",
                        ["unclear bill"]),
    "possible duplicate": ("A receipt that looks like one already recorded. Never counted twice.", ["copy"]),
    "amount mismatch": ("A transaction and its receipt differ a little (often tax or a tip).", ["amount differs"]),
    "unusual amount": ("A receipt far above what is usual at that merchant, or a first large one there.", []),
    "spending variance": ("An expense category far above a usual month (twice the median of the three months before, and "
                          "$40 more).", ["spending is up", "spike"]),
    "merchant": ("Where the purchase was made.", ["shop", "store"]),
    "expenses": ("Money spent for the resident, from recorded receipts (possible duplicates left out).", ["spent",
                                                                                                          "spend"]),
    "expense category": ("What a line item was for: groceries, medical, pharmacy and so on.", []),
    "resident expense statement": ("One resident's expenses for a month by category, with the receipts behind them.",
                                   ["family statement"]),
}


def model_note() -> str:
    """One instruction for the model: say these terms, never the words they replace."""
    pairs = "; ".join(f'say "{term}", not ' + " or ".join(f'"{old}"' for old in olds)
                      for term, (_meaning, olds) in TERMS.items() if olds)
    return f"Use accounting words: {pairs}."


@router.get("/vocabulary")
def vocabulary():
    return [{"term": term, "means": means, "replaces": olds} for term, (means, olds) in TERMS.items()]
