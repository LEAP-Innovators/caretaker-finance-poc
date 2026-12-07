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

import re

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
    "balance": ("Resident funds left: the opening balance from the facility's ledger, plus money in, minus the "
                "transactions since.", []),
    "anomaly detector": ("The automatic checks over every transaction and receipt. Anomaly detection is the "
                         "checking; what it finds is raised as an exception for a person to review.", []),
    "resident expense statement": ("One resident's expenses for a month by category, with the receipts behind them.",
                                   ["family statement"]),
}


# Exception text is written once, when the exception is raised, and kept. Text kept before the vocabulary used the
# everyday words: these are those sentences (reconcile/matching.py, checks.py, steps.py and receipts/service.py as they
# were) and what each says now. db.init() rewords what is stored, once; text that fits none of them is left alone.
OLD_DETAILS: list[tuple[re.Pattern, str]] = [(re.compile(old), new) for old, new in [
    (r"^The card paid (.+?)\. It could be any of these bills: (.+)\. Pick the right one\.$",
     r"The transaction of \1 could be any of these receipts: \2. Pick the right one."),
    (r"^The card paid (.+?), but the (.+) bill that day says (.+?)\. Often tax or a tip\. Check the bill\.$",
     r"The transaction is \1, but the \2 receipt that day says \3. Often tax or a tip. Review the receipt."),
    (r"^The card paid (.+?) and no bill matches it\. Upload the bill if you have it\.$",
     r"The transaction of \1 has no receipt. Upload the receipt if you have it."),
    (r"^Several bills fit this payment\. Pick the correct bill\.$",
     r"Several receipts fit this transaction. Pick the correct receipt."),
    (r"^First bill from (.+), and it is (.+?) \((.+?)\)\. Check it is right\.$",
     r"First receipt from \1, and it is \2 (\3). Review it."),
    (r"^(.+ is more than usual: the last \d+) bills there were (.+)$", r"\1 receipts there were \2"),
    (r"^Looks like a copy of the same shop bill from (.+?): same shop(, total and day| and total)\. "
     r"Check it before it is counted twice\.$",
     r"Possible duplicate of the same merchant receipt from \1: same merchant\2. Review it before it is counted twice."),
    (r"^Looks like a copy of the (.+) bill from (.+?): same shop(, total and day| and total)\. "
     r"Check it before it is counted twice\.$",
     r"Possible duplicate of the \1 receipt from \2: same merchant\3. Review it before it is counted twice."),
    (r"^The (.+) (was|were) hard to read on this bill\. Check (it|them) against the photo, then mark it checked\.$",
     r"The \1 \2 hard to read on this receipt. Check \3 against the photo, then mark it as reviewed."),
]]


def reword(detail: str) -> str:
    """An exception's kept text in the controlled vocabulary. Text already in it (or not one of ours) comes back as is."""
    for old, new in OLD_DETAILS:
        if old.match(detail):
            said = old.sub(new, detail)
            return said.replace("shop name", "merchant name") if " hard to read on this receipt" in said else said
    return detail


def model_note() -> str:
    """One instruction for the model: say these terms, never the words they replace."""
    pairs = "; ".join(f'say "{term}", not ' + " or ".join(f'"{old}"' for old in olds)
                      for term, (_meaning, olds) in TERMS.items() if olds)
    return f"Use accounting words: {pairs}."


def model_example() -> str:
    """The same, shown once: a model copies an example more readily than a list."""
    return ("Write \"expenses\", never \"spent\" or \"spending\": \"Agnes Ellis's expenses at Walmart were $115.19\", "
            "not \"Agnes Ellis spent $115.19 at Walmart\". Write \"transaction\", never \"card payment\".")


@router.get("/vocabulary")
def vocabulary():
    return [{"term": term, "means": means, "replaces": olds} for term, (means, olds) in TERMS.items()]
