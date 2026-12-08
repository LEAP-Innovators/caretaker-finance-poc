"""Every chat answer carries one A2UI v1.0 surface (app/summarizer/a2ui.py) that keeps the spec's rules."""
import json

from app.summarizer import a2ui, service
from app.summarizer.guards import off_topic

from .test_chat import NOV, model, scripted  # noqa: F401 (scripted is a fixture)

# Props each basic-catalog component may carry here, besides the common ones.
COMMON = {"id", "component", "weight", "@metadata", "@accessibility"}
PROPS = {"Text": {"text", "variant"}, "Column": {"children", "justify", "align"},
         "Row": {"children", "justify", "align"}, "List": {"children", "direction", "align"},
         "Button": {"child", "action", "variant"}, "Card": {"child"}}
TEXT_VARIANTS = {"body", "caption"}
BUTTON_VARIANTS = {"default", "primary", "borderless"}


def pointer(data, path: str):
    """JSON Pointer lookup (RFC 6901); KeyError when the path is not in the data."""
    value = data
    for part in [p for p in path.split("/") if p]:
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def check_surface(message: dict) -> dict:
    """The spec's rules for one createSurface message; returns the components by id."""
    assert set(message) == {"version", "createSurface"} and message["version"] == "1.0"
    surface = message["createSurface"]
    assert set(surface) <= {"surfaceId", "catalogId", "sendDataModel", "components", "dataModel", "metadata"}
    assert surface["surfaceId"] and surface["catalogId"] == a2ui.BASIC_CATALOG and "theme" not in surface
    components = surface["components"]
    by_id = {c["id"]: c for c in components}
    assert len(by_id) == len(components), "component ids are unique"
    assert "root" in by_id
    data = surface["dataModel"]
    templates = {}  # component id -> the data path its items come from
    for comp in components:
        kind = comp["component"]
        assert kind in PROPS and kind in a2ui.COMPONENTS, kind
        assert set(comp) <= COMMON | PROPS[kind], (comp["id"], set(comp) - COMMON - PROPS[kind])
        if kind == "Text":
            assert comp.get("variant", "body") in TEXT_VARIANTS
        if kind == "Button":
            assert comp["child"] in by_id and comp.get("variant", "default") in BUTTON_VARIANTS
            assert set(comp["action"]) == {"event"} and comp["action"]["event"]["name"]
        children = comp.get("children")
        if isinstance(children, list):
            assert all(child in by_id for child in children), comp["id"]
        elif isinstance(children, dict):
            assert set(children) == {"path", "componentId"} and children["componentId"] in by_id
            if children["path"].startswith("/"):  # a relative path is a list inside each item of an outer template
                assert isinstance(pointer(data, children["path"]), list)
            templates[children["componentId"]] = children["path"]
    # Every component is reachable from root, and a binding inside a template reads each of its items (`items` is the
    # list of data items a component is drawn for; None outside any template).
    seen, todo = set(), [("root", None)]
    while todo:
        cid, items = todo.pop()
        if cid in seen:
            continue
        seen.add(cid)
        comp = by_id[cid]
        if cid in templates:
            path = templates[cid]
            if path.startswith("/"):
                items = pointer(data, path)
            else:
                assert items is not None, f"{cid} lists a relative path outside a template"
                items = [inner for item in items for inner in pointer(item, path)]
        bound = [comp.get("text"), comp.get("@metadata", {}).get("fill")]
        for value in bound + list(comp.get("action", {}).get("event", {}).get("context", {}).values()):
            if isinstance(value, dict):
                path = value["@path"]
                if path.startswith("/"):
                    pointer(data, path)
                else:
                    assert items is not None, f"{cid} binds a relative path outside a template"
                    for item in items:
                        pointer(item, path)
        children = comp.get("children")
        nested = children if isinstance(children, list) else [children["componentId"]] if children else []
        todo += [(child, items) for child in nested + ([comp["child"]] if "child" in comp else [])]
    assert seen == set(by_id), f"not reachable from root: {set(by_id) - seen}"
    return by_id


