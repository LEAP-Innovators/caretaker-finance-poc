"""The chat's bill and statement cards are A2UI v1.0 surfaces (app/web/cards.js), run in Node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CARDS = ROOT / "app" / "web" / "cards.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

BASIC = {"Text", "Column", "Row", "List", "Button", "Card", "ChoicePicker"}
CATEGORIES = ["groceries", "pharmacy", "medical", "personal care", "household", "clothing", "transport", "utilities", "other"]
DRAFT = {
    "draft_id": "d_1", "shop": "Walmart", "bill_date": "2026-11-14", "total_cents": 5273, "tax_cents": 226,
    "needs_check": ["items[0].category"], "possible_duplicate_of": [],
    "items": [
        {"description": "GV Snack Mix", "total_cents": 298, "category": "groceries", "needs_check": True},
        {"description": "Equate Ibuprofen 200mg", "total_cents": 897, "category": "pharmacy", "needs_check": False},
    ],
}


def node(call: str) -> dict:
    script = f"const c = require({json.dumps(str(CARDS))}); console.log(JSON.stringify({call}));"
    return json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=20, check=True).stdout)


def bill(draft=DRAFT, **options) -> dict:
    return node(f"c.bill({json.dumps(draft)}, {json.dumps({'resident': 'Agnes Ellis', 'categories': CATEGORIES, **options})})")


def parts(message: dict) -> tuple[dict, dict]:
    surface = message["createSurface"]
    return {c["id"]: c for c in surface["components"]}, surface["dataModel"]


def test_a_bill_card_is_an_a2ui_surface_from_the_basic_catalog():
    message = bill()
    assert message["version"] == "1.0"
    surface = message["createSurface"]
    assert surface["catalogId"].endswith("/basic/catalog.json") and surface["surfaceId"] == "bill-d_1"
    components, data = parts(message)
    assert {c["component"] for c in components.values()} <= BASIC
    assert components["root"]["component"] == "Card"
    assert "<" not in json.dumps(message)  # data, never markup
    assert data["figure"] == "$52.73"
    assert {f["name"]: f["value"] for f in data["fields"]} == {
        "Resident": "Agnes Ellis", "Merchant": "Walmart", "Date": "Nov 14, 2026",
        "Items": "2 items · Groceries, Pharmacy", "Tax": "$2.26"}


def test_an_unsure_category_is_picked_on_the_card_and_save_carries_the_pick():
    components, data = parts(bill())
    assert data["tag"] == {"text": "1 to review", "tone": "warning"}
    assert data["picks"] == [{"index": 0, "name": "GV Snack Mix", "amount": "$2.98", "label": "Category for GV Snack Mix",
                              "category": ["groceries"]}]
    assert components["pick_choice"]["component"] == "ChoicePicker"
    assert components["pick_choice"]["value"] == {"@path": "category"}
    save = components["save"]["action"]["event"]
    assert save["name"] == "save_bill" and save["context"]["picks"] == {"@path": "/picks"}
    assert components["edit"]["action"]["event"]["name"] == "edit_bill"


def test_a_total_not_read_clearly_needs_edit_and_a_match_says_matched():
    unclear = {**DRAFT, "needs_check": ["total_cents"], "items": [{**DRAFT["items"][1]}]}
    components, data = parts(bill(unclear))
    assert [b for b in components if components[b]["component"] == "Button"] == ["check"]
    assert components["check"]["action"]["event"]["name"] == "edit_bill" and data["picks"] == []
    sure = {**DRAFT, "needs_check": [], "items": [{**DRAFT["items"][1]}]}
    _, matched = parts(bill(sure, match={"line_date": "2026-11-15", "amount_cents": -5273}))
    assert matched["tag"] == {"text": "Reconciled", "tone": "accent", "mark": "check"}
    assert {"name": "Transaction", "value": "Nov 15 · $52.73", "mono": True} in matched["fields"]


def test_a_scan_card_shows_that_scan_only_not_other_saved_bills():
    _, data = parts(bill({**DRAFT, "possible_duplicate_of": ["b_1"]}))
    assert data["tag"] == {"text": "1 to review", "tone": "warning"}
    assert "b_1" not in json.dumps(data) and "saved" not in json.dumps(data).lower()


def test_a_statement_card_offers_review_and_a_question():
    result = {"statement_id": "s_1", "lines": 13, "matched": 8}
    space = {"flags": [1, 2, 3, 4, 5, 6], "card_cents": 45584, "matched_cents": 29639}
    message = node(f"c.statement({json.dumps(result)}, {json.dumps(space)}, {{resident: 'Agnes Ellis', month: '2026-11'}})")
    components, data = parts(message)
    assert {c["component"] for c in components.values()} <= BASIC
    assert data["figure"] == "8 of 13" and data["tag"] == {"text": "6 exceptions", "tone": "warning"}
    assert {f["name"]: f["value"] for f in data["fields"]} == {
        "Resident": "Agnes Ellis", "Month": "November 2026", "Transactions": "$455.84", "Reconciled": "$296.39"}
    assert components["review"]["action"]["event"] == {"name": "open_page", "context": {"page": "reconcile"}}
    assert components["ask"]["action"]["event"]["name"] == "ask"
    # Flags are gone through in the chat first; the page is the second choice.
    assert components["actions"]["children"] == ["ask", "review"] and components["ask"]["variant"] == "primary"


def test_an_upload_of_transactions_already_in_says_so_and_counts_the_whole_month():
    """Live 8 Dec: the month's figure came from the upload alone ("10 of 13" while the month held 26)."""
    space = {"flags": [1, 2, 3], "card_cents": 45584, "matched_cents": 29639, "reconciled": 10, "lines": 13}
    nothing_new = {"statement_id": "s_2", "lines": 0, "matched": 0, "already_in": 13}
    data = parts(node(f"c.statement({json.dumps(nothing_new)}, {json.dumps(space)}, {{month: '2026-11'}})"))[1]
    assert data["figure"] == "10 of 13"
    said = lambda result: node(f"c.statementSummary({json.dumps(result)}, {json.dumps(space)})")  # noqa: E731
    assert said(nothing_new) == ("All 13 transactions were already in, so nothing was added. "
                                 "10 of 13 transactions are reconciled with receipts. 3 exceptions need review.")
    assert said({"lines": 2, "matched": 1, "already_in": 13}) == (
        "Added 2 new transactions; 13 were already in. "
        "10 of 13 transactions are reconciled with receipts. 3 exceptions need review.")
    assert said({"lines": 13, "matched": 9, "already_in": 0}) == (
        "10 of 13 transactions are reconciled with receipts. 3 exceptions need review.")
    assert said({"lines": 1, "matched": 1}) .startswith("10 of 13")  # an older server's answer, no already_in


def test_the_page_opens_on_ndc_assist_not_on_a_full_page():
    page = (ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
    assert '<body data-view="assist">' in page
    assert page.index('src="web/a2ui.js') < page.index('src="web/cards.js') < page.index('src="web/chat.js')


def test_bills_are_added_in_the_chat_only():
    page = (ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
    assert '<form id="scan-form" class="card" novalidate hidden>' in page  # All bills shows no upload
    shell = (ROOT / "app" / "web" / "shell.js").read_text(encoding="utf-8")
    assert 'new CustomEvent("scanfor"' in shell and '"uploadfor"' not in shell  # "Upload receipt" goes to the chat
