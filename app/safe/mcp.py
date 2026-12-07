"""SAFE's own MCP server: the policies as tools any agent can call, with the same permissions as the page.

    http://127.0.0.1:8080/safe/mcp/     streamable HTTP; the caller's id comes in the X-Caller header

    ask_policy(question)              safe:read     a short answer citing its sections; company policy first
    search_policies(question)         safe:read     the sections that bear on a question, with their rules and citations
    list_policies()                   safe:read     the company's policies and the caller's own
    list_conflicts()                  safe:read     where the caller's own policies disagree with company policy
    add_policy(file_name, text?|file_base64?, title?, scope?)
                                      safe:write (own) / safe:manage (company)   adds a policy and reads it in
"""
from __future__ import annotations

import base64
import binascii
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from starlette.concurrency import run_in_threadpool

from .. import mcp_server
from . import flow, reading, service

INSTRUCTIONS = ("SAFE holds a care facility's policies: the company's (apply to everyone, and always come first) and "
                "each user's own (apply only to that user). Every answer cites the policy sections it rests on. Where "
                "a user's own policy disagrees with company policy, the company policy applies and the clash is listed.")
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MAX_TEXT = (reading.MAX_BYTES * 4) // 3 + 4


def _source(source: dict) -> dict:
    return {"n": source["n"], "cite": service.cite(source), "document": source["document"],
            "scope": source["scope"], "title": source["title"], "page": source["page"], "found": source["found"],
            "links": source["links"], "text": source["text"][:2000],
            "rules": [{k: r[k] for k in ("kind", "topic", "statement")} for r in source["rules"]]}


def build() -> MCPServer:
    server = MCPServer(name="safe", title="SAFE policies", instructions=INSTRUCTIONS)

    @server.tool(structured_output=True, annotations=READ_ONLY,
                 description="Ask a question about the policies. The answer cites its sources as [n].")
    async def ask_policy(question: str, ctx: Context) -> dict[str, Any]:
        caller = mcp_server.caller_for(ctx, "safe:read")
        try:
            return await run_in_threadpool(service.ask, caller, question)
        except service.Refused as refused:
            raise ToolError(refused.detail) from None

    @server.tool(structured_output=True, annotations=READ_ONLY,
                 description="The policy sections that bear on a question, company policy first, with the rules "
                             "each states and how to cite it.")
    async def search_policies(question: str, ctx: Context) -> dict[str, Any]:
        caller = mcp_server.caller_for(ctx, "safe:read")
        try:
            found = await run_in_threadpool(service.search, caller, question)
        except service.Refused as refused:
            raise ToolError(refused.detail) from None
        return {"sources": [_source(s) for s in found["sources"]], "conflicts": found["conflicts"]}

    @server.tool(structured_output=True, annotations=READ_ONLY,
                 description="The policies the caller sees: the company's, then their own.")
    async def list_policies(ctx: Context) -> dict[str, Any]:
        caller = mcp_server.caller_for(ctx, "safe:read")
        return {"policies": await run_in_threadpool(service.documents, caller)}

    @server.tool(structured_output=True, annotations=READ_ONLY,
                 description="Where the caller's own policies disagree with company policy (company policy applies).")
    async def list_conflicts(ctx: Context) -> dict[str, Any]:
        caller = mcp_server.caller_for(ctx, "safe:read")
        return {"conflicts": await run_in_threadpool(service.conflicts, caller)}

    @server.tool(structured_output=True,
                 description="Add a policy: plain text (text) or a PDF, Markdown or text file (file_base64). "
                             "scope 'user' (default) applies only to the caller; 'company' needs permission to "
                             "manage company policies. The policy is read in before this returns.")
    async def add_policy(file_name: str, ctx: Context, text: str | None = None, file_base64: str | None = None,
                         title: str | None = None, scope: str = "user") -> dict[str, Any]:
        caller = mcp_server.caller_for(ctx, "safe:read")
        if (text is None) == (file_base64 is None):
            raise ToolError("Give the policy as text or as file_base64, not both.")
        if text is not None:
            data = text.encode("utf-8")
        else:
            if len(file_base64) > MAX_TEXT:
                raise ToolError("The file is larger than 10 MB.")
            try:
                data = base64.b64decode(file_base64, validate=True)
            except (binascii.Error, ValueError):
                raise ToolError("file_base64 is not base64.") from None
        try:
            row = await run_in_threadpool(service.add, caller, data, file_name, title=title, scope=scope)
        except service.Refused as refused:
            raise ToolError(refused.detail) from None
        if row["again"] and row["status"] != "failed":
            return {**await run_in_threadpool(flow._current, row["id"]), "again": True}
        return {**await flow.read_now(row["id"], row["title"]), "again": row["again"]}

    return server


mount = mcp_server.Mount(build)