def test_an_answer_with_bills_is_one_valid_surface(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    body = client.post("/chat", json={"question": "How much did Agnes Ellis spend in November?",
                                      "person_id": "p_a"}).json()
    by_id = check_surface(body["a2ui"])
    surface = body["a2ui"]["createSurface"]
    assert surface["surfaceId"] == f"chat-{body['chat_id']}"
    data = surface["dataModel"]
    assert data["answer"] == body["answer"] == "It comes to $378.01."
    assert [b["bill_id"] for b in data["bills"]] == body["bill_ids"] and len(data["bills"]) == 11
    assert [s["text"] for s in data["steps"]] == body["steps"]
    assert by_id["bills_box"]["@metadata"]["disclosure"] == {"title": "The 11 receipts behind this answer", "open": False}
    assert by_id["bill_open"]["action"]["event"]["name"] == "open_bill"
    assert "tone" not in by_id["answer"]["@metadata"]
    # The surface holds no figure the payload does not: its amounts are the bills' own totals.
    amounts = {b["amount"] for b in data["bills"]}
    assert amounts == {f"${b['total_cents'] / 100:,.2f}" for b in body["bills"]}


def test_an_off_topic_answer_is_a_muted_surface_with_no_bills(client, scripted):
    from app.summarizer.turn import Reply
    scripted["model"] = lambda messages, specs: Reply("Sure, here is a coffee recipe.")
    body = client.post("/chat", json={"question": "How do I make coffee?", "person_id": "p_a"}).json()
    by_id = check_surface(body["a2ui"])
    assert body["a2ui"]["createSurface"]["dataModel"]["answer"] == off_topic("Agnes Ellis")
    assert set(by_id) == {"root", "answer"} and by_id["answer"]["@metadata"]["tone"] == "muted"


def test_a_reopened_chat_carries_the_same_surface(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "category": "groceries", **NOV}))
    body = client.post("/chat", json={"question": "Groceries?", "person_id": "p_a"}).json()
    opened = client.get(f"/chats/{body['conversation_id']}").json()
    assert opened["messages"][0]["a2ui"] == body["a2ui"]
    check_surface(opened["messages"][0]["a2ui"])


def test_one_bill_starts_open_and_says_bill(client):
    bill = {"bill_id": "b_1", "person_id": "p_a", "shop": "Kroger", "bill_date": "2026-11-03", "total_cents": 549}
    message = a2ui.answer_surface("ch_1", "It was $5.49.", [bill], [], [549])
    by_id = check_surface(message)
    assert by_id["bills_box"]["@metadata"]["disclosure"] == {"title": "The receipt behind this answer", "open": True}
    assert message["createSurface"]["dataModel"]["bills"][0] | {} == {
        "bill_id": "b_1", "person_id": "p_a", "bill_date": "2026-11-03", "when": "Nov 3", "shop": "Kroger",
        "amount": "$5.49", "total_cents": 549}
    context = by_id["bill_open"]["action"]["event"]["context"]  # See receipt shows the photo, named by merchant and total
    assert context["shop"] == {"@path": "shop"} and context["total_cents"] == {"@path": "total_cents"}
    assert "steps_box" not in by_id
    json.dumps(message)  # plain JSON, nothing else


def test_the_validator_catches_a_broken_surface():
    import pytest
    good = a2ui.answer_surface("ch_1", "Hi.", [], ["Looked."], [])
    broken = json.loads(json.dumps(good))
    broken["createSurface"]["components"].append({"id": "stray", "component": "Text", "text": "x"})
    with pytest.raises(AssertionError):
        check_surface(broken)
    broken = json.loads(json.dumps(good))
    broken["createSurface"]["components"][0]["children"].append("missing")
    with pytest.raises(AssertionError):
        check_surface(broken)


# The picture beside an answer (app/summarizer/visual.py, drawn by a2ui._summary) --------------------------------------

def summary_of(body: dict) -> tuple[dict, dict]:
    by_id = check_surface(body["a2ui"])
    return by_id, body["a2ui"]["createSurface"]["dataModel"].get("summary")


def test_a_total_comes_with_figure_tiles_its_bills_and_a_link_to_all_bills(client, scripted):
    scripted["model"] = model(("spend_total", {"person_id": "p_a", **NOV}))
    body = client.post("/chat", json={"question": "How much did Agnes Ellis spend in November?", "person_id": "p_a"}).json()
    by_id, summary = summary_of(body)
    assert by_id["summary"]["component"] == "Card" and by_id["root"]["children"][:2] == ["answer", "summary"]
    assert summary["title"] == "November 2026 · Agnes Ellis"
    assert summary["tiles"] == [{"label": "Expenses", "value": "$378.01"}, {"label": "Receipts", "value": "11"}]
    assert summary["links"] == [{"label": "All receipts", "page": "receipts", "month": "2026-11"}]
    # The bills sit inside the card, and the card's figure is the answer's own.
    assert "bills_box" in by_id["summary_body"]["children"] and "$378.01" in body["answer"]
    assert by_id["link"]["action"]["event"]["name"] == "open_page"
    assert body["summary"] == summary


