"""MCP tools: the PoC's parts as tools any agent can call, with the same permissions as the page.

    http://127.0.0.1:8080/mcp/      streamable HTTP; the caller's id comes in the X-Caller header, as on the page

    scan_bill(person_id, photo_base64)    receipts:write   reads a bill photo (through the receipts Nexus endpoint) into
                                                           a draft. Never saves: a person checks and saves it.
    list_bills(person_id?, month?)        receipts:read    saved bills, newest first
    list_flags(person_id?)                reconcile:read   open flags: copies, missing bills, amounts that differ
    ask(question, person_id?)             summarizer:ask   the Summarizer's guarded answer (POST /chat)

Every tool checks the caller's permission and people with app/access.py, the same code the endpoints use, so an agent
can never see or do more than the person it acts for. Amounts are whole cents, dates YYYY-MM-DD.
"""
from __future__ import annotations

import base64
import binascii
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse

from . import access, db, temporal, vocabulary
from .flows import service as flows
from .receipts import reading, service as receipts

INSTRUCTIONS = ("Receipts that care home staff upload for the residents they look after, reconciled with the residents' "
                "card transactions. Amounts are whole cents. Every tool acts only for the caller's residents. Receipts "
                "are read into drafts; a staff member reviews and records them. " + vocabulary.model_note())
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MAX_PHOTO_TEXT = (reading.MAX_IMAGE_BYTES * 4) // 3 + 4
MAX_ROWS = 100


def caller_for(ctx: Context, permission: str, person_id: str | None = None) -> access.Caller:
    """The caller named in X-Caller, who must hold `permission` and look after `person_id`."""
    headers = ctx.headers or {}
    try:
        found = access.caller(headers.get("x-caller"))
        if not found.may(permission):
            raise HTTPException(403, "not_allowed")
        found.check_person(person_id)
    except HTTPException as refused:
        raise ToolError(str(refused.detail)) from None
    return found


def _bills(person_id: str | None, month: str | None, people) -> list[dict]:
    rows = receipts.bills(person_id, month, people=people)[:MAX_ROWS]
    return [{"bill_id": b["id"], "person_id": b["person_id"], "shop": b["shop"], "bill_date": b["bill_date"],
             "total_cents": b["total_cents"], "categories": sorted({i["category"] for i in b["items"]}),
             "open_flags": len(b["open_flags"])} for b in rows]


def _flags(person_id: str | None, people) -> list[dict]:
    where, args = ["f.status = 'open'"], []
    if person_id:
        where.append("coalesce(b.person_id, l.person_id) = ?")
        args.append(person_id)
    if people is not None:
        where.append(f"coalesce(b.person_id, l.person_id) in ({', '.join('?' * len(people)) or 'null'})")
        args.extend(sorted(people))
    with db.session() as conn:
        return conn.execute(f"""select f.id as flag_id, f.kind, f.detail, coalesce(b.person_id, l.person_id) as person_id,
                                f.bill_id, f.card_line_id, f.created_at from flags f
                                left join bills b on b.id = f.bill_id left join card_lines l on l.id = f.card_line_id
                                where {' and '.join(where)} order by f.created_at desc, f.id limit {MAX_ROWS}""",
                            args).fetchall()


def build() -> MCPServer:
    server = MCPServer(name="caretaker-finance", title="NDC Assist", instructions=INSTRUCTIONS)

    @server.tool(structured_output=True, description="Read a photo of a receipt into a draft for a staff member to review. Does not record the receipt.")
    async def scan_bill(person_id: str, photo_base64: str, ctx: Context) -> dict[str, Any]:
        caller_for(ctx, "receipts:write")
        if len(photo_base64) > MAX_PHOTO_TEXT:
            raise ToolError("receipt_too_large")
        try:
            photo = base64.b64decode(photo_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ToolError("photo_not_base64") from None
        try:
            await run_in_threadpool(receipts.check_person, person_id)
            caller_for(ctx, "receipts:write", person_id)
            draft = await flows.scan_via_nexus(photo, person_id)
        except (receipts.Refused, temporal.Refused) as refused:
            raise ToolError(refused.reason) from None
        except reading.ScanFailure as failure:
            raise ToolError(failure.reason) from None
        keep = ("draft_id", "person_id", "shop", "bill_date", "total_cents", "tax_cents", "items", "needs_check",
                "possible_duplicate_of")
        return {**{key: draft.get(key) for key in keep},
                "next_step": "A staff member checks this draft and saves it on the Receipts tab."}

    @server.tool(structured_output=True, description="Recorded receipts, newest first. Month is YYYY-MM.", annotations=READ_ONLY)
    async def list_bills(ctx: Context, person_id: str | None = None, month: str | None = None) -> dict[str, Any]:
        found = caller_for(ctx, "receipts:read", person_id)
        try:
            return {"bills": await run_in_threadpool(_bills, person_id, month, found.people)}
        except receipts.Refused as refused:
            raise ToolError(refused.reason) from None

    @server.tool(structured_output=True, description="Open exceptions a staff member should review: possible duplicates, missing receipts, "
                             "amount mismatches, unusual amounts, unclear receipts, multiple possible receipts.", annotations=READ_ONLY)
    async def list_flags(ctx: Context, person_id: str | None = None) -> dict[str, Any]:
        found = caller_for(ctx, "reconcile:read", person_id)
        return {"flags": await run_in_threadpool(_flags, person_id, found.people)}

    @server.tool(structured_output=True, description="Ask a question about expenses. The answer only uses figures from recorded receipts.",
                 annotations=READ_ONLY)
    async def ask(question: str, ctx: Context, person_id: str | None = None) -> dict[str, Any]:
        found = caller_for(ctx, "summarizer:ask", person_id)
        from .main import app  # the same endpoint the page uses
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            reply = await client.post("/chat", json={"question": question, "person_id": person_id},
                                      headers={"X-Caller": found.id}, timeout=120)
        if reply.status_code in (404, 405):
            raise ToolError("The question part is not switched on yet.")
        try:
            body = reply.json()
        except ValueError:
            body = None
        if reply.status_code != 200 or not isinstance(body, dict):
            raise ToolError(str(body.get("detail", reply.status_code)) if isinstance(body, dict) else "ask_failed")
        return body

    return server


class Mount:
    """An MCP mount (/mcp, and SAFE's /safe/mcp). Each app start builds a new MCP server (its session manager runs
    once per start)."""

    def __init__(self, builder=None):
        self.app = None
        self.builder = builder or build

    async def __call__(self, scope, receive, send):
        if self.app is None:
            await PlainTextResponse("MCP is not running", 503)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @asynccontextmanager
    async def running(self):
        server = self.builder()
        # The MCP library takes only this machine's own name (its guard against a page elsewhere reaching a local
        # server by another name). Hosted, the app is reached through a gateway by a name it never knows, and the
        # sign-in stands in front of every MCP call, so the name is not checked there.
        hosted = bool(os.environ.get("DEMO_SESSION_SECRET"))
        self.app = server.streamable_http_app(
            streamable_http_path="/", stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False) if hosted else None)
        try:
            async with server.session_manager.run():
                yield
        finally:
            self.app = None


mount = Mount()
