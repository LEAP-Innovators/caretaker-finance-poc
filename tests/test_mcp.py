"""MCP tools over real streamable HTTP: the same permissions as the page, and the same answers."""
import asyncio
import base64
import re
import socket
import threading
import time
from contextlib import contextmanager

import httpx2
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from app import db

from .conftest import DEMO_PHOTO
from .test_flows import waiting_line


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def served(fresh):
    """The app on a real port, on its own fresh data."""
    with running_app() as url:
        yield url


@contextmanager
def running_app():
    """The app on a real port; yields its MCP address."""
    from app.main import app
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}/mcp/"
    finally:
        server.should_exit = True
        thread.join(20)


def call(url, caller, tool, **arguments):
    async def go():
        async with httpx2.AsyncClient(headers={"X-Caller": caller} if caller else {}, timeout=60) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                if tool is None:
                    return [t.name for t in (await client.list_tools()).tools]
                return await client.call_tool(tool, arguments)
    return asyncio.run(go())


def refusal(result) -> str:
    assert result.is_error
    return re.sub(r"^Error executing tool \w+: ", "", result.content[0].text)


def test_the_four_tools_are_offered(served):
    assert sorted(call(served, "c_1", None)) == ["ask", "list_bills", "list_flags", "scan_bill"]


def test_a_caretaker_lists_only_their_own_peoples_bills(served):
    result = call(served, "c_1", "list_bills")
    bills = result.structured_content["bills"]
    with db.session() as conn:
        own = {r["id"] for r in conn.execute("select id from people where caretaker_id = 'c_1'").fetchall()}
    assert bills and {b["person_id"] for b in bills} <= own
    assert all(isinstance(b["total_cents"], int) for b in bills)
    assert refusal(call(served, "c_1", "list_bills", person_id="p_b")) == "person_not_allowed"


def test_no_caller_or_an_unknown_one_gets_nothing(served):
    assert refusal(call(served, None, "list_bills")) == "caller_needed"
    assert refusal(call(served, "x_9", "list_flags")) == "caller_unknown"


def test_scan_bill_reads_a_draft_and_never_saves(served):
    photo = base64.b64encode(DEMO_PHOTO.read_bytes()).decode()
    draft = call(served, "c_1", "scan_bill", person_id="p_a", photo_base64=photo).structured_content
    assert (draft["shop"], draft["total_cents"], draft["bill_date"]) == ("Walmart", 5273, "2026-11-14")
    assert "Receipts tab" in draft["next_step"]
    with db.session() as conn:
        assert conn.execute("select saved_bill_id from drafts where id = ?",
                            (draft["draft_id"],)).fetchone()["saved_bill_id"] is None
    assert refusal(call(served, "o_1", "scan_bill", person_id="p_a", photo_base64=photo)) == "not_allowed"
    assert refusal(call(served, "c_1", "scan_bill", person_id="p_b", photo_base64=photo)) == "person_not_allowed"
    assert refusal(call(served, "c_1", "scan_bill", person_id="p_a", photo_base64="not base64!")) == "photo_not_base64"


def test_list_flags_keeps_to_the_callers_people(served):
    waiting_line(person="p_a")
    waiting_line(person="p_b")
    mine = call(served, "c_1", "list_flags").structured_content["flags"]
    everyone = call(served, "o_1", "list_flags").structured_content["flags"]
    assert {f["person_id"] for f in mine} == {"p_a"}
    assert {f["person_id"] for f in everyone} == {"p_a", "p_b"}
    assert all(f["kind"] == "missing_receipt" for f in everyone)


def test_ask_gives_the_same_guarded_answer_as_the_page(served, monkeypatch):
    from app.summarizer import turn
    from .summarizer.test_chat import NOV, model
    scripted = model(("spend_total", {"person_id": "p_a", "category": "groceries", **NOV}))
    monkeypatch.setattr(turn, "gateway_complete", lambda messages, specs, session=None: scripted(messages, specs))
    answer = call(served, "c_1", "ask", question="How much went on groceries?", person_id="p_a").structured_content
    assert answer["answer"] == "It comes to $59.38." and answer["figures"] == [{"label": "$59.38", "cents": 5938}]
    assert len(answer["bill_ids"]) == 5 and {b["person_id"] for b in answer["bills"]} == {"p_a"}
    assert refusal(call(served, "c_1", "ask", question="x", person_id="p_b")) == "person_not_allowed"


def test_a_hosted_app_answers_mcp_under_its_own_address_behind_the_sign_in(fresh, monkeypatch):
    """Live, 8 Dec: on the hosted address every MCP call got 421 "Invalid Host header". The MCP library takes only
    this machine's own name unless told; hosted, the app is reached by a name it never knows, and the sign-in stands
    in front of it."""
    from app import login
    monkeypatch.setenv("DEMO_SESSION_SECRET", "s" * 32)
    until = str(int(time.time()) + 600)
    signed_in = {login.COOKIE: f"{until}.{login.signature(until)}"}
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Host": "assist.example.org", "Accept": "application/json, text/event-stream", "X-Caller": "c_1"}
    with running_app() as url:
        for address, tool in ((url, "list_bills"), (url.replace("/mcp/", "/safe/mcp/"), "ask_policy")):
            assert httpx2.post(address, json=listing, headers=headers).status_code == 401  # not signed in
            reply = httpx2.post(address, json=listing, headers=headers, cookies=signed_in)
            assert reply.status_code == 200, reply.text
            assert tool in reply.text
    # On a laptop (no sign-in) the library's guard stays: a page elsewhere cannot reach the tools by another name.
    monkeypatch.delenv("DEMO_SESSION_SECRET")
    with running_app() as url:
        assert httpx2.post(url, json=listing, headers=headers).status_code == 421