def test_spend_by_shop_draws_bars_the_largest_full(client, scripted):
    scripted["model"] = model(("spend_by", {"person_id": "p_a", "group_by": "shop", **NOV}),
                              answer="The most went to {figure}.", read="groups.0.group")
    body = client.post("/chat", json={"question": "Which shop cost the most?", "person_id": "p_a"}).json()
    by_id, summary = summary_of(body)
    rows = summary["bars"]["rows"]
    assert summary["bars"]["title"] == "By merchant" and rows[0]["share"] == 1.0
    assert all(0 <= r["share"] <= 1 for r in rows) and [r["share"] for r in rows] == sorted((r["share"] for r in rows), reverse=True)
    assert by_id["bar_meter"]["@metadata"] == {"style": "meter", "fill": {"@path": "share"}}
    assert rows[0]["name"] in body["answer"]


def test_a_month_review_shows_a_meter_what_waits_and_a_link_to_that_month(client):
    from ..test_flows import waiting_line
    waiting_line()
    body = client.post("/chat", json={"question": "Summarize reconciliation for 2026-11.", "person_id": "p_a"}).json()
    by_id, summary = summary_of(body)
    matched, lines = summary["meter"]["value"].split(" of ")
    assert f"{matched} of {lines} transactions reconciled" in body["answer"]
    assert {"label": "Reconciliation", "page": "reconcile", "month": "2026-11"} in summary["links"]
    assert summary["meter"]["share"] == 0 and summary["tiles"] == [{"label": "Exceptions", "value": "1"}]
    [flag] = summary["flags"]
    assert (flag["what"], flag["month"]) == ("Missing receipt", "2026-11")
    # What can be done about it in the chat: scan the bill (the card payment named), close it, or Review.
    assert [(a["label"], a["do"]) for a in flag["actions"]] == [
        ("Scan the receipt", "scan"), ("Close without a receipt", "resolve"), ("Review", "review")]
    scan = flag["actions"][0]
    assert scan["flag_id"].startswith("f_") and (scan["person_id"], scan["line_date"], scan["amount_cents"]) == (
        "p_a", "2026-11-15", -5273)
    assert flag["actions"][2]["month"] == "2026-11"
    event = by_id["flag_act"]["action"]["event"]
    assert event["name"] == "flag_action" and event["context"]["do"] == {"@path": "do"}


def test_a_refusal_or_a_look_up_that_found_nothing_has_no_picture(client, scripted):
    from app.summarizer.turn import Reply
    scripted["model"] = lambda messages, specs: Reply("Sure, here is a coffee recipe.")
    body = client.post("/chat", json={"question": "How do I make coffee?", "person_id": "p_a"}).json()
    assert summary_of(body)[1] is None and body["summary"] is None
    scripted["model"] = model(("spend_total", {"person_id": "p_a", "date_from": "2020-01-01", "date_to": "2020-01-31"}))
    body = client.post("/chat", json={"question": "Spending in January 2020?", "person_id": "p_a"}).json()
    assert body["summary"] is None and "summary" not in check_surface(body["a2ui"])


def test_a_total_with_an_unread_amount_says_not_known_and_no_figure():
    from app.summarizer import visual
    seen = {"found": "incomplete", "bill_count": 2, "items_without_amount": 1, "bills": []}
    picture = visual.build([{"name": "spend_total", "arguments": {"person_id": "p_a", **NOV}, "seen": seen}], {"p_a": "Agnes Ellis"})
    assert picture["tiles"][0] == {"label": "Expenses", "value": "Not known yet"}
    assert visual.build([{"name": "spend_total", "arguments": {}, "seen": {"refused": "no"}}], {}) is None



