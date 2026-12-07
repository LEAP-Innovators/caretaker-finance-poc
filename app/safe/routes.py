"""SAFE's endpoints. The caller's id comes in X-Caller, as for every part (app/access.py).

    GET    /safe/documents                  the policies the caller sees, company first
    POST   /safe/documents                  upload (multipart: file, title?, scope company | user); waits for reading
    GET    /safe/documents/{id}             one policy: its sections and the rules each states
    GET    /safe/documents/{id}/file        the original file
    DELETE /safe/documents/{id}             remove (one's own policy; safe:manage any)
    GET    /safe/conflicts                  where the caller's own policies disagree with company policy
    POST   /safe/ask       {"question"}     a short cited answer
    GET    /safe/search?q=                  the sections that bear on a question (for agents and the Summarizer)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import access
from . import flow, reading, service, storage

router = APIRouter(prefix="/safe", tags=["safe"])
READ = access.require("safe:read")
WRITE = access.require("safe:write")


def _refused(refused: service.Refused) -> HTTPException:
    return HTTPException(refused.status, {"reason": refused.reason, "message": refused.detail})


@router.get("/documents")
def documents(caller: access.Caller = Depends(READ)):
    return {"documents": service.documents(caller), "may": {"upload_own": caller.may("safe:write"),
                                                             "upload_company": caller.may("safe:manage")},
            "storage": storage.where()}


@router.post("/documents")
async def upload(file: UploadFile = File(...), title: str = Form(""), scope: str = Form("user"),
                 caller: access.Caller = Depends(READ)):
    data = await file.read(reading.MAX_BYTES + 1)
    try:
        row = await run_in_threadpool(service.add, caller, data, file.filename or "", title=title, scope=scope,
                                      declared_type=file.content_type)
    except service.Refused as refused:
        raise _refused(refused) from None
    if row["again"] and row["status"] != "failed":
        return {**await run_in_threadpool(flow._current, row["id"]), "again": True}
    return {**await flow.read_now(row["id"], row["title"]), "again": row["again"]}


@router.get("/documents/{document_id}")
def document(document_id: str, caller: access.Caller = Depends(READ)):
    try:
        return service.document(caller, document_id)
    except service.Refused as refused:
        raise _refused(refused) from None


@router.get("/documents/{document_id}/file")
def original(document_id: str, caller: access.Caller = Depends(READ)):
    try:
        data, kind, name = service.original(caller, document_id)
    except service.Refused as refused:
        raise _refused(refused) from None
    except FileNotFoundError:
        raise HTTPException(404, {"reason": "file_missing", "message": "The original file is not in storage."})
    safe_name = "".join(c for c in name if c.isalnum() or c in "._- ")[:100] or "policy"
    return Response(data, media_type=kind, headers={"Content-Disposition": f'inline; filename="{safe_name}"',
                                                       "X-Content-Type-Options": "nosniff"})


@router.delete("/documents/{document_id}")
def remove(document_id: str, caller: access.Caller = Depends(WRITE)):
    try:
        service.remove(caller, document_id)
    except service.Refused as refused:
        raise _refused(refused) from None
    return {"removed": document_id}


@router.get("/conflicts")
def conflicts(caller: access.Caller = Depends(READ)):
    return {"conflicts": service.conflicts(caller)}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/ask")
async def ask(body: Question, caller: access.Caller = Depends(READ)):
    try:
        return await run_in_threadpool(service.ask, caller, body.question)
    except service.Refused as refused:
        raise _refused(refused) from None


@router.get("/search")
async def search(q: str, caller: access.Caller = Depends(READ)):
    try:
        found = await run_in_threadpool(service.search, caller, q)
    except service.Refused as refused:
        raise _refused(refused) from None
    return {"sources": [{**s, "cite": service.cite(s)} for s in found["sources"]], "conflicts": found["conflicts"]}
