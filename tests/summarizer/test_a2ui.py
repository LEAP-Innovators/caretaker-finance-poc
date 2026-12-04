"""Every chat answer carries one A2UI v1.0 surface (app/summarizer/a2ui.py) that keeps the spec's rules."""
import json

from app.summarizer import a2ui, service
from app.summarizer.guards import off_topic

from .test_chat import NOV, model, scripted  # noqa: F401 (scripted is a fixture)

# Props each basic-catalog component may carry here, besides the common ones.
COMMON = {"id", "component", "weight", "@metadata", "@accessibility"}
PROPS = {"Text": {"text", "variant"}, "Column": {"children", "justify", "align"},
         "Row": {"children", "justify", "align"}, "List": {"children", "direction", "align"},
         "Button": {"child", "action", "variant"}}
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
            assert isinstance(pointer(data, children["path"]), list)
            templates[children["componentId"]] = children["path"]
    # Every component is reachable from root, and a binding inside a template reads each of its items.
    seen, todo = set(), [("root", None)]
    while todo:
        cid, items = todo.pop()
        if cid in seen:
            continue
        seen.add(cid)
        comp = by_id[cid]
        if cid in templates:
            items = templates[cid]
        for value in [comp.get("text")] + list(comp.get("action", {}).get("event", {}).get("context", {}).values()):
            if isinstance(value, dict):
                path = value["@path"]
                if path.startswith("/"):
                    pointer(data, path)
                else:
                    assert items, f"{cid} binds a relative path outside a template"
                    for item in pointer(data, items):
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
    assert by_id["bills_box"]["@metadata"]["disclosure"] == {"title": "The 11 bills behind this answer", "open": False}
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
    assert by_id["bills_box"]["@metadata"]["disclosure"] == {"title": "The bill behind this answer", "open": True}
    assert message["createSurface"]["dataModel"]["bills"][0] | {} == {
        "bill_id": "b_1", "person_id": "p_a", "bill_date": "2026-11-03", "when": "Nov 3", "shop": "Kroger",
        "amount": "$5.49"}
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