def test_receipts_asked_by_category_show_that_categorys_part():
    """Seen on live (7 Dec): "pharmacy in November" answered $56.90 but the bars showed each receipt's whole total."""
    from app.summarizer import visual
    seen = {"bill_count": 2, "bills": [
        {"bill_id": "b1", "shop": "Walmart", "bill_date": "2026-11-16", "total_cents": 3272, "items": [
            {"item": "Rx Refill", "category": "pharmacy", "amount_cents": 1500},
            {"item": "Acetaminophen 500mg", "category": "pharmacy", "amount_cents": 897},
            {"item": "Shampoo", "category": "personal care", "amount_cents": 649}]},
        {"bill_id": "b2", "shop": "CVS Pharmacy", "bill_date": "2026-11-07", "total_cents": 1147, "items": [
            {"item": "Ibuprofen 200mg 100ct", "category": "pharmacy", "amount_cents": 1147}]}]}
    step = {"name": "list_bills", "arguments": {"person_id": "p_a", "category": "pharmacy", **NOV}, "seen": seen}
    rows = visual.build([step], {"p_a": "Agnes Ellis"})["bars"]["rows"]
    assert [(r["name"], r["value"]) for r in rows] == [("Walmart", "$23.97"), ("CVS Pharmacy", "$11.47")]
    assert rows[0]["note"].endswith("Rx Refill, Acetaminophen 500mg · of $32.72") and "Shampoo" not in rows[0]["note"]
    assert "of $" not in rows[1]["note"]  # the whole receipt is pharmacy
    # Not asked by category: each receipt's own total, as before.
    plain = visual.build([{**step, "arguments": {"person_id": "p_a", **NOV}}], {"p_a": "Agnes Ellis"})["bars"]["rows"]
    assert [r["value"] for r in plain] == ["$32.72", "$11.47"] and "Shampoo" in plain[0]["note"]


def test_waiting_items_offer_the_bills_to_match_and_a_read_only_caller_gets_review_only():
    from app.summarizer import visual
    row = {"id": "f_1", "kind": "choose_match", "detail": "Could be either.", "line_date": "2026-11-12",
           "options": [{"bill_id": "b_1", "bill_date": "2026-11-10", "shop": "Great Clips", "total_cents": 1800},
                       {"bill_id": "b_2", "bill_date": "2026-11-12", "shop": "Great Clips", "total_cents": 1800}]}
    old = {"id": "f_2", "kind": "unusual_amount", "detail": "Big.", "bill_date": "2026-10-03"}
    items, more = visual.tasks([row, old], "2026-11", writable=True)
    assert more is None and len(items) == 1  # October's flag is not in November's list
    assert [(a["label"], a["do"], a["bill_id"]) for a in items[0]["actions"]] == [
        ("Reconcile with Great Clips · Nov 10 · $18.00", "choose", "b_1"),
        ("Reconcile with Great Clips · Nov 12 · $18.00", "choose", "b_2"),
        ("Review", "review", "")]
    assert all(set(a) == set(visual.ACTION) for a in items[0]["actions"])  # one Button template reads every action
    items, _ = visual.tasks([row], "2026-11", writable=False)
    assert [a["do"] for a in items[0]["actions"]] == ["review"]
    items, more = visual.tasks([{**old, "id": f"f_{n}", "bill_date": "2026-11-03"} for n in range(6)], "2026-11", True)
    assert len(items) == visual.MAX_FLAGS and more == "and 2 more in Reconciliation"
    assert items[0]["actions"][0] == {**visual.ACTION, "label": "Mark as reviewed", "do": "resolve", "flag_id": "f_0"}


def test_open_receipt_names_the_merchant_and_total_for_the_photo_it_shows():
    from app.summarizer import visual
    row = {"id": "f_1", "kind": "unusual_amount", "bill_id": "b_0005", "person_id": "p_a", "bill_date": "2026-11-18",
           "shop": "Millbrook Medical Supply", "bill_total_cents": 14999, "detail": "First receipt from it"}
    items, _ = visual.tasks([row], "2026-11", writable=False)
    opened = next(a for a in items[0]["actions"] if a["do"] == "open")
    assert (opened["shop"], opened["total_cents"], opened["bill_date"]) == ("Millbrook Medical Supply", 14999, "2026-11-18")
    components = []
    a2ui._summary({"flags": items}, components)
    context = next(c for c in components if c["id"] == "flag_act")["action"]["event"]["context"]
    assert context["shop"] == {"@path": "shop"} and context["total_cents"] == {"@path": "total_cents"}
